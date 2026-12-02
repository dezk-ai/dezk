"""A spawned SQLite-backed service closes its store when SIGTERM stops it.

Each test runs the real service function in a spawn child on a temporary root,
sends SIGTERM as ``Process.terminate`` and the host ``stop`` do, and checks the
exit within a bound, a normal exit through the ``finally`` that closes the
store, and no ``-wal`` or ``-shm`` sidecar left beside the database.
The bound is generous for a loaded runner; a clean stop takes well under a second.
"""
from contextlib import ExitStack
import multiprocessing
import os
from pathlib import Path
import signal
import socket
import sys
import tempfile
import threading
import time
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from .service_rpc import ServiceStop
from .firecracker import ProviderDenied
from testing.edition_test_support import as_open_edition

SCRIPTS = str(Path(__file__).resolve().parents[1] / 'scripts')
STOP_BOUND = 5.0


def script_function(module, name):
    """A script's function, run with the scripts folder on the path as the script itself runs: a function may import
    a sibling script when it is called (demo_runtime imports capacity_links), not only at module import."""
    with patch.object(sys, 'path', [SCRIPTS, *sys.path]):
        function = getattr(__import__(module), name)

    def call(*args, **kwargs):
        with patch.object(sys, 'path', [SCRIPTS, *sys.path]):
            return function(*args, **kwargs)
    return call


def answers(socket_path):
    """Only serve_forever answers a line; a bound socket alone is not ready."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(str(socket_path))
            client.sendall(b'{"action":"ping"}\n')
            return client.recv(1) != b''
    except OSError:
        return False


def sidecars(database):
    return [path.name for path in (Path(f'{database}-wal'), Path(f'{database}-shm')) if path.exists()]


class SpawnedService(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='sigterm-store-')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.context = multiprocessing.get_context('spawn')

    def start(self, target, args, kwargs, socket_path, ready=answers):
        # A spawn child receives the parent's sys.path; the services live in scripts/.
        with patch.object(sys, 'path', [SCRIPTS, *sys.path]):
            child = self.context.Process(target=target, args=args, kwargs=kwargs)
            child.start()
        self.addCleanup(self.reap, child)
        deadline = time.monotonic() + 30
        while not ready(socket_path):
            if not child.is_alive():
                self.fail(f'The service exited during startup with {child.exitcode}.')
            if time.monotonic() > deadline:
                self.fail('The service did not answer.')
            time.sleep(.02)
        return child

    @staticmethod
    def reap(child):
        if child.is_alive():
            child.kill()
        child.join(5)

    def assert_clean_stop(self, child, database):
        self.assertTrue(sidecars(database), 'The open WAL store must hold sidecars before the stop.')
        started = time.monotonic()
        child.terminate()
        child.join(STOP_BOUND)
        elapsed = time.monotonic() - started
        self.assertFalse(child.is_alive(), f'The service did not stop within {STOP_BOUND} s.')
        self.assertLess(elapsed, STOP_BOUND)
        self.assertEqual(sidecars(database), [])
        # Exit code 0, not -SIGTERM: the function returned through its finally.
        self.assertEqual(child.exitcode, 0)


class SpawnedServiceTermination(SpawnedService):
    def test_audit_domain_serves_its_instances_in_one_process_and_fails_together(self):
        # ADR 0068 amendment 2026-11-01: one audit domain process serves each
        # instance on its own socket; adds the node domain at the end. A remove closes that instance's store and keeps the
        # others; a failed instance stops the whole domain; SIGTERM stops it in order.
        from . import service_domain
        uid, gid = os.getuid(), os.getgid()
        if uid == 0:
            self.skipTest('A domain never runs as root; run this test as an ordinary user.')
        # Note: the open tree has only the node and broker domains; a launch service adds further domains and
        # checks their entries in its own suite.
        self.enterContext(as_open_edition())
        self.assertEqual(service_domain.domain_names(), {'node', 'broker'})
        with self.assertRaisesRegex(ProviderDenied, service_domain.REFUSAL):
            service_domain.ServiceDomains(custody=(uid + 1, uid + 1), audit=(uid, gid))
        domains = service_domain.ServiceDomains()

        # The arguments of an audit instance: its private directory, its socket and its identities.
        def audit(name, initialize=None):
            directory = self.root / name
            directory.mkdir(mode=0o700, exist_ok=True)
            return (directory, self.root / f'{name}.sock', uid, uid, gid, 64, {'log': str(directory / 'records.log')})

        def ready(handle, path):
            deadline = time.monotonic() + 30
            while not answers(path):
                self.assertTrue(handle.is_alive(), 'The domain exited during startup.')
                self.assertLess(time.monotonic(), deadline, 'The instance did not answer.')
                time.sleep(.02)
        # A domain that the open edition does not have refuses each start.
        for domain in ('audit', 'custody'):
            with self.assertRaises(ProviderDenied):
                domains.start(domain, 'audit', ('audit', {'socket': str(self.root / 'x.sock')}, uid, gid, True))
        self.assertEqual(list(domains.hosts.values()), [])
        with patch.object(service_domain, 'domain_process', domain_as_test_user):
            # docs/editions.md: the audit entries are of a launch service, so the open audit domain has no
            # instance; the open edition refuses the entry before the domain starts. The core does not name the
            # entry, so it refuses it as an unknown entry. A launch service checks its own audit and node domain
            # instances in its own suite.
            with self.assertRaisesRegex(ProviderDenied, service_domain.REFUSAL):
                domains.start('audit', 'delivery-audit', audit('first'))

            # The node domain keeps the launcher's identity. docs/editions.md: the open edition refuses the entries
            # that only a launch service adds before the domain starts.
            with self.assertRaises(ProviderDenied):
                service_domain.DomainHost('node', uid + 1, gid)
            node = service_domain.DomainHost('node', uid, gid)
            with self.assertRaises(ProviderDenied):
                node.start('custody', ('custody', {'socket': str(self.root / 'x.sock')}, uid, gid, True), {})
            authority_args = ('authority', {'root': str(self.root), 'custody_uid': uid,
                              'socket': str(self.root / 'authority.sock')}, uid, gid, False)
            # The core names only the entries that the open edition starts. A launch service adds the entries
            # of its edition; an added entry is admitted only in its own domain and never in the broker domain, it
            # never replaces an entry of the core, and a malformed one refuses.
            added = {'domain': 'audit', 'options': frozenset({'one'}), 'identity': lambda args, identity=None: (uid, gid),
                     'socket': lambda args: args[0], 'target': lambda args: len, 'restartable': True}
            part = lambda: {'added': added, 'network-observation': added, 'bad': {**added, 'domain': 'broker'}}
            # Note: the entries are a required launch part, which a tree with extensions gives.
            with patch('workspaces.extensions.launch_part',
                       side_effect=lambda name, environment=None: part if name == service_domain.EXTENSION_ENTRIES else None), \
                    patch('workspaces.extensions.required_launch_part',
                          side_effect=lambda name: part if name == service_domain.EXTENSION_ENTRIES else None):
                self.assertEqual([service_domain.admitted(domain, 'added')
                                  for domain in ('custody', 'audit', 'node', 'broker')], [False, True, False, False])
                self.assertEqual((service_domain._extension_entry('network-observation'),
                                  service_domain.admitted('audit', 'network-observation'),
                                  service_domain.entry_options('added'), service_domain.entry_identity('added', []),
                                  service_domain.entry_socket('added', ['/run/added.sock']), service_domain._target('added', [])),
                                 (None, False, frozenset({'one'}), (uid, gid), '/run/added.sock', len))
                # An entry that neither the core nor a launch service names has no options: it refuses.
                for refused in (lambda: service_domain.admitted('audit', 'bad'), lambda: service_domain.entry_socket('added', ['relative']),
                                lambda: service_domain.entry_options('other')):
                    with self.assertRaisesRegex(ProviderDenied, service_domain.REFUSAL):
                        refused()
                self.assertIs(service_domain.admitted('broker', 'bad'), False)
            self.assertEqual({domain: [entry for entry in ('custody', 'audit', 'authority', 'bot-authority',
                                                           'network-observation', 'added', ['custody'])
                                       if service_domain.admitted(domain, entry)] for domain in ('custody', 'audit', 'node')},
                             {'custody': [], 'audit': [], 'node': ['network-observation']})
            # The core names the modules of its own entries only. The audit domain has none, and the
            # custody domain does not load the key service core, which only an added entry needs.
            self.assertEqual((service_domain.preload('audit'), 'workspaces.key_service' in service_domain.preload('custody')),
                             ((), False))
            for entry, arguments, options in (('authority', authority_args, {}), ('billing-usage', (
                    self.root / 'usage.sock', uid), {'database_configuration': None})):
                with self.assertRaisesRegex(ProviderDenied, service_domain.REFUSAL):
                    node.start(entry, arguments, options)
            self.assertIsNone(node.process)

            # One broker domain serves the admin round and the probe-only model-selection
            # registry on their own sockets; a registry that is not probe-only stops the domain.
            broker = service_domain.DomainHost('broker', uid, gid)
            peer = {'socket': str(self.root / 'peer.sock'), 'uid': uid}
            rounds = broker.start('admin-round', ({'socket': str(self.root / 'round.sock'), 'group': gid,
                                  'caller_uid': uid, 'custody': peer, 'audit': peer}, uid, gid), {})
            registry = broker.start('model-selection', ({'socket': str(self.root / 'registry.sock'), 'group': gid,
                                    'caller_uid': uid, 'probe_only': True, 'custody': peer}, uid, gid), {})
            for handle, name in ((rounds, 'round'), (registry, 'registry')):
                self.addCleanup(self.reap, handle)
                ready(handle, self.root / f'{name}.sock')
            self.assertEqual(rounds.pid, registry.pid)
            failed = broker.start('model-selection', ({'socket': str(self.root / 'other.sock'), 'group': gid,
                                  'caller_uid': uid}, uid, gid), {})
            deadline = time.monotonic() + STOP_BOUND
            while failed.is_alive() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertFalse(any(handle.is_alive() for handle in (rounds, registry, failed)))
            self.assertEqual(broker.exitcode, 1)
            self.assertFalse((self.root / 'round.sock').exists() or (self.root / 'registry.sock').exists())


def domain_as_test_user(domain, uid, gid, control):
    """Spawn target: the real domain process; an unprivileged test cannot set its groups."""
    from .service_domain import domain_process
    with patch('os.setgroups'):
        domain_process(domain, uid, gid, control)


class ServiceStopHandler(TestCase):
    def setUp(self):
        previous = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        self.previous = previous



    def bound(self, path, request=False):
        server = MagicMock()
        server.server_address = str(path)
        server.__enter__.return_value = server

        def bind():
            path.touch()
            if request:
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            return server
        return server, bind


    def test_a_failing_before_close_still_unlinks_the_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'service.sock'
            server, bind = self.bound(path)

            def failing():
                raise RuntimeError('hook failed')
            with ServiceStop() as stop:
                with self.assertRaisesRegex(RuntimeError, 'hook failed'):
                    stop.run(bind, before_close=failing)
            self.assertFalse(path.exists())


    def test_a_request_between_the_check_and_the_bind_leaves_no_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'service.sock'
            server, bind = self.bound(path, request=True)
            with ServiceStop() as stop:
                stop.run(bind)
            server.serve_forever.assert_not_called()
            self.assertFalse(path.exists())


    def test_a_request_after_serve_writes_no_closed_pipe(self):
        with ServiceStop() as stop:
            stop.serve(Mock())
            self.assertIsNone(signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None))
            self.assertTrue(stop.requested)

    def sigint_recorder(self):
        calls = []
        previous = signal.getsignal(signal.SIGINT)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        signal.signal(signal.SIGINT, lambda signum, frame: calls.append(signum))
        return calls


    def test_a_second_sigint_forces_the_previous_action_in_any_phase(self):
        for phase in ('startup', 'after a term', 'after serve'):
            with self.subTest(phase=phase):
                forced = self.sigint_recorder()
                with ServiceStop((signal.SIGTERM, signal.SIGINT), force_on_repeat=(signal.SIGINT,)) as stop:
                    if phase == 'after a term':
                        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
                    if phase == 'after serve':
                        stop.serve(Mock())
                    handler = signal.getsignal(signal.SIGINT)
                    handler(signal.SIGINT, None)
                    self.assertEqual(forced, [])
                    handler(signal.SIGINT, None)
                    self.assertEqual(forced, [signal.SIGINT])


    def test_a_forced_keyboard_interrupt_in_run_unlinks_the_socket_and_closes(self):
        # Finding 4: through run, so the socket unlink runs under the interrupt.
        previous = signal.getsignal(signal.SIGINT)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        signal.signal(signal.SIGINT, signal.default_int_handler)
        closed = []
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'service.sock'
            server, bind = self.bound(path)

            def interrupted(poll_interval):
                handler = signal.getsignal(signal.SIGINT)
                handler(signal.SIGINT, None)
                handler(signal.SIGINT, None)
            server.serve_forever.side_effect = interrupted
            with self.assertRaises(KeyboardInterrupt):
                with ExitStack() as closing:
                    stop = closing.enter_context(
                        ServiceStop((signal.SIGTERM, signal.SIGINT), force_on_repeat=(signal.SIGINT,)))
                    closing.callback(closed.append, 'first store')
                    closing.callback(closed.append, 'last store')
                    stop.run(bind)
            self.assertFalse(path.exists())
        self.assertEqual(closed, ['last store', 'first store'])
        self.assertTrue(stop.requested)
        # The SIGTERM handler still records, and writes to no closed pipe.
        self.assertIsNone(signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None))
        self.assertIs(signal.getsignal(signal.SIGINT), signal.default_int_handler)

    def test_force_on_repeat_refuses_sigterm_and_unrecorded_signals(self):
        # An internal change findings 1 and 5: a normal stop sends SIGTERM twice, and a wrong
        # argument is a programming error, not a refused operation.
        for signals, force in (((signal.SIGTERM,), (signal.SIGTERM,)),
                               ((signal.SIGTERM, signal.SIGINT), (signal.SIGTERM, signal.SIGINT)),
                               ((signal.SIGTERM,), (signal.SIGINT,))):
            with self.subTest(force=force):
                with self.assertRaises(ValueError):
                    ServiceStop(signals, force_on_repeat=force)
                self.assertEqual(signal.getsignal(signal.SIGTERM), self.previous)


    def test_run_does_not_bind_after_a_request(self):
        with ServiceStop() as stop:
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            bind = Mock()
            stop.run(bind)
        bind.assert_not_called()

    def test_off_the_main_thread_it_refuses(self):
        errors = []

        def create():
            try:
                ServiceStop()
            except ProviderDenied as error:
                errors.append(error)

        thread = threading.Thread(target=create)
        thread.start()
        thread.join(5)
        self.assertEqual(len(errors), 1)
        self.assertEqual(signal.getsignal(signal.SIGTERM), self.previous)
