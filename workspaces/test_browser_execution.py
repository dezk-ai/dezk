"""Current generated browser evidence, exact audit and closed namespace tests."""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from .browser_execution_contract import BrowserNamespace
from .browser_execution_records import BrowserExecutionRecords, BrowserReviewRecords, BrowserPolicyRecords
from testing.browser_execution_test_support import NativeBrowserFixture
from .browser_review import BrowserReviewStore
from .firecracker import ProviderDenied
from .policy_decision import PolicyDecisionStore
from .retention import RETENTION_SECONDS
from control_plane import dezk_env


class RetentionAuthority:
    def __init__(self):
        self.events = {}
        self.held = False
        self.lost_finish = False

    @contextmanager
    def maintenance(self, scope):
        if self.held:
            raise ProviderDenied('Held namespace')
        yield

    def reserve(self, scope, request, page, limit):
        self.events.setdefault(request, 'reserved')

    def finish(self, scope, request, page, limit, result):
        self.events[request] = 'succeeded'
        if self.lost_finish:
            raise ProviderDenied('Lost finish reply')


class BrowserBehavior:
    def setUp(self):
        from .test_browser_tools import BrowserToolTests
        BrowserToolTests.setUp(self)
        backend = self.make_backend()
        self.binding = BrowserNamespace(self.owner,self.run,3,self.review_store.statement)
        self.evidence = BrowserExecutionRecords(backend,self.binding)
        self.evidence.enroll()
        self.addCleanup(self.evidence.close)
        self.review_store = BrowserReviewStore(BrowserReviewRecords(self.evidence),self.binding.statement)
        self.policy_store = PolicyDecisionStore.from_records(BrowserPolicyRecords(self.evidence),capacity=128)
        self.console.review_store, self.console.policy_store = self.review_store, self.policy_store
        self.console.evidence = self.evidence

    def record(self, request):
        self.audit.append(deepcopy(request))
        return request['event'] if request['action'] == 'reserve' else True

    def relay(self, request):
        self.forwarded.append(deepcopy(request))
        return deepcopy(self.replies[request['action']])

    def call(self, name, **arguments):
        return dict(id=str(uuid4()),name=name,arguments=arguments)

    def execute(self, call, grant=None):
        return json.loads(self.executor.execute(grant or self.grant, {'request':str(uuid4())},call))

    def old_behavior(self, name):
        from .test_browser_tools import BrowserToolTests
        getattr(BrowserToolTests,name)(self)

    def test_each_tool_retains_exact_review_policy_and_audit(self):
        self.old_behavior('test_each_tool_is_one_reviewed_decided_audited_relay_command')

    def test_exact_replay_does_not_repeat_relay(self):
        self.old_behavior('test_replay_returns_retained_result_without_a_second_relay_command')

    def test_owner_run_generation_refusal_precedes_relay(self):
        self.old_behavior('test_binding_owner_generation_run_and_window_deny_before_relay')

    def test_interrupted_relay_remains_unknown(self):
        def lost(request):
            self.forwarded.append(deepcopy(request))
            raise ProviderDenied('Guest relay unavailable.')
        self.console.relay = lost
        call = self.call('browser.navigate',url='https://allowed.test/')
        first = self.execute(call)
        request = self.audit[0]['event']
        with self.evidence.operation():
            self.assertEqual(self.evidence._review(request)['state'],'unknown')
        self.assertEqual(self.execute(call),first)
        self.assertEqual(len(self.forwarded),1)
        self.assertEqual(self.policy_store.inspect(request)['outcome']['state'],'unknown')
        self.assertEqual([entry['outcome'] for entry in self.audit if entry['action']=='finish'],['unknown'])
        self.evidence.close_namespace()
        self.assertIn('unresolved',self.evidence.status()['blockers'])

    def test_current_policy_recheck_precedes_relay(self):
        self.old_behavior('test_dispatch_change_during_review_denies_before_relay')

    def test_lost_annotation_preserves_unknown_stage(self):
        self.old_behavior('test_lost_guest_completion_annotation_identifies_the_uncertain_stage')

    def test_actual_annotated_audit_replays_only_from_exact_acknowledgement(self):
        from testing.audit_sink_test_support import MemoryAudit
        audit = MemoryAudit(os.geteuid())
        calls = []
        def authenticated(request):
            calls.append(deepcopy(request))
            return audit.handle(request,os.geteuid())
        self.console.audit = authenticated
        call = self.call('browser.navigate',url='https://allowed.test/')
        first = self.execute(call)
        self.assertEqual(len(self.forwarded),1)
        self.assertEqual([v['action'] for v in calls],['reserve','annotate','finish'])
        self.assertEqual(self.execute(call),first)
        self.assertEqual(len(self.forwarded),1)
        self.assertEqual([v['action'] for v in calls],['reserve','annotate','finish'])
        self.evidence.close_namespace()
        self.assertEqual(self.evidence.status()['blockers'],[])

    def test_actual_lost_finish_reply_does_not_infer_acknowledgement_on_replay(self):
        from testing.audit_sink_test_support import MemoryAudit
        audit = MemoryAudit(os.geteuid())
        def lost_reply(request):
            accepted = audit.handle(request,os.geteuid())
            return None if request['action']=='finish' else accepted
        self.console.audit = lost_reply
        call = self.call('browser.navigate',url='https://allowed.test/')
        self.execute(call)
        with self.assertRaisesRegex(ProviderDenied,'Conflicting audit reservation'):
            self.execute(call)
        self.assertEqual(len(self.forwarded),1)
        self.evidence.close_namespace()
        self.assertIn('audit',self.evidence.status()['blockers'])

    def test_uncertain_source_finish_does_not_retry_or_replace_original_failure(self):
        original = RuntimeError('Synthetic lost local commit acknowledgement')
        finish = self.review_store.finish
        def committed_then_lost(*arguments):
            finish(*arguments)
            raise original
        call = self.call('browser.navigate',url='https://allowed.test/')
        with patch.object(self.review_store,'finish',side_effect=committed_then_lost) as observed:
            with self.assertRaises(RuntimeError) as caught:
                self.execute(call)
        self.assertIs(caught.exception,original)
        self.assertEqual(observed.call_count,1)
        self.assertEqual(len(self.forwarded),1)
        request = next(v['event'] for v in self.audit if v['action']=='reserve')
        with self.evidence.operation():
            self.assertEqual(self.evidence._review(request)['state'],'created')
            self.assertIsNotNone(self.evidence._review(request)['audit_acknowledgement'])
        self.assertEqual([v['outcome'] for v in self.audit if v['action']=='finish'],['created'])
        self.execute(call)
        self.assertEqual(len(self.forwarded),1)
        self.evidence.close_namespace()
        self.assertEqual(self.evidence.status()['blockers'],[])

    def test_local_acknowledgement_failure_preserves_completed_result(self):
        with patch.object(self.evidence,'acknowledge',side_effect=ProviderDenied('Synthetic local bookkeeping failure')):
            result=self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        from .browser_console import NAVIGATED
        self.assertEqual(result,NAVIGATED)
        request=next(v['event'] for v in self.audit if v['action']=='reserve')
        self.assertEqual(self.policy_store.inspect(request)['outcome']['state'],'confirmed')
        self.assertEqual([v['outcome'] for v in self.audit if v['action']=='finish'],['created'])
        with self.evidence.operation():self.assertIsNone(self.evidence._review(request)['audit_acknowledgement'])
        self.assertEqual(len(self.forwarded),1)

    def test_acknowledgement_reread_failure_still_finishes_known_audit_outcome(self):
        original=RuntimeError('Synthetic source evidence reread failure')
        checked=self.evidence.acknowledged
        def unavailable(request,**options):
            if 'outcome' in options:raise original
            return checked(request,**options)
        with patch.object(self.evidence,'acknowledged',side_effect=unavailable):
            with self.assertRaises(RuntimeError) as caught:self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        self.assertIs(caught.exception,original)
        self.assertEqual([v['outcome'] for v in self.audit if v['action']=='finish'],['created'])
        request=next(v['event'] for v in self.audit if v['action']=='reserve')
        with self.evidence.operation():self.assertIsNone(self.evidence._review(request)['audit_acknowledgement'])
        self.assertEqual(len(self.forwarded),1)

    def test_source_failure_before_commit_preserves_known_independent_outcome(self):
        from testing.audit_sink_test_support import MemoryAudit
        audit = MemoryAudit(os.geteuid())
        self.console.audit = lambda request:audit.handle(request,os.geteuid())
        original = ProviderDenied('Synthetic source write refusal before commit')
        call = self.call('browser.navigate',url='https://allowed.test/')
        with patch.object(self.review_store,'finish',side_effect=original) as observed:
            with self.assertRaises(ProviderDenied) as caught:
                self.execute(call)
        self.assertIs(caught.exception,original)
        self.assertEqual(observed.call_count,1)
        request = self.executor.request_id(call['id'])
        self.assertEqual(audit.records.event(request)[1],'created')
        self.assertEqual(self.policy_store.inspect(request)['outcome']['state'],'confirmed')
        with self.evidence.operation():
            row = self.evidence._review(request)
            self.assertEqual(row['state'],'attempted')
            self.assertIsNone(row['audit_acknowledgement'])
        self.evidence.close_namespace()
        self.assertIn('unresolved',self.evidence.status()['blockers'])
        self.assertEqual(len(self.forwarded),1)

    def test_source_reread_failure_cannot_downgrade_known_created_audit(self):
        from testing.audit_sink_test_support import MemoryAudit
        audit = MemoryAudit(os.geteuid())
        self.console.audit = lambda request:audit.handle(request,os.geteuid())
        original = RuntimeError('Synthetic lost source commit reply')
        finish,inspect = self.review_store.finish,self.review_store.inspect
        committed = [False]
        def committed_then_lost(*arguments):
            finish(*arguments)
            committed[0] = True
            raise original
        def unavailable_read(*arguments):
            if committed[0]:
                raise ProviderDenied('Synthetic source reread unavailable')
            return inspect(*arguments)
        call = self.call('browser.navigate',url='https://allowed.test/')
        with patch.object(self.review_store,'finish',side_effect=committed_then_lost) as observed,patch.object(self.review_store,'inspect',side_effect=unavailable_read):
            with self.assertRaises(RuntimeError) as caught:
                self.execute(call)
        self.assertIs(caught.exception,original)
        self.assertEqual(observed.call_count,1)
        request = self.executor.request_id(call['id'])
        self.assertEqual(audit.records.event(request)[1],'created')
        with self.evidence.operation():
            self.assertIsNone(self.evidence._review(request)['audit_acknowledgement'])
        self.evidence.close_namespace()
        self.assertIn('audit',self.evidence.status()['blockers'])
        self.assertEqual(len(self.forwarded),1)

    def test_matching_audit_true_persists_full_acknowledgement(self):
        self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        request = next(v['event'] for v in self.audit if v['action']=='reserve')
        with self.evidence.operation():
            row = self.evidence._review(request)
            ack = json.loads(row['audit_acknowledgement'])
            self.assertEqual(ack['request'],request)
            self.assertEqual(ack['owner'],self.owner)
            self.assertEqual(ack['run'],self.run)
            self.assertEqual(ack['generation'],3)
            self.assertEqual(ack['binding'],row['binding_digest'])
            self.assertEqual(ack['outcome'],'created')
        self.evidence.close_namespace()
        self.assertEqual(self.evidence.status()['blockers'],[])

    def test_lost_audit_finish_reply_preserves_source_and_blocks_cleanup(self):
        def lost(request):
            result = self.record(request)
            return None if request['action']=='finish' else result
        self.console.audit = lost
        self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        self.evidence.close_namespace()
        self.assertIn('audit',self.evidence.status()['blockers'])

    def test_lost_reserve_reply_is_prepared_and_cannot_be_abandoned(self):
        def lost(request):
            self.record(request)
            raise ProviderDenied('Lost reservation reply')
        self.console.audit = lost
        with self.assertRaisesRegex(ProviderDenied,'Lost reservation reply'):
            self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        self.assertEqual(self.forwarded,[])
        self.evidence.close_namespace()
        self.assertIn('unresolved',self.evidence.status()['blockers'])
        with self.evidence.operation():
            request = self.audit[0]['event']
            self.assertIsNotNone(self.evidence._review(request)['audit_prepared'])

    def test_closed_unattempted_policy_is_abandoned_without_audit(self):
        self.policy['policy_effect'] = 'deny'
        with self.assertRaises(ProviderDenied):
            self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        self.assertEqual(self.forwarded,[])
        self.assertEqual(self.audit,[])
        self.evidence.close_namespace()
        self.assertEqual(self.evidence.status()['blockers'],[])

    def test_close_refuses_writes_and_reenrollment(self):
        self.evidence.close_namespace()
        with self.assertRaises(ProviderDenied):
            self.evidence.enroll()
        with self.assertRaises(ProviderDenied):
            with self.evidence.operation(write=True):
                self.fail('Closed namespace admitted a write')

    def test_scope_conflicts_refuse_even_when_namespace_id_is_supplied(self):
        for changed in (dict(owner=self.owner|dict(tenant=str(uuid4()))),dict(run=str(uuid4())),dict(generation=4)):
            binding = BrowserNamespace(**(dict(owner=self.owner,run=self.run,generation=3,statement=self.binding.statement)|changed))
            impostor = BrowserExecutionRecords(self.make_backend(),binding)
            if impostor.backend is not self.evidence.backend:
                self.addCleanup(impostor.close)
            impostor.namespace = self.evidence.namespace
            with self.assertRaises(ProviderDenied):
                with impostor.operation():
                    self.fail('Conflicting scope admitted')

    def test_distinct_fixed_capacities_and_full_evidence(self):
        self.assertEqual(self.policy_store.capacity,128)
        self.assertEqual(self.review_store.capacity,4096)
        self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        request = self.audit[0]['event']
        with self.evidence.operation():
            row = self.evidence._review(request)
            self.assertEqual(json.loads(row['proposal'])['authority']['owner'],self.owner)
            self.assertIsInstance(json.loads(row['result']),dict)
            self.assertEqual(json.loads(row['response']),{})

    def test_status_query_count_does_not_grow_per_review(self):
        counts = []
        for size in (1,4):
            while len(self.forwarded)<size:
                self.execute(self.call('browser.navigate',url='https://allowed.test/'))
            with patch.object(self.evidence,'_execute',wraps=self.evidence._execute) as queries:
                self.assertEqual(self.evidence.status()['blockers'],['live'])
            counts.append(queries.call_count)
        self.assertEqual(counts[0],counts[1])
        self.assertLessEqual(counts[1],8)
        self.evidence.close_namespace()
        self.assertEqual(self.evidence.status()['blockers'],[])

    def test_retained_policy_outcome_mismatch_blocks_status_and_cleanup(self):
        from .browser_execution_records import encoded
        from .policy_decision import compile_terminal_outcome
        with patch('time.time',return_value=time.time()-RETENTION_SECONDS-10):
            self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        request = next(v['event'] for v in self.audit if v['action']=='reserve')
        conflicting = compile_terminal_outcome(state='denied',result=None,
            evidence=dict(reason='Synthetic contradictory terminal policy'))
        with self.policy_store.transaction():
            self.policy_store.records.policy_outcome((encoded(conflicting),request))
        clock=self.expired_close()
        clock.__enter__()
        self.addCleanup(clock.__exit__,None,None,None)
        self.assertIn('audit',self.evidence.status()['blockers'])
        authority = RetentionAuthority()
        with self.assertRaises(ProviderDenied):
            self.evidence.cleanup(authority,page=1,limit=1)
        self.assertEqual(authority.events,{})
        with self.evidence.operation():
            self.assertIsNotNone(self.evidence._review(request))
            self.assertEqual(json.loads(self.evidence._policy(request)['outcome'])['state'],'denied')

    @contextmanager
    def expired_close(self):
        self.evidence.close_namespace()
        # An explicit operator fixture clock advances the already-closed
        # namespace for retention qualification; runtime cannot rewrite closure.
        with patch.object(self.evidence.backend,'current_time',side_effect=lambda:float(self.evidence.backend._execute('SELECT EXTRACT(EPOCH FROM clock_timestamp())').fetchone()[0])+RETENTION_SECONDS+10):
            yield

    def test_bounded_cleanup_repeats_exact_page_after_lost_finish(self):
        for _ in range(3):
            self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        authority = RetentionAuthority()
        clock=self.expired_close()
        clock.__enter__()
        self.addCleanup(clock.__exit__,None,None,None)
        authority.held = True
        with self.assertRaises(ProviderDenied):
            self.evidence.cleanup(authority,page=1,limit=2)
        authority.held = False
        authority.lost_finish = True
        with self.assertRaises(ProviderDenied):
            self.evidence.cleanup(authority,page=1,limit=2)
        self.assertEqual(self.evidence.receipt(1)['result']['removed'],2)
        self.assertFalse(self.evidence.receipt(1)['acknowledged'])
        import psycopg
        with self.assertRaises((psycopg.errors.CheckViolation,ProviderDenied)):
            with self.evidence.operation(write=True,lifecycle=True):
                self.evidence._execute('DELETE FROM browser_execution.reviews WHERE namespace=%s',(self.evidence.namespace,))
        with self.evidence.operation():
            requests = self.evidence._execute('SELECT request FROM browser_execution.reviews WHERE namespace=%s ORDER BY request',(self.evidence.namespace,)).fetchall()
            deleted_policies = [request for (request,) in requests if self.evidence._policy(request) is None]
            self.assertEqual(len(requests),3)
            self.assertEqual(len(deleted_policies),2)
            for request in deleted_policies:
                self.assertTrue(self.evidence.acknowledged(request))
        self.assertEqual(self.evidence.status()['blockers'],[])
        authority.lost_finish = False
        first = self.evidence.cleanup(authority,page=1,limit=2)
        self.assertEqual(first.removed,2)
        self.assertEqual(self.evidence.cleanup(authority,page=1,limit=2),first)
        with self.assertRaises(ProviderDenied):
            self.evidence.cleanup(authority,page=1,limit=1)
        second = self.evidence.cleanup(authority,page=2,limit=2)
        third = self.evidence.cleanup(authority,page=3,limit=2)
        self.assertEqual(first.removed+second.removed+third.removed,6)
        self.assertTrue(third.retired)
        self.assertEqual(self.evidence.cleanup(authority,page=4,limit=2).removed,0)
        self.assertEqual(len(authority.events),3)
        self.assertEqual(self.evidence.status()['state'],'retired')
        with self.evidence.operation():
            self.assertEqual(self.evidence._execute('SELECT count(*) FROM browser_execution.namespaces WHERE namespace=%s',(self.evidence.namespace,)).fetchone()[0],1)

    def test_direct_evidence_delete_requires_a_prepared_cleanup_phase(self):
        import psycopg
        self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        for closed in (False,True):
            if closed:self.evidence.close_namespace()
            for table in ('reviews','policy_decisions'):
                with self.subTest(closed=closed,table=table),self.assertRaises((psycopg.errors.CheckViolation,ProviderDenied)):
                    with self.evidence.operation(write=True,lifecycle=True):
                        self.evidence._execute('DELETE FROM browser_execution.'+table+' WHERE namespace=%s',(self.evidence.namespace,))

    def test_old_evidence_does_not_expire_a_newly_closed_namespace(self):
        original=self.evidence.backend.current_time
        with patch.object(self.evidence.backend,'current_time',side_effect=lambda:original()-RETENTION_SECONDS-10):
            self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        self.evidence.close_namespace()
        with self.assertRaises(ProviderDenied):
            self.evidence.cleanup(RetentionAuthority(),page=1,limit=1)

    def test_unresolved_and_recent_rows_refuse_cleanup(self):
        self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        self.evidence.close_namespace()
        with self.assertRaises(ProviderDenied):
            self.evidence.cleanup(RetentionAuthority(),page=1,limit=1)
        with self.assertRaises(ProviderDenied):
            self.evidence.cleanup(RetentionAuthority(),page=1,limit=129)

    def test_unprepared_review_is_explicitly_abandoned_after_confirmed_close(self):
        # Fail before the prepare operation. Existing denial behavior remains
        # an exception and no relay/audit call is made.
        with patch.object(self.console,'_reserve_command_audit',side_effect=ProviderDenied('Before audit')):
            with self.assertRaisesRegex(ProviderDenied,'Before audit'):
                self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        self.assertEqual(self.forwarded,[])
        self.assertEqual(self.audit,[])
        self.evidence.close_namespace()
        self.assertEqual(self.evidence.status()['blockers'],[])
        with self.evidence.operation():
            states = self.evidence._execute('SELECT state,audit_prepared FROM browser_execution.reviews WHERE namespace=%s',(self.evidence.namespace,)).fetchall()
            self.assertEqual(states,[('abandoned',None)])

    def test_invalid_acknowledgement_cannot_enable_retirement(self):
        self.console.audit = lambda request: request['event'] if request['action']=='reserve' else None
        self.execute(self.call('browser.navigate',url='https://allowed.test/'))
        with self.evidence.operation(write=True,lifecycle=True):
            self.evidence._execute("UPDATE browser_execution.reviews SET audit_acknowledgement='{}' WHERE namespace=%s",(self.evidence.namespace,))
        self.evidence.close_namespace()
        self.assertIn('audit',self.evidence.status()['blockers'])

    def test_binding_and_floor_guards_survive_generated_schema(self):
        def forbidden(query,values=()):
            import psycopg
            with self.fixture.admin() as db:
                with self.assertRaises(psycopg.Error):
                    db.execute(query,values)
        forbidden('UPDATE browser_execution.namespaces SET run=%s WHERE namespace=%s',(str(uuid4()),self.evidence.namespace))
        forbidden('UPDATE browser_execution.configuration SET epoch=epoch+1')
        self.evidence.close_namespace()
        forbidden('UPDATE browser_execution.namespaces SET closed_at=NULL WHERE namespace=%s',(self.evidence.namespace,))
        forbidden('UPDATE browser_execution.namespaces SET cleanup_page=-1 WHERE namespace=%s',(self.evidence.namespace,))


@unittest.skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql'
    and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'),'Requires private verified-TLS PostgreSQL.')
class CurrentPostgreSQLBrowserTests(BrowserBehavior,unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.fixture = NativeBrowserFixture(settings.DATABASES['default'],dezk_env.require('DEZK_TEST_POSTGRESQL_CA'))
        try:
            cls.fixture.setup()
        except BaseException:
            cls.fixture.close()
            raise
        cls.addClassCleanup(cls.fixture.close)

    def make_backend(self):
        return self.fixture.backend()

    def test_catalog_fingerprint_and_runtime_role_are_pinned(self):
        from .browser_execution_schema_generated import CATALOG_FINGERPRINT
        self.assertEqual(self.fixture.fingerprint(),CATALOG_FINGERPRINT)
        import psycopg
        with self.fixture.connect() as db:
            for query in ('SELECT * FROM browser_execution.django_migrations',
                          'CREATE TABLE browser_execution.denied(value int)',
                          "UPDATE browser_execution.configuration SET epoch=epoch+1"):
                with self.assertRaises(psycopg.Error):
                    db.execute(query)
        from .browser_execution_records import (
            BrowserPolicyRecords,
            BrowserReviewRecords,
            PostgreSQLBrowserBackend,
            UnifiedBrowserBackend,
            _browser_execution_is_unified,
        )
        from .browser_execution_schema import SCHEMA_POLICY
        from .browser_execution_database import BrowserConnectionFactory, BrowserDatabaseProfile
        from .runtime_postgresql_schema import forget_verified_schemas, unified_rls_policies
        from scripts.current_leaf_database_launcher import LeafLauncher
        from testing.postgresql_test_support import create_database
        from testing.unified_node_schema_test_support import browser_execution_ddl
        import hashlib

        with self.assertRaises(ProviderDenied):
            PostgreSQLBrowserBackend(self.fixture.connect,database_identity=self.fixture.identity,
                store=self.fixture.store,runtime_role='foreign_role',epoch=1)

        # Unified node.browser_execution_* schema detection, store RLS isolation, and fail-closed verification.
        self.assertFalse(_browser_execution_is_unified(self.fixture.connect))
        u_db = 'u_brw_' + uuid4().hex
        u_role_1 = 'u_brw_' + uuid4().hex[:16]
        u_role_2 = 'u_brw_' + uuid4().hex[:16]
        u_store_1 = str(uuid4())
        u_store_2 = str(uuid4())
        with self.fixture.admin() as admin_db:
            admin_db.execute(create_database(u_db))
            for role in (u_role_1, u_role_2):
                admin_db.execute(
                    psycopg.sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION').format(
                        psycopg.sql.Identifier(role), psycopg.sql.Literal(self.fixture.password),
                    )
                )

        def _cleanup_unified_browser():
            with self.fixture.admin() as cleanup_db:
                cleanup_db.execute(psycopg.sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(psycopg.sql.Identifier(u_db)))
                for role in (u_role_1, u_role_2):
                    cleanup_db.execute(psycopg.sql.SQL('DROP ROLE IF EXISTS {}').format(psycopg.sql.Identifier(role)))

        self.addCleanup(_cleanup_unified_browser)

        def _connect_unified(role):
            params = self.fixture.params | dict(user=role, password=self.fixture.password, dbname=u_db, autocommit=True, connect_timeout=5)
            return psycopg.connect(**params)

        with psycopg.connect(**(self.fixture.params | dict(user=settings.DATABASES['default']['USER'], password=settings.DATABASES['default']['PASSWORD'], dbname=u_db, autocommit=True))) as setup_db:
            setup_db.execute(psycopg.sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(psycopg.sql.Identifier(u_db)))
            setup_db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
            setup_db.execute('CREATE SCHEMA node')
            setup_db.execute('REVOKE ALL ON SCHEMA node FROM PUBLIC')
            for stmt in browser_execution_ddl():
                setup_db.execute(stmt)
            for table in ('configuration', 'namespaces', 'policy_decisions', 'reviews'):
                utbl = f'browser_execution_{table}'
                setup_db.execute(f'ALTER TABLE node.{utbl} ENABLE ROW LEVEL SECURITY')
                setup_db.execute(f'ALTER TABLE node.{utbl} FORCE ROW LEVEL SECURITY')
            for tbl, pname, _, _, _, using_expr, check_expr in unified_rls_policies(
                'browser_execution_configuration',
                ('browser_execution_namespaces', 'browser_execution_policy_decisions', 'browser_execution_reviews'),
            ):
                qual = using_expr.replace('FROM browser_execution_configuration ', 'FROM node.browser_execution_configuration ')
                chk = check_expr.replace('FROM browser_execution_configuration ', 'FROM node.browser_execution_configuration ')
                setup_db.execute(
                    f'CREATE POLICY {pname} ON node.{tbl} AS PERMISSIVE FOR ALL '
                    f'USING ({qual}) WITH CHECK ({chk})'
                )
            for role in (u_role_1, u_role_2):
                setup_db.execute(psycopg.sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(psycopg.sql.Identifier(u_db), psycopg.sql.Identifier(role)))
                setup_db.execute(psycopg.sql.SQL('GRANT USAGE ON SCHEMA node TO {}').format(psycopg.sql.Identifier(role)))
                setup_db.execute(psycopg.sql.SQL('GRANT EXECUTE ON FUNCTION node.browser_execution_store() TO {}').format(psycopg.sql.Identifier(role)))
                for table in ('configuration', 'namespaces', 'policy_decisions', 'reviews'):
                    utbl = f'browser_execution_{table}'
                    rights = sorted(SCHEMA_POLICY.table_privileges[table])
                    if rights:
                        setup_db.execute(psycopg.sql.SQL(f'GRANT {", ".join(rights)} ON node.{utbl} TO {{}}').format(psycopg.sql.Identifier(role)))
                    updates = sorted(SCHEMA_POLICY.updates[table])
                    if updates:
                        setup_db.execute(psycopg.sql.SQL(f'GRANT UPDATE ({", ".join(updates)}) ON node.{utbl} TO {{}}').format(psycopg.sql.Identifier(role)))
            for store_id, role in ((u_store_1, u_role_1), (u_store_2, u_role_2)):
                setup_db.execute(
                    'INSERT INTO node.browser_execution_configuration(database_identity, store, schema_version, epoch, runtime_role) '
                    'VALUES(%s,%s,1,1,%s)',
                    (self.fixture.identity, store_id, role),
                )

            u_conn_1 = lambda: _connect_unified(u_role_1)
            u_conn_2 = lambda: _connect_unified(u_role_2)
            self.assertTrue(_browser_execution_is_unified(u_conn_1))
            forget_verified_schemas()
            u_backend_1 = UnifiedBrowserBackend(u_conn_1, database_identity=self.fixture.identity, store=u_store_1, runtime_role=u_role_1, epoch=1)
            u_backend_2 = UnifiedBrowserBackend(u_conn_2, database_identity=self.fixture.identity, store=u_store_2, runtime_role=u_role_2, epoch=1)
            owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
            statement = dict(published=True, version=2, guidance='Unified browser review')
            binding_1 = BrowserNamespace(owner, str(uuid4()), 1, statement)
            binding_2 = BrowserNamespace(owner, str(uuid4()), 1, statement)
            u_rec_1 = BrowserExecutionRecords(u_backend_1, binding_1)
            u_rec_2 = BrowserExecutionRecords(u_backend_2, binding_2)
            try:
                u_rec_1.enroll()
                u_rec_2.enroll()
                policies_1 = BrowserPolicyRecords(u_rec_1)
                request_id = str(uuid4())
                policy_input = json.dumps(
                    dict(owner=owner, run=binding_1.run, generation=binding_1.generation, request=request_id),
                    sort_keys=True, separators=(',', ':'),
                )
                policies_1.policy_insert((request_id, policy_input, hashlib.sha256(policy_input.encode()).hexdigest(), time.time()))
                policies_1.policy_decide(('{"effect":"allow"}', 'a' * 64, request_id))
                policies_1.policy_finish(('{"state":"confirmed"}', request_id))
                self.assertEqual(policies_1.policy_row(request_id)['state'], 'finished')
                self.assertEqual(BrowserReviewRecords(u_rec_1).review_count(), 0)
                u_rec_1.close_namespace()
                self.assertEqual(u_rec_1.status()['state'], 'closed')
                with u_conn_1() as db1:
                    self.assertEqual(db1.execute('SELECT count(*) FROM node.browser_execution_configuration').fetchone()[0], 1)
                    self.assertEqual(db1.execute('SELECT count(*) FROM node.browser_execution_namespaces').fetchone()[0], 1)
                    self.assertEqual(db1.execute('SELECT count(*) FROM node.browser_execution_policy_decisions').fetchone()[0], 1)
                with u_conn_2() as db2:
                    self.assertEqual(db2.execute('SELECT count(*) FROM node.browser_execution_configuration').fetchone()[0], 1)
                    self.assertEqual(db2.execute('SELECT count(*) FROM node.browser_execution_namespaces').fetchone()[0], 1)
                    self.assertEqual(db2.execute('SELECT count(*) FROM node.browser_execution_policy_decisions').fetchone()[0], 0)
            finally:
                u_rec_1.close()
                u_rec_2.close()

            class _LocalBrowserFactory(BrowserConnectionFactory):
                def __init__(self, profile, connect):
                    self.profile = profile
                    self._connect = connect
                    self._unified = None
                    self._closed = False

                def __call__(self):
                    return self._connect()

                def transaction_connection(self):
                    return self._connect()

                def transaction_ended(self):
                    pass

                def release(self, connection):
                    connection.close()

            factory = _LocalBrowserFactory(
                BrowserDatabaseProfile(
                    database=u_db,
                    user=u_role_1,
                    password=self.fixture.password,
                    host=self.fixture.params['host'],
                    port=int(self.fixture.params['port']),
                    sslrootcert=str(self.fixture.ca or ''),
                    database_identity=self.fixture.identity,
                    store=u_store_1,
                    epoch=1,
                    budget_directory='/unused',
                    schema_version=1,
                ),
                u_conn_1,
            )
            forget_verified_schemas()
            opened = LeafLauncher.open_records(None, factory)
            self.assertIsInstance(opened, UnifiedBrowserBackend)
            opened.close()
            ns = factory.open_namespace(BrowserNamespace(owner, str(uuid4()), 1, statement), enroll=True)
            ns.close()

            setup_db.execute('CREATE POLICY evil_brw_allow ON node.browser_execution_reviews FOR SELECT USING (true)')
            forget_verified_schemas()
            with self.assertRaises(ProviderDenied):
                UnifiedBrowserBackend(u_conn_1, database_identity=self.fixture.identity, store=u_store_1, runtime_role=u_role_1, epoch=1)
            setup_db.execute('DROP POLICY evil_brw_allow ON node.browser_execution_reviews')
            setup_db.execute('ALTER TABLE node.browser_execution_reviews DROP CONSTRAINT node_browser_review_state')
            forget_verified_schemas()
            with self.assertRaises(ProviderDenied):
                UnifiedBrowserBackend(u_conn_1, database_identity=self.fixture.identity, store=u_store_1, runtime_role=u_role_1, epoch=1)
            setup_db.execute("ALTER TABLE node.browser_execution_reviews ADD CONSTRAINT node_browser_review_state CHECK (state IN ('reviewed', 'attempted', 'created', 'denied', 'unknown', 'abandoned'))")
            setup_db.execute('CREATE OR REPLACE FUNCTION node.browser_execution_store() RETURNS UUID LANGUAGE sql STABLE SET search_path = pg_catalog AS $$ SELECT NULL::uuid $$')
            forget_verified_schemas()
            with self.assertRaises(ProviderDenied):
                UnifiedBrowserBackend(u_conn_1, database_identity=self.fixture.identity, store=u_store_1, runtime_role=u_role_1, epoch=1)

    def test_review_replay_checks_its_binding_digest_and_proposal_shape(self):
        """The browser review store checked neither, where the automation store did."""
        import hashlib
        self.execute(self.call('browser.click',x=1,y=1))
        request = self.audit[0]['event']
        with self.evidence.operation():
            row = self.evidence._review(request)
        binding = row['binding_digest']
        self.assertEqual(self.review_store.inspect(request,binding)['binding_digest'],binding)
        for wrong in ('not-a-digest',binding.upper(),None):
            with self.assertRaisesRegex(ProviderDenied,'Browser review binding denied'):
                self.review_store.inspect(request,wrong)
        reshaped = dict(json.loads(row['proposal']),extra=True)
        encoded = json.dumps(reshaped,sort_keys=True,separators=(',',':'))
        # The schema refuses a proposal change; a superuser trigger bypass
        # stands in for storage corruption.
        with self.fixture.admin() as db:
            db.execute("SET session_replication_role='replica'")
            db.execute('UPDATE browser_execution.reviews SET proposal=%s,proposal_digest=%s WHERE namespace=%s AND request=%s',
                       (encoded,hashlib.sha256(encoded.encode()).hexdigest(),self.evidence.namespace,request))
        with self.assertRaisesRegex(ProviderDenied,'Browser action review evidence unavailable'):
            self.review_store.inspect(request,binding)

    def test_close_after_early_validation_refuses_the_waiting_writer(self):
        started, proceed = threading.Event(), threading.Event()
        scope = self.binding
        writer = BrowserExecutionRecords(self.fixture.backend(),scope)
        self.addCleanup(writer.close)
        original = writer._namespace
        def pause(*,lock=False):
            if lock:
                started.set()
                if not proceed.wait(10):
                    raise AssertionError('Writer interleaving timed out')
            return original(lock=lock)
        writer._namespace = pause
        outcomes = []
        def write():
            try:
                with writer.operation(write=True):
                    outcomes.append('admitted')
            except ProviderDenied:
                outcomes.append('closed')
        thread = threading.Thread(target=write)
        thread.start()
        try:
            self.assertTrue(started.wait(10))
            self.evidence.close_namespace()
        finally:
            proceed.set()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes,['closed'])
        # The hourly sweep's cursor passes a held namespace, so a namespace closed later still retires,
        # with one namespace in each sweep; when the hold goes, the held namespace retires on a later turn.
        from .browser_namespace_cleanup import BrowserNamespaceSweep
        from .browser_execution_records import PostgreSQLBrowserBackend
        from .run_namespace_cleanup import OnlineRetention
        later = BrowserExecutionRecords(self.fixture.backend(),BrowserNamespace(dict(self.owner,tenant=str(uuid4())),str(uuid4()),3,scope.statement))
        self.addCleanup(later.close)
        later.enroll()
        later.close_namespace()
        held, sweep, now = {scope.owner['tenant']}, BrowserNamespaceSweep(limit=1), time.time()+RETENTION_SECONDS+10
        aged = lambda backend: float(backend._execute('SELECT EXTRACT(EPOCH FROM clock_timestamp())').fetchone()[0])+RETENTION_SECONDS+10
        with patch.object(PostgreSQLBrowserBackend,'current_time',aged):
            with self.evidence.operation():
                waiting = self.evidence._execute('SELECT count(*) FROM browser_execution.namespaces WHERE retired_at IS NULL AND closed_at IS NOT NULL').fetchone()[0]
            for expected in (('closed','retired'),('retired','retired')):
                for _ in range(waiting+1):
                    sweep.run(self.fixture.backend,OnlineRetention(lambda tenant: tenant in held),now=now)
                self.assertEqual((self.evidence.status()['state'],later.status()['state']),expected)
                held.clear()
        # A refused open of one namespace in a short batch does not stop the batch: the next namespace retires.
        for _ in range(2):
            closing = BrowserExecutionRecords(self.fixture.backend(),BrowserNamespace(self.owner,str(uuid4()),3,scope.statement))
            self.addCleanup(closing.close)
            closing.enroll()
            closing.close_namespace()
        opened = []
        def refuse_first_row():
            opened.append(None)
            if len(opened)==2:
                raise ProviderDenied('Refused open')
            return self.fixture.backend()
        with patch.object(PostgreSQLBrowserBackend,'current_time',aged):
            BrowserNamespaceSweep().run(refuse_first_row,OnlineRetention(lambda tenant: False),now=time.time()+RETENTION_SECONDS+10)
            self.assertEqual(closing.status()['state'],'retired')

    def test_admitted_writer_drains_before_close(self):
        started, proceed, closed = threading.Event(), threading.Event(), threading.Event()
        writer = BrowserExecutionRecords(self.fixture.backend(),self.binding)
        closer = BrowserExecutionRecords(self.fixture.backend(),self.binding)
        self.addCleanup(writer.close)
        self.addCleanup(closer.close)
        failures = []
        def write():
            try:
                with writer.operation(write=True):
                    isolation = writer._execute('SHOW transaction_isolation').fetchone()[0]
                    if isolation != 'read committed':
                        raise AssertionError(isolation)
                    started.set()
                    if not proceed.wait(.5):
                        pass
            except BaseException as exc:
                failures.append(exc)
        def close():
            try:
                closer.close_namespace()
                closed.set()
            except BaseException as exc:
                failures.append(exc)
        thread = threading.Thread(target=write)
        thread.start()
        self.assertTrue(started.wait(10))
        closing = threading.Thread(target=close)
        closing.start()
        self.assertFalse(closed.wait(.05))
        proceed.set()
        thread.join(10)
        closing.join(10)
        self.assertEqual(failures,[])
        self.assertTrue(closed.is_set())


@unittest.skipUnless(os.geteuid()==0 and settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql'
    and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'),'Requires root and private loopback TLS PostgreSQL.')
class CurrentRootBrowserProfileTests(unittest.TestCase):
    def test_actual_browser_child_inherits_only_its_profile_and_confirmed_stop_closes_namespace(self):
        import hashlib
        from pathlib import Path
        import subprocess
        import sys
        from tempfile import TemporaryDirectory
        from .browser_tool_launcher import RunBrowserToolLauncher
        from .browser_execution_database import BrowserConnectionFactory
        fixture = NativeBrowserFixture(settings.DATABASES['default'],dezk_env.require('DEZK_TEST_POSTGRESQL_CA'))
        try:
            fixture.setup(seed=False)
            with TemporaryDirectory(prefix='browser-profile-') as temporary:
                root = Path(temporary)
                root.chmod(0o700)
                budget = root/(fixture.identity+'-'+fixture.store+'-1')
                budget.mkdir(mode=0o700)
                for number in ('0','1'):
                    (budget/number).touch(mode=0o600)
                ca = root/'ca.crt'
                ca.write_bytes(Path(fixture.ca).read_bytes())
                ca.chmod(0o644)
                profile = dict(schema=1,service='browser-execution',schema_version=1,database=fixture.database,
                    user=fixture.runtime,password=fixture.password,host=fixture.params['host'],port=int(fixture.params['port']),
                    sslrootcert=str(ca),database_identity=fixture.identity,store=fixture.store,epoch=1,budget_directory=str(budget))
                path = root/'profile.json'
                path.write_text(json.dumps(profile))
                path.chmod(0o600)
                attempt = root/'bootstrap-attempt'
                attempt.mkdir(mode=0o700)
                result = subprocess.run([sys.executable,'-m','schema_authority.bootstrap',
                    '--runtime-profile',str(path),'--service-uid','0','--operator','operator:browser-fixture','--attempt',str(attempt)],
                    cwd=Path(__file__).resolve().parents[1],env=os.environ|fixture.environment|dict(SCHEMA_DATABASE_CA=str(ca)),capture_output=True,text=True,timeout=30)
                self.assertEqual(result.returncode,0,result.stdout+result.stderr)
                self.assertEqual(json.loads((attempt/'outcome.json').read_text())['state'],'complete')
                descriptor = os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
                try:
                    capability = dict(profile_fd=descriptor,profile_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
                    with self.assertRaises(ProviderDenied):
                        BrowserConnectionFactory(capability|dict(profile_sha256='0'*64),expected_uid=0)
                    owner = {key:str(uuid4()) for key in ('tenant','subject','workspace')}
                    run = str(uuid4())
                    statement = dict(published=True,version=2,guidance='Synthetic browser review')
                    launcher = RunBrowserToolLauncher(root=root/'b',python=sys.executable,runtime=str(Path(__file__).resolve().parents[1]),
                        worker_uid=5101,worker_gid=5101,statement=statement,audit=dict(socket='/unused',uid=5102),
                        dispatch=dict(socket='/unused',binding={},server_uid=0),state=dict(owner=owner,generation=3),
                        guard_socket='/unused',vsock='/unused',hostname=dict(policies='/absent',bindings='/absent'),database=capability)
                    try:
                        # The real child opens its protected browser capability,
                        # then fails on deliberately absent hostname prerequisites.
                        result = launcher.bind(binding=dict(owner=owner,run=run,ceiling=['bot:dispatch']),window=str(uuid4()),
                            dispatch='synthetic',deadline=time.time()+60,reviewer=dict(socket='/unused',uid=0,binding=dict(owner=owner,run=run,generation=3)))
                        self.assertIsNone(result)
                        records = launcher.database_factory.open_namespace(BrowserNamespace(owner,run,3,statement))
                        try:
                            self.assertEqual(records.status()['state'],'closed')
                        finally:
                            records.close()
                        for failure_point in ('config','spawn','uncertain'):
                            failed_run = str(uuid4())
                            failure = RuntimeError('Synthetic uncertain launch') if failure_point=='uncertain' else OSError('Synthetic pre-start refusal')
                            target = patch('workspaces.browser_tool_launcher.json.dump',side_effect=failure) if failure_point=='config' else patch.object(launcher,'spawn',side_effect=failure)
                            with target, self.assertRaises(type(failure)) as caught:
                                launcher.bind(binding=dict(owner=owner,run=failed_run,ceiling=['bot:dispatch']),window=str(uuid4()),
                                    dispatch='synthetic',deadline=time.time()+60,reviewer=dict(socket='/unused',uid=0,binding=dict(owner=owner,run=failed_run,generation=3)))
                            self.assertIs(caught.exception,failure)
                            failed_records = launcher.database_factory.open_namespace(BrowserNamespace(owner,failed_run,3,statement))
                            try:
                                self.assertEqual(failed_records.status()['state'],'open' if failure_point=='uncertain' else 'closed')
                            finally:
                                failed_records.close()
                            self.assertEqual(launcher.runs,{})
                            self.assertEqual(launcher.namespaces,{})
                        # The hourly sweep retires the closed namespaces once their retention age has passed,
                        # and the open one (an uncertain launch) stays. Before that age nothing is retired.
                        from .browser_namespace_cleanup import BrowserNamespaceSweep
                        from .browser_execution_records import PostgreSQLBrowserBackend
                        self.assertEqual(BrowserNamespaceSweep().run_capability(capability,RetentionAuthority(),now=time.time()),0)
                        later = lambda backend: float(backend._execute('SELECT EXTRACT(EPOCH FROM clock_timestamp())').fetchone()[0])+RETENTION_SECONDS+10
                        with patch.object(PostgreSQLBrowserBackend,'current_time',later):
                            held = RetentionAuthority()
                            held.held = True
                            self.assertEqual(BrowserNamespaceSweep().run_capability(capability,held,now=time.time()+RETENTION_SECONDS+10),0)
                            self.assertEqual(BrowserNamespaceSweep().run_capability(capability,RetentionAuthority(),now=time.time()+RETENTION_SECONDS+10),3)
                        records = launcher.database_factory.open_namespace(BrowserNamespace(owner,run,3,statement))
                        try:
                            self.assertEqual(records.status()['state'],'retired')
                            with records.operation():
                                states = dict(records._execute('SELECT run,retired_at IS NOT NULL FROM browser_execution.namespaces').fetchall())
                            self.assertEqual(sorted(states.values()),[False,True,True,True])
                        finally:
                            records.close()
                        private = root/'b'/run/'private'
                        self.assertFalse((private/'reviews.sqlite3').exists())
                        self.assertFalse((private/'policy.sqlite3').exists())
                        # An omitted capability cannot restore historical files.
                        with self.assertRaises(ProviderDenied):
                            RunBrowserToolLauncher(root=root/'b',python=sys.executable,runtime='.',worker_uid=5101,worker_gid=5101,
                                statement=statement,audit={},dispatch={},state=dict(owner=owner,generation=3),guard_socket='/unused',vsock='/unused',hostname={})
                    finally:
                        launcher.close()
                finally:
                    os.close(descriptor)
        finally:
            fixture.close()
