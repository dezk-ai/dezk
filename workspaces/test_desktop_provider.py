"""Enrollment guards only; host ownership is simulated, not OS qualification."""
from copy import deepcopy
import json
import os
import socket
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from .desktop_provider import DesktopBackend, renewal_configuration
from .desktop_handoff_contract import BROWSER_FENCE_REQUEST
from .firecracker import ProviderDenied



class FakeBrowserFenceFlush:
    """A guest acknowledgement never replaces the host's independent fence (a double, formerly in
    desktop_handoff_contract)."""

    def __init__(self, *, fail=False):
        self.fail = fail
        self.calls = []

    def __call__(self, endpoint: Path, request: dict) -> dict:
        if request != BROWSER_FENCE_REQUEST:
            raise ProviderDenied('Invalid browser fence request.')
        self.calls.append((Path(endpoint), deepcopy(request)))
        if self.fail:
            raise ProviderDenied('Guest browser flush unavailable.')
        return {'flushed': True}

class DesktopRetirementTests(unittest.TestCase):
    def setUp(self):
        self.backend = object.__new__(DesktopBackend)
        self.backend.root = Path('/synthetic-provider')
        self.backend.running = Mock(return_value=False)
        self.state = {'owner': {'workspace': str(uuid4())}, 'generation': 9, 'uid': 300100,
                      'last_fenced_generation': 7, 'state': 'running'}

    def test_prepared_replacement_does_not_prevent_confirming_old_retirement(self):
        with patch.object(Path, 'exists', return_value=False):
            self.assertTrue(self.backend.retirement_confirmed(self.state, 7))
        self.assertEqual(self.backend.running.call_args.args[0]['generation'], 7)
        self.assertEqual(self.state['generation'], 9)

    def test_journal_progress_never_overrides_lingering_old_resources(self):
        old = {**self.state, 'generation': 7}
        resources = (Path('/run/netns') / ('apb-' + self.state['owner']['workspace'] + '-7'),
                     Path('/dev/mapper') / self.backend.mapping_name(old), self.backend.guard_socket(old))
        for resource in resources:
            with self.subTest(resource=resource), patch.object(Path, 'exists', lambda path, *, _resource=resource: path == _resource):
                self.assertFalse(self.backend.retirement_confirmed(self.state, 7))
        self.backend.running.return_value = True
        with patch.object(Path, 'exists', return_value=False):
            self.assertFalse(self.backend.retirement_confirmed(self.state, 7))

    def test_missing_fence_proof_and_current_or_future_generations_are_denied(self):
        for generation in (0, 8, 9, 10):
            self.assertFalse(self.backend.retirement_confirmed(self.state, generation))
        del self.state['last_fenced_generation']
        self.assertFalse(self.backend.retirement_confirmed(self.state, 7))

    def test_desktop_memory_ceiling_is_512_mib_without_swap(self):
        limits = self.backend.resource_limits()
        self.assertEqual(limits['memory.max'], str(512 * 1024 * 1024))
        self.assertEqual(limits['memory.swap.max'], '0')
        config = {}
        self.backend.configure({}, config)
        self.assertEqual(config['machine-config']['mem_size_mib'], 480)
        # ADR 0287 rule 4: the computer's cgroup counts its out-of-memory kills; a gone or
        # unreadable cgroup reads as unknown.
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(DesktopBackend, 'cgroup', return_value=Path(directory)):
            self.assertIsNone(DesktopBackend.oom_kills(self.backend, self.state))
            (Path(directory) / 'memory.events').write_text('low 0\nhigh 3\nmax 9\noom 2\noom_kill 3\noom_group_kill 1\n')
            self.assertEqual(DesktopBackend.oom_kills(self.backend, self.state), 3)

    def test_browser_flush_uses_pre_stop_phase(self):
        with tempfile.TemporaryDirectory() as directory:
            jail = Path(directory) / 'jail'
            (Path(directory) / 'console.log').write_text('BROWSER_RELAY_READY\n')
            self.backend.jail = Mock(return_value=jail)
            self.backend.running.return_value = True
            flush = FakeBrowserFenceFlush()
            self.backend.browser_fence_flush = flush
            # docs/editions.md: the stop announces itself to the extensions before the flush; the open edition has
            # no hook, and the flush follows in each edition.
            from testing.edition_test_support import no_extensions
            with patch('workspaces.extensions.run') as announced:
                self.backend.prepare_stop(self.state)
            announced.assert_called_once_with('computer.stopping', backend=self.backend, state=self.state)
            with no_extensions():
                self.backend.prepare_stop(self.state)
            self.assertEqual(flush.calls, [(jail / 'browser.vsock', BROWSER_FENCE_REQUEST)] * 2)
            # ADR 0287 rule 2: an idle rest sends the same request and says whether the guest flushed.
            with patch.object(Path, 'read_text', side_effect=AssertionError('whole console read')):  # An internal issue
                self.assertTrue(self.backend.flush_browser(self.state))
            self.assertEqual(len(flush.calls), 3)
            # A start asks a relay on its fixed port when the console lost its marker: only an accepted
            # connection counts, and a missing socket does not.
            jail.mkdir()
            self.assertFalse(DesktopBackend.relay_listens(self.backend, self.state, 5900))
            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(str(jail / 'browser.vsock'))
                listener.listen(2)
                asked = []

                def answer():
                    for reply in (b'OK 1073741824\n', b''):
                        with listener.accept()[0] as peer:
                            asked.append(peer.recv(64))
                            peer.sendall(reply)
                thread = threading.Thread(target=answer)
                thread.start()
                self.assertIs(DesktopBackend.relay_listens(self.backend, self.state, 5900), True)
                self.assertIs(DesktopBackend.relay_listens(self.backend, self.state, 5000), False)
                thread.join(5)
            self.assertEqual(asked, [b'CONNECT 5900\n', b'CONNECT 5000\n'])

    def test_failed_or_missing_browser_flush_does_not_raise(self):
        with tempfile.TemporaryDirectory() as directory:
            jail = Path(directory) / 'jail'
            console = Path(directory) / 'console.log'
            self.backend.jail = Mock(return_value=jail)
            self.backend.running.return_value = True
            flush = FakeBrowserFenceFlush(fail=True)
            self.backend.browser_fence_flush = flush
            self.backend.prepare_stop(self.state)
            self.assertEqual(flush.calls, [])
            console.write_text('BROWSER_RELAY_READY\n')
            self.backend.prepare_stop(self.state)
            self.assertEqual(len(flush.calls), 1)
            self.assertFalse(self.backend.flush_browser(self.state))


class DesktopEnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.workspace, self.consumer = str(uuid4()), str(uuid4())
        self.owner = {'tenant': str(uuid4()), 'workspace': self.workspace}
        self.config = self.root/'renewal-config.json'
        self.value = {'node_sessions': {'socket': '/node.sock'}, 'supervisor_ids': {self.workspace: self.consumer}}
        self.fstat = os.fstat
        # The node reader and company check have their own tests.
        for target in ('workspaces.desktop_node_authority.NodeDesktopAuthority',
                       'workspaces.node_authority_runtime.current_company_binding'):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, value=None):
        self.config.write_text(json.dumps(self.value if value is None else value))
        self.config.chmod(0o600)

    def host_owned(self, descriptor):
        info = self.fstat(descriptor)
        return SimpleNamespace(st_uid=0, st_mode=info.st_mode)

    def test_missing_config_keeps_fixed_and_each_boot_has_fresh_incarnation(self):
        self.assertIsNone(renewal_configuration(self.root, self.owner))
        self.write()
        with patch('workspaces.desktop_provider._profile_fstat', side_effect=self.host_owned):
            first = renewal_configuration(self.root, self.owner)
            second = renewal_configuration(self.root, self.owner)
            # The old per-consumer enrollment no longer selects an authority.
            self.write({'public_key': 'ab'*32, 'supervisor_ids': {self.workspace: self.consumer}})
            with self.assertRaisesRegex(ProviderDenied, 'Invalid desktop renewal enrollment'):
                renewal_configuration(self.root, self.owner)
        self.assertEqual(first['node_sessions'], second['node_sessions'])
        self.assertNotEqual(first['incarnation'], second['incarnation'])
        self.assertEqual(first['consumer_id'], self.consumer)


    def test_missing_owner_unsafe_mode_owner_and_symlink_deny(self):
        self.write({**self.value, 'supervisor_ids': {str(uuid4()): self.consumer}})
        with patch('workspaces.desktop_provider._profile_fstat', side_effect=self.host_owned):
            with self.assertRaises(ProviderDenied):
                renewal_configuration(self.root, self.owner)
        self.write()
        self.config.chmod(0o644)
        with patch('workspaces.desktop_provider._profile_fstat', side_effect=self.host_owned):
            with self.assertRaises(ProviderDenied):
                renewal_configuration(self.root, self.owner)
        self.config.chmod(0o600)
        with patch('workspaces.desktop_provider._profile_fstat', return_value=SimpleNamespace(st_uid=1234, st_mode=0o100600)):
            with self.assertRaises(ProviderDenied):
                renewal_configuration(self.root, self.owner)
        self.config.unlink()
        self.config.symlink_to(self.root/'absent')
        with self.assertRaises(ProviderDenied):
            renewal_configuration(self.root, self.owner)
