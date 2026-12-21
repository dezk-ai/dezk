"""Current node-family records and exact metadata guards."""
from pathlib import Path
import json
import os
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from uuid import uuid4

from .firecracker import ProviderDenied
from .admission_owner import owner_checked
from control_plane import dezk_env


class NodeProcessCases:
    """Shared current node-family cases; a subclass supplies records and new_records."""

    def test_authority_binding_and_monotonic_barrier_preserve_exact_candidate(self):
        r=self.records
        with r.transaction():
            r.enroll_authority(self.company)
            r.remember(self.tenant,7,b'original candidate bytes')
        with r.transaction(readonly=True):
            self.assertEqual(r.authority(self.tenant)['candidate'],b'original candidate bytes')
        with self.assertRaises(ProviderDenied),r.transaction():r.remember(self.tenant,6,b'older')
        with self.assertRaises(ProviderDenied),r.transaction():
            r.enroll_authority(dict(self.company,tenant_epoch=str(uuid4())))
        with self.assertRaises(ProviderDenied),r.transaction(readonly=True):r.authority(str(uuid4()))

    def test_run_retirement_and_spent_tombstone_cannot_rearm(self):
        r=self.records;run=str(uuid4())
        value=dict(run=run,owner='exact owner',generation=3,claim='original claim',grant='original grant',retired=False)
        with r.transaction():r.insert_run(value)
        with r.transaction():self.assertIs(r.renew_run(run,'renewed grant'),True)
        # An admit reads the owner's live runs and the runs of other generations, and not a run that
        # retired in its own generation.
        ended,earlier=str(uuid4()),str(uuid4())
        with r.transaction():
            r.insert_run(dict(value,run=ended));r.retire_run(ended)
            r.insert_run(dict(value,run=earlier,generation=2));r.retire_run(earlier)
        with r.transaction(readonly=True):
            self.assertEqual(sorted(r.owner_runs('exact owner',3)),sorted([(run,3,False),(earlier,2,True)]))
            self.assertEqual(list(r.owner_runs('another owner',3)),[])
        with r.transaction():r.retire_run(run,spent=True)
        # A renewal that a retire overtook stores nothing and says so (review of an internal merge request).
        with r.transaction():self.assertIs(r.renew_run(run,'late grant'),False)
        with r.transaction(readonly=True):
            self.assertEqual(r.run(run),dict(value,owner=None,generation=None,claim='{}',grant='{}',retired=True))
        with self.assertRaises(ProviderDenied),r.transaction():
            r._query('UPDATE {schema}runs SET retired=? WHERE run=?',(False,r._id(run)))
        # ADR 0281 decision G and amendment 7: a retired run keeps its first retired time. The runtime
        # deletes it an hour later; the database refuses to delete a live run and a younger retired one.
        import time
        from .node_process_operations import RUN_RETENTION_SECONDS
        old,young,live=str(uuid4()),str(uuid4()),str(uuid4())
        long_ago=time.time()-2*3600
        with r.transaction():
            for item in (old,young,live):r.insert_run(dict(value,run=item,generation=5))
            r.retire_run(old,now=long_ago);r.retire_run(old,now=time.time());r.retire_run(young)
        at=lambda item:r._query('SELECT retired_at FROM {schema}runs WHERE run=?',(r._id(item),)).fetchone()
        with r.transaction(readonly=True):
            self.assertEqual((at(old)[0],at(live)[0]),(long_ago,None))
        for kept in (young,live):
            with self.subTest(kept=kept),self.assertRaises(ProviderDenied),r.transaction():
                r._query('DELETE FROM {schema}runs WHERE run=?',(r._id(kept),))
        with self.assertRaises(ProviderDenied),r.transaction():
            r._query('UPDATE {schema}runs SET retired_at=? WHERE run=?',(0.0,r._id(young)))
        with r.transaction():
            self.assertEqual(r.purge_runs(time.time()-RUN_RETENTION_SECONDS,time.time()),1)
        with r.transaction(readonly=True):
            self.assertEqual((at(old),at(young) is None,r.run(live)['retired']),(None,False,False))

    def seal_row(self, records, values):
        """Note: a dispatch seal, which only an extension writes, for the open reads of
        the records. With ``records`` the runtime role writes it, which only an extension's added rights permit;
        without, the operator writes it in an exclusive write of the records, whose commit makes kept views stale as
        a seal of an extension does."""
        values = dict(group_role='dispatch', **values)
        if records is not None:
            records._query('INSERT INTO {schema}generation_seals(' + ','.join(values) + ') VALUES (' +
                           ','.join('?' for _ in values) + ')',
                           tuple(records._id(value) if name in ('command', 'incarnation') else value
                                 for name, value in values.items()))
            return
        with self.records.transaction():
            self.operator.execute('INSERT INTO node_process.generation_seals(' + ','.join(values) + ') VALUES (' +
                                  ','.join('%s' for _ in values) + ')', tuple(values.values()))

    def test_startup_retires_saved_runs(self):
        # Note: the node process store has no activities; the node activity member holds them.
        r=self.records;run=str(uuid4())
        with r.transaction():
            r.insert_run(dict(run=run,owner='exact owner',generation=4,claim='claim',grant='grant',retired=False))
            r.startup()
        with r.transaction(readonly=True):
            self.assertTrue(r.run(run)['retired'])

    def test_seal_is_per_group_and_has_immutable_command(self):
        r=self.records;seal=dict(owner='exact owner',generation=2,command=str(uuid4()),incarnation=str(uuid4()))
        # Note: the runtime role inserts a seal only with the rights that an extension adds; an open
        # tree adds none, so there it only reads seals.
        from . import node_process_schema_generated as generated
        from .runtime_postgresql_schema import runtime_rights
        try:
            with r.transaction():self.seal_row(r,dict(seal,owner='probe owner'))
            inserted=True
        except ProviderDenied:inserted=False
        self.assertEqual(inserted,'INSERT' in runtime_rights(generated)[0]['generation_seals'])
        self.seal_row(None,seal)
        with r.transaction(readonly=True):
            self.assertEqual(r.seal('dispatch','exact owner',2),dict(command=seal['command'],incarnation=seal['incarnation']))
            self.assertIsNone(r.seal('model','exact owner',2))
        with self.assertRaises(ProviderDenied),r.transaction():
            r._query('UPDATE {schema}generation_seals SET command=?',(r._id(str(uuid4())),))
        # A dispatch check reads the binding, drain, run and seal in one statement.
        import time
        from unittest.mock import patch
        from .bot_dispatch import ROLES
        from .service_rpc import canonical
        from .node_dispatch import NodeDispatchService
        from .node_process_operations import dispatch_check
        core=NodeDispatchService.__new__(NodeDispatchService);now=time.time()
        directory=TemporaryDirectory();self.addCleanup(directory.cleanup)
        core._now,core.path,core.records=lambda:now,Path(directory.name)/'dispatch.sqlite3',r
        core.placements={role:dict(id='node-'+role,incarnation=str(uuid4())) for role in ROLES}
        claim=dict(owner=dict(tenant=self.tenant,subject=str(uuid4()),workspace=str(uuid4())),generation=2,
            slot=str(uuid4()),kind='bot',context=dict(conversation=str(uuid4()),message=str(uuid4()),bot_version=str(uuid4()),
            statement_version=1,session_digest='a'*64,permission_revision=7))
        expires=dict(expires_at_ms=now*1000+60000)
        grant=core._grant(claim,dict(session=dict(session_epoch=2,**expires),applied=dict(binding=self.company,revision=8,**expires)),
                          now+30,1,('bot:dispatch',))
        with r.transaction():r.insert_run(dict(run=claim['slot'],owner=owner_checked(claim['owner']),generation=2,
            claim=canonical(claim),grant=canonical(grant),retired=False))
        current,statements,execute=[],[],r._execute
        core._current=lambda *value:current.append(value)
        def counted(query,values=()):
            statements.append(query);return execute(query,values)
        with patch.object(r,'_execute',counted):self.assertEqual(dispatch_check(core,claim['slot']),grant)
        self.assertEqual((len(statements),current),(1,[(claim,grant)]))
        # ADR 0281 amendment of 2026-11-12: the view is kept, so the next check reads nothing. A shared
        # write of another run keeps it; a committed write of this run, or any other write, makes it stale.
        with r.transaction(shared=True):r.retire_run(str(uuid4()))
        with patch.object(r,'_execute',counted):self.assertEqual(dispatch_check(core,claim['slot']),grant)
        self.assertEqual(len(statements),1)
        # A renewal is kept in memory and writes no row (ADR 0281 amendment of 2026-11-12); a restart retires it.
        renewed=core._grant(claim,dict(session=dict(session_epoch=2,**expires),applied=dict(binding=self.company,revision=8,**expires)),
                            now+30,2,('bot:dispatch',))
        with r.transaction(shared=True):self.assertTrue(r.renew_run(claim['slot'],canonical(renewed)))
        with patch.object(r,'_execute',counted):self.assertEqual(dispatch_check(core,claim['slot']),renewed)
        self.assertEqual(len(statements),2)
        with r.transaction(readonly=True):self.assertEqual(r.run(claim['slot'])['grant'],canonical(renewed))
        self.assertEqual(self.operator.execute('SELECT "grant" FROM node_process.runs WHERE run=%s',
                                               (claim['slot'],)).fetchone()[0],canonical(grant))
        self.seal_row(None,dict(seal,owner=owner_checked(claim['owner'])))
        with self.assertRaisesRegex(ProviderDenied,'sealed'):dispatch_check(core,claim['slot'])
        self.assertEqual(len(current),3)
        # ADR 0255 amendment of 2026-11-10: a records transaction runs with the six settings,
        # which a connection gets once for each schema and keeps after a rolled-back transaction.
        with r.transaction(readonly=True):
            self.assertEqual([r._execute('SHOW '+name).fetchone()[0] for name in ('statement_timeout','search_path')],
                             ['5s','pg_catalog,node_process'])
        from .runtime_postgresql_schema import apply_connection_settings
        connection=self.connect();self.addCleanup(connection.close)
        sent,execute=[],connection.execute
        def counted(query,*args,**kwargs):
            sent.append(query);return execute(query,*args,**kwargs)
        with patch.object(connection,'execute',counted):
            for schema in ('node_process','node_process','content_service','content_service'):
                apply_connection_settings(connection,schema)
        self.assertEqual(len(sent),2)  # 2 statements for 4 calls across 2 schemas.
        with self.assertRaises(RuntimeError),connection.transaction():raise RuntimeError
        self.assertEqual([connection.execute('SHOW '+name).fetchone()[0] for name in
                          ('lock_timeout','statement_timeout','transaction_timeout','idle_in_transaction_session_timeout',
                           'search_path','synchronous_commit')],['1s','5s','5s','10s','pg_catalog,content_service','on'])
        # ADR 0281 amendment of 2026-11-10: a dispatch retire locks the configuration row FOR SHARE,
        # so it does not wait for another dispatch write; with FOR UPDATE it waits out lock_timeout.
        from .node_process_operations import dispatch_handle
        from .synchronized import KeyedLock,SharedLock
        other=self.new_records();self.addCleanup(other.close)
        core.records,core.lock,core.writers,core.db=other,SharedLock(),KeyedLock(),object()
        core.controller_uid,core.reader_uids=os.getuid(),frozenset()
        with r.transaction(shared=True):
            self.assertIs(dispatch_handle(core,{'action':'retire','run':claim['slot']},os.getuid()),True)

    def test_queries_require_checked_transactions_and_fixed_page_bounds(self):
        from copy import deepcopy
        from unittest.mock import patch
        import psycopg
        with self.assertRaises(ProviderDenied):self.records.group('dispatch')
        with self.assertRaises(ProviderDenied),self.records.transaction():self.records.run_page(limit=129)
        # One fresh header read checks the node, launch assignment and every service group. A later
        # read transaction does not read it again until an exclusive write of this process, such as a bind
        # or a drain, could have changed the groups.
        self.records.__dict__.pop('_binding_checked', None)
        with patch.object(self.records, '_execute', wraps=self.records._execute) as queries:
            with self.records.transaction(readonly=True):pass
            self.assertEqual(len(queries.call_args_list), 1)
            with self.records.transaction(readonly=True):pass
            self.assertEqual(len(queries.call_args_list), 1)
            with self.records.transaction():pass
            calls = len(queries.call_args_list)
            with self.records.transaction(readonly=True):pass
            self.assertEqual(len(queries.call_args_list), calls + 1)
        # A write transaction still locks its configuration row, against a dispatch write too.
        with self.records.transaction():
            for mode in ('UPDATE', 'SHARE'):
                with self.subTest(mode=mode), self.assertRaises(psycopg.errors.LockNotAvailable), \
                        self.operator.transaction():
                    self.operator.execute("SET LOCAL lock_timeout='50ms'")
                    self.operator.execute('SELECT store FROM node_process.configuration FOR ' + mode)
        # ADR 0281 amendment of 2026-11-10: a dispatch write locks it FOR SHARE, so another
        # dispatch write does not wait, and every other writer (FOR UPDATE) still does.
        with self.records.transaction(shared=True):
            with self.operator.transaction():
                self.operator.execute("SET LOCAL lock_timeout='50ms'")
                self.operator.execute('SELECT store FROM node_process.configuration FOR SHARE')
            with self.assertRaises(psycopg.errors.LockNotAvailable), self.operator.transaction():
                self.operator.execute("SET LOCAL lock_timeout='50ms'")
                self.operator.execute('SELECT store FROM node_process.configuration FOR UPDATE')
            # A row lock has no queue. The store's advisory lock queues writers: while a FOR UPDATE
            # writer waits, a new dispatch write waits behind it, so a stream of them cannot starve it.
            from concurrent.futures import ThreadPoolExecutor
            import time
            other=self.new_records();self.addCleanup(other.close)
            pool=ThreadPoolExecutor(max_workers=1);self.addCleanup(pool.shutdown)
            def write():
                with other.transaction():pass
            # Budget: the writer has the 1 s lock_timeout of the records, so the main thread finds it,
            # fails its 50 ms request and commits well inside that second. Only this key of this database counts.
            key=self.records.writer_key&0xFFFFFFFFFFFFFFFF
            waiting=pool.submit(write);deadline=time.monotonic()+.9
            while not self.operator.execute("SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND NOT granted "
                    "AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) "
                    "AND classid=%s::oid AND objid=%s::oid AND objsubid=1",(key>>32,key&0xFFFFFFFF)).fetchone()[0]:
                self.assertLess(time.monotonic(),deadline,'The writer does not wait on the store advisory lock.')
                time.sleep(.01)
            with self.assertRaises(psycopg.errors.LockNotAvailable), self.operator.transaction():
                self.operator.execute("SET LOCAL lock_timeout='50ms'")
                self.operator.execute('SELECT pg_advisory_xact_lock_shared(%s)',(self.records.writer_key,))
        waiting.result(timeout=5)
        with self.assertRaises(ProviderDenied),self.records.transaction(readonly=True,shared=True):pass
        variants = []
        for field in ('node', 'launch_binding', 'store'):
            binding = deepcopy(self.binding);binding[field] = str(uuid4());variants.append(binding)
        for field in ('role', 'identity', 'service'):
            binding = deepcopy(self.binding);binding['groups'][0][field] = str(uuid4());variants.append(binding)
        binding = deepcopy(self.binding);binding['groups'].pop();variants.append(binding)
        for binding in variants:
            records = self.new_records()
            records.expected = binding
            records.store = binding['store']
            try:
                for readonly in (True, False):
                    with self.subTest(binding=binding, readonly=readonly), self.assertRaises(ProviderDenied):
                        with records.transaction(readonly=readonly):pass
            finally:records.close()

        # Unified node.node_process_* SQL rewriter, detection, zero-privilege table checks, and runtime path.
        from .node_process_database import _node_process_is_unified
        from .node_process_postgresql import (
            ConcurrentUnifiedNodeProcessRecords,
            DISPATCH_VIEW,
            UnifiedNodeProcessRecords,
            _rewrite_node_process_sql,
        )
        from .runtime_postgresql_schema import forget_verified_schemas
        from psycopg import sql
        from testing.postgresql_test_support import create_database

        self.assertEqual(
            _rewrite_node_process_sql(_rewrite_node_process_sql(DISPATCH_VIEW)),
            _rewrite_node_process_sql(DISPATCH_VIEW),
        )
        self.assertIn('ON CONFLICT(store,tenant) DO NOTHING', _rewrite_node_process_sql(
            'INSERT INTO node_process.authorities(tenant) VALUES (%s) ON CONFLICT(tenant) DO NOTHING'
        ))
        self.assertIn('COALESCE(node.node_process_runs.retired_at,%s)', _rewrite_node_process_sql(
            "INSERT INTO node_process.runs(run,retired_at) VALUES (%s,%s) "
            "ON CONFLICT(run) DO UPDATE SET retired_at=COALESCE(node_process.runs.retired_at,%s)"
        ))
        self.assertIn("'node_process.runs'", _rewrite_node_process_sql(
            "SELECT 'node_process.runs', run FROM node_process.runs"
        ))
        self.assertFalse(_node_process_is_unified(self.connect))

        u_db = 'u_np_' + uuid4().hex
        u_role = 'u_np_' + uuid4().hex[:16]
        u_binding = deepcopy(self.binding)
        u_binding['store'] = str(uuid4())
        u_binding['runtime_role'] = u_role
        u_pw = self.params['password']
        self.admin.execute(create_database(u_db))
        self.admin.execute(
            sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION').format(
                sql.Identifier(u_role), sql.Literal(u_pw),
            )
        )
        def _cleanup_u_np():
            self.admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(u_db)))
            self.admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(u_role)))
        self.addCleanup(_cleanup_u_np)

        def u_np_connect():
            return psycopg.connect(
                **(self.params | {'user': u_role, 'password': u_pw, 'sslmode': 'verify-full',
                                  'sslrootcert': dezk_env.require('DEZK_TEST_POSTGRESQL_CA'),
                                  'require_auth': 'scram-sha-256'}),
                dbname=u_db, autocommit=True,
            )

        with psycopg.connect(**self.params, dbname=u_db, autocommit=True) as setup_db:
            setup_db.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(u_db)))
            setup_db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
            setup_db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(u_db), sql.Identifier(u_role)))
            setup_db.execute('CREATE SCHEMA node')
            setup_db.execute('REVOKE ALL ON SCHEMA node FROM PUBLIC')
            setup_db.execute(
                'CREATE TABLE node.node_process_configuration ('
                'store uuid NOT NULL PRIMARY KEY, database_identity uuid NOT NULL, '
                'schema_version integer NOT NULL, epoch bigint NOT NULL, runtime_role text NOT NULL, '
                'node uuid NOT NULL, launch_binding text NOT NULL)'
            )
            setup_db.execute(
                'CREATE FUNCTION node.node_process_store() RETURNS uuid LANGUAGE sql STABLE SET search_path = pg_catalog '
                'AS $$ SELECT store FROM node.node_process_configuration WHERE runtime_role = current_user $$'
            )
            setup_db.execute(
                'CREATE TABLE node.node_process_authorities ('
                'tenant uuid NOT NULL, binding text NOT NULL, required_revision bigint NOT NULL, '
                'candidate bytea NULL, store uuid NOT NULL DEFAULT node.node_process_store(), '
                'PRIMARY KEY (store, tenant))'
            )
            setup_db.execute(
                'CREATE TABLE node.node_process_service_groups ('
                'role text NOT NULL, identity uuid NOT NULL UNIQUE, service text NOT NULL, '
                'incarnation uuid NULL, drain uuid NULL, store uuid NOT NULL DEFAULT node.node_process_store(), '
                'PRIMARY KEY (store, role))'
            )
            setup_db.execute(
                'CREATE TABLE node.node_process_generation_seals ('
                'owner text NOT NULL, generation bigint NOT NULL, command uuid NOT NULL, '
                'incarnation uuid NOT NULL, group_role text NOT NULL, '
                'store uuid NOT NULL DEFAULT node.node_process_store(), '
                'PRIMARY KEY (store, group_role, owner, generation))'
            )
            setup_db.execute(
                'CREATE TABLE node.node_process_activities ('
                'activity uuid NOT NULL, owner text NOT NULL, generation bigint NOT NULL, '
                'run uuid NOT NULL, action text NOT NULL, state text NOT NULL, receipt text NULL, '
                'repair text NULL, repair_state text NULL, group_role text NOT NULL, '
                'store uuid NOT NULL DEFAULT node.node_process_store(), PRIMARY KEY (store, group_role, activity))'
            )
            setup_db.execute(
                'CREATE TABLE node.node_process_runs ('
                'run uuid NOT NULL, owner text NULL, generation bigint NULL, claim text NOT NULL, '
                '"grant" text NOT NULL, retired boolean NOT NULL, retired_at double precision NULL, '
                'store uuid NOT NULL DEFAULT node.node_process_store(), PRIMARY KEY (store, run))'
            )
            setup_db.execute(
                'CREATE FUNCTION node.node_process_preserve_node() RETURNS trigger '
                'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ BEGIN RETURN NEW; END; $$'
            )
            setup_db.execute(
                'CREATE FUNCTION node.node_process_preserve_run_tombstone() RETURNS trigger '
                'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ BEGIN RETURN OLD; END; $$'
            )
            for tbl, tname in (
                ('configuration', 'node_guard_configuration'),
                ('authorities', 'node_guard_authorities'),
                ('service_groups', 'node_guard_service_groups'),
                ('generation_seals', 'node_guard_generation_seals'),
                ('activities', 'node_guard_activities'),
                ('runs', 'node_guard_runs'),
            ):
                setup_db.execute(
                    f'CREATE TRIGGER {tname} BEFORE UPDATE ON node.node_process_{tbl} '
                    'FOR EACH ROW EXECUTE FUNCTION node.node_process_preserve_node()'
                )
            setup_db.execute(
                'CREATE TRIGGER node_guard_runs_delete BEFORE DELETE ON node.node_process_runs '
                'FOR EACH ROW EXECUTE FUNCTION node.node_process_preserve_run_tombstone()'
            )
            setup_db.execute(
                'REVOKE ALL ON FUNCTION node.node_process_store(), node.node_process_preserve_node(), '
                'node.node_process_preserve_run_tombstone() FROM PUBLIC'
            )
            for tbl in ('configuration', 'authorities', 'service_groups', 'generation_seals', 'activities', 'runs'):
                fq = f'node.node_process_{tbl}'
                setup_db.execute(f'ALTER TABLE {fq} ENABLE ROW LEVEL SECURITY')
                setup_db.execute(f'ALTER TABLE {fq} FORCE ROW LEVEL SECURITY')
                if tbl == 'configuration':
                    setup_db.execute(
                        f'CREATE POLICY node_process_{tbl}_role_isolation ON {fq} AS PERMISSIVE FOR ALL '
                        'USING (runtime_role = current_user) WITH CHECK (runtime_role = current_user)'
                    )
                else:
                    setup_db.execute(
                        f'CREATE POLICY node_process_{tbl}_role_isolation ON {fq} AS PERMISSIVE FOR ALL '
                        f'USING (EXISTS (SELECT 1 FROM node.node_process_configuration cfg WHERE cfg.runtime_role = current_user AND cfg.store = {fq}.store)) '
                        f'WITH CHECK (EXISTS (SELECT 1 FROM node.node_process_configuration cfg WHERE cfg.runtime_role = current_user AND cfg.store = {fq}.store))'
                    )
            setup_db.execute(sql.SQL('GRANT USAGE ON SCHEMA node TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(sql.SQL('GRANT EXECUTE ON FUNCTION node.node_process_store() TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(sql.SQL('GRANT SELECT, UPDATE(launch_binding) ON node.node_process_configuration TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(sql.SQL('GRANT SELECT, INSERT, UPDATE(candidate, required_revision) ON node.node_process_authorities TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(sql.SQL('GRANT SELECT ON node.node_process_service_groups TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(sql.SQL('GRANT SELECT ON node.node_process_generation_seals TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(sql.SQL('GRANT SELECT, INSERT, DELETE, UPDATE(claim, generation, "grant", owner, retired, retired_at) ON node.node_process_runs TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(
                'INSERT INTO node.node_process_configuration VALUES (%s,%s,2,1,%s,%s,%s)',
                (u_binding['store'], u_binding['database_identity'], u_role, self.node, u_binding['launch_binding']),
            )
            setup_db.execute(
                'INSERT INTO node.node_process_service_groups VALUES (%s,%s,%s,NULL,NULL,%s)',
                ('dispatch', u_binding['groups'][0]['identity'], 'node-dispatch', u_binding['store']),
            )
            self.assertTrue(_node_process_is_unified(u_np_connect))
            forget_verified_schemas()
            u_np = ConcurrentUnifiedNodeProcessRecords(
                u_np_connect, binding=u_binding, database_identity=u_binding['database_identity'],
                store=u_binding['store'], runtime_role=u_role, epoch=1,
            )
            try:
                self.assertIsInstance(u_np, UnifiedNodeProcessRecords)
                run_id = str(uuid4())
                with u_np.transaction():
                    u_np.enroll_authority(self.company)
                    u_np.insert_run({
                        'run': run_id, 'owner': json.dumps(self.company, sort_keys=True),
                        'generation': 1, 'claim': '{"slot":1}', 'grant': '{}', 'retired': False,
                    })
                    u_np.retire_run(run_id, now=100.0)
                    self.assertEqual(u_np.purge_runs(200.0, 200.0), 1)
                self.assertIsNone(u_np.dispatch_view(run_id)['run'])
            finally:
                u_np.close()

            setup_db.execute('CREATE POLICY evil_np_allow ON node.node_process_runs FOR SELECT USING (true)')
            forget_verified_schemas()
            with self.assertRaises(ProviderDenied):
                UnifiedNodeProcessRecords(
                    u_np_connect, binding=u_binding, database_identity=u_binding['database_identity'],
                    store=u_binding['store'], runtime_role=u_role, epoch=1,
                )

    def test_current_authority_reopen_never_infers_applied_enforcement(self):
        from unittest.mock import patch
        from .node_authority import NodeAuthorityBinding
        from .node_authority_runtime import DurableNodeAuthority
        from .test_node_authority import NodeAuthorityFixture,Enforcer
        fixture=NodeAuthorityFixture();fixture.setUp();fixture.binding=NodeAuthorityBinding(**self.company)
        candidate=fixture.document().encode()
        with TemporaryDirectory() as directory:
            records=self.new_records()
            with patch('sqlite3.connect',side_effect=AssertionError('Current authority opened SQLite')):
                store=DurableNodeAuthority(directory,fixture.binding,records=records,wall_ms=lambda:fixture.now)
            try:
                store.install(candidate,Enforcer())
                self.assertEqual(store.applied().revision,8)
                store.require_revision(9)
            finally:store.close()
            records=self.new_records()
            with patch('sqlite3.connect',side_effect=AssertionError('Current authority reopened SQLite')):
                reopened=DurableNodeAuthority(directory,fixture.binding,records=records,wall_ms=lambda:fixture.now)
            try:
                with self.assertRaises(ProviderDenied):reopened.applied()
                with records.transaction(readonly=True):
                    self.assertEqual(records.authority(self.tenant)['required_revision'],9)
                    self.assertEqual(records.authority(self.tenant)['candidate'],candidate)
            finally:reopened.close()


from django.db import connection
from testing.service_schema_test_support import ServiceDatabaseFixture


class NodeProcessPostgreSQLFixture(ServiceDatabaseFixture):
    """The node-process records on the private PostgreSQL database; the commercial edition tests its isolated restore on it."""
    fixture_service, fixture_schema = 'node-process', 'node_process'

    def setUp(self):
        self.operator.execute('TRUNCATE node_process.activities,node_process.generation_seals,node_process.runs,'
                              'node_process.authorities,node_process.service_groups,node_process.configuration')
        self.node, self.tenant = str(uuid4()), str(uuid4())
        self.company = dict(node=self.node,tenant=self.tenant,tenant_epoch=str(uuid4()))
        self.binding = dict(schema=2,database_identity=str(uuid4()),store=str(uuid4()),epoch=1,
                            runtime_role=self.role,node=self.node,
                            launch_binding=json.dumps(self.company,sort_keys=True,separators=(',',':')),
                            groups=[dict(role='dispatch',identity=str(uuid4()),service='node-dispatch')])
        b=self.binding
        self.operator.execute('INSERT INTO node_process.configuration VALUES (%s,%s,2,1,%s,%s,%s)',
            (b['store'],b['database_identity'],b['runtime_role'],self.node,b['launch_binding']))
        for group in b['groups']:
            self.operator.execute('INSERT INTO node_process.service_groups(role,store,identity,service,incarnation,drain) '
                'VALUES (%s,%s,%s,%s,NULL,NULL)',(group['role'],b['store'],group['identity'],group['service']))
        from .node_process_postgresql import PostgreSQLNodeProcessRecords
        self.records=PostgreSQLNodeProcessRecords(self.connect,binding=b,database_identity=b['database_identity'],
                                                  store=b['store'],runtime_role=b['runtime_role'],epoch=1)
        self.addCleanup(self.records.close)

    def new_records(self,binding=None):
        from .node_process_postgresql import PostgreSQLNodeProcessRecords
        b=binding or self.binding
        return PostgreSQLNodeProcessRecords(self.connect,binding=b,database_identity=b['database_identity'],
                                             store=b['store'],runtime_role=b['runtime_role'],epoch=1)


@skipUnless(connection.vendor == 'postgresql' and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'),
            'Actual private verified-TLS PostgreSQL required.')
class CurrentNodeProcessPostgreSQLTests(NodeProcessPostgreSQLFixture, NodeProcessCases, TestCase):
    @skipUnless(dezk_env.get('DEZK_NATIVE_NODE_PROCESS')=='1',
                'Protected node world requires the private root profile selection.')
    def test_protected_node_world_capability_and_alias_refusal(self):
        import time
        from dataclasses import replace
        from hashlib import sha256
        from .node_authority import NodeAuthorityBinding,SubjectAuthority
        from .test_node_authority import NodeAuthorityFixture
        from testing.node_process_test_support import verify_protected_node_world
        fixtures=[]
        for index in range(2):
            current=NodeAuthorityFixture();current.setUp();current.now=int(time.time()*1000)
            current.binding=(NodeAuthorityBinding(**self.company) if index==0 else
                NodeAuthorityBinding(self.node,str(uuid4()),str(uuid4())))
            current.policy=SubjectAuthority(current.subject,('bot:dispatch','model:respond'),(),(),())
            current.digest=sha256(('native-node-session-'+str(index)).encode()).hexdigest()
            current.session=replace(current.session,session_digest=current.digest,expires_at_ms=current.now+60000,
                                    csrf='synthetic-native-node-csrf')
            fixtures.append(current)
        verify_protected_node_world(self,fixtures[0].document().encode().decode('ascii'),
                                    fixtures[1].document().encode().decode('ascii'))
