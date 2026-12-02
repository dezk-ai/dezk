"""Failed startup recovery with a real journal and simulated host resources."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from scripts.demo_boot import boot_initial_desktop
from .browser_network import GuardianReadinessUnavailable
from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied
from .test_firecracker import SimulatedHost


class DemoBootTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.backend = SimulatedHost()
        self.owner = Owner(uuid4(), uuid4(), uuid4())
        self.store = LocalWorkspaceStore(Path(self.directory.name), self.backend)
        self.store.provision(self.owner, uuid4())
        self.starts = []
        self.proofs = []
        original = self.backend.start
        def start(state):
            if self.starts:
                self.assertFalse(self.backend.live)
                self.assertEqual(self.proofs, [1])
            self.starts.append(dict(state))
            original(state)
            if len(self.starts) == 1:
                raise GuardianReadinessUnavailable('Guardian readiness unavailable.')
        self.backend.start = start
        def proof(state, generation):
            self.proofs.append(generation)
            return (state['last_fenced_generation'] == generation
                    and not self.backend.running({**state, 'generation': generation}))
        self.backend.retirement_confirmed = proof


    def test_unconfirmed_resources_block_retry_after_journal_stop(self):
        self.backend.retirement_confirmed = lambda *args: False
        with self.assertRaisesRegex(ProviderDenied, 'retirement remains unconfirmed'):
            boot_initial_desktop(self.store, self.owner, retry_guardian=True)
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.store.inspect(self.owner)['state'], 'stopped')


    def test_qualification_does_not_retry(self):
        with self.assertRaises(GuardianReadinessUnavailable):
            boot_initial_desktop(self.store, self.owner)
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.proofs, [])


    def test_second_readiness_failure_is_fenced_and_not_retried_again(self):
        def start(state):
            self.starts.append(dict(state))
            self.backend.live.add((state['owner']['workspace'], state['generation']))
            raise GuardianReadinessUnavailable('unready')
        self.backend.start = start
        with self.assertRaises(GuardianReadinessUnavailable):
            boot_initial_desktop(self.store, self.owner, retry_guardian=True)
        self.assertEqual([s['generation'] for s in self.starts], [1, 3])
        self.assertEqual(self.proofs, [1, 3])
        self.assertFalse(self.backend.live)
        self.assertEqual(self.store.inspect(self.owner)['generation'], 4)

    def test_lost_boot_ownership_and_unstopped_workspaces_never_retry(self):
        def changed_command(state):
            self.starts.append(dict(state))
            altered = {**state, 'last_command': str(uuid4())}
            self.store._save(self.owner, altered)
            raise GuardianReadinessUnavailable('unready')
        self.backend.start = changed_command
        with self.assertRaisesRegex(ProviderDenied, 'ownership is uncertain'):
            boot_initial_desktop(self.store, self.owner, retry_guardian=True)
        self.assertEqual(self.store.inspect(self.owner)['state'], 'starting')
        with self.assertRaisesRegex(ProviderDenied, 'stopped workspace'):
            boot_initial_desktop(self.store, self.owner, retry_guardian=True)
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.proofs, [])

    def test_failed_guardian_handle_is_retained_until_independent_fencing(self):
        from contextlib import ExitStack
        from unittest.mock import Mock, patch
        from .desktop_provider import DesktopBackend
        backend = DesktopBackend.__new__(DesktopBackend)
        backend.root = Path(self.directory.name)
        backend.audit_socket = backend.root / 'audit.sock'
        backend.guardians = {}
        backend.network_fixture_processes = {}
        backend.mandatory_routes = ()
        backend.route_authority = ()
        backend.jail_id = lambda state: 'generation-1'
        backend.jail = lambda state: backend.root / 'jail'
        backend.guard_socket = lambda state: backend.root / 'guard.sock'
        backend.fixture_log = lambda state: backend.root / 'fixture.log'
        backend.wait_console = Mock()
        child = Mock()
        network = Mock()
        def created(*args, on_started, **kwargs):
            on_started(network)
        child.is_alive.side_effect = [True, False]
        def failed(*args, on_started, **kwargs):
            on_started(child)
            raise GuardianReadinessUnavailable('unready')
        with ExitStack() as stack:
            stack.enter_context(patch('workspaces.desktop_provider.renewal_configuration', return_value=None))
            stack.enter_context(patch('workspaces.browser_network.create_network',side_effect=created))
            stack.enter_context(patch('workspaces.encrypted_disks.EncryptedJailerBackend.start'))
            stack.enter_context(patch('workspaces.browser_network.start_guardian', side_effect=failed))
            stack.enter_context(patch('workspaces.encrypted_disks.EncryptedJailerBackend.fence'))
            stack.enter_context(patch('workspaces.browser_network.cleanup_network'))
            with self.assertRaises(GuardianReadinessUnavailable):
                backend.start({'owner': self.owner.fields(), 'generation': 1})
            self.assertIs(backend.guardians['generation-1'], child)
            self.assertIs(backend.network_fixture_processes['generation-1'], network)
            backend.fence({'generation': 1})
        child.terminate.assert_called_once_with()
        child.kill.assert_called_once_with()
        self.assertEqual(child.join.call_count, 2)
        self.assertFalse(backend.guardians)
