"""Private controller fixtures; these prove application and database guards."""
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

        # Phase 5.3i-2: unified node.controller_execution_* detection, RLS isolation, trigger checks, and marker advance.
        import json
        from pathlib import Path
        import tempfile
        from psycopg import sql
        from testing.postgresql_test_support import create_database
        from testing.unified_node_schema_test_support import controller_execution_ddl
        from . import controller_execution_schema_generated as _ce_manifest
        from .controller_admission_postgresql import (
            ControllerPolicyRecords,
            ControllerRepairAuditRecords,
            UnifiedControllerBackend,
            _UNIFIED_CONTROLLER_EXECUTION_SPEC,
            _controller_execution_is_unified,
            _rewrite_controller_execution_sql,
        )
        from .controller_database import ControllerConnectionFactory
        from .controller_execution_schema import FINGERPRINT as _LEGACY_CE_FP
        from .controller_records import AdmissionOperation
        from .controller_selection import ControllerSource, selected_marker
        from .policy_decision import compile_terminal_outcome
        from .runtime_postgresql_schema import forget_verified_schemas
        from .test_network_observation_database import synthetic_root_metadata

        self.assertFalse(_controller_execution_is_unified(self.connect))
        self.assertEqual(
            _rewrite_controller_execution_sql(
                "WITH turns AS (SELECT id FROM controller_execution.turns WHERE store=%s) "
                "SELECT 'controller_execution.turns' FROM turns"
            ),
            "WITH turns AS (SELECT id FROM node.controller_execution_turns WHERE store=%s) "
            "SELECT 'controller_execution.turns' FROM turns",
        )

        u_db = 'u_ce_' + uuid4().hex
        u_rt_1 = 'u_ce_r1_' + uuid4().hex[:12]
        u_rt_2 = 'u_ce_r2_' + uuid4().hex[:12]
        u_none = 'u_ce_no_' + uuid4().hex[:12]
        u_store_1 = str(uuid4())
        u_store_2 = str(uuid4())
        u_fleet_1 = str(uuid4())
        u_fleet_2 = str(uuid4())
        self.admin.execute(create_database(u_db))
        for rname in (u_rt_1, u_rt_2, u_none):
            self.admin.execute(
                sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION').format(
                    sql.Identifier(rname), sql.Literal(self.password),
                )
            )

        def _cleanup_unified_ce():
            self.admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(u_db)))
            for rname in (u_rt_1, u_rt_2, u_none):
                self.admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(rname)))

        self.addCleanup(_cleanup_unified_ce)

        ce_tables = tuple(sorted(_ce_manifest.COLUMNS))
        ca_path = dezk_env.get('DEZK_TEST_POSTGRESQL_CA')

        def _connect(role_name, dbname=u_db):
            extra = (
                {}
                if not ca_path
                else {'sslmode': 'verify-full', 'sslrootcert': ca_path, 'require_auth': 'scram-sha-256'}
            )
            return psycopg.connect(
                **(self.params | dict(user=role_name, password=self.password, dbname=dbname, autocommit=True) | extra)
            )

        with psycopg.connect(**(self.params | dict(dbname=u_db, autocommit=True))) as setup_db:
            setup_db.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(u_db)))
            setup_db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
            setup_db.execute('CREATE SCHEMA node')
            setup_db.execute('REVOKE ALL ON SCHEMA node FROM PUBLIC')
            for stmt in controller_execution_ddl():
                setup_db.execute(stmt)
            for tbl in ce_tables:
                setup_db.execute(f'ALTER TABLE node.controller_execution_{tbl} ENABLE ROW LEVEL SECURITY')
                setup_db.execute(f'ALTER TABLE node.controller_execution_{tbl} FORCE ROW LEVEL SECURITY')
            setup_db.execute(
                'CREATE POLICY controller_execution_configuration_role_isolation ON node.controller_execution_configuration '
                'AS PERMISSIVE FOR ALL USING (runtime_role = CURRENT_USER) WITH CHECK (runtime_role = CURRENT_USER)'
            )
            for tbl in ce_tables:
                if tbl == 'configuration':
                    continue
                setup_db.execute(
                    f'CREATE POLICY controller_execution_{tbl}_role_isolation ON node.controller_execution_{tbl} '
                    'AS PERMISSIVE FOR ALL '
                    'USING (EXISTS (SELECT 1 FROM node.controller_execution_configuration cfg '
                    f'WHERE cfg.runtime_role = CURRENT_USER AND cfg.store = node.controller_execution_{tbl}.store)) '
                    'WITH CHECK (EXISTS (SELECT 1 FROM node.controller_execution_configuration cfg '
                    f'WHERE cfg.runtime_role = CURRENT_USER AND cfg.store = node.controller_execution_{tbl}.store))'
                )
            setup_db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(u_db), sql.Identifier(u_none)))
            for role in (u_rt_1, u_rt_2):
                setup_db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(u_db), sql.Identifier(role)))
                setup_db.execute(sql.SQL('GRANT USAGE ON SCHEMA node TO {}').format(sql.Identifier(role)))
                for tbl in ce_tables:
                    rights = sorted(SCHEMA_POLICY.table_privileges[tbl])
                    if rights:
                        setup_db.execute(
                            sql.SQL(f'GRANT {", ".join(rights)} ON node.controller_execution_{tbl} TO {{}}').format(sql.Identifier(role))
                        )
                    updates = sorted(SCHEMA_POLICY.updates[tbl])
                    if updates:
                        setup_db.execute(
                            sql.SQL(f'GRANT UPDATE ({", ".join(updates)}) ON node.controller_execution_{tbl} TO {{}}').format(sql.Identifier(role))
                        )
            for s_id, fl_id, role in ((u_store_1, u_fleet_1, u_rt_1), (u_store_2, u_fleet_2, u_rt_2)):
                setup_db.execute(
                    'INSERT INTO node.controller_execution_configuration'
                    '(store,database_identity,singleton,schema_version,epoch,runtime_role,policy_capacity,repair_capacity) '
                    'VALUES(%s,%s,true,2,1,%s,2097152,1024)',
                    (s_id, self.identity, role),
                )
                setup_db.execute(
                    'INSERT INTO node.controller_execution_fleet_admission(store,identity,next_turn_position) '
                    'VALUES(%s,%s,0)',
                    (s_id, fl_id),
                )

            with self.assertRaises(ProviderDenied):
                _controller_execution_is_unified(lambda: _connect(u_none))
            setup_db.execute('CREATE SCHEMA controller_execution')
            setup_db.execute('CREATE TABLE controller_execution.configuration (store UUID NOT NULL PRIMARY KEY)')
            setup_db.execute(sql.SQL('GRANT USAGE ON SCHEMA controller_execution TO {}').format(sql.Identifier(u_rt_1)))
            setup_db.execute(sql.SQL('GRANT SELECT ON controller_execution.configuration TO {}').format(sql.Identifier(u_rt_1)))
            try:
                with self.assertRaises(ProviderDenied):
                    _controller_execution_is_unified(lambda: _connect(u_rt_1))
            finally:
                setup_db.execute('DROP SCHEMA controller_execution CASCADE')

        self.assertTrue(_controller_execution_is_unified(lambda: _connect(u_rt_1)))
        self.assertTrue(_controller_execution_is_unified(lambda: _connect(u_rt_2)))

        with tempfile.TemporaryDirectory() as td:
            import hashlib
            import os
            from .runtime_postgresql_primitives import _BudgetedConnection
            root = Path(td)
            private_dir = root / 'controller'
            private_dir.mkdir(mode=0o700)
            ca_file = private_dir / 'ca.crt'
            ca_file.write_bytes(Path(ca_path).read_bytes() if ca_path else b'unused')
            ca_file.chmod(0o644)
            budget_dir = private_dir / f'{self.identity}-{u_store_1}-1'
            budget_dir.mkdir(mode=0o700)
            for slot_idx in range(2):
                (budget_dir / str(slot_idx)).touch(mode=0o600)
            prof_path = private_dir / 'controller.json'
            prof_doc = {
                'schema': 1, 'schema_version': 2, 'service': 'controller-admission',
                'database': u_db, 'user': u_rt_1, 'password': self.password,
                'host': '127.0.0.1', 'port': int(self.params['port']),
                'sslrootcert': str(ca_file), 'database_identity': self.identity,
                'store': u_store_1, 'epoch': 1, 'budget_directory': str(budget_dir),
                'fleet_identity': u_fleet_1, 'policy_capacity': 2097152,
            }
            prof_bytes = json.dumps(prof_doc, sort_keys=True).encode('utf-8')
            prof_path.write_bytes(prof_bytes)
            prof_path.chmod(0o600)
            prof_sha = hashlib.sha256(prof_bytes).hexdigest()
            marker_root = private_dir / 'controller.db'
            marker = selected_marker(marker_root)
            marker.write_text(json.dumps({
                'schema': 1, 'service': 'controller-admission', 'profile_sha256': prof_sha,
                'database_identity': self.identity, 'store': u_store_1, 'epoch': 1,
                'fleet_identity': u_fleet_1, 'schema_fingerprint': _LEGACY_CE_FP,
            }, sort_keys=True, separators=(',', ':')) + '\n')
            marker.chmod(0o600)

            original_budgeted_connect = _BudgetedConnection.connect

            def _ci_connect(**kwargs):
                extra = (
                    {}
                    if not ca_path
                    else {'sslmode': 'verify-full', 'sslrootcert': kwargs['sslrootcert'], 'require_auth': 'scram-sha-256'}
                )
                return original_budgeted_connect(
                    **(self.params | dict(
                        user=kwargs['user'], password=kwargs['password'], dbname=kwargs['dbname'],
                        autocommit=kwargs.get('autocommit', True),
                        connect_timeout=kwargs.get('connect_timeout', 2),
                        application_name=kwargs.get('application_name', ''),
                    ) | extra)
                )

            with synthetic_root_metadata(private_dir), patch('os.geteuid', return_value=0), patch(
                'workspaces.runtime_postgresql_primitives._BudgetedConnection.connect',
                side_effect=_ci_connect,
            ):
                forget_verified_schemas()
                fd_1 = os.open(prof_path, os.O_RDONLY | os.O_CLOEXEC)
                try:
                    factory = ControllerConnectionFactory({'profile_fd': fd_1, 'profile_sha256': prof_sha}, expected_uid=0)
                    self.addCleanup(factory.close)
                    self.assertTrue(factory.is_unified())
                finally:
                    try:
                        os.close(fd_1)
                    except OSError:
                        pass
                fd_2 = os.open(prof_path, os.O_RDONLY | os.O_CLOEXEC)
                try:
                    src = ControllerSource(marker_root, {'profile_fd': fd_2, 'profile_sha256': prof_sha})
                    self.addCleanup(src.close)
                    self.assertEqual(src.binding.schema_fingerprint, _UNIFIED_CONTROLLER_EXECUTION_SPEC.catalog_fingerprint)
                    self.assertEqual(json.loads(marker.read_text())['schema_fingerprint'], _UNIFIED_CONTROLLER_EXECUTION_SPEC.catalog_fingerprint)
                finally:
                    try:
                        os.close(fd_2)
                    except OSError:
                        pass

                u_b1 = UnifiedControllerBackend(
                    lambda: _connect(u_rt_1), database_identity=self.identity, store=u_store_1, runtime_role=u_rt_1,
                )
                u_b2 = UnifiedControllerBackend(
                    lambda: _connect(u_rt_2), database_identity=self.identity, store=u_store_2, runtime_role=u_rt_2,
                )
                u_adm1 = ControllerAdmissionRecords(u_b1, fleet_identity=u_fleet_1)
                u_adm2 = ControllerAdmissionRecords(u_b2, fleet_identity=u_fleet_2)
                u_pol1 = ControllerPolicyRecords(u_b1, fleet_identity=u_fleet_1)
                u_rep1 = ControllerRepairAuditRecords(u_b1, fleet_identity=u_fleet_1)
                try:
                    t1_id = str(uuid4())
                    t2_id = str(uuid4())
                    with u_adm1.transaction(exclusive=True):
                        u_adm1.operation(AdmissionOperation.ENQUEUE_INSERT, (t1_id, 'owner-1', json.dumps({'conversation': 'c1'})))
                    with u_adm2.transaction(exclusive=True):
                        u_adm2.operation(AdmissionOperation.ENQUEUE_INSERT, (t2_id, 'owner-2', json.dumps({'conversation': 'c2'})))
                    with u_adm1.transaction(readonly=True):
                        states = u_adm1.operation(AdmissionOperation.STATES_SELECT, ('owner-1', t1_id))
                        self.assertEqual([(r['id'], r['state']) for r in states.rows], [(t1_id, 'queued')])
                        self.assertEqual(u_adm1.operation(AdmissionOperation.STATES_SELECT, ('owner-2', t2_id)).rows, [])
                    req_id = str(uuid4())
                    with u_pol1.transaction():
                        u_pol1.policy_insert((req_id, '{}', 'a' * 64, 1.0))
                        u_pol1.policy_decide(('{"ok":true}', 'b' * 64, req_id))
                        u_pol1.policy_finish((json.dumps(compile_terminal_outcome(state='confirmed', result={'ok': True}, evidence={'src': 'p'})), req_id))
                        self.assertEqual(u_pol1.policy_purge(10.0), 1)
                    with u_rep1.transaction():
                        ev_id = str(uuid4())
                        u_rep1.insert({'event': ev_id, 'request': req_id, 'binding': '{}', 'binding_digest': 'c' * 64, 'status': 'reserved', 'reason': None})
                        u_rep1.outcome(ev_id, req_id, 'completed', 'completed')
                        self.assertEqual(u_rep1.count(), 1)
                    from .controller_admission_postgresql import _rewrite_controller_execution_sql
                    self.assertEqual(
                        _rewrite_controller_execution_sql("SELECT 'link_hosts.install' FROM controller_execution.link_hosts"),
                        "SELECT 'link_hosts.install' FROM node.controller_execution_link_hosts",
                    )
                    self.assertEqual(
                        _rewrite_controller_execution_sql(
                            'INSERT INTO controller_execution.link_hosts (store,host,install,budget_mib) '
                            'VALUES (%s,%s,%s,%s) ON CONFLICT (store,host) DO UPDATE SET budget_mib=EXCLUDED.budget_mib '
                            'WHERE link_hosts.install=EXCLUDED.install RETURNING host'
                        ),
                        'INSERT INTO node.controller_execution_link_hosts (store,host,install,budget_mib) '
                        'VALUES (%s,%s,%s,%s) ON CONFLICT (store,host) DO UPDATE SET budget_mib=EXCLUDED.budget_mib '
                        'WHERE controller_execution_link_hosts.install=EXCLUDED.install RETURNING host',
                    )
                    ws_id, sub_id = str(uuid4()), str(uuid4())
                    with psycopg.connect(**(self.params | dict(dbname=u_db))) as pg_upsert_db:
                        for budget_mib in (4096, 8192):
                            self.assertEqual(
                                pg_upsert_db.execute(
                                    _rewrite_controller_execution_sql(
                                        'INSERT INTO controller_execution.link_hosts '
                                        '(store,host,install,join_digest,join_expires_at,join_used,incarnation,budget_mib) '
                                        'VALUES (%s,%s,%s,NULL,NULL,false,NULL,%s) ON CONFLICT (store,host) DO UPDATE '
                                        'SET budget_mib=EXCLUDED.budget_mib WHERE link_hosts.install=EXCLUDED.install '
                                        'RETURNING budget_mib'
                                    ),
                                    (u_store_1, 'host-0', 'install-1', budget_mib),
                                ).fetchone(),
                                (budget_mib,),
                            )
                        for digest in ('a' * 64, 'b' * 64):
                            self.assertEqual(
                                pg_upsert_db.execute(
                                    _rewrite_controller_execution_sql(
                                        'INSERT INTO controller_execution.link_hosts '
                                        '(store,host,install,join_digest,join_expires_at,join_used,incarnation) '
                                        'VALUES (%s,%s,%s,%s,%s,false,NULL) ON CONFLICT (store,host) DO UPDATE '
                                        'SET join_digest=EXCLUDED.join_digest,join_expires_at=EXCLUDED.join_expires_at,'
                                        'join_used=false WHERE link_hosts.install=EXCLUDED.install AND '
                                        '(link_hosts.join_digest IS DISTINCT FROM EXCLUDED.join_digest OR NOT link_hosts.join_used) '
                                        'RETURNING host'
                                    ),
                                    (u_store_1, 'host-1', 'install-1', digest, 160),
                                ).fetchone(),
                                ('host-1',),
                            )
                        for generation in (1, 2):
                            self.assertEqual(
                                pg_upsert_db.execute(
                                    _rewrite_controller_execution_sql(
                                        'INSERT INTO controller_execution.link_placements '
                                        '(store,workspace,host,tenant,subject,size,generation) '
                                        'VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (store,workspace) DO UPDATE '
                                        'SET host=EXCLUDED.host,size=EXCLUDED.size,generation=EXCLUDED.generation '
                                        'WHERE link_placements.tenant=EXCLUDED.tenant '
                                        'AND link_placements.subject=EXCLUDED.subject RETURNING generation'
                                    ),
                                    (u_store_1, ws_id, 'host-0', u_store_1, sub_id, 'small', generation),
                                ).fetchone(),
                                (generation,),
                            )
                        for dns_used, conn_used in ((2, 3), (5, 1)):
                            self.assertEqual(
                                pg_upsert_db.execute(
                                    _rewrite_controller_execution_sql(
                                        'INSERT INTO controller_execution.link_egress_records '
                                        '(store,kind,host,workspace,item,generation,tenant,subject,body,batch,'
                                        'received_at,dns_used,connection_used) VALUES '
                                        '(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (store,kind,host,workspace,item) '
                                        'DO UPDATE SET dns_used=GREATEST(link_egress_records.dns_used,EXCLUDED.dns_used),'
                                        'connection_used=GREATEST(link_egress_records.connection_used,EXCLUDED.connection_used) '
                                        'RETURNING dns_used,connection_used'
                                    ),
                                    (u_store_1, 'total', 'host-0', ws_id, 'w1', 2, u_store_1, sub_id, '{}', 'b1',
                                     100, dns_used, conn_used),
                                ).fetchone(),
                                (5 if dns_used == 5 else 2, 3),
                            )
                        pg_upsert_db.rollback()
                    with _connect(u_rt_1) as r1_raw:
                        self.assertEqual(r1_raw.execute('SELECT count(*) FROM node.controller_execution_turns').fetchone()[0], 1)
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                            r1_raw.execute('INSERT INTO node.controller_execution_fleet_admission(store,identity) VALUES(%s,%s)', (u_store_2, u_fleet_2))
                    with self.assertRaises(ProviderDenied), u_b1.transaction():
                        u_b1._execute('UPDATE controller_execution.configuration SET policy_capacity=policy_capacity+1 WHERE store=%s', (u_store_1,))
                finally:
                    u_adm1.close()
                    u_adm2.close()
                    u_pol1.close()
                    u_rep1.close()

        with psycopg.connect(**(self.params | dict(dbname=u_db, autocommit=True))) as tamper_db:
            tamper_db.execute('CREATE POLICY evil_ce_53i2 ON node.controller_execution_turns FOR SELECT USING (true)')
        forget_verified_schemas()
        try:
            with self.assertRaises(ProviderDenied):
                UnifiedControllerBackend(
                    lambda: _connect(u_rt_1), database_identity=self.identity, store=u_store_1, runtime_role=u_rt_1,
                )
        finally:
            with psycopg.connect(**(self.params | dict(dbname=u_db, autocommit=True))) as tamper_db:
                tamper_db.execute('DROP POLICY IF EXISTS evil_ce_53i2 ON node.controller_execution_turns')
            forget_verified_schemas()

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
        from .policy_decision import compile_terminal_outcome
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
