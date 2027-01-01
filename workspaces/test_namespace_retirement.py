"""Synthetic namespace lifecycle behavior on restricted PostgreSQL service roles.

These tests do not qualify guest retirement, host process exclusion or a live
maintenance procedure. The authority fake represents the closed operator seam.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from threading import Event
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import SimpleTestCase

from .firecracker import ProviderDenied
from .model_broker import ModelLedger
from .model_ledger_namespace import namespace_for_run
from .namespace_retirement import encoded, acknowledge_model
from .namespace_retirement_contract import NamespaceState, RetirementBlocker as Block
from .run_namespace_cleanup import OnlineRetention, retire
from .service_schema_current import CurrentModelLedgerRecords, CurrentPolicyRecords
from testing.model_ledger_test_support import ModelLedgerPostgreSQLFixture
from control_plane import dezk_env


class Authority:
    """Exact independent audit fake. Holds and failed evidence fail closed."""
    def __init__(self):
        self.held = False
        self.events = {}
        self.interrupt_reserve = False
        self.interrupt_finish = False
        self.scopes = []

    @contextmanager
    def maintenance(self, scope):
        if self.held is not False:
            raise ProviderDenied('Held or unavailable.')
        self.scopes.append(scope)
        yield

    def reserve(self, scope, request, page, limit):
        key = (scope, request, page, limit)
        self.events.setdefault(key, ['reserved'])
        if self.interrupt_reserve:
            raise ProviderDenied('Reservation reply unknown.')

    def finish(self, scope, request, page, limit, result):
        if self.interrupt_finish:
            raise ProviderDenied('Outcome reply unknown.')
        events = self.events[scope, request, page, limit]
        if events == ['reserved']:
            events.append('succeeded')
        if events != ['reserved', 'succeeded']:
            raise ProviderDenied('Conflicting independent audit.')


@skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql',
            'Requires private PostgreSQL.')
class ModelNamespaceLifecycleTests(ModelLedgerPostgreSQLFixture, SimpleTestCase):
    schema_version = 2
    schema_file = 'model_ledger_v2.sql'
    records_type = CurrentModelLedgerRecords

    def setUp(self):
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.run, self.anchor = str(uuid4()), str(uuid4())
        self.store = namespace_for_run(self.anchor, self.owner, self.run)
        self.operator.execute('INSERT INTO model_ledger.configuration(store,database_identity,schema_version,epoch,runtime_role) '
                              'VALUES(%s,%s,2,1,%s),(%s,%s,2,1,%s)',
                              (self.anchor, self.identity, self.role, self.store, self.identity, self.role))
        self.operator.execute('INSERT INTO model_ledger.budget VALUES(%s,%s,1000,\'tokens\',10,10)',
                              (self.store, self.owner['tenant']))
        self.operator.execute('INSERT INTO model_ledger.worker_configuration(store,tenant,subject,workspace,run,policy_capacity) '
                              'VALUES(%s,%s,%s,%s,%s,128)', (self.store, *self.owner.values(), self.run))
        self.records = self.backend(admission_store=self.anchor)
        self.lifecycle = self.records.lifecycle(owner=self.owner, run=self.run)
        self.clock = self.enterContext(patch('workspaces.namespace_retirement.timestamp', return_value=1000.))
        self.authority = Authority()

    def seed(self, count=1, *, state='finished', outcome='confirmed'):
        for _ in range(count):
            self.operator.execute('INSERT INTO model_ledger.policy_decisions(store,request,policy_input,policy_input_digest,state,outcome,recorded_at) '
                'VALUES(%s,%s,%s,%s,%s,%s,1)', (self.store, str(uuid4()), '{}', 'a'*64, state, encoded(dict(state=outcome))))

    def expire(self):
        self.clock.return_value = 1000. + 86401

    def count(self):
        return self.operator.execute('SELECT count(*) FROM model_ledger.policy_decisions WHERE store=%s',
                                     (self.store,)).fetchone()[0]

    def test_bounded_growth_cleanup_retains_owner_budget_and_identity_floors(self):
        self.seed(9)
        self.assertEqual(self.count(), 9)
        self.assertEqual(self.lifecycle.close_namespace().state, NamespaceState.CLOSED)
        self.assertIn(Block.RETENTION, self.lifecycle.status().blockers)
        with self.assertRaises(ProviderDenied):
            self.lifecycle.cleanup(self.authority, page=1, limit=3)
        self.expire()
        for page, wanted in ((1, 6), (2, 3), (3, 0)):
            result = self.lifecycle.cleanup(self.authority, page=page, limit=3)
            self.assertEqual((result.removed, self.count()), (3, wanted))
        self.assertTrue(result.retired)
        self.assertEqual(self.lifecycle.status().state, NamespaceState.RETIRED)
        self.assertEqual(self.lifecycle.cleanup(self.authority, page=3, limit=3), result)
        with self.assertRaises(ProviderDenied):
            self.lifecycle.cleanup(self.authority, page=1, limit=3)
        row = self.operator.execute('SELECT next_gap_id,tenant,subject,workspace,run FROM model_ledger.worker_configuration WHERE store=%s',
                                    (self.store,)).fetchone()
        self.assertEqual(row, (0, *self.owner.values(), self.run))
        self.assertEqual(tuple(self.records.budget()), (1000, 10))
        self.assertEqual(self.lifecycle.cleanup(self.authority, page=4, limit=3).removed, 0)

    def test_growth_for_five_tenants_and_fifteen_completed_namespaces(self):
        stores = []
        for _tenant in range(5):
            owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
            for _run in range(3):
                run = str(uuid4())
                store = namespace_for_run(self.anchor, owner, run)
                self.operator.execute('INSERT INTO model_ledger.configuration(store,database_identity,schema_version,epoch,runtime_role) VALUES(%s,%s,2,1,%s)',
                                      (store, self.identity, self.role))
                self.operator.execute("INSERT INTO model_ledger.budget VALUES(%s,%s,1000,'tokens',10,10)", (store, owner['tenant']))
                self.operator.execute('INSERT INTO model_ledger.worker_configuration(store,tenant,subject,workspace,run,policy_capacity) VALUES(%s,%s,%s,%s,%s,128)',
                                      (store, *owner.values(), run))
                for _decision in range(9):
                    self.operator.execute('INSERT INTO model_ledger.policy_decisions(store,request,policy_input,policy_input_digest,state,outcome,recorded_at) '
                        "VALUES(%s,%s,'{}',%s,'finished',%s,1)", (store,str(uuid4()),'a'*64,encoded(dict(state='confirmed'))))
                record = self.backend(store=store, admission_store=self.anchor)
                stores.append((store, owner['tenant'], record.lifecycle(owner=owner, run=run)))
        namespaces = [store for store, _, _ in stores]
        before = self.operator.execute('SELECT count(*) FROM model_ledger.policy_decisions WHERE store=ANY(%s::uuid[])', (namespaces,)).fetchone()[0]
        self.assertEqual(before, 135)
        # ADR 0229: the online sweep closes each finished namespace and
        # retires it only after the retention age and while its tenant has no hold.
        held = {stores[0][1]}
        authority = OnlineRetention(lambda tenant: tenant in held)
        self.assertEqual({retire(lifecycle, authority) for *_, lifecycle in stores}, {None})
        self.assertEqual({lifecycle.status().state for *_, lifecycle in stores}, {NamespaceState.CLOSED})
        self.expire()
        self.assertEqual([retire(lifecycle, authority) for *_, lifecycle in stores], [None] * 3 + [NamespaceState.RETIRED] * 12)
        held.clear()
        self.assertEqual({retire(lifecycle, authority) for *_, lifecycle in stores}, {NamespaceState.RETIRED})
        after = self.operator.execute('SELECT count(*) FROM model_ledger.policy_decisions WHERE store=ANY(%s::uuid[])', (namespaces,)).fetchone()[0]
        retired = self.operator.execute('SELECT count(*) FROM model_ledger.configuration WHERE store=ANY(%s::uuid[]) AND retired_at IS NOT NULL', (namespaces,)).fetchone()[0]
        self.assertEqual((after, retired), (0, 15))
        for table in ('configuration','budget','worker_configuration'):
            self.assertEqual(self.operator.execute(f'SELECT count(*) FROM model_ledger.{table} WHERE store=ANY(%s::uuid[])', (namespaces,)).fetchone()[0],15)
        print('Namespace growth: five tenants, fifteen runs, source rows 135 -> 0; retained owner/budget/floor rows 45; retired namespaces 15.')

    def test_open_held_missing_hold_and_invalid_pages_do_not_delete(self):
        self.seed()
        with self.assertRaises(ProviderDenied):
            self.lifecycle.cleanup(self.authority, page=1, limit=1)
        self.lifecycle.close_namespace()
        self.expire()
        for held in (True, None):
            self.authority.held = held
            with self.assertRaises(ProviderDenied):
                self.lifecycle.cleanup(self.authority, page=1, limit=1)
        self.authority.held = False
        for page, limit in ((0, 1), (True, 1), (1, 0), (1, 129), (1, True), (2, 1)):
            with self.assertRaises(ProviderDenied):
                self.lifecycle.cleanup(self.authority, page=page, limit=limit)
        self.assertEqual(self.count(), 1)

    def test_pending_unknown_unprojected_and_unfenced_sources_refuse_closure(self):
        probes = [
            ("INSERT INTO policy_decisions(store,request,policy_input,policy_input_digest,state) VALUES(%s,'pending','{}','a','reserved')", Block.PENDING, 'policy_decisions'),
            ("INSERT INTO policy_decisions(store,request,policy_input,policy_input_digest,state,outcome) VALUES(%s,'unknown','{}','a','finished','{\"state\":\"unknown\"}')", Block.UNRESOLVED, 'policy_decisions'),
            ("INSERT INTO observation_generations(store,generation,run,booted_at,readiness_budget) VALUES(%s,1,'run',1,1)", Block.UNRESOLVED, 'observation_generations'),
            ("INSERT INTO observation_gaps(store,id,generation,kind,detail,state,recorded_at) VALUES(%s,1,1,'missing','{}','open',1)", Block.UNRESOLVED, 'observation_gaps'),
            ("INSERT INTO browser_call_attempts(store,subject,message,call_id,binding,round_number,request,call_digest,outcome,reason) VALUES(%s,'s','m','call','b',1,'r','d','unknown','effect-reserved')", Block.UNRESOLVED, 'browser_call_attempts'),
            ("INSERT INTO browser_call_attempts(store,subject,message,call_id,binding,round_number,request,call_digest,outcome,reason) VALUES(%s,'s','m','call','b',1,'r','d','unrecognized','invalid')", Block.UNRESOLVED, 'browser_call_attempts'),
            ("INSERT INTO calls(store,subject,message,binding,request,profile,context_digest,reserved,state,audit_event) VALUES(%s,'s','m','b','r','p','d',1,'completed','event')", Block.AUDIT, 'calls'),
        ]
        for query, blocker, table in probes:
            with self.subTest(blocker=blocker, table=table):
                self.operator.execute('SET search_path=model_ledger')
                if table == 'observation_gaps':
                    self.operator.execute('UPDATE worker_configuration SET next_gap_id=1 WHERE store=%s', (self.store,))
                self.operator.execute(query, (self.store,))
                self.assertIn(blocker, self.lifecycle.status().blockers)
                with self.assertRaises(ProviderDenied):
                    self.lifecycle.close_namespace()
                # Operator-only removal of injected blockers, outside runtime
                # cleanup. Policy decisions retain their existing live DELETE.
                guarded=table!='policy_decisions'
                if guarded:self.operator.execute(f'ALTER TABLE {table} DISABLE TRIGGER require_delete_phase')
                try:self.operator.execute(f'DELETE FROM {table} WHERE store=%s', (self.store,))
                finally:
                    if guarded:self.operator.execute(f'ALTER TABLE {table} ENABLE TRIGGER require_delete_phase')

    def test_actual_browser_budget_denial_is_settled_for_retirement(self):
        # ADR 0293: the limit is 96; these limit mechanics run at 32 to stay fast.
        self.enterContext(patch('workspaces.model_ledger.BROWSER_CALL_LIMIT', 32))
        import hashlib
        grant = dict(owner=self.owner, run=self.run, generation=1, bot_version=str(uuid4()),
            conversation=str(uuid4()), message=str(uuid4()), statement_version=1, session_digest='a'*64,
            session_epoch=1, permission_revision=1, run_deadline=1001., consumers={})
        request = dict(operation='model.respond',schema=2,request=str(uuid4()),round=1,segment=[],tools=[])
        binding = ModelLedger.binding(grant)
        _, request_id, digest = ModelLedger.round_request(request)
        event = str(uuid4())
        self.operator.execute('UPDATE model_ledger.configuration SET next_round_position=1 WHERE store=%s', (self.store,))
        self.operator.execute('INSERT INTO model_ledger.round_turns(store,subject,message,binding,profile,expected_round,state) '
            "VALUES(%s,%s,%s,%s,'p',1,'active')", (self.store,self.owner['subject'],grant['message'],binding))
        self.operator.execute('INSERT INTO model_ledger.round_declarations(store,declarations_digest,declarations) '
            'VALUES(%s,%s,%s)', (self.store,hashlib.sha256(b'[]').hexdigest(),'[]'))
        self.operator.execute('INSERT INTO model_ledger.rounds(store,subject,message,round_number,binding,request,request_digest,profile,payload_digest,reserved,state,audit_event,position,transcript_start,transcript_end,declarations_digest) '
            "VALUES(%s,%s,%s,1,%s,%s,%s,'p','d',0,'attempted',%s,1,0,0,%s)",
            (self.store,self.owner['subject'],grant['message'],binding,request_id,digest,event,hashlib.sha256(b'[]').hexdigest()))
        ledger = ModelLedger.from_records(self.records,self.owner['tenant'],attempt_limit=10)
        with self.records.transaction():
            for _ in range(32):
                self.records.insert_browser_call((self.owner['subject'],grant['message'],str(uuid4()),binding,1,request_id,'a'*64,'completed','host-result'))
        call = dict(id=str(uuid4()),name='browser.navigate',arguments=dict(url='https://example.test'))
        self.assertIs(ledger.reserve_browser_call(grant,request,call),False)
        self.assertEqual(self.operator.execute('SELECT outcome,reason FROM model_ledger.browser_call_attempts WHERE store=%s AND call_id=%s',
                         (self.store,call['id'])).fetchone(),('denied','browser-call-limit'))
        ledger.finish_round(grant,request,'completed',dict(input_tokens=0,output_tokens=0),0,observation_start=0,observation_end=0)
        ledger.acknowledge_audit(grant,request,dict(action='finish',event=event,outcome='completed',usage=dict(input_tokens=0,output_tokens=0)))
        self.lifecycle.close_namespace()
        self.expire()
        self.assertTrue(self.lifecycle.cleanup(self.authority,page=1,limit=128).retired)

    def test_terminal_round_limit_matches_its_exact_audit_outcome(self):
        grant = dict(owner=self.owner,run=self.run,generation=1,bot_version=str(uuid4()),
            conversation=str(uuid4()),message=str(uuid4()),statement_version=1,session_digest='a'*64,
            session_epoch=1,permission_revision=1,run_deadline=1001.,consumers={})
        request = dict(operation='model.respond',schema=2,request=str(uuid4()),round=1,segment=[],tools=[])
        binding = ModelLedger.binding(grant)
        _, request_id, digest = ModelLedger.round_request(request)
        event = str(uuid4())
        self.operator.execute('UPDATE model_ledger.configuration SET next_round_position=1 WHERE store=%s',(self.store,))
        self.operator.execute('INSERT INTO model_ledger.rounds(store,subject,message,round_number,binding,request,request_digest,profile,payload_digest,reserved,state,audit_event,position,usage,observed_call_count) '
            "VALUES(%s,%s,%s,1,%s,%s,%s,'p','d',0,'round_limit',%s,1,%s,1)",
            (self.store,self.owner['subject'],grant['message'],binding,request_id,digest,event,encoded(dict(input_tokens=1,output_tokens=0))))
        acknowledge_model(self.records,subject=self.owner['subject'],message=grant['message'],binding=binding,request=request,
            frame=dict(action='finish',event=event,outcome='round_limit',usage=dict(input_tokens=1,output_tokens=0),observed_call_count=1))
        self.lifecycle.close_namespace()
        self.expire()
        self.assertTrue(self.lifecycle.cleanup(self.authority,page=1,limit=1).retired)

    def test_exact_source_acknowledgement_rejects_foreign_binding_outcome_and_usage(self):
        grant = dict(owner=self.owner, run=self.run, generation=1, bot_version=str(uuid4()),
            conversation=str(uuid4()), message=str(uuid4()), statement_version=1, session_digest='a'*64,
            session_epoch=1, permission_revision=1, run_deadline=1001., consumers={})
        binding = ModelLedger.binding(grant)
        event, request = str(uuid4()), str(uuid4())
        self.operator.execute('INSERT INTO model_ledger.calls(store,subject,message,binding,request,profile,context_digest,reserved,state,audit_event,usage) '
            'VALUES(%s,%s,%s,%s,%s,\'p\',\'d\',1,\'completed\',%s,%s)',
            (self.store, self.owner['subject'], grant['message'], binding, request, event, encoded(dict(input_tokens=1,output_tokens=0))))
        frame = dict(action='finish', event=event, outcome='completed', usage=dict(input_tokens=1,output_tokens=0))
        args = dict(subject=self.owner['subject'], message=grant['message'], binding=binding, request=dict(operation='model.respond', schema=1, request=request))
        for changes in (dict(subject=str(uuid4())), dict(binding='foreign')):
            with self.assertRaises(ProviderDenied):
                acknowledge_model(self.records, **(args | changes), frame=frame)
        for changed in (frame | dict(event=str(uuid4())), frame | dict(outcome='failed'), frame | dict(usage=None)):
            with self.assertRaises(ProviderDenied):
                acknowledge_model(self.records, **args, frame=changed)
        acknowledge_model(self.records, **args, frame=frame)
        acknowledge_model(self.records, **args, frame=frame)
        self.assertEqual(self.lifecycle.close_namespace().state, NamespaceState.CLOSED)

    def test_interrupted_reservation_and_outcome_resume_only_the_same_page(self):
        self.seed(3)
        self.lifecycle.close_namespace()
        self.expire()
        self.authority.interrupt_reserve = True
        with self.assertRaises(ProviderDenied):
            self.lifecycle.cleanup(self.authority, page=1, limit=2)
        self.assertEqual((self.lifecycle.receipt(1)['state'], self.count()), ('prepared', 3))
        for page, limit in ((2, 2), (1, 1)):
            with self.assertRaises(ProviderDenied):
                self.lifecycle.cleanup(self.authority, page=page, limit=limit)
        self.authority.interrupt_reserve = False
        self.authority.interrupt_finish = True
        with self.assertRaises(ProviderDenied):
            self.lifecycle.cleanup(self.authority, page=1, limit=2)
        self.assertEqual((self.lifecycle.receipt(1)['state'], self.count()), ('committed', 1))
        self.authority.interrupt_finish = False
        self.assertEqual(self.lifecycle.cleanup(self.authority, page=1, limit=2).removed, 2)
        self.assertEqual(self.count(), 1)
        self.assertTrue(self.lifecycle.cleanup(self.authority, page=2, limit=2).retired)

    def test_lost_deletion_commit_reply_requires_exact_receipt_before_more_work(self):
        self.seed(4)
        self.lifecycle.close_namespace()
        self.expire()
        transaction = self.lifecycle._transaction
        calls = 0
        @contextmanager
        def unknown_commit():
            nonlocal calls
            calls += 1
            with transaction() as db:
                yield db
            if calls == 2:
                raise ProviderDenied('Synthetic lost commit acknowledgement.')
        with patch.object(self.lifecycle, '_transaction', unknown_commit):
            with self.assertRaises(ProviderDenied):
                self.lifecycle.cleanup(self.authority, page=1, limit=2)
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.lifecycle.receipt(1)['removed'], 2)
        self.assertEqual(self.lifecycle.cleanup(self.authority, page=1, limit=2).removed, 2)
        self.assertEqual(self.count(), 2)

    def test_foreign_tenant_run_namespace_and_stale_epoch_refuse(self):
        for key in self.owner:
            with self.assertRaises(ProviderDenied):
                self.records.lifecycle(owner=self.owner | {key: str(uuid4())}, run=self.run)
        with self.assertRaises(ProviderDenied):
            self.records.lifecycle(owner=self.owner, run=str(uuid4()))
        with self.assertRaises(ProviderDenied):
            self.backend(admission_store=self.anchor, epoch=2)

    def test_runtime_delete_of_model_evidence_requires_prepared_phase(self):
        import psycopg
        self.operator.execute("INSERT INTO model_ledger.calls(store,subject,message,binding,request,profile,context_digest,reserved,state,audit_event) VALUES(%s,'s','m','b','r','p','d',1,'completed','event')",(self.store,))
        for closed in (False,True):
            if closed:self.operator.execute('UPDATE model_ledger.configuration SET closed_at=1000 WHERE store=%s',(self.store,))
            with self.assertRaises(psycopg.errors.CheckViolation):
                with self.records.connect() as db:
                    db.execute('DELETE FROM model_ledger.calls WHERE store=%s',(self.store,))

    def test_native_binding_and_history_guards_survive_current_migrations(self):
        import psycopg
        self.operator.execute('UPDATE model_ledger.configuration SET next_review_position=5,next_outbox_position=5,next_round_position=5 WHERE store=%s', (self.store,))
        for assignment, value in (('database_identity',str(uuid4())),('epoch',2),('runtime_role','foreign'),
                                   ('next_review_position',4),('next_outbox_position',4),('next_round_position',4)):
            with self.subTest(field=assignment), self.assertRaises(psycopg.errors.CheckViolation):
                self.operator.execute('UPDATE model_ledger.configuration SET '+assignment+'=%s WHERE store=%s', (value,self.store))
        self.operator.execute('UPDATE model_ledger.worker_configuration SET next_gap_id=5 WHERE store=%s', (self.store,))
        for assignment, value in (('subject',str(uuid4())),('next_gap_id',4)):
            with self.assertRaises(psycopg.errors.CheckViolation):
                self.operator.execute('UPDATE model_ledger.worker_configuration SET '+assignment+'=%s WHERE store=%s', (value,self.store))
        self.lifecycle.close_namespace()
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.operator.execute('UPDATE model_ledger.configuration SET closed_at=NULL WHERE store=%s', (self.store,))

    def test_nested_worker_write_does_not_wait_for_the_request_counter_lock(self):
        worker = CurrentPolicyRecords(self.records.connect,owner=self.owner,run=self.run,capacity=128,
            database_identity=self.identity,store=self.store,runtime_role=self.role,admission_store=self.anchor)
        self.addCleanup(worker.close)
        request = str(uuid4())
        with self.records.transaction():
            with worker.transaction():
                worker.policy_insert((request,encoded(dict(owner=self.owner,run=self.run)),'a'*64,1.))
                worker.policy_finish((encoded(dict(state='confirmed')),request))
        self.assertEqual(self.count(),1)
        self.lifecycle.close_namespace()
        self.expire()
        self.assertTrue(self.lifecycle.cleanup(self.authority,page=1,limit=1).retired)

    def test_worker_rechecks_closure_after_earlier_validation_and_before_write(self):
        import psycopg
        validated, release = Event(), Event()
        owner, run, store, anchor = self.owner, self.run, self.store, self.anchor
        identity, role = self.identity, self.role
        parameters = self.params | dict(user=role,password=self.password,dbname=self.database,autocommit=True,connect_timeout=5)
        if ca := dezk_env.get('DEZK_TEST_POSTGRESQL_CA'):
            parameters |= dict(sslmode='verify-full',sslrootcert=ca,require_auth='scram-sha-256')
        case = self
        class PausedConnection(psycopg.Connection):
            def execute(self, statement, *args, **kwargs):
                # Pause real SQL at the owning worker lock, after the normal
                # schema, epoch and configuration metadata reads have run.
                query = str(statement)
                if 'FROM worker_configuration WHERE store=' in query and query.endswith(' FOR UPDATE'):
                    case.assertEqual(super().execute('SHOW transaction_isolation').fetchone(),('read committed',))
                    validated.set()
                    case.assertTrue(release.wait(3))
                return super().execute(statement,*args,**kwargs)
        def write():
            record = CurrentPolicyRecords(lambda:PausedConnection.connect(**parameters),owner=owner,run=run,capacity=128,
                database_identity=identity,store=store,runtime_role=role,admission_store=anchor)
            try:
                with record.transaction():
                    record.policy_insert((str(uuid4()),encoded(dict(owner=owner,run=run)),'a'*64,1.))
            finally:
                record.close()
        with ThreadPoolExecutor(1) as workers:
            writing = workers.submit(write)
            try:
                self.assertTrue(validated.wait(3))
                self.assertEqual(self.lifecycle.close_namespace().state,NamespaceState.CLOSED)
            finally:
                release.set()
            with self.assertRaises(ProviderDenied):
                writing.result(timeout=3)
        self.assertEqual(self.count(),0)

    def test_close_waits_for_worker_write_then_all_new_writes_refuse(self):
        entered, release, closing = Event(), Event(), Event()
        connect = self.records.connect
        def writer():
            record = CurrentPolicyRecords(connect, owner=self.owner, run=self.run, capacity=128,
                database_identity=self.identity, store=self.store, runtime_role=self.role, admission_store=self.anchor)
            try:
                with record.transaction():
                    entered.set()
                    self.assertTrue(release.wait(2))
                    request = str(uuid4())
                    record.policy_insert((request, encoded(dict(owner=self.owner, run=self.run)), 'a'*64, 1.))
                    record.policy_finish((encoded(dict(state='confirmed')), request))
            finally:
                record.close()
        def close():
            record = CurrentModelLedgerRecords(connect, database_identity=self.identity,
                store=self.store, admission_store=self.anchor, runtime_role=self.role)
            try:
                closing.set()
                lifecycle = record.lifecycle(owner=self.owner, run=self.run)
                return lifecycle.close_namespace()
            finally:
                record.close()
        with ThreadPoolExecutor(2) as workers:
            writing = workers.submit(writer)
            self.assertTrue(entered.wait(2))
            closed = workers.submit(close)
            self.assertTrue(closing.wait(2))
            # The lifecycle constructor itself uses the same owning lock.
            self.assertFalse(closed.done())
            release.set()
            writing.result(timeout=3)
            self.assertEqual(closed.result(timeout=3).state, NamespaceState.CLOSED)
        with self.assertRaises(ProviderDenied):
            with self.records.transaction():
                pass
        worker = CurrentPolicyRecords(connect, owner=self.owner, run=self.run, capacity=128,
            database_identity=self.identity, store=self.store, runtime_role=self.role, admission_store=self.anchor)
        self.addCleanup(worker.close)
        with self.assertRaises(ProviderDenied):
            with worker.transaction():
                pass


from . import test_reviewer_postgresql as _reviewer_cases
from .reviewer_database import reviewer_namespace
from .reviewer_transport import _digest


class ReviewerNamespaceLifecycleTests(_reviewer_cases.ReviewerPostgreSQLFixture, SimpleTestCase):
    """Current reviewer lifecycle behavior with a separate test-free fixture."""
    def lifecycle(self, *, provenance="scripted", config=None):
        # Existing component tests use arbitrary namespace ids. A real
        # allocation uses the deterministic identity and retains exact binding.
        # docs/editions.md: the open checks run on a scripted reviewer; ``config`` replaces its execution config.
        from scripts.reviewer_execution_provenance import execution_provenance
        from scripts.published_reviewer_fixture import reviewer_profile
        minimal=dict(config) if config is not None else dict(review_model=None,review_token_budget=self.budget)
        if provenance=='unprojected':
            # A review model whose launcher names no model audit target.
            from .review_model import launcher_review_model
            from .test_review_model import published
            minimal['review_model']=launcher_review_model(published(),socket='/fixture/custody.sock',uid=0)
        minimal|=dict(binding=self.binding,review_token_budget=self.budget)
        self.profile=reviewer_profile(minimal)
        with patch('workspaces.edition.declared_edition',return_value='open') if provenance=='unprojected' else nullcontext():
            proof=execution_provenance(minimal) if provenance else None
        self.store=reviewer_namespace(self.anchor,_digest(dict(binding=self.binding,profile=self.profile)))
        self.operator.execute('INSERT INTO reviewer_execution.account(store,identity,initial_budget,available,capacity,performance_enabled,lifecycle_binding,execution_provenance) '
            'VALUES(%s,%s,%s,%s,%s,%s,%s,%s)', (self.store, _digest(dict(binding=self.binding,profile=self.profile)),
            self.budget, self.budget, self.capacity, self.performance_enabled, encoded(self.binding),encoded(proof) if proof else None))
        records = self.records()
        self.addCleanup(records.close)
        return records, records.lifecycle(binding=self.binding)

    def test_missing_provenance_remains_blocked_and_cannot_be_backfilled(self):
        import psycopg
        records,lifecycle=self.lifecycle(provenance=None)
        self.assertIn(Block.AUDIT,lifecycle.status().blockers)
        with self.assertRaises(ProviderDenied):lifecycle.close_namespace()
        with self.assertRaises(psycopg.Error):
            self.operator.execute("UPDATE reviewer_execution.account SET execution_provenance='{}' WHERE store=%s",(self.store,))

    def test_new_scripted_positive_reservation_retires_without_a_provider_projection(self):
        for provenance in ('scripted','unprojected'):
            with self.subTest(provenance=provenance):
                if provenance!='scripted':
                    self.setUp()
                self.retires_without_projection(provenance)

    def retires_without_projection(self,provenance):
        records,lifecycle=self.lifecycle(provenance=provenance)
        from scripts.published_reviewer_fixture import scripted_review
        from .reviewer_execution import ReviewerExecutionLedger,GovernedReviewerEvaluator
        ledger=ReviewerExecutionLedger.from_records(records,binding=self.binding,profile=self.profile)
        result=GovernedReviewerEvaluator(ledger,transport=scripted_review,authorize=lambda request:True).evaluate_request(self.request)
        self.assertEqual(result['decision'],'pass')
        reserved,acknowledgement=self.operator.execute('SELECT reserved,audit_acknowledgement FROM reviewer_execution.reviews WHERE store=%s',(self.store,)).fetchone()
        self.assertGreater(reserved,0)
        self.assertIsNone(acknowledgement)
        with patch('workspaces.namespace_retirement.timestamp',return_value=1000.):lifecycle.close_namespace()
        with patch('workspaces.namespace_retirement.timestamp',return_value=87401.):
            self.assertTrue(lifecycle.cleanup(Authority(),page=1,limit=1).retired)
        self.assertEqual(self.operator.execute('SELECT count(*) FROM reviewer_execution.account WHERE store=%s',(self.store,)).fetchone()[0],1)
        with self.assertRaises(ProviderDenied):
            with records.transaction():pass

    def test_runtime_delete_of_reviewer_evidence_requires_prepared_phase(self):
        import psycopg
        records,lifecycle=self.lifecycle(provenance='scripted')
        self.operator.execute("INSERT INTO reviewer_execution.reviews(store,nonce,digest,state,reserved,charged,terminal) VALUES(%s,%s,%s,'completed',10,0,1)",(self.store,str(uuid4()),'a'*64))
        for closed in (False,True):
            if closed:lifecycle.close_namespace()
            with self.assertRaises(psycopg.errors.CheckViolation):
                with self.connect() as db:
                    db.execute('DELETE FROM reviewer_execution.reviews WHERE store=%s',(self.store,))

    def test_native_reviewer_account_binding_remains_immutable(self):
        import psycopg
        records, lifecycle = self.lifecycle()
        for field, value in (('store',str(uuid4())),('identity','b'*64),('initial_budget',self.budget+1),
                              ('capacity',self.capacity+1),('performance_enabled',not self.performance_enabled),('lifecycle_binding','foreign'),('execution_provenance',None)):
            with self.subTest(field=field), self.assertRaises(psycopg.Error):
                self.operator.execute('UPDATE reviewer_execution.account SET '+field+'=%s WHERE store=%s', (value,self.store))
        self.assertEqual(lifecycle.status().state,NamespaceState.OPEN)

    def test_reviewer_unknown_and_foreign_reviewer_binding_refuse_retirement(self):
        records, lifecycle = self.lifecycle()
        foreign = deepcopy(self.binding)
        foreign['owner']['tenant'] = str(uuid4())
        with self.assertRaises(ProviderDenied):
            records.lifecycle(binding=foreign)
        self.operator.execute('INSERT INTO reviewer_execution.reviews(store,nonce,digest,state,reserved,charged,terminal) '
            'VALUES(%s,%s,%s,\'unknown\',10,10,0)', (self.store,str(uuid4()),'a'*64))
        self.assertIn(Block.UNRESOLVED, lifecycle.status().blockers)
        with self.assertRaises(ProviderDenied):
            lifecycle.close_namespace()
