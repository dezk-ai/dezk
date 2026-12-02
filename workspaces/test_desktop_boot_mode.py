"""Application boot selection; no claim of live guest or browser qualification."""
import json
import hashlib
import os
from pathlib import Path
import shlex
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from guest.desktop.boot_mode import select_mode
from .desktop_provider import QUIET_BOOT_ARGUMENTS, REPORTING_ORDER, DesktopBackend
from .encrypted_disks import EncryptedJailerBackend
from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied
from .test_firecracker import SimulatedHost
from testing.edition_test_support import as_open_edition


class DesktopBootModeTests(TestCase):

    def test_overlay_journal_without_authenticated_profile_requires_migration(self):
        with TemporaryDirectory() as root:
            host = SimulatedHost()
            host.storage_profile = lambda state: {
                'schema': 1, 'format': 'overlayfs-v1',
                'lower_digest': hashlib.sha256(state['image'].encode()).hexdigest(),
                'architecture': 'x86_64',
                'kernel_digest': hashlib.sha256((state['image'] + ':kernel').encode()).hexdigest(),
                'cpu_template': 'none', 'owner': state['owner'],
                'disk_generation': state['disk_generation']}
            store = LocalWorkspaceStore(root, host)
            owner = Owner(uuid4(), uuid4(), uuid4())
            state = store.provision(owner, uuid4())
            state.pop('storage_profile')
            store._save(owner, state)
            with self.assertRaises(ProviderDenied):
                store.inspect(owner)

    def test_guest_requires_one_closed_host_mode(self):
        for mode in ('desktop', 'automated'):
            self.assertEqual(select_mode('root=/dev/vda agent_platform.mode=' + mode), mode)
        for value in ('', 'agent_platform.mode', 'agent_platform.mode=unknown',
                      'agent_platform.mode=desktop agent_platform.mode=automated',
                      'agent_platform.mode=automated agent_platform.mode=automated'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                select_mode(value)

    def test_journal_binds_mode_and_clears_it_for_next_default_desktop(self):
        with TemporaryDirectory() as root:
            host = SimulatedHost()
            store = LocalWorkspaceStore(root, host)
            owner = Owner(uuid4(), uuid4(), uuid4())
            store.provision(owner, uuid4())
            command = uuid4()
            running = store.boot(owner, command, 0, boot_mode='automated')
            self.assertEqual(store.inspect(owner)['boot_mode'], 'automated')
            self.assertEqual(store.boot(owner, command, 0, boot_mode='automated'), running)
            with self.assertRaises(ProviderDenied):
                store.boot(owner, command, 0)
            stopped = store.stop(owner, running['generation'])
            desktop = store.boot(owner, uuid4(), stopped['generation'])
            self.assertNotIn('boot_mode', desktop)

    def test_invalid_host_mode_never_allocates_generation(self):
        with TemporaryDirectory() as root:
            host = SimulatedHost()
            store = LocalWorkspaceStore(root, host)
            owner = Owner(uuid4(), uuid4(), uuid4())
            before = store.provision(owner, uuid4())
            for mode in (True, '', 'automated extra=1'):
                with self.assertRaises(ProviderDenied):
                    store.boot(owner, uuid4(), 0, boot_mode=mode)
                self.assertEqual(store.inspect(owner), before)
                self.assertEqual(host.live, set())

    def test_host_boot_config_has_exactly_one_mode_without_identity(self):
        backend = object.__new__(DesktopBackend)
        backend.resource_profile = 'browser'
        for state, expected in (({}, 'desktop'), ({'boot_mode': 'automated'}, 'automated')):
            config = {'boot-source': {'boot_args': 'console=ttyS0'}}
            backend.configure(state, config)
            self.assertEqual(config['boot-source']['boot_args'],
                             f'console=ttyS0 {QUIET_BOOT_ARGUMENTS} '
                             'init=/opt/desktop/overlay_init.py agent_platform.mode=' + expected + ' ' + REPORTING_ORDER)
        # ADR 0287 rule 2: the host alone sets the page reporting order; a repair boot has no balloon and no order.
        for state, args in (({'boot_mode': None}, 'console=ttyS0'),
                            ({}, 'agent_platform.mode=automated'),
                            ({}, 'console=ttyS0 page_reporting.page_reporting_order=9')):
            with self.assertRaises(ProviderDenied):
                backend.configure(state, {'boot-source': {'boot_args': args}})
        empty = {}
        backend.configure({}, empty)
        self.assertEqual(empty['boot-source']['boot_args'],
                         f'{QUIET_BOOT_ARGUMENTS} init=/opt/desktop/overlay_init.py '
                         'agent_platform.mode=desktop ' + REPORTING_ORDER)
        # The host names the boot's lower image, so the guest clears its system layer on a change.
        named = {}
        backend.configure({'storage_profile': {'lower_digest': 'c' * 64}}, named)
        self.assertEqual(named['boot-source']['boot_args'].split()[-2:],
                         ['agent_platform.lower=' + 'c' * 64, REPORTING_ORDER])
        for state, args in (({'storage_profile': {'lower_digest': 'C' * 64}}, ''),
                            ({'storage_profile': {'lower_digest': 'c' * 63}}, ''),
                            ({}, 'agent_platform.lower=' + 'c' * 64)):
            with self.assertRaises(ProviderDenied):
                backend.configure(state, {'boot-source': {'boot_args': args}})
        with self.assertRaises(ProviderDenied):
            backend.configure({}, {'boot-source': {'boot_args': None}})
        with self.assertRaises(ProviderDenied):
            backend.configure({}, {'boot-source': {'boot_args': 'init=/sbin/init'}})
        repair = {'boot-source': {'boot_args': 'console=ttyS0'}}
        backend.configure({'repair_mode': 'system-v1'}, repair)
        self.assertEqual(
            repair['boot-source']['boot_args'],
            f'console=ttyS0 {QUIET_BOOT_ARGUMENTS} init=/opt/desktop/overlay_init.py '
            'agent_platform.mode=desktop agent_platform.repair=system-v1 agent_platform.packages=off',
        )
        self.assertNotIn('network-interfaces', repair)
        self.assertNotIn('vsock', repair)
        for state, arguments in (
            ({'repair_mode': 'unknown'}, 'console=ttyS0'),
            ({}, 'console=ttyS0 agent_platform.repair=system-v1'),
        ):
            with self.assertRaises(ProviderDenied):
                backend.configure(state, {'boot-source': {'boot_args': arguments}})
        def firecracker_config():
            return {'boot-source': {'boot_args': 'console=ttyS0 root=/dev/vda ro rootfstype=squashfs'},
                    'drives': [{'drive_id': 'rootfs', 'path_on_host': '/rootfs', 'is_root_device': True,
                                'is_read_only': True}, {'drive_id': 'data', 'path_on_host': '/data.ext4'}]}
        with as_open_edition():
            backend.density = None
            for state in ({}, {'boot_mode': 'automated'}):
                config = firecracker_config()
                backend.configure(state, config)
                self.assertEqual((config['drives'][0]['is_root_device'], config.get('pmem')), (True, None))
                self.assertIn('rootfstype=squashfs', config['boot-source']['boot_args'])
            backend.configure({'repair_mode': 'system-v1'}, repair_config := firecracker_config())
            self.assertNotIn('pmem', repair_config)
            self.assertFalse(hasattr(backend, 'prepare_system_image'))
            backend.density = None
            self.assertIsNone(backend.computer_density().configure_root({}, {}))

    def test_owner_package_policy_sets_the_package_argument(self):
        """ADR 0157 item 3: the host reads the trusted owner's policy and passes
        only a boolean; a failed or doubtful read turns the target off."""
        owner = {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}
        backend = object.__new__(DesktopBackend)
        backend.resource_profile = 'browser'
        seen = []

        def boot_args(answer, state=None):
            def source(value):
                seen.append(value)
                if isinstance(answer, Exception):
                    raise answer
                return answer
            backend.package_policy = source
            config = {'boot-source': {'boot_args': 'console=ttyS0'}}
            backend.configure({'owner': owner} if state is None else state, config)
            return config['boot-source']['boot_args']

        base = (f'console=ttyS0 {QUIET_BOOT_ARGUMENTS} init=/opt/desktop/overlay_init.py '
                'agent_platform.mode=desktop')
        self.assertEqual(boot_args(True), base + ' ' + REPORTING_ORDER)
        self.assertEqual(seen, [owner])
        for answer in (False, None, 'true', 1, ProviderDenied('Node package policy unavailable.'),
                       OSError(), TimeoutError(), KeyError('policy')):
            with self.subTest(answer=answer):
                self.assertEqual(boot_args(answer), base + ' agent_platform.packages=off ' + REPORTING_ORDER)
        seen.clear()
        self.assertEqual(boot_args(True, state={}), base + ' agent_platform.packages=off ' + REPORTING_ORDER)
        self.assertEqual(seen, [])
        # The argument is the host's alone: a base line that already names it is refused.
        for line in ('agent_platform.packages=on', 'console=ttyS0 agent_platform.packages=off',
                     'agent_platform.edition=open'):
            with self.subTest(line=line), self.assertRaises(ProviderDenied):
                backend.configure({'owner': owner}, {'boot-source': {'boot_args': line}})
        # docs/editions.md decision 2b: only an open launcher's backend names the open edition to the guest.
        for flag in (1, 'true', None):
            backend.open_edition = flag
            self.assertEqual(boot_args(True), base + ' ' + REPORTING_ORDER)
        backend.open_edition = True
        self.assertEqual(boot_args(True), base + ' agent_platform.edition=open ' + REPORTING_ORDER)
        # Each edition boots only its own root image, and the revision names it.
        from .desktop_provider import edition_root, select_edition_root
        from .edition import own_edition
        from .image_features import image_features
        # The tree's edition picks the root, also with a hand-set DEZK_EDITION=open.
        self.assertEqual(DesktopBackend.ROOT_SHA, edition_root(own_edition()))
        self.addCleanup(select_edition_root, own_edition())
        with as_open_edition():
            with self.assertRaisesRegex(ProviderDenied, r'^This edition has no root image\.$'):
                edition_root('commercial')
            select_edition_root('open')
            self.assertEqual(backend.ROOT_SHA, edition_root('open'))
            self.assertIn(f':root-{edition_root("open")[:16]}:', backend.image_revision)
            features = image_features(backend.image_revision)
            self.assertIn('workspace-files-v1', features)
        for edition in ('', 'Open', None):
            with self.subTest(edition=edition), self.assertRaises(ProviderDenied):
                edition_root(edition)

    def test_host_package_policy_reads_the_node_enrollment_and_fails_closed(self):
        """Without node enrollment no profile is published to this host and the
        ADR 0090 target stays; with it, only an explicit allowance keeps it."""
        from . import desktop_node_authority
        owner = {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}
        enrolled = {'node_sessions': {'path': 'node.sock'}, 'consumer_id': str(uuid4()), 'incarnation': str(uuid4())}
        with TemporaryDirectory() as root:
            backend = object.__new__(DesktopBackend)
            backend.root = Path(root)
            # No enrollment file: the legacy fixed-mode host keeps the target.
            self.assertIs(backend.package_installs_for({'owner': owner}), True)
            for enrollment, published, expected in (
                    (None, AssertionError('not read'), True),
                    ({'store': 'local', 'consumer_id': str(uuid4())}, AssertionError('not read'), True),
                    (enrolled, True, True),
                    (enrolled, False, False),
                    (enrolled, ProviderDenied('Node package policy unavailable.'), False),
                    (enrolled, OSError('node socket'), False),
                    (ProviderDenied('Invalid desktop renewal enrollment.'), None, False)):
                def read(config, value, published=published):
                    self.assertEqual((config, value), (enrolled['node_sessions'], owner))
                    if isinstance(published, Exception):
                        raise published
                    return published

                def configuration(path, value, enrollment=enrollment):
                    self.assertEqual((path, value), (backend.root, owner))
                    if isinstance(enrollment, Exception):
                        raise enrollment
                    return enrollment
                with self.subTest(enrollment=enrollment, published=published), patch(
                        'workspaces.desktop_provider.renewal_configuration', configuration), patch.object(
                        desktop_node_authority, 'node_package_installs', read):
                    self.assertIs(backend.package_installs_for({'owner': owner}), expected)
            with patch('workspaces.desktop_provider.renewal_configuration', return_value=enrolled):
                self.assertIs(backend.package_installs_for({}), False)

    def test_node_package_read_follows_only_an_explicit_false(self):
        from . import desktop_node_authority, node_authority_runtime
        owner = {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}
        reader = type('Reader', (), {'path': 'node.sock', 'binding': object(), 'server_uid': 7})
        for policy, expected in (({'operations': ['bot:dispatch']}, True),
                                 ({'operations': ['bot:dispatch'], 'package_installs': False}, False)):
            def read(path, *, binding, server_uid, owner, policy=policy):
                self.assertEqual((path, binding, server_uid), ('node.sock', 'binding', 7))
                return {'policy': policy}
            with self.subTest(policy=policy), patch.object(
                    desktop_node_authority, 'NodeDesktopAuthority', lambda config: reader), patch.object(
                    desktop_node_authority, 'current_company_binding',
                    lambda path, *, launch, server_uid, tenant, refusal: 'binding'), patch.object(
                    node_authority_runtime, 'read_node_owner', read):
                self.assertIs(desktop_node_authority.node_package_installs({}, owner), expected)

        def refused(path, *, launch, server_uid, tenant, refusal):
            raise ProviderDenied(refusal)
        with patch.object(desktop_node_authority, 'NodeDesktopAuthority', lambda config: reader), \
                patch.object(desktop_node_authority, 'current_company_binding', refused), \
                self.assertRaises(ProviderDenied):
            desktop_node_authority.node_package_installs({}, owner)

    def test_repair_boot_has_no_desktop_authority_or_network_setup(self):
        backend = object.__new__(DesktopBackend)
        # A repair boot removes the computer's earlier placement record and writes none.
        backend.root = Path(self.enterContext(TemporaryDirectory()))
        state = {'repair_mode': 'system-v1', 'owner': {'workspace': 'w'}}
        placement = backend.root / 'supervisor-placement-w.json'
        placement.write_text('{}')
        with patch.object(EncryptedJailerBackend, 'start') as start, patch.object(
                DesktopBackend, 'wait_console') as ready, patch(
                    'workspaces.browser_network.create_network'
                ) as network:
            backend.start(state)
        start.assert_called_once_with(backend, state)
        self.assertFalse(placement.exists())
        ready.assert_called_once_with(state, 'OVERLAY_REPAIR_READY', timeout=35)
        network.assert_not_called()
        self.assertEqual(backend.jailer_arguments(state), [])
        self.assertEqual(backend.launch_prefix(state), ['/usr/bin/unshare', '--net'])
