"""Real PostgreSQL model replay, namespace and budget behavior."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from django.conf import settings

from .firecracker import ProviderDenied
from testing.postgresql_test_support import counted_connections
from .runtime_postgresql_profile import end_service_connection
from .model_broker import ModelLedger, context_preload_records, CONTEXT_PRELOAD_KIND
from testing.model_broker_v2_fixture import (ModelBrokerV2Fixture, MeasuredTransport, ToolProfile, BatchTransport,
                                             completed, text_event)
from . import test_model_broker_v2_rounds as rounds
from . import test_model_broker_v2_tools as tools
from . import test_model_broker_v2_policy as policy
from . import test_model_input_sources as sources
from control_plane import dezk_env


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql','Requires an isolated PostgreSQL test server.')
class ModelLedgerPostgreSQLTests(ModelBrokerV2Fixture):
    def test_runtime_transaction_arms_its_bound(self):
        from .test_runtime_postgresql_startup import assert_armed_runtime_bound
        records = self.backend()
        self.addCleanup(records.close)
        with records._session(readonly=True) as db:
            assert_armed_runtime_bound(self, db)

    async def test_source_acknowledgement_follows_the_exact_independent_finish(self):
        import json
        broker, transport = self.measured_broker()
        await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
        row = self.ledger.records.round((self.owner['subject'], self.grant['message'], 1))
        acknowledgement = self.operator.execute('SELECT audit_acknowledgement FROM model_ledger.rounds '
            'WHERE store=%s AND audit_event=%s', (self.store, row['audit_event'])).fetchone()[0]
        frame = json.loads(acknowledgement)
        self.assertEqual((frame['event'], frame['outcome'], frame['usage']),
                         (row['audit_event'], 'completed', {'input_tokens':8,'output_tokens':3}))
        self.assertEqual(len(transport.calls), 1)

    async def test_lost_independent_finish_reply_keeps_source_unacknowledged(self):
        real_audit = self.audit
        def lost(frame):
            result = real_audit(frame)
            if frame['action'] == 'finish':
                raise OSError('Synthetic lost independent finish reply.')
            return result
        broker, _ = self.measured_broker(audit=lost)
        with self.assertRaisesRegex(OSError, 'lost independent finish'):
            await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
        self.assertEqual(self.operator.execute('SELECT state,audit_acknowledgement FROM model_ledger.rounds '
            'WHERE store=%s', (self.store,)).fetchone(), ('completed', None))


    def setUp(self):
        super().setUp()
        self.ledger.close()
        self.store=self.namespace(self.owner['tenant'])
        self.ledger=ModelLedger.from_records(self.backend(),self.owner['tenant'],attempt_limit=10)
        self.addCleanup(self.ledger.close)
        self.fix_audit_clock(1000.)
        # 8 browser slots show the same PostgreSQL accounting as 32 at a quarter of the rounds.
        self.enterContext(patch('workspaces.model_ledger.BROWSER_CALL_LIMIT',8))
        self.clock=[10.]
        self.profile=ToolProfile()
        deployment=self.performance_deployment()
        if deployment is not None:
            self.profile.performance_deployment=deployment

    def performance_deployment(self):
        """Note: the model deployment of the profile; the open edition captures no model calls (docs/editions.md), and a
        test that reruns these tests gives its own."""
        return None

    assert_bridge_names_preserved=tools.ModelBrokerV2ToolsTests.assert_bridge_names_preserved
    check_guest_called_wrapper=tools.ModelBrokerV2ToolsTests.check_guest_called_wrapper
    def measured_broker(self, transport=None, **changes):
        transport = MeasuredTransport(self.clock) if transport is None else transport
        return self.broker(transport, profile=self.profile, monotonic=lambda: self.clock[0], **changes), transport

    test_later_round_reloads_context_after_tool_results=rounds.ModelBrokerV2RoundsTests.test_later_round_reloads_context_after_tool_results
    test_tool_search_wrapper_resolves_to_reviewed_guest_called_host_tool=tools.ModelBrokerV2ToolsTests.test_tool_search_wrapper_resolves_to_reviewed_guest_called_host_tool
    test_press_and_scroll_share_the_browser_call_limit_and_carry_sources=tools.ModelBrokerV2ToolsTests.test_press_and_scroll_share_the_browser_call_limit_and_carry_sources
    test_crash_after_policy_decision_reuses_exact_retained_allow=policy.ModelBrokerV2PolicyTests.test_crash_after_policy_decision_reuses_exact_retained_allow


    def reopen_ledger(self):
        return ModelLedger.from_records(self.backend(),self.owner['tenant'],attempt_limit=10)

    pending_call=sources.ModelInputSourceTests.pending_call
    snapshot=sources.ModelInputSourceTests.snapshot
    test_complete_model_inputs_cover_earlier_rounds=sources.ModelInputSourceTests.test_guest_file_result_and_all_earlier_inputs_remain_covered

    async def test_worker_readers_share_the_selected_namespace(self):
        broker,transport=self.measured_broker()
        result=await broker.respond_v2('trusted',self.request(),deliver=self.deliver)
        self.assertEqual(result['outcome'],'completed')
        self.assertEqual(self.ledger.records.round_count()[0],1)
        self.assertEqual([tuple(row) for row in self.ledger.records.round_outcomes()],[(1,'completed')])
        key=(self.owner['subject'],self.grant['message'])
        self.assertEqual(self.ledger.records.latest_turn_outcome(key)['state'],'completed')
        self.assertIsNone(self.ledger.records.latest_turn_outcome((str(uuid4()),key[1])))
        other=self.backend(self.namespace(self.owner['tenant']))
        self.assertEqual(other.round_count()[0],0)
        self.assertEqual(other.round_outcomes(),[])
        self.assertIsNone(other.latest_turn_outcome(key))

    def remove_round(self, number):
        # Explicit operator fault injection; the runtime role cannot disable
        # the namespace cleanup phase trigger.
        self.operator.execute('ALTER TABLE model_ledger.rounds DISABLE TRIGGER require_delete_phase')
        try:
            self.operator.execute('DELETE FROM model_ledger.rounds WHERE store=%s AND round_number=%s',(self.store,number))
        finally:
            self.operator.execute('ALTER TABLE model_ledger.rounds ENABLE TRIGGER require_delete_phase')


    async def test_host_preload_and_provider_round_keep_order_and_budget(self):
        transport=BatchTransport([])
        broker=self.broker(transport,context_preload=True)
        broker.turn('trusted')
        tools=[self.declaration(name) for name in ('project_context','workspace_notes','terminal')]
        before=tuple(self.ledger.records.budget())
        result=await broker.respond_v2('trusted',self.request(tools=tools),deliver=self.deliver)
        self.assertEqual(result['outcome'],'tool_results_required')
        self.assertEqual(transport.calls,[])
        self.assertEqual(tuple(self.ledger.records.budget()),before)
        row=self.ledger.records.round((self.owner['subject'],self.grant['message'],1))
        self.assertEqual((row['kind'],row['reserved']),(CONTEXT_PRELOAD_KIND,0))
        calls=context_preload_records(self.grant['message'])
        segment=[dict(role='tool',tool_call_id=call['id'],name=call['name'],content='{"success":true}') for call in calls]
        transport.batches.append(completed(text_event('answer')))
        result=await broker.respond_v2('trusted',self.request(2,tools=tools,segment=segment),deliver=self.deliver)
        self.assertEqual(result['outcome'],'completed')
        self.assertEqual(len(transport.calls),1)
        self.assertEqual([tuple(row) for row in self.ledger.records.round_outcomes()],[(1,'tool_results_required'),(2,'completed')])
        self.assertEqual(self.ledger.records.latest_turn_outcome((self.owner['subject'],self.grant['message']))['state'],'completed')


    def test_complete_schema_contract_refuses_constraint_default_and_index_changes(self):
        name=self.operator.execute("SELECT conname FROM pg_constraint WHERE conrelid='model_ledger.rounds'::regclass "
            "AND contype='u' AND pg_get_constraintdef(oid) LIKE '%%subject, message, request%%'").fetchone()[0]
        self.operator.execute(sql.SQL('ALTER TABLE model_ledger.rounds DROP CONSTRAINT {}').format(sql.Identifier(name)))
        try:
            with self.assertRaises(ProviderDenied):self.backend()
        finally:self.operator.execute(sql.SQL('ALTER TABLE model_ledger.rounds ADD CONSTRAINT {} UNIQUE(store,subject,message,request)').format(sql.Identifier(name)))
        self.operator.execute('ALTER TABLE model_ledger.rounds ALTER COLUMN performance_schema SET DEFAULT 2')
        try:
            with self.assertRaises(ProviderDenied):self.backend()
        finally:self.operator.execute('ALTER TABLE model_ledger.rounds ALTER COLUMN performance_schema SET DEFAULT 1')
        self.operator.execute('DROP INDEX model_ledger.ledger_outbox_owner')
        try:
            with self.assertRaises(ProviderDenied):self.backend()
        finally:self.operator.execute('CREATE INDEX ledger_outbox_owner ON model_ledger.performance_outbox(store,subject,position)')
        self.backend().check_profile(self.owner['tenant'],'tokens',10)

    def reserve(self, ledger=None, grant=None, amount=200):
        return (ledger or self.ledger).reserve(grant or self.grant,str(uuid4()),'synthetic',{},amount,str(uuid4()))

    def test_attempt_remains_consumed_after_connection_reopen(self):
        self.assertTrue(self.reserve())
        self.ledger.attempt(self.grant)
        again=ModelLedger.from_records(self.backend(),self.owner['tenant'],attempt_limit=10)
        self.addCleanup(again.close)
        self.assertFalse(self.reserve(again))
        with self.assertRaises(ProviderDenied):again.attempt(self.grant)
        self.assertEqual(tuple(again.records.budget()),(99800,9))

    def test_namespace_preserves_file_local_keys_and_budget(self):
        self.assertTrue(self.reserve())
        other=ModelLedger.from_records(self.backend(self.namespace(self.owner['tenant'])),self.owner['tenant'],attempt_limit=10)
        self.addCleanup(other.close)
        self.assertTrue(self.reserve(other))
        other.finish(self.grant,'completed',charged=10)
        self.assertEqual(tuple(other.records.budget()),(99990,9))
        self.assertEqual(tuple(self.ledger.records.budget()),(99800,9))
        self.assertEqual(self.ledger.records.call((self.owner['subject'],self.grant['message']))['state'],'reserved')
        with self.assertRaises(ProviderDenied):ModelLedger.from_records(self.backend(),str(uuid4()),attempt_limit=10)

    def test_concurrent_reservations_cannot_overdraw(self):
        barrier=Barrier(2)
        def reserve():
            ledger=ModelLedger.from_records(self.backend(),self.owner['tenant'],attempt_limit=10)
            grant=deepcopy(self.grant);grant['message']=str(uuid4());barrier.wait()
            try:return self.reserve(ledger,grant,70000)
            except ProviderDenied as error:
                self.assertIn('budget exhausted',str(error));return False
            finally:ledger.close()
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(lambda _:reserve(),range(2)))
        self.assertEqual(sorted(results),[False,True])
        self.assertEqual(tuple(self.ledger.records.budget()),(30000,9))

    def test_live_factory_admission_anchor_is_checked_at_open_not_per_transaction(self):
        anchor = str(uuid4())
        self.operator.execute(
            'INSERT INTO model_ledger.configuration(store,database_identity,schema_version,epoch,runtime_role) '
            'VALUES(%s,%s,%s,1,%s)', (anchor, self.identity, self.schema_version, self.role))
        records = self.backend(admission_store=anchor)
        # After open, a read is the settings statement, the configuration row and the read itself.
        # Each clean session returns its connection, so a factory can keep it.
        ended = patch('workspaces.model_ledger_postgresql.end_service_connection', wraps=end_service_connection)
        with ended as returned, counted_connections(records) as (queries, connections):
            for _ in range(2):
                queries.clear()
                self.assertEqual(tuple(records.budget()), (100000, 10))
                self.assertEqual(len(queries), 3)
                self.assertEqual(sum('SELECT available,remaining FROM budget' in q for q in queries), 1)
            queries.clear()
            with records.transaction():
                self.assertEqual(len(queries), 2 + self.namespace_write_checks)
                for _ in range(2):
                    before = len(queries)
                    self.assertEqual(tuple(records.budget()), (100000, 10))
                    self.assertEqual(len(queries) - before, 1)
        self.assertFalse(any('pg_catalog.has_table_privilege' in q for q in queries))
        self.assertEqual(len(connections), 3)
        self.assertTrue(all(db.closed for db in connections))
        self.assertEqual([call.args[2] for call in returned.call_args_list], [True] * 3)
        with ended as returned, self.assertRaises(ValueError), records.transaction():
            raise ValueError
        self.assertEqual([call.args[2] for call in returned.call_args_list], [False])
        self.operator.execute('INSERT INTO model_ledger.budget VALUES(%s,%s,1,%s,1,1)', (anchor, self.owner['tenant'], 'tokens'))
        with self.assertRaises(ProviderDenied):
            self.backend(admission_store=anchor)

    def test_budget_reads_inside_a_transaction_reuse_its_one_verified_session(self):
        with counted_connections(self.ledger.records) as (queries, connections):
            with self.ledger.records.transaction():
                self.assertEqual(sum('pg_catalog.has_table_privilege' in q for q in queries), 0)
                for _ in range(2):
                    before = len(queries)
                    self.assertEqual(tuple(self.ledger.records.budget()), (100000, 10))
                    self.assertEqual(len(queries)-before, 1)
        self.assertEqual(len(connections), 1)
        self.assertTrue(connections[0].closed)

        # Exercise real idle reuse without weakening the counted-cursor
        # close evidence above. This helper does not qualify an OS boundary.
        from testing.postgresql_test_support import FixtureConnections
        pool = FixtureConnections()
        self.addCleanup(pool.close)
        parameters = self.params | dict(dbname=self.database, user=self.role,
                                        password=self.password, autocommit=True)
        if ca := dezk_env.get('DEZK_TEST_POSTGRESQL_CA'):
            parameters.update(sslmode='verify-full', sslrootcert=ca, require_auth='scram-sha-256')
        first = pool.connect(**parameters)
        first_pid = first.execute('SELECT pg_backend_pid()').fetchone()[0]
        first.close()
        first.close()  # A second release must not lend one session twice.
        self.assertIs(pool.connect(**parameters), first)
        second = pool.connect(**parameters)
        self.assertIsNot(first, second)
        second_pid = second.execute('SELECT pg_backend_pid()').fetchone()[0]
        self.assertNotEqual(first_pid, second_pid)
        first.close()
        second.close()
        with self.assertRaises(psycopg.OperationalError):
            pool.connect(**(parameters | dict(password="Wrong synthetic fixture password")))
        overflow = pool.connect(**(parameters | dict(application_name="fixture-overflow")))
        overflow.close()
        self.assertTrue(overflow.closed)
        def another_thread():
            with pool.connect(**parameters) as db:
                return db.execute('SELECT pg_backend_pid()').fetchone()[0]
        with ThreadPoolExecutor(max_workers=1) as workers:
            thread_pid = workers.submit(another_thread).result(timeout=5)
        self.assertNotIn(thread_pid, (first_pid, second_pid))
        # A separate login in the same helper cannot receive a cached runtime session.
        with pool.connect(**(self.params | dict(dbname=self.database, autocommit=True))) as admin:
            self.assertNotEqual(admin.info.user, self.role)
        borrowed = pool.connect(**parameters)
        with patch('testing.postgresql_test_support.os.getpid', return_value=pool.pid + 1):
            with self.assertRaises(RuntimeError):
                pool.connect(**parameters)
            borrowed.close()
            pool.close()
        self.assertFalse(borrowed.closed)
        borrowed.close()
        # A closed backend and a live transaction cannot return to the idle list.
        psycopg.Connection.close(borrowed)
        replacement = pool.connect(**parameters)
        self.assertIsNot(replacement, borrowed)
        replacement.execute('BEGIN')
        replacement.close()
        self.assertTrue(replacement.closed)
        outstanding = pool.connect(**parameters)
        pool.close()
        self.assertTrue(outstanding.closed)
        self.assertTrue(first.closed)
        self.assertTrue(second.closed)
        pool.close()
        with self.assertRaises(RuntimeError):
            pool.connect(**parameters)

        # Ended workers must not occupy both idle slots for the rest of the class.
        workers_pool = FixtureConnections()
        self.addCleanup(workers_pool.close)
        barrier = Barrier(2)
        def worker_session():
            db = workers_pool.connect(**parameters)
            try:
                barrier.wait(timeout=5)
            finally:
                db.close()
            return db
        with ThreadPoolExecutor(max_workers=2) as workers:
            ended = [workers.submit(worker_session) for _ in range(2)]
            ended = [future.result(timeout=5) for future in ended]
        with workers_pool.connect(**(self.params | dict(dbname=self.database, autocommit=True))):
            self.assertTrue(all(db.closed for db in ended))
        # A server thread per request reuses the session of the finished thread.
        def request_session():
            db = workers_pool.connect(**parameters)
            db.close()
            return db
        with ThreadPoolExecutor(max_workers=1) as workers:
            finished = workers.submit(request_session).result(timeout=5)
        later = workers_pool.connect(**parameters)
        self.assertIs(later, finished)
        later.close()
        self.assertFalse(later.closed)
        self.assertIs(workers_pool.connect(**parameters), later)

    def test_shared_schema_policy_refuses_row_security_and_rewrite_rules(self):
        cases = (
            ('ALTER TABLE model_ledger.budget ENABLE ROW LEVEL SECURITY',
             'ALTER TABLE model_ledger.budget DISABLE ROW LEVEL SECURITY'),
            ('CREATE RULE discard_calls AS ON INSERT TO model_ledger.calls DO INSTEAD NOTHING',
             'DROP RULE discard_calls ON model_ledger.calls'),
        )
        for change, undo in cases:
            with self.subTest(change=change):
                self.operator.execute(change)
                try:
                    with self.assertRaises(ProviderDenied):
                        self.backend()
                finally:
                    self.operator.execute(undo)
                self.assertEqual(tuple(self.backend().budget()), (100000, 10))

    def test_column_only_right_and_grant_options_still_refuse(self):
        from .test_runtime_postgresql_privileges import assert_direct_column_equivalence
        assert_direct_column_equivalence(self)
        role = sql.Identifier(self.role)
        cases = (
            ('GRANT UPDATE(database_identity) ON model_ledger.configuration TO {}',
             'REVOKE UPDATE(database_identity) ON model_ledger.configuration FROM {}'),
            ('GRANT SELECT ON model_ledger.budget TO {} WITH GRANT OPTION',
             'REVOKE GRANT OPTION FOR SELECT ON model_ledger.budget FROM {}'),
            ('GRANT UPDATE(next_review_position) ON model_ledger.configuration TO {} WITH GRANT OPTION',
             'REVOKE GRANT OPTION FOR UPDATE(next_review_position) ON model_ledger.configuration FROM {}'),
        )
        for grant, revoke in cases:
            with self.subTest(grant=grant):
                self.operator.execute(sql.SQL(grant).format(role))
                try:
                    with self.assertRaises(ProviderDenied):
                        self.backend()
                finally:
                    self.operator.execute(sql.SQL(revoke).format(role))
                self.assertEqual(tuple(self.backend().budget()), (100000, 10))

    def test_sequence_right_outside_the_service_schema_still_refuses(self):
        self.operator.execute('CREATE SEQUENCE public.unexpected_sequence')
        try:
            self.operator.execute(sql.SQL('GRANT USAGE ON SEQUENCE public.unexpected_sequence TO {}').format(
                sql.Identifier(self.role)))
            with self.assertRaises(ProviderDenied):
                self.backend()
        finally:
            self.operator.execute('DROP SEQUENCE public.unexpected_sequence')
        self.assertEqual(tuple(self.backend().budget()), (100000, 10))

    def test_wrong_identity_extra_grant_and_counter_regression_refuse(self):
        with self.assertRaises(ProviderDenied):self.backend(database_identity=str(uuid4()))
        with self.assertRaises(ProviderDenied):self.backend(epoch=2)
        grant=sql.SQL('GRANT TRUNCATE ON model_ledger.rounds TO {}').format(sql.Identifier(self.role))
        revoke=sql.SQL('REVOKE TRUNCATE ON model_ledger.rounds FROM {}').format(sql.Identifier(self.role))
        self.operator.execute(grant)
        try:
            with self.assertRaises(ProviderDenied):self.backend()
        finally:self.operator.execute(revoke)
        self.operator.execute('UPDATE model_ledger.configuration SET next_review_position=1 WHERE store=%s',(self.store,))
        with self.assertRaises(psycopg.Error):
            self.operator.execute('UPDATE model_ledger.configuration SET next_review_position=0 WHERE store=%s',(self.store,))

    def test_failed_database_transaction_keeps_both_quota_and_fact_unchanged(self):
        with self.assertRaisesRegex(RuntimeError,'rollback'):
            with self.ledger.transaction():
                self.ledger.records.debit_budget((500,))
                raise RuntimeError('rollback')
        self.assertEqual(tuple(self.ledger.records.budget()),(100000,10))
        with self.assertRaises(ProviderDenied):self.ledger.records.debit_budget((1,))

        import hashlib
        import json
        import os
        from pathlib import Path
        import tempfile
        from testing.postgresql_test_support import create_database
        from testing.unified_node_schema_test_support import model_ledger_ddl
        from .model_ledger_database import ModelLedgerConnectionFactory
        from .model_ledger_launch import (
            MODEL_ATTEMPT_LIMIT,
            _attach_namespace,
            allocate_namespace,
            failure,
            open_model_ledger,
        )
        from .model_ledger_namespace import _detect_operator_unified
        from .model_ledger_source import ModelLedgerSourceGuard
        from .namespace_retirement import NamespaceLifecycle, acknowledge_model
        from .runtime_postgresql_schema import detect_unified_service_schema, forget_verified_schemas
        from .service_schema_current import (
            CurrentModelLedgerRecords,
            UnifiedModelLedgerRecords,
            UnifiedPolicyRecords,
            UnifiedWorkerObservationRecords,
            _MODEL_LEDGER_TABLES,
        )
        from .test_namespace_retirement import Authority

        def _connect(role, dbname):
            params = self.params | dict(user=role, password=self.password, dbname=dbname, autocommit=True, connect_timeout=5)
            if ca := dezk_env.get('DEZK_TEST_POSTGRESQL_CA'):
                params |= dict(sslmode='verify-full', sslrootcert=ca, require_auth='scram-sha-256')
            return psycopg.connect(**params)

        self.assertFalse(detect_unified_service_schema(
            lambda: _connect(self.role, self.database),
            target_schema='broker',
            target_table='model_ledger_configuration',
            legacy_schema='model_ledger',
            legacy_table='configuration',
            refusal=CurrentModelLedgerRecords.schema_policy.refusal,
        ))

        u_db = 'u_ml_' + uuid4().hex
        u_rt_1 = 'u_ml_r1_' + uuid4().hex[:12]
        u_rt_2 = 'u_ml_r2_' + uuid4().hex[:12]
        u_op_1 = 'u_ml_o1_' + uuid4().hex[:12]
        u_op_2 = 'u_ml_o2_' + uuid4().hex[:12]
        u_none = 'u_ml_no_' + uuid4().hex[:12]
        u_anchor_1 = str(uuid4())
        u_anchor_2 = str(uuid4())
        self.admin.execute(create_database(u_db))
        for role in (u_rt_1, u_rt_2, u_op_1, u_op_2, u_none):
            self.admin.execute(
                sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION').format(
                    sql.Identifier(role), sql.Literal(self.password),
                )
            )

        def _cleanup_unified_ml():
            self.admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(u_db)))
            for role in (u_rt_1, u_rt_2, u_op_1, u_op_2, u_none):
                self.admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role)))

        self.addCleanup(_cleanup_unified_ml)

        with psycopg.connect(**(self.params | dict(dbname=u_db, autocommit=True))) as setup_db:
            setup_db.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(u_db)))
            setup_db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
            setup_db.execute('CREATE SCHEMA broker')
            setup_db.execute('REVOKE ALL ON SCHEMA broker FROM PUBLIC')
            for stmt in model_ledger_ddl():
                setup_db.execute(stmt)
            for table in sorted(_MODEL_LEDGER_TABLES):
                setup_db.execute(f'ALTER TABLE broker.model_ledger_{table} ENABLE ROW LEVEL SECURITY')
                setup_db.execute(f'ALTER TABLE broker.model_ledger_{table} FORCE ROW LEVEL SECURITY')
            setup_db.execute(
                'CREATE POLICY model_ledger_configuration_role_isolation ON broker.model_ledger_configuration '
                'AS PERMISSIVE FOR ALL USING (runtime_role = current_user OR operator_role = current_user) '
                'WITH CHECK (runtime_role = current_user OR operator_role = current_user)'
            )
            for table in sorted(_MODEL_LEDGER_TABLES):
                if table == 'configuration':
                    continue
                setup_db.execute(
                    f'CREATE POLICY model_ledger_{table}_role_isolation ON broker.model_ledger_{table} '
                    f'AS PERMISSIVE FOR ALL '
                    f'USING (EXISTS (SELECT 1 FROM broker.model_ledger_configuration cfg '
                    f'WHERE (current_user = cfg.runtime_role OR current_user = cfg.operator_role) '
                    f'AND cfg.store = broker.model_ledger_{table}.store)) '
                    f'WITH CHECK (EXISTS (SELECT 1 FROM broker.model_ledger_configuration cfg '
                    f'WHERE (current_user = cfg.runtime_role OR current_user = cfg.operator_role) '
                    f'AND cfg.store = broker.model_ledger_{table}.store))'
                )
            setup_db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(u_db), sql.Identifier(u_none)))
            for role in (u_rt_1, u_rt_2):
                setup_db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(u_db), sql.Identifier(role)))
                setup_db.execute(sql.SQL('GRANT USAGE ON SCHEMA broker TO {}').format(sql.Identifier(role)))
                for table in _MODEL_LEDGER_TABLES:
                    rights = sorted(CurrentModelLedgerRecords.schema_policy.table_privileges[table])
                    if rights:
                        setup_db.execute(
                            sql.SQL(f'GRANT {", ".join(rights)} ON broker.model_ledger_{table} TO {{}}').format(sql.Identifier(role))
                        )
                    updates = sorted(CurrentModelLedgerRecords.schema_policy.updates[table])
                    if updates:
                        setup_db.execute(
                            sql.SQL(f'GRANT UPDATE ({", ".join(updates)}) ON broker.model_ledger_{table} TO {{}}').format(sql.Identifier(role))
                        )
            for op_role in (u_op_1, u_op_2):
                setup_db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(u_db), sql.Identifier(op_role)))
                setup_db.execute(sql.SQL('GRANT USAGE ON SCHEMA broker TO {}').format(sql.Identifier(op_role)))
                for table in _MODEL_LEDGER_TABLES:
                    setup_db.execute(
                        sql.SQL(f'GRANT SELECT ON broker.model_ledger_{table} TO {{}}').format(sql.Identifier(op_role))
                    )
                for table in ('configuration', 'budget', 'worker_configuration'):
                    setup_db.execute(
                        sql.SQL(f'GRANT INSERT ON broker.model_ledger_{table} TO {{}}').format(sql.Identifier(op_role))
                    )
                setup_db.execute(
                    sql.SQL('GRANT UPDATE ON broker.model_ledger_configuration TO {}').format(sql.Identifier(op_role))
                )
            for anchor, role, op_role in ((u_anchor_1, u_rt_1, u_op_1), (u_anchor_2, u_rt_2, u_op_2)):
                setup_db.execute(
                    'INSERT INTO broker.model_ledger_configuration(store,database_identity,schema_version,epoch,runtime_role,operator_role) '
                    'VALUES(%s,%s,2,1,%s,%s)',
                    (anchor, self.identity, role, op_role),
                )

            # Fail closed on neither and on mixed legacy+unified grants.
            with self.assertRaises(ProviderDenied):
                detect_unified_service_schema(
                    lambda: _connect(u_none, u_db),
                    target_schema='broker', target_table='model_ledger_configuration',
                    legacy_schema='model_ledger', legacy_table='configuration',
                    refusal=CurrentModelLedgerRecords.schema_policy.refusal,
                )
            with _connect(u_none, u_db) as none_db:
                with self.assertRaises(ValueError):
                    _detect_operator_unified(none_db)
            setup_db.execute('CREATE SCHEMA model_ledger')
            setup_db.execute('CREATE TABLE model_ledger.configuration (store UUID NOT NULL PRIMARY KEY)')
            setup_db.execute(sql.SQL('GRANT USAGE ON SCHEMA model_ledger TO {}, {}').format(sql.Identifier(u_rt_1), sql.Identifier(u_op_1)))
            setup_db.execute(sql.SQL('GRANT SELECT ON model_ledger.configuration TO {}, {}').format(sql.Identifier(u_rt_1), sql.Identifier(u_op_1)))
            try:
                with self.assertRaises(ProviderDenied):
                    detect_unified_service_schema(
                        lambda: _connect(u_rt_1, u_db),
                        target_schema='broker', target_table='model_ledger_configuration',
                        legacy_schema='model_ledger', legacy_table='configuration',
                        refusal=CurrentModelLedgerRecords.schema_policy.refusal,
                    )
                with _connect(u_op_1, u_db) as mix_op_db:
                    with self.assertRaises(ValueError):
                        _detect_operator_unified(mix_op_db)
            finally:
                setup_db.execute('DROP SCHEMA model_ledger CASCADE')

        self.assertTrue(detect_unified_service_schema(
            lambda: _connect(u_rt_1, u_db),
            target_schema='broker', target_table='model_ledger_configuration',
            legacy_schema='model_ledger', legacy_table='configuration',
            refusal=CurrentModelLedgerRecords.schema_policy.refusal,
        ))
        self.assertTrue(detect_unified_service_schema(
            lambda: _connect(u_rt_2, u_db),
            target_schema='broker', target_table='model_ledger_configuration',
            legacy_schema='model_ledger', legacy_table='configuration',
            refusal=CurrentModelLedgerRecords.schema_policy.refusal,
        ))

        with tempfile.TemporaryDirectory() as td:
            from .test_network_observation_database import synthetic_root_metadata
            root = Path(td)
            private_dir = root / 'operator'
            private_dir.mkdir(mode=0o700)
            ca_file = private_dir / 'ca.crt'
            ca_env = dezk_env.get('DEZK_TEST_POSTGRESQL_CA')
            ca_file.write_bytes(Path(ca_env).read_bytes() if ca_env else b'unused')
            ca_file.chmod(0o644)
            budget_dir = root / f'{self.identity}-{u_anchor_1}-1'
            budget_dir.mkdir(mode=0o700)
            for slot_idx in range(2):
                (budget_dir / str(slot_idx)).touch(mode=0o600)
            prof_path = private_dir / 'model-ledger.json'
            prof_doc = {
                'schema': 1, 'schema_version': 2, 'service': 'model-ledger',
                'database': u_db, 'user': u_rt_1, 'password': self.password,
                'host': '127.0.0.1', 'port': int(self.params['port']),
                'sslrootcert': str(ca_file), 'database_identity': self.identity,
                'store': u_anchor_1, 'epoch': 1, 'budget_directory': str(budget_dir),
            }
            prof_path.write_text(json.dumps(prof_doc, sort_keys=True))
            prof_path.chmod(0o600)
            self.enterContext(synthetic_root_metadata(private_dir))
            if not ca_env or self.params.get('host', '127.0.0.1') != '127.0.0.1':
                from .runtime_postgresql_primitives import _BudgetedConnection
                original_budgeted_connect = _BudgetedConnection.connect

                def _ci_connect(**kwargs):
                    extra = (
                        {}
                        if not ca_env
                        else {
                            'sslmode': 'verify-full',
                            'sslrootcert': kwargs['sslrootcert'],
                            'require_auth': 'scram-sha-256',
                        }
                    )
                    return original_budgeted_connect(
                        **(
                            self.params
                            | dict(
                                user=kwargs['user'],
                                password=kwargs['password'],
                                dbname=kwargs['dbname'],
                                autocommit=kwargs.get('autocommit', True),
                                connect_timeout=kwargs.get('connect_timeout', 2),
                                application_name=kwargs.get('application_name', ''),
                            )
                            | extra
                        )
                    )

                self.enterContext(
                    patch(
                        'workspaces.runtime_postgresql_primitives._BudgetedConnection.connect',
                        side_effect=_ci_connect,
                    )
                )
            prof_fd = os.open(prof_path, os.O_RDONLY | os.O_CLOEXEC)
            self.addCleanup(os.close, prof_fd)
            forget_verified_schemas()
            factory = ModelLedgerConnectionFactory(prof_fd, expected_uid=os.getuid())
            self.addCleanup(factory.close)
            self.assertTrue(factory.is_unified())

            alloc_root = private_dir / 'allocations'
            alloc_root.mkdir(mode=0o700)
            worker_root = root / 'worker'
            worker_root.mkdir(mode=0o700)
            u_owner = {k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')}
            u_run = str(uuid4())
            (worker_root / 'runs').mkdir(mode=0o700)
            (worker_root / 'runs' / u_run).mkdir(mode=0o700)
            u_source = worker_root / 'runs' / u_run / 'model.db'
            with _connect(u_op_1, u_db) as op_conn_1, patch('os.geteuid', return_value=0):
                allocation = allocate_namespace(
                    op_conn_1, factory, alloc_root,
                    owner=u_owner, run=u_run, source_release='a' * 40, operator_identity='operator:fixture',
                )
                with failure(), ModelLedgerSourceGuard(
                    u_source, service_uid=factory.expected_uid, exclusive=True, allow_selected=True,
                ):
                    selected_sha = _attach_namespace(u_source, factory, allocation, owner=u_owner, run=u_run)

            def _open_desc():
                return os.open(prof_path, os.O_RDONLY)

            d1 = _open_desc()
            selected = open_model_ledger(worker_root, dict(owner=u_owner, run=u_run), dict(profile_fd=d1, selection_sha256=selected_sha))
            self.addCleanup(selected.close)
            try:
                os.close(d1)
            except OSError:
                pass
            self.assertIsInstance(selected.ledger.records, UnifiedModelLedgerRecords)
            pol_store, obs_ledger = selected.open_worker_state(owner=u_owner, run=u_run, capacity=8 * MODEL_ATTEMPT_LIMIT)
            self.addCleanup(pol_store.close)
            self.addCleanup(obs_ledger.close)
            self.assertIsInstance(pol_store.records, UnifiedPolicyRecords)
            self.assertIsInstance(obs_ledger.records, UnifiedWorkerObservationRecords)

            u_msg = str(uuid4())
            u_req = str(uuid4())
            u_req_2 = str(uuid4())
            u_evt = 'evt-' + uuid4().hex
            u_evt_2 = 'evt-' + uuid4().hex
            u_digest = hashlib.sha256(b'u-ml').hexdigest()
            u_binding = json.dumps({'owner': u_owner, 'run': u_run, 'message': u_msg}, sort_keys=True, separators=(',', ':'))
            round_req = {'schema': 2, 'operation': 'model.respond', 'round': 1, 'request': u_req}
            round_req_digest = ModelLedger.round_request(round_req)[2]
            round_req_2 = {'schema': 2, 'operation': 'model.respond', 'round': 2, 'request': u_req_2}
            round_req_2_digest = ModelLedger.round_request(round_req_2)[2]
            with selected.transaction():
                with pol_store.records.read_with_ledger(selected.ledger.records):
                    self.assertIsNone(pol_store.records.policy_row('pol-1'))
                selected.records.insert_call((u_owner['subject'], u_msg, u_binding, 'req1', 'prof', u_digest, 50, u_evt))
                selected.records.finish_call(('completed', json.dumps({'input_tokens': 5, 'output_tokens': 2}), 7, u_owner['subject'], u_msg))
                selected.records.insert_turn((u_owner['subject'], u_msg, u_binding, 'prof', None, 8, 1))
                selected.records.insert_round((u_owner['subject'], u_msg, 1, u_binding, u_req, round_req_digest, 'prof', u_digest, 50, u_evt, 0, None, None, '[]', '4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945', '[]', None, None))
                selected.records.finish_round(('completed', json.dumps({'input_tokens': 5, 'output_tokens': 2}), 7, '[]', 0, None, None, None, None, None, u_owner['subject'], u_msg, 1))
                selected.records.insert_round((u_owner['subject'], u_msg, 2, u_binding, u_req_2, round_req_2_digest, 'prof', u_digest, 50, u_evt_2, 0, None, None, '[]', '4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945', '[]', None, None))
                selected.records.finish_round(('completed', json.dumps({'input_tokens': 5, 'output_tokens': 2}), 7, '[]', 0, None, None, None, None, None, u_owner['subject'], u_msg, 2))
                selected.records.advance_turn((3, 'completed', u_owner['subject'], u_msg))
                selected.records.insert_tool_review((u_owner['subject'], u_msg, 1, 'c1', u_digest, u_digest, u_digest, 1, 1, 'allow', 'host', u_digest, 1))

            with pol_store.records.transaction():
                pol_store.records.policy_insert(('pol-1', json.dumps({'owner': u_owner, 'run': u_run}), u_digest, 100.0))
                pol_store.records.policy_finish((json.dumps({'state': 'completed'}), 'pol-1'))
            with obs_ledger.records.transaction():
                obs_ledger.records.insert_generation((1, u_run, 10.0, 5.0, 0))
                obs_ledger.records.fence_generation(1)
                obs_ledger.records.insert_batch((1, 1, 1, 10.0, '[]', 11.0, 0))

            finish_frame = {'action': 'finish', 'event': u_evt, 'outcome': 'completed', 'usage': {'input_tokens': 5, 'output_tokens': 2}}
            finish_frame_2 = {'action': 'finish', 'event': u_evt_2, 'outcome': 'completed', 'usage': {'input_tokens': 5, 'output_tokens': 2}}
            acknowledge_model(selected.ledger.records, subject=u_owner['subject'], message=u_msg, binding=u_binding, request=round_req, frame=finish_frame)
            acknowledge_model(selected.ledger.records, subject=u_owner['subject'], message=u_msg, binding=u_binding, request=round_req_2, frame=finish_frame_2)
            acknowledge_model(selected.ledger.records, subject=u_owner['subject'], message=u_msg, binding=u_binding, request={'schema': 1, 'operation': 'model.respond', 'request': 'req1'}, frame=finish_frame)

            # Cross-role RLS isolation: store-2 runtime and operator roles see 0 rows of store-1.
            for other_role in (u_rt_2, u_op_2):
                with _connect(other_role, u_db) as other_conn:
                    self.assertEqual(other_conn.execute('SELECT count(*) FROM broker.model_ledger_configuration').fetchone()[0], 1)
                    self.assertEqual(other_conn.execute('SELECT count(*) FROM broker.model_ledger_rounds').fetchone()[0], 0)
                    self.assertEqual(other_conn.execute('SELECT count(*) FROM broker.model_ledger_round_declarations').fetchone()[0], 0)
                    self.assertEqual(other_conn.execute('SELECT count(*) FROM broker.model_ledger_worker_configuration').fetchone()[0], 0)
            with _connect(u_rt_1, u_db) as rt1_conn:
                self.assertEqual(rt1_conn.execute('SELECT count(*) FROM broker.model_ledger_round_declarations WHERE store = %s', (allocation['namespace'],)).fetchone()[0], 1)

            # NamespaceLifecycle close + bounded cleanup retire unified tables cleanly.
            lifecycle = NamespaceLifecycle(selected.ledger.records, owner=u_owner, run=u_run)
            with patch('workspaces.namespace_retirement.timestamp', return_value=1000.0):
                self.assertEqual(lifecycle.close_namespace().state.value, 'closed')
            with patch('workspaces.namespace_retirement.timestamp', return_value=87401.0):
                res = lifecycle.cleanup(Authority(), page=1, limit=128)
            self.assertTrue(res.retired)
            with _connect(u_rt_1, u_db) as rt1_conn:
                self.assertEqual(
                    rt1_conn.execute('SELECT count(*) FROM broker.model_ledger_rounds WHERE store = %s', (allocation['namespace'],)).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    rt1_conn.execute('SELECT count(*) FROM broker.model_ledger_round_declarations WHERE store = %s', (allocation['namespace'],)).fetchone()[0],
                    0,
                )
