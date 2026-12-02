"""Trusted profile and authenticated recovery guards with simulated file owner.

These tests do not qualify host resource enforcement or browser rendering.
"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase

from .browser_provider import BrowserBackend
from .desktop_provider import MEMBER_SIZES, DesktopBackend, desktop_resource_profile
from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied


class DesktopResourceProfileTests(SimpleTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = self.root / 'desktop-resource-profile'
        self.fstat = os.fstat
        self.owner = Owner(uuid4(), uuid4(), uuid4())
        self.host_owner = patch('workspaces.desktop_provider._profile_fstat', side_effect=self.root_owned)
        self.host_owner.start()
        self.addCleanup(self.host_owner.stop)
        def parent_init(backend, root, *args, **kwargs):
            backend.root = Path(root)
        initializer = patch.object(BrowserBackend, '__init__', autospec=True, side_effect=parent_init)
        initializer.start()
        self.addCleanup(initializer.stop)

    def root_owned(self, descriptor):
        info = self.fstat(descriptor)
        return SimpleNamespace(st_uid=0, st_mode=info.st_mode)

    def backend(self, requested=None):
        return DesktopBackend(self.root, '/artifacts', None, '/audit', resource_profile=requested)

    def write(self, value):
        self.config.write_text(json.dumps(value))
        self.config.chmod(0o600)


    def test_changed_profile_cannot_reinterpret_authenticated_state(self):
        backend = self.backend('compact')
        store = LocalWorkspaceStore(self.root, backend)
        store._save(self.owner, {'owner': self.owner.fields(), 'image': backend.image_revision})
        self.write({'schema': 1, 'profile': 'browser'})
        with self.assertRaises(ProviderDenied):
            LocalWorkspaceStore(self.root, self.backend()).inspect(self.owner)


    def sized(self, sizes):
        return DesktopBackend(self.root, '/artifacts', None, '/audit', resource_profile='small',
                              size_for=lambda owner: sizes.get(owner['subject'], 'small'))

    def test_each_member_runs_at_its_assigned_size_under_its_own_label(self):
        """ADR 0139: medium and large bind their own label, guest size, and host limits."""
        expected = {'small': (4096, 4, 4608, '400000 100000'), 'medium': (8192, 4, 8704, '400000 100000'),
                    'large': (16384, 8, 16896, '800000 100000')}
        for size, (guest, vcpus, host, quota) in expected.items():
            with self.subTest(size=size):
                backend = self.sized({str(self.owner.subject): size})
                label = backend.image_revision_for(self.owner.fields())
                self.assertTrue(label.endswith(f':resource-{size}-adr0139'))
                config = {'boot-source': {'boot_args': 'console=ttyS0'}}
                backend.configure({'image': label}, config)
                self.assertEqual((config['machine-config']['mem_size_mib'], config['machine-config']['vcpu_count']),
                                 (guest, vcpus))
                # Host memory: the guest reports its free pages to the host; the balloon takes no memory.
                self.assertEqual(config['balloon'], {'amount_mib': 0, 'deflate_on_oom': True,
                                                     'stats_polling_interval_s': 0, 'free_page_reporting': True})
                limits = backend.resource_limits_for({'image': label})
                self.assertEqual((limits['memory.max'], limits['cpu.max'], limits['memory.swap.max']),
                                 (str(host * 1024 * 1024), quota, '0'))
        # Existing small workspaces keep exactly the label the first slice gave them.
        self.assertEqual(self.sized({}).image_revision_for(self.owner.fields()), self.backend().image_revision)
        self.assertTrue(all(size['guest_mib'] >= 4096 and size['vcpus'] >= 4 for size in MEMBER_SIZES.values()))

    def test_an_unknown_or_missing_size_fails_closed(self):
        for answer in ('tiny', '', None, 8192):
            with self.subTest(answer=answer):
                backend = DesktopBackend(self.root, '/artifacts', None, '/audit', resource_profile='small',
                                         size_for=lambda owner, answer=answer: answer)
                with self.assertRaises(ProviderDenied):
                    backend.image_revision_for(self.owner.fields())
        backend = self.sized({})
        for state in ({}, {'image': 'other-label'}, {'image': backend.image_revision + ':resource-tiny-adr0139'}):
            with self.subTest(state=state), self.assertRaises(ProviderDenied):
                backend.configure(state, {'boot-source': {'boot_args': 'console=ttyS0'}})

    def test_only_member_sizing_reads_a_member_size(self):
        self.write({'schema': 1, 'profile': 'browser'})
        browser = DesktopBackend(self.root, '/artifacts', None, '/audit',
                                 size_for=lambda owner: 'large')
        self.assertEqual(browser.image_revision_for(self.owner.fields()), browser.image_revision)
        config = {'boot-source': {'boot_args': 'console=ttyS0'}}
        browser.configure({}, config)
        self.assertEqual(config['machine-config']['mem_size_mib'], 1024)

    def test_a_size_change_rebinds_the_label_at_the_next_cold_boot(self):
        sizes = {}
        backend = self.sized(sizes)
        store = LocalWorkspaceStore(self.root, backend)
        state = {'owner': self.owner.fields(), 'image': backend.image_revision_for(self.owner.fields()),
                 'disk_generation': 1}
        state['storage_profile'] = store._storage_profile(state)
        self.assertEqual(store._select_boot_image(state)['image'], state['image'])
        sizes[str(self.owner.subject)] = 'medium'
        moved = store._select_boot_image(state)
        self.assertTrue(moved['image'].endswith(':resource-medium-adr0139'))
        self.assertNotEqual(moved['image'], state['image'])

    def test_only_browser_moves_to_small_and_only_when_asked(self):
        self.write({'schema': 1, 'profile': 'browser'})
        browser = self.backend()
        self.assertEqual(browser.resource_profile, 'browser')
        moved = self.backend('small')
        self.assertEqual(moved.resource_profile, 'small')
        self.assertNotEqual(moved.image_revision, browser.image_revision)
        self.assertEqual(self.backend().resource_profile, 'small')
        with self.assertRaises(ProviderDenied):
            self.backend('browser')  # never back down
        self.write({'schema': 1, 'profile': 'compact'})
        with self.assertRaises(ProviderDenied):
            self.backend('small')  # compact qualification is never resized
        self.config.unlink()
        LocalWorkspaceStore(self.root, self.backend())
        with self.assertRaises(ProviderDenied):
            self.backend('small')  # an existing implicit compact provider stays compact

    def test_unknown_extra_and_duplicate_fields_fail_closed(self):
        for value in ({'schema': 1, 'profile': 'unknown'}, {'schema': True, 'profile': 'compact'},
                      {'schema': 1, 'profile': 'browser', 'memory': 4096}, [], None):
            with self.subTest(value=value):
                self.write(value)
                with self.assertRaises(ProviderDenied):
                    self.backend()
        self.config.write_text('{"schema":1,"profile":"compact","profile":"browser"}')
        with self.assertRaises(ProviderDenied):
            self.backend()
        with self.assertRaises(ProviderDenied):
            desktop_resource_profile(self.root, 'unknown')


class MemberSizeSourceTests(SimpleTestCase):
    """ADR 0139: the launcher asks the control plane's registry at each boot."""

    def source(self, registry):
        import sys
        scripts = str(Path(__file__).resolve().parents[1] / 'scripts')
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        from chat_runtime import member_size_source
        return member_size_source(registry)

    def test_the_answer_is_the_registrys_and_a_failure_refuses_the_boot(self):
        asked = []

        class Registry:
            def computer_size(self, tenant, subject):
                asked.append((tenant, subject))
                return 'large'
        owner = Owner(uuid4(), uuid4(), uuid4()).fields()
        self.assertEqual(self.source(Registry())(owner), 'large')
        self.assertEqual(asked, [(owner['tenant'], owner['subject'])])
        # The placement of a new computer passes the provider's Owner itself.
        self.assertEqual(self.source(Registry())(Owner(*(owner[key] for key in ('tenant', 'subject', 'workspace')))),
                         'large')
        self.assertEqual(asked[-1], (owner['tenant'], owner['subject']))
        for error in (OSError('socket gone'), ProviderDenied('refused'), TimeoutError()):
            class Broken:
                def computer_size(self, tenant, subject, error=error):
                    raise error
            with self.subTest(error=error), self.assertRaises(ProviderDenied):
                self.source(Broken())(owner)
