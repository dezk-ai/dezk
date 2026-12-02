"""Private controller fixtures; these prove application and database guards."""
import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
from unittest import TestCase, skipUnless
from uuid import uuid4

import psycopg

from .controller_admission_postgresql import PostgreSQLControllerBackend, ControllerAdmissionRecords
from .controller_execution_schema import SCHEMA_POLICY
from .dispatch_queue import WorkspaceAdmission
from .firecracker import ProviderDenied
from testing.service_schema_test_support import ServiceDatabaseFixture
from . import test_dispatch_queue as admission_tests
from control_plane import dezk_env


@skipUnless(dezk_env.get('DEZK_DB_ENGINE')=='postgresql'
            and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'), 'Private verified-TLS PostgreSQL required.')
class CurrentControllerPostgreSQLTests(ServiceDatabaseFixture, TestCase):
    fixture_service='controller-admission'
    fixture_schema='controller_execution'

    def setUp(self):
        self.bootstrap_service()
        self.fleet_identity=str(self.operator.execute('SELECT identity FROM controller_execution.fleet_admission').fetchone()[0])
        admission_tests.DispatchQueueTests.start_queue(self)

    def open(self):
        backend=PostgreSQLControllerBackend(self.connect,database_identity=self.identity,
            store=self.store,runtime_role=self.role)
        records=ControllerAdmissionRecords(backend,fleet_identity=self.fleet_identity)
        return WorkspaceAdmission(self.path,records=records,eligible=lambda *args:self.allowed,
            generation=lambda owner:self.generation,fenced=self.fenced,
            coexisting=lambda claim:self.parallel,
            coexisting_use=lambda claim:self.participation.append(claim.copy()) or True)

    fenced=admission_tests.DispatchQueueTests.fenced
    enqueue=admission_tests.DispatchQueueTests.enqueue

    def test_current_exact_conversation_read_and_absent_foreign_turn(self):
        from scripts.chat_host import ChatHost
        # A host thread reuses its admission queue across actions and checks the selection on each
        # reuse; another thread gets its own queue, and a changed selection refuses.
        from contextlib import closing
        from scripts import chat_host as host_module
        built, checks = [], []
        def check_selection():
            checks.append(1)
            if len(checks) > 2:
                raise ProviderDenied('Selection changed.')
        reused = ChatHost.__new__(ChatHost)
        reused.path, reused.fenced = self.path, lambda proof: True
        reused.controller = SimpleNamespace(check_selection=check_selection)
        reused.adapter = SimpleNamespace(admission_generation=lambda owner: 1)
        with patch.object(host_module, 'admission_records', lambda source, path: object()), \
                patch.object(host_module, 'WorkspaceAdmission', lambda *args, **values: built.append(1) or SimpleNamespace(close=lambda: None)):
            with closing(reused.queue()), closing(reused.queue()):
                pass
            other = threading.Thread(target=lambda: reused.queue()); other.start(); other.join()
            self.assertEqual((len(built), len(checks)), (2, 1))
            reused.queue()
            with self.assertRaises(ProviderDenied):
                reused.queue()
        host = ChatHost.__new__(ChatHost)
        host.owner = SimpleNamespace(fields=lambda: self.owner)
        host.path, host.lock = self.path, threading.RLock()
        host.drain = lambda: False
        host.queue = self.open
        host.dispatch_broker = Mock(side_effect=AssertionError('Idle polling opens no broker.'))
        host.wake_due = lambda: None
        host.retire_room_workspace = lambda: False
        host.expire_session = lambda: None
        with patch.object(self, 'connect', wraps=self.connect) as connected:
            host.tick()
        self.assertTrue(host.tick_idle)
        self.assertEqual(connected.call_count, 4,
            'One queue binding and one fresh polling read must open four checked connections; '
            'without a due flag there is no second read (#482).')
        from workspaces.admission_owner import owner_checked
        from workspaces.stream_wake import EVERY, WakeSender, owner_key
        # A chat edge's listener hears an owner's admission write at its commit.
        with patch.object(self.queue.records.backend, 'connect', SimpleNamespace(listener=self.connect)):
            listening = self.queue.records.listener()
        self.addCleanup(listening.close)
        heard = lambda: [notice.payload for notice in listening.notifies(timeout=.3)]
        self.assertNotIn(owner_checked(self.owner), self.queue.active_owners())
        first=self.enqueue()
        self.assertEqual(heard(), [owner_key(self.owner)])
        with self.queue.records.transaction(readonly=True):
            self.assertRaises(ProviderDenied, self.queue.records.notify, owner_key(self.owner))
            # ADR 0225: announce takes a transaction of its own, never an admission one.
            self.assertRaises(ProviderDenied, self.queue.records.announce, [owner_key(self.owner)])
        self.queue.records.announce([owner_key(self.owner)])
        self.assertEqual(heard(), [owner_key(self.owner)])
        sender = WakeSender(self.queue.records.backend.notify)
        sender.mark(owner_key(self.owner))
        try:
            self.assertEqual(sorted(heard()), sorted([EVERY, owner_key(self.owner)]))
        finally:
            sender.close()
        self.assertIn(owner_checked(self.owner), self.queue.active_owners())  # The coordinator's one scan.
        self.assertEqual([(row['id'],row['state']) for row in self.queue.conversation_turns(self.owner,self.context['conversation'])],[(first,'queued')])
        self.assertIsNone(self.queue.turn_record({**self.owner,'subject':str(uuid4())},first))
        self.assertEqual(self.queue.first_queued_turn(self.owner)['id'],first)
        # A page poll's three reads share one read-only transaction.
        with patch.object(self.queue.records.backend, 'connect', wraps=self.queue.records.backend.connect) as connected:
            with self.queue.read_snapshot():
                self.queue.workspace(self.owner)
                self.queue.conversation_turns(self.owner,self.context['conversation'])
                self.assertEqual(self.queue.failures(self.owner,[first]),{})
        self.assertEqual(connected.call_count, 1)
        with patch.object(self.queue.records.backend, 'connect', wraps=self.queue.records.backend.connect) as connected:
            state = self.queue.poll_state(self.owner)
        self.assertEqual(connected.call_count, 1)
        self.assertEqual(state, {'workspace': None, 'bot_channel': None,
                               'turn': dict(self.queue.first_queued_turn(self.owner))})
        self.assertTrue(self.queue.has_queued_turn(self.owner))
        self.assertFalse(hasattr(self.queue, 'db'))
        self.assertEqual(heard(), [], 'Reads send no wake.')

    def test_full_owner_epoch_store_and_role_mismatches_refuse(self):
        turn=self.enqueue()
        for field in ('tenant','subject','workspace'):
            other={**self.owner,field:str(uuid4())}
            self.assertIsNone(self.queue.turn_record(other,turn))
            with self.assertRaises(ProviderDenied):self.queue.turn_replay(other,turn)
            with self.assertRaises(ProviderDenied):self.queue.cancel(other,turn)
        options=dict(database_identity=self.identity,store=self.store,runtime_role=self.role)
        for changed in (dict(store=str(uuid4())),dict(epoch=2),dict(runtime_role='foreign_controller_role')):
            with self.subTest(changed=changed),self.assertRaises(ProviderDenied):
                PostgreSQLControllerBackend(self.connect,**(options|changed))
        self.assertEqual(self.queue.turn_record(self.owner,turn)['state'],'queued')
        self.policy_replay_checks()

    def test_floor_and_binding_guards_refuse_regression(self):
        self.enqueue()
        # Only stopped maintenance completion lowers a generation, with its receipt from the same transaction.
        self.operator.execute("INSERT INTO controller_execution.workspaces (store,workspace,owner,generation,slot,kind) "
                              "VALUES (%s,'w634','o634',5,'c634','repair')", (self.store,))
        self.operator.execute("INSERT INTO controller_execution.repair_releases (store,workspace,command,owner,result) "
                              "VALUES (%s,'w634','c634','o634','{\"generation\":2,\"status\":\"completed\"}')",
                              (self.store,))
        # ADR 0243: a released bot slot lowers a generation only with its turn row from the same transaction.
        self.operator.execute("INSERT INTO controller_execution.workspaces (store,workspace,owner,generation,slot,kind) "
                              "VALUES (%s,'w751','o751',5,'c751','bot')", (self.store,))
        for statement in ("UPDATE controller_execution.fleet_admission SET next_turn_position=0",
                          "UPDATE controller_execution.turns SET context='{}'",
                          "UPDATE controller_execution.configuration SET epoch=2",
                          "UPDATE controller_execution.workspaces SET generation=2 WHERE workspace='w634'",
                          "UPDATE controller_execution.workspaces SET generation=2,slot=NULL,kind=NULL WHERE workspace='w634'",
                          "UPDATE controller_execution.workspaces SET generation=3,slot=NULL,kind=NULL WHERE workspace='w751'"):
            with self.assertRaises(psycopg.errors.CheckViolation):
                self.operator.execute(statement)
        # Admission writes share the fleet row; an enqueue, which advances its turn position, takes it
        # alone and waits for the writes in flight, and an enqueue outside such a transaction refuses.
        from .controller_records import AdmissionOperation
        from .runtime_postgresql_schema import apply_connection_settings
        def records(connect=self.connect):
            return ControllerAdmissionRecords(PostgreSQLControllerBackend(connect, database_identity=self.identity,
                store=self.store, runtime_role=self.role), fleet_identity=self.fleet_identity)
        def patient():
            # The holder and the waiter get the runtime settings with 60 s lock, statement and transaction
            # timeouts on a session outside the class pool. The lock wait then ends with the release, not with
            # the 1 s lock_timeout, and the holder's 5 s transaction_timeout cannot end the hold on a loaded host.
            connection = psycopg.connect(**(self.params | dict(user=self.role, password=self.password,
                                                               dbname=self.database, autocommit=True)))
            apply_connection_settings(connection, SCHEMA_POLICY.schema)
            connection.execute(', '.join(["SELECT pg_catalog.set_config('lock_timeout','60s',false)"] + [
                f"pg_catalog.set_config('{name}','60s',false)" for name in
                ('statement_timeout', 'transaction_timeout', 'idle_in_transaction_session_timeout')]))
            return connection
        first, second, waiting = records(patient), records(), records(patient)
        self.addCleanup(first.close); self.addCleanup(second.close); self.addCleanup(waiting.close)
        held, release, alone = threading.Event(), threading.Event(), threading.Event()
        holder_pid = []
        def hold():
            with first.transaction():
                holder_pid.append(first.backend._execute('SELECT pg_catalog.pg_backend_pid()').fetchone()[0])
                held.set(); release.wait()
        holder = threading.Thread(target=hold); holder.start()
        self.addCleanup(holder.join, 60); self.addCleanup(release.set)
        self.assertTrue(held.wait(60))
        started = time.monotonic()
        with second.transaction():
            with self.assertRaises(ProviderDenied):
                second.operation(AdmissionOperation.ENQUEUE_INSERT, (str(uuid4()), '{}', '{}'))
        self.assertLess(time.monotonic() - started, 2)
        def enqueue_alone():
            with waiting.transaction(exclusive=True):
                alone.set()
        waiter = threading.Thread(target=enqueue_alone); waiter.start()
        # The exclusive transaction waits on the holder's row lock: PostgreSQL reports its session blocked by
        # the holder's, and it has not entered its body.
        deadline = time.monotonic() + 60
        while not self.operator.execute("SELECT EXISTS (SELECT FROM pg_catalog.pg_stat_activity WHERE "
                "wait_event_type='Lock' AND %s=ANY(pg_catalog.pg_blocking_pids(pid)))", (holder_pid[0],)).fetchone()[0]:
            self.assertFalse(alone.is_set())
            self.assertLess(time.monotonic(), deadline, 'The exclusive transaction did not wait for the holder.')
            time.sleep(.01)
        self.assertFalse(alone.is_set())
        release.set(); holder.join(60)
        self.assertFalse(holder.is_alive())
        self.assertTrue(alone.wait(60)); waiter.join(60)


    def policy_replay_checks(self):
        """The exact replay, unknown refinement and ceiling of the policy store, a part of
        test_full_owner_epoch_store_and_role_mismatches_refuse (ADR 0217)."""
        from .controller_admission_postgresql import ControllerPolicyRecords
        from .policy_decision import PolicyDecisionStore,compile_terminal_outcome
        from .test_dispatch_policy_capacity import DispatchPolicyCapacityTests
        backend=PostgreSQLControllerBackend(self.connect,database_identity=self.identity,
            store=self.store,runtime_role=self.role)
        records=ControllerPolicyRecords(backend,fleet_identity=self.fleet_identity)
        # An internal issue, ADR 0227 section 3: the runtime role holds UPDATE on policy_capacity for its row lock, but the
        # guard refuses it any change of the ceiling; the owner raises it, and the dispatch store of the
        # selection path opens at the raised ceiling (review of an internal merge request).
        with self.assertRaises(ProviderDenied), backend.transaction():
            backend._execute('UPDATE controller_execution.configuration SET policy_capacity=policy_capacity+1 WHERE store=%s',
                             (backend.store,))
        self.operator.execute('UPDATE controller_execution.configuration SET policy_capacity=2097152')
        from .controller_selection import ControllerSource
        source=ControllerSource.__new__(ControllerSource)
        source.check_selection=source._pin=lambda *path:None
        source.factory=SimpleNamespace(open_policy=lambda:ControllerPolicyRecords(backend,fleet_identity=self.fleet_identity))
        policy=source.policy(self.path)
        self.addCleanup(policy.close)
        records=policy.records
        self.assertEqual(policy.capacity,2097152)
        request=str(uuid4())
        value=DispatchPolicyCapacityTests.value(self,request)
        first=policy.decide(request,value)
        self.assertEqual(policy.decide(request,value),first)
        unknown=compile_terminal_outcome(state='unknown',result=None,evidence={'source':'lost-reply'})
        policy.finish(request,value,unknown)
        confirmed=compile_terminal_outcome(state='confirmed',result={'committed':True},evidence={'source':'exact-proof'})
        finished=policy.finish(request,value,confirmed)
        self.assertEqual(policy.finish(request,value,confirmed),finished)
        with self.assertRaises(ProviderDenied):
            policy.finish(request,value,unknown)
        # ADR 0078 amendment "purge at the ceiling": a full ledger removes its oldest finished decision
        # older than the longest run, inside the window; a younger one stays, and one full of decisions in
        # flight refuses (review of an internal merge request).
        from unittest.mock import patch
        policy.capacity=records.policy_count()
        second=str(uuid4())
        with self.assertRaisesRegex(ProviderDenied,'capacity'):
            policy.decide(second,DispatchPolicyCapacityTests.value(self,second))
        with patch('workspaces.retention.CEILING_PURGE_MIN_AGE_SECONDS',0):  # as if the run ended long ago
            policy.decide(second,DispatchPolicyCapacityTests.value(self,second))
        with records.transaction(readonly=True):
            self.assertIsNone(records.policy_row(request))
        third=str(uuid4())
        with self.assertRaisesRegex(ProviderDenied,'capacity'):
            policy.decide(third,DispatchPolicyCapacityTests.value(self,third))
        # Review of an internal merge request: the runtime opens a policy store for each dispatch tick, and each new store
        # checks the ceiling at its first write. A ledger of 1,000 decisions in flight refuses each tick.
        import time
        with records.transaction():
            for _ in range(1000):
                records.policy_insert((str(uuid4()),'{}','0'*64,time.time()))
        for _ in range(3):
            tick=source.policy(self.path)
            tick.capacity=1000
            other=str(uuid4())
            with self.assertRaisesRegex(ProviderDenied,'capacity'):
                tick.decide(other,DispatchPolicyCapacityTests.value(self,other))
        turn=self.enqueue()
        self.assertEqual(self.queue.turn_record(self.owner,turn)['state'],'queued')
