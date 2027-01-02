"""Room workspace admissions run at most N at a time, in order, and none is dropped."""
import asyncio
import inspect
from contextlib import ExitStack
import io
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, call, patch
from uuid import uuid4

from .room_admission import DEFAULT_BOUND, BoundedAdmissions
from testing.edition_test_support import as_open_edition

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))


class BoundedAdmissionTests(TestCase):
    def test_more_newcomers_than_the_bound_run_at_most_n_at_once_in_order(self):
        bound, total = 2, 7
        lock = threading.Lock()
        running, peak, started, finished = [0], [0], [], []
        gates = [threading.Event() for _ in range(total)]
        all_done = threading.Event()

        def work(index):
            def admit():
                with lock:
                    running[0] += 1
                    peak[0] = max(peak[0], running[0])
                    started.append(index)
                gates[index].wait(5)
                with lock:
                    running[0] -= 1
                    finished.append(index)
                    if len(finished) == total:
                        all_done.set()
            return admit

        admissions = BoundedAdmissions(bound)
        for index in range(total):
            admissions.submit(work(index))
        self.assertEqual(admissions.counts()['waiting'], total - bound)
        # Release them one at a time; each release lets exactly the next waiting one start.
        for index in range(total):
            gates[index].set()
        self.assertTrue(all_done.wait(10))
        self.assertLessEqual(peak[0], bound)
        # Two admissions started together may begin in either order; each ran once.
        self.assertEqual(sorted(started), list(range(total)))
        self.assertEqual(sorted(finished), list(range(total)))
        self.assertEqual(admissions.counts(), {'running': 0, 'waiting': 0, 'bound': bound})


class RuntimeAdmissionTests(TestCase):
    def setUp(self):
        import chat_runtime
        self.runtime = chat_runtime
        self.host_type = chat_runtime.ChatHost
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.started = []
        self.thread_type = threading.Thread
        self.patches.enter_context(patch.object(chat_runtime.threading, 'Thread', side_effect=
            lambda *, target, name, daemon: SimpleNamespace(start=lambda: self.started.append((name, target)))))
        self.patches.enter_context(patch.object(chat_runtime, 'open_dispatch_policy_store', return_value=object()))
        self.hosts = self.patches.enter_context(patch.object(chat_runtime, 'ChatHost',
            side_effect=lambda *, owner, **kwargs: SimpleNamespace(owner=owner, nudge=Mock())))
        self.store, self.model = Mock(), Mock()
        self.store.inspect.side_effect = chat_runtime.ProviderDenied('New fixture workspace')
        self.store.link_placement = None  # a real store has one, or None on a one-host install
        self.router = chat_runtime.HostRouter([])
        self.owners, self.principals = [], []
        self.renewal = None
        self.recover = Mock()
        self.target = {'socket': '/unused/fixture-content.sock', 'uid': 123}

    def compose(self, bound=2):
        experiment = SimpleNamespace(root=Path('/unused/room-fixture'),
            args=SimpleNamespace(room_admission_bound=bound, node_authority=True, demo_start_only=True))
        self.admit, self.lock, self.admitted = self.runtime.owner_admission(
            experiment=experiment, backend=object(), store=self.store, adapter=object(), model=self.model,
            source={}, targets={}, key=object(), dispatch_socket='/unused/audit.sock',
            admission_path='/unused/admission.db', policy_path='/unused/policy.db', router=self.router,
            owners=self.owners, principal_owners=self.principals, get_renewal=lambda: self.renewal,
            recover_owner=self.recover)

    def fields(self):
        return {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}

    def due(self, owners):
        with patch.object(self.runtime.asyncio, 'to_thread', new_callable=AsyncMock,
                          return_value=[{'owner': owner} for owner in owners]) as read:
            asyncio.run(self.runtime.admit_room_turns(self.target, self.router, self.admit))
        read.assert_awaited_once_with(self.runtime.rpc, self.target['socket'], {'action': 'room.due'}, expected_uid=123)

    def finish(self, index=0):
        _, work = self.started.pop(index)
        with self.assertLogs(self.runtime.__name__, 'WARNING'):
            work()

    def test_due_rooms_use_runtime_admission_bound_and_admit_each_owner_once(self):
        for bound in (None, 1, 2):
            with self.subTest(bound=bound):
                self.compose(bound)
                owners = [self.fields() for _ in range(5)]
                before = len(self.owners)
                self.due(owners)
                self.due(owners)  # A second poll must not enqueue duplicate work.
                self.assertEqual(len(self.started), bound or DEFAULT_BOUND)
                while self.started:
                    self.finish()
                admitted = self.owners[before:]
                self.assertEqual([owner.fields() for owner in admitted], owners)
                self.assertEqual([host.owner for host in self.admitted], admitted)
                self.assertEqual(self.principals[before:], admitted)
                self.assertTrue(all(self.router.hosts[owner['workspace']].owner.fields() == owner for owner in owners))
                # A new host asks for its due turn on its first tick, not after the next poll.
                self.assertTrue(all(getattr(host, 'due_pending', False) for host in self.admitted))
                for host in self.admitted:
                    host.wake_checked = 1.0
                self.due(owners)  # Completed hosts must not be provisioned again.
                self.assertEqual(self.started, [])
                # Their own hosts are flagged and nudged instead.
                self.assertTrue(all(self.router.hosts[owner['workspace']].due_pending for owner in owners))
                # Found work does not wait for the host's own pause between two checks.
                self.assertTrue(all(self.router.hosts[owner['workspace']].wake_checked == 0 for owner in owners))
        self.assertEqual(self.store.provision.call_count, 15)
        self.assertEqual(self.model.admit_owner.call_count, 15)
        self.assertEqual(self.hosts.call_count, 15)
        # ADR 0260: a message waits for the same read, with no room bound, or no host looks for it.
        known, absent = self.fields(), self.fields()
        router = SimpleNamespace(hosts={known['workspace']: object()}, due=Mock())
        admit = Mock()
        # ADR 0316 sections 3 and 4: a background job and the report of an ended job wait for the next read in the
        # same way.
        with patch.object(self.runtime.asyncio, 'to_thread', new_callable=AsyncMock,
                          side_effect=[[{'owner': known}, {'owner': absent}], [{'owner': known}],
                                       [{'owner': known}]]) as read:
            asyncio.run(self.runtime.admit_agent_messages(self.target, router, admit))
        self.assertEqual(read.await_args_list, [
            call(self.runtime.rpc, self.target['socket'], {'action': action}, expected_uid=123)
            for action in ('message.due', 'job.due', 'job.reports')])
        self.assertEqual(router.due.call_args_list, [call(known)] * 3)
        admit.assert_called_once_with(absent, room=False)
        # The poll reads all due work every DUE_SECONDS; a notice of a published turn authority reads the room
        # turns, messages and jobs at once and once more a second later. A notice for another key reads nothing.
        from .stream_wake import ROOM_DUE, WakeHub, room_key
        hub, reads = WakeHub(), []
        notices, due = hub.follow((ROOM_DUE,)), {'checked': 0., 'again': None}
        read = lambda kind: AsyncMock(side_effect=lambda *args: reads.append(kind))
        with patch.object(self.runtime, 'admit_room_turns', read('room')), \
                patch.object(self.runtime, 'admit_agent_messages', read('message')), \
                patch.object(self.runtime.asyncio, 'to_thread', read('schedule')):
            def at(now, *keys):
                hub.wake(keys)
                asyncio.run(self.runtime.read_due_work(self.target, router, admit, due, notices, now=now))
                taken, reads[:] = list(reads), []
                return taken
            self.assertEqual(at(100.), ['schedule', 'room', 'message'])
            self.assertEqual(at(101., room_key(known['tenant'], str(uuid4()))), [])
            self.assertEqual(at(102., ROOM_DUE), ['room', 'message'])
            self.assertEqual(at(102.5), [])
            self.assertEqual(at(103.), ['room', 'message'])
            self.assertEqual(at(104.), [])
            self.assertEqual(at(105.), ['schedule', 'room', 'message'])
        # Only the service loop calls it, and a test of this function alone cannot see that loop.
        self.assertIn('await read_due_work(', inspect.getsource(self.runtime))
        # A finished room turn's workspace that remains after a restart gets an ended room host.
        self.compose(1)
        gone, kept, loaded = self.fields(), self.fields(), self.fields()
        host = SimpleNamespace(owner=SimpleNamespace(fields=lambda: loaded), nudge=Mock())
        self.router.hosts[loaded['workspace']] = host
        self.store.inspect.side_effect = [self.runtime.ProviderDenied('Workspace not found.'), {'state': 'stopped'}]
        checked, provisioned = set(), self.store.provision.call_count
        for _ in range(2):  # One admission for each workspace in a controller run.
            with patch.object(self.runtime.asyncio, 'to_thread', new_callable=AsyncMock, return_value=[
                    {'turn': str(uuid4()), 'owner': owner} for owner in (gone, kept, loaded)]) as read:
                asyncio.run(self.runtime.admit_finished_rooms(self.target, self.router, self.admit, checked))
            read.assert_awaited_once_with(self.runtime.rpc, self.target['socket'], {'action': 'room.finished'},
                                          expected_uid=123)
        self.started.pop(0)[1]()  # Gone: no host and no new disk.
        self.finish()
        self.assertEqual(self.started, [])
        self.assertNotIn(gone['workspace'], self.router.hosts)
        ended = self.router.hosts[kept['workspace']]
        self.assertTrue(ended.room_turn and ended.room_turn_ended)
        self.assertTrue(host.room_turn and host.room_turn_ended)
        host.nudge.assert_called_once_with()
        self.assertEqual(self.store.provision.call_count, provisioned)
        self.assertIn('await admit_finished_rooms(', inspect.getsource(self.runtime))


    def test_personal_and_room_chat_hosts_share_the_provider_preparation_guard(self):
        from .firecracker import LocalWorkspaceStore, StartupCapacityUnavailable
        from .test_firecracker import SimulatedHost
        with TemporaryDirectory() as directory:
            backend = SimulatedHost()
            backend.startup_preparation_limit = 1
            self.store = LocalWorkspaceStore(directory, backend)
            def host_factory(*, owner, **kwargs):
                host = self.host_type.__new__(self.host_type)
                host.owner, host.store = owner, self.store
                host.lock = threading.RLock()
                return host
            self.hosts.side_effect = host_factory
            self.compose(1)
            self.admit(self.fields())
            self.due([self.fields()])
            while self.started:
                self.finish()
            self.assertEqual(len(self.admitted), 2)
            backend.fail_start = True
            # A failed first start keeps its place while its computer is not confirmed stopped.
            with patch.object(backend, 'fence', side_effect=RuntimeError('unconfirmed')), \
                    self.assertRaises(RuntimeError), self.assertLogs('demo_boot', level='WARNING'):
                self.admitted[0].first_boot()
            backend.fail_start = False
            with self.assertRaises(StartupCapacityUnavailable):
                self.admitted[1].first_boot()
            self.assertEqual(self.store.inspect(self.admitted[1].owner)['generation'], 0)
            # A room host's first generation is fenced unstarted, which needs no capacity;
            # its one boot is the turn's own preparation, which the capacity check still guards.
            room = self.admitted[1]
            room.room_turn = True
            live = set(backend.live)
            fresh = self.store.inspect(room.owner)
            room.first_boot()
            # Two first uses can both read generation 0 before the host lock; the second replays the fence.
            with patch.object(room.store, 'inspect', return_value=fresh):
                room.first_boot()
            state = self.store.inspect(room.owner)
            self.assertEqual((state['state'], state['generation'], state['last_fenced_generation']),
                             ('stopped', 2, 1))
            self.assertEqual(backend.live, live)
            with self.assertRaises(StartupCapacityUnavailable):
                self.store.check_startup_capacity(room.owner)
            self.store.stop(self.admitted[0].owner, 1)
            self.store.check_startup_capacity(room.owner)
            self.assertEqual(self.store.boot(room.owner, uuid4(), 2, boot_mode='automated')['state'], 'running')
            # A personal host's first use still boots its desktop once capacity is free.
            from .firecracker import Owner
            personal = host_factory(owner=Owner(uuid4(), uuid4(), uuid4()))
            self.store.provision(personal.owner, uuid4())
            self.store.stop(room.owner, 3)
            personal.first_boot()
            self.assertEqual(self.store.inspect(personal.owner)['state'], 'running')
            # docs/editions.md: the lifecycle part of an extension gives the chat host mixin of a lifecycle that it
            # owns (workspaces.computer_host.host_class); the open edition gives none, so no part outside this
            # host starts or fences its computer.
            class Owned:
                def external_lifecycle(self, *, for_start=False):
                    return True
            with as_open_edition():
                shared = self.host_type.__new__(self.host_type)
                self.assertIs(type(shared), self.host_type)
                self.assertFalse(shared.external_lifecycle(for_start=True))
                with patch('workspaces.firecracker.lifecycle_part', return_value=SimpleNamespace(chat_host=Owned)):
                    shared = self.host_type.__new__(self.host_type)
            self.assertEqual(type(shared).__mro__[1:3], (Owned, self.host_type))
            self.assertTrue(shared.external_lifecycle())

    def test_personal_admission_bypasses_a_full_room_queue_and_reads_current_renewal(self):
        self.compose(1)
        first, waiting, personal = (self.fields() for _ in range(3))
        self.due([first, waiting])
        self.admit(personal)
        self.assertEqual([name for name, _ in self.started], ['room-admission', 'owner-admission'])
        self.renewal = Mock()
        self.store.inspect.side_effect = None  # Existing workspaces follow recovery rather than provision.
        self.finish(1)
        self.assertEqual([owner.fields() for owner in self.owners], [personal])
        self.recover.assert_called_once_with(self.owners[0])
        self.renewal.admit_owner.assert_called_once_with(self.owners[0])
        self.assertEqual(len(self.started), 1)
        self.finish()
        self.assertEqual(len(self.started), 1)
        self.finish()
        self.assertEqual([owner.fields() for owner in self.owners], [personal, first, waiting])

    def test_failed_provision_releases_room_capacity_and_allows_an_exact_retry(self):
        self.compose(1)
        broken, next_owner = self.fields(), self.fields()
        self.store.provision.side_effect = [RuntimeError('fixture provisioning failed'), None, None]
        self.due([broken, next_owner])
        self.finish()
        self.assertEqual(self.owners, [])
        self.assertEqual(len(self.started), 1)
        self.due([broken])
        self.finish()
        self.assertEqual([owner.fields() for owner in self.owners], [next_owner])
        self.assertEqual(len(self.started), 1)
        self.finish()
        self.assertEqual([owner.fields() for owner in self.owners], [next_owner, broken])
        self.assertEqual(self.store.provision.call_count, 3)


class RoomAdmissionArgumentTests(TestCase):
    def test_invalid_bound_is_refused_by_argument_parsing(self):
        from demo_runtime import parse_args
        for value in ('0', '-1', '65'):
            with self.subTest(value=value), patch('sys.stderr', new_callable=io.StringIO) as error:
                with self.assertRaises(SystemExit) as refused:
                    parse_args(['--root', '/unused/room-fixture', '--profile', 'minimal',
                                '--room-admission-bound', value], demo_mode='start')
                self.assertEqual(refused.exception.code, 2)
                self.assertIn('--room-admission-bound', error.getvalue())
                self.assertIn('1 to 64', error.getvalue())
