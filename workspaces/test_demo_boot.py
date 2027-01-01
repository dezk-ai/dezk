"""Demo desktop boot tests with a real journal and simulated host resources."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from scripts.demo_boot import boot_initial_desktop
from .browser_network import GuardianReadinessUnavailable
from .firecracker import LocalWorkspaceStore, Owner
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
        self.original_start = self.backend.start
        def start(state):
            self.starts.append(dict(state))
            self.original_start(state)
            if len(self.starts) == 1:
                raise GuardianReadinessUnavailable('Guardian readiness unavailable.')
        self.backend.start = start
        def proof(state, generation):
            self.proofs.append(generation)
            return (state['last_fenced_generation'] == generation
                    and not self.backend.running({**state, 'generation': generation}))
        self.backend.retirement_confirmed = proof

    def test_boot_initial_desktop_starts_stopped_workspace(self):
        self.backend.start = self.original_start
        state = boot_initial_desktop(self.store, self.owner)
        self.assertEqual(state['state'], 'running')
        self.assertEqual(state['generation'], 1)
        self.assertTrue(self.backend.running(state))

    def test_qualification_does_not_retry(self):
        with self.assertRaises(GuardianReadinessUnavailable):
            boot_initial_desktop(self.store, self.owner)
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.proofs, [])
        # The failed start is fenced: it holds no start place, so another computer can start.
        state = self.store.inspect(self.owner)
        self.assertEqual((state['state'], state.get('last_fenced_generation')), ('stopped', 1))
        self.assertFalse(self.backend.running({**state, 'generation': 1}))
        other = Owner(uuid4(), uuid4(), uuid4())
        self.store.provision(other, uuid4())
        self.backend.startup_preparation_limit = 1
        self.assertEqual(boot_initial_desktop(self.store, other)['state'], 'running')
        self.assertEqual(boot_initial_desktop(self.store, self.owner)['generation'], 3)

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
