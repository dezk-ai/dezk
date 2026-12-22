"""Selected supervisor ordering/readers with application-test principals.

The private-owner checks use doubles here. Native cases prove actual UID,
profile and process-lease admission; this module makes no OS qualification.
"""
from unittest import TestCase,skipUnless
from unittest.mock import patch

from .firecracker import ProviderDenied
from .hostname_egress_runtime import HostnameEgressSupervisor,component_receipt
from testing.hostname_postgresql_test_support import HostnameParentFixture, POSTGRES


class Adapter:
    def __init__(self,events,prefix):self.events,self.prefix=events,prefix;self.fail_ready=False
    def _call(self,context,method,state):
        self.events.append(self.prefix+'.'+method)
        if method=='ready' and self.fail_ready:raise ProviderDenied('Fixture readiness lost')
        return component_receipt(context,state)
    def deny(self,c):return self._call(c,'deny','packets-denied')
    def withdraw(self,c):return self._call(c,'withdraw','packets-withdrawn')
    def absent(self,c):return self._call(c,'absent','packets-absent' if self.prefix=='packets' else 'services-absent')
    def start(self,c):return self._call(c,'start','services-started')
    def ready(self,c):return self._call(c,'ready','services-ready')
    def stop(self,c):return self._call(c,'stop','services-stopped')


@skipUnless(POSTGRES,'Requires private verified-TLS PostgreSQL.')
class CurrentHostnameSupervisorTests(HostnameParentFixture,TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('workspaces.hostname_egress_runtime._private_root'))
        self.enterContext(patch('workspaces.hostname_egress_runtime._private_file'))
        self.events=[]
        root=self.root/'supervisor';root.mkdir(mode=0o700)
        self.packets,self.services=Adapter(self.events,'packets'),Adapter(self.events,'services')
        self.supervisor=HostnameEgressSupervisor(root,packets=self.packets,services=self.services,records_parent=self.parent)
        self.state=dict(owner=self.context['owner'],generation=self.context['generation'])

    def recorded(self):
        """The supervisor rows of the generation: (state, context). Note: the read-only retirement observation
        of these rows is not in this tree."""
        import json
        rows=self.groups['state'].operator.execute('SELECT state,context FROM hostname_state.supervisor WHERE workspace=%s AND generation=%s',
                                                   (self.state['owner']['workspace'],self.state['generation'])).fetchall()
        return [(state,json.loads(context)) for state,context in rows]

    def preparer(self):
        def directory(path):
            path.mkdir(mode=0o700,exist_ok=True)
            return path
        self.enterContext(patch('workspaces.hostname_egress_world._directory',side_effect=directory))
        self.supervisor._prepare_generation=lambda context:self.parent.prepare_generation(
            context,capacity=8)

    def test_enrollment_is_new_and_never_absence_or_service_permission(self):
        self.preparer()
        self.parent.prepare_generation(self.context,capacity=8)
        self.assertNotIn('absent',[state for state,_ in self.recorded()])
        self.assertEqual(self.events,[])
        self.supervisor.start(self.context)
        self.assertEqual(self.events,['packets.deny','services.start','services.ready','packets.deny'])
        self.assertEqual(self.audit.records,[])  # ADR 0228 rule 7: enrollment is bookkeeping
        self.assertEqual(self.parent.current_enrollment(self.context)['state'],'complete')
        self.supervisor.start(self.context)
        self.assertEqual(self.audit.records,[])
        self.assertNotIn('absent',[state for state,_ in self.recorded()])

    def test_selected_mode_and_confirmed_absence_reject_foreign_owner(self):
        from uuid import uuid4
        from .hostname_egress_runtime import generation_context
        from .hostname_policy_binding import HostnamePolicyBindingStore
        missing=generation_context(dict(self.state,owner=dict(self.state['owner'],workspace=str(uuid4()))),'none')
        with self.subTest(enrollment='missing'):
            with self.assertRaises(ProviderDenied):self.supervisor.fence(missing)
            self.assertEqual(self.events,[])
            bindings=HostnamePolicyBindingStore(self.root/'bindings.sqlite3',records=self.parent.world_records('bindings'))
            try:bindings.fence(owner=missing['owner'],generation=missing['generation'])
            finally:bindings.close()
            self.assertEqual(self.supervisor.fence(missing)['state'],'fenced')
            self.assertEqual(self.events,['packets.withdraw','packets.absent','services.stop','services.absent'])
            self.assertEqual(self.supervisor.absent(missing)['state'],'absent')
            self.assertIsNone(self.supervisor.recorded_mode(missing['owner']['workspace'],missing['generation']))
            with patch.object(self.services,'absent',side_effect=ProviderDenied('Fixture service is still live')):
                with self.assertRaises(ProviderDenied):self.supervisor.fence(missing)
        self.parent.enroll_generation(self.value)
        self.assertEqual(self.supervisor.recorded_mode(self.context['owner']['workspace'],self.context['generation']),'allow-all')
        before=list(self.events)
        with self.subTest(enrollment='conflicting-mode'):
            with self.assertRaises(ProviderDenied):self.supervisor.fence(generation_context(self.state,'none'))
            self.assertEqual(self.events,before)
        self.supervisor.start(self.context)
        self.supervisor.fence(self.context)
        self.assertEqual(self.events[-4:],['packets.withdraw','packets.absent','services.stop','services.absent'])
        self.assertEqual(self.recorded(),[('absent',self.context)])
        # ADR 0229: the next ready generation removes the absent one's egress
        # detail, and keeps its supervisor, store configuration and floor reads.
        namespace=self.context['context_digest'];db=self.groups['state'].operator
        db.execute("INSERT INTO hostname_state.connections(kind,connection_id,workspace,generation,body,state,configuration) VALUES('connections',%s,%s,1,'{}','terminal',%s)",
                   (str(uuid4()),self.context['owner']['workspace'],namespace+':connections'))
        self.preparer()
        following=generation_context(dict(self.state,generation=2),'allow-all')
        self.assertEqual(self.parent.retired_generations(following),[self.context])
        self.supervisor.start(following)
        # A purged generation keeps its supervisor row, and no later boot purges it again.
        self.assertEqual(self.parent.retired_generations(following),[])
        self.assertEqual(db.execute('SELECT count(*) FROM hostname_state.connections WHERE configuration=%s',(namespace+':connections',)).fetchone(),(0,))
        self.assertEqual(db.execute('SELECT count(*) FROM hostname_state.store_configuration WHERE namespace=%s',(namespace,)).fetchone(),(7,))
        self.assertEqual(self.recorded(),[('absent',self.context)])

    def test_lost_state_commit_acknowledgement_retries_to_the_same_complete_enrollment(self):
        # The completion mark commits with the rows, so a retry finds a complete enrollment or none
        # (moved from the commercial hostname state tests, audit 17 N17-CN-1).
        from .hostname_state import enrollment_receipt as receipt
        self.parent.factories['state'].lose_write=1
        with self.assertRaises(ProviderDenied):self.parent.enroll_generation(self.value)
        self.assertEqual(self.parent.enroll_generation(self.value),receipt(self.value))
        self.assertEqual(self.parent.child_selection(self.context)['enrollment'],receipt(self.value))
        self.assertEqual(self.audit.records,[])

    def test_partial_start_keeps_recovering_until_explicit_fence(self):
        self.preparer()
        self.parent.enroll_generation(self.value)
        self.services.fail_ready=True
        with self.assertRaises(ProviderDenied):self.supervisor.start(self.context)
        self.assertNotIn('absent',[state for state,_ in self.recorded()])
        self.services.fail_ready=False
        self.supervisor.fence(self.context)
        self.assertEqual([state for state,_ in self.recorded()],['absent'])

        # Exercise unified node.hostname_state_* schema with forced store-scoped RLS and HostnameParent.
        from types import SimpleNamespace
        from uuid import UUID, uuid4
        import psycopg
        from psycopg import sql
        from control_plane import dezk_env
        from testing.hostname_postgresql_test_support import Factory, Lease
        from testing.postgresql_test_support import create_database
        from testing.unified_node_schema_test_support import hostname_state_ddl
        from .hostname_egress_runtime import generation_context
        from .hostname_state import (HostnameOperation, HostnameParent, PostgreSQLHostnameRecords, StateBackend,
                                     SupervisorJournal, UnifiedHostnameStateBackend, _HOSTNAME_STATE_CONFIG_TABLES,
                                     _UNIFIED_HOSTNAME_STATE_SPEC, _hostname_state_is_unified,
                                     enrollment_configurations, recorded_mode)
        from .runtime_postgresql_schema import forget_verified_schemas

        st_fix = self.groups['state']
        hs_db = 'u_hs_' + uuid4().hex
        hs_role = 'r_' + uuid4().hex
        hs_other_role = 'r_' + uuid4().hex
        hs_pw = uuid4().hex + uuid4().hex
        hs_db_id = str(uuid4())
        hs_store = str(uuid4())
        hs_other_store = str(uuid4())
        st_fix.admin.execute(create_database(hs_db))
        for role_name in (hs_role, hs_other_role):
            st_fix.admin.execute(
                sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE INHERIT NOREPLICATION').format(
                    sql.Identifier(role_name), sql.Literal(hs_pw),
                )
            )

        def _cleanup_hs():
            st_fix.admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(hs_db)))
            for role_name in (hs_role, hs_other_role):
                st_fix.admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role_name)))

        self.addCleanup(_cleanup_hs)

        with psycopg.connect(**st_fix.params, dbname=hs_db, autocommit=True) as hs_setup:
            hs_setup.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(hs_db)))
            hs_setup.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
            hs_setup.execute('CREATE SCHEMA node')
            hs_setup.execute('REVOKE ALL ON SCHEMA node FROM PUBLIC')
            for stmt in hostname_state_ddl():
                hs_setup.execute(stmt)
            for tname in sorted(_UNIFIED_HOSTNAME_STATE_SPEC.columns):
                hs_setup.execute(f'ALTER TABLE node.{tname} ENABLE ROW LEVEL SECURITY')
                hs_setup.execute(f'ALTER TABLE node.{tname} FORCE ROW LEVEL SECURITY')
            hs_setup.execute(
                'CREATE POLICY hostname_state_configuration_role_isolation ON node.hostname_state_configuration '
                'USING (runtime_role = CURRENT_USER) WITH CHECK (runtime_role = CURRENT_USER)'
            )
            for tbl in (
                'binding_windows', 'binding_workspaces', 'generations', 'node_network_denials',
                'pruned_generations', 'superseded_policies', 'superseded_windows', 'supervisor',
            ):
                tname = f'hostname_state_{tbl}'
                expr = (
                    f'EXISTS (SELECT 1 FROM node.hostname_state_configuration cfg '
                    f'WHERE cfg.runtime_role = CURRENT_USER AND cfg.store = {tname}.store)'
                )
                hs_setup.execute(f'CREATE POLICY {tname}_role_isolation ON node.{tname} USING ({expr}) WITH CHECK ({expr})')
            hs_setup.execute(
                'CREATE POLICY hostname_state_store_configuration_role_isolation ON node.hostname_state_store_configuration '
                'USING (EXISTS (SELECT 1 FROM node.hostname_state_supervisor sup '
                'JOIN node.hostname_state_configuration cfg ON cfg.store = sup.store '
                'WHERE cfg.runtime_role = CURRENT_USER AND sup.namespace = hostname_state_store_configuration.namespace)) '
                'WITH CHECK (EXISTS (SELECT 1 FROM node.hostname_state_supervisor sup '
                'JOIN node.hostname_state_configuration cfg ON cfg.store = sup.store '
                'WHERE cfg.runtime_role = CURRENT_USER AND sup.namespace = hostname_state_store_configuration.namespace))'
            )
            for tbl in _HOSTNAME_STATE_CONFIG_TABLES:
                tname = f'hostname_state_{tbl}'
                expr = (
                    'EXISTS (SELECT 1 FROM node.hostname_state_store_configuration sc '
                    'JOIN node.hostname_state_supervisor sup ON sup.namespace = sc.namespace '
                    'JOIN node.hostname_state_configuration cfg ON cfg.store = sup.store '
                    f'WHERE cfg.runtime_role = CURRENT_USER AND sc.identity = {tname}.configuration)'
                )
                hs_setup.execute(f'CREATE POLICY {tname}_role_isolation ON node.{tname} USING ({expr}) WITH CHECK ({expr})')

            for role_name, s_id in ((hs_role, hs_store), (hs_other_role, hs_other_store)):
                hs_setup.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(hs_db), sql.Identifier(role_name)))
                hs_setup.execute(sql.SQL('GRANT USAGE ON SCHEMA node TO {}').format(sql.Identifier(role_name)))
                for raw_tbl in StateBackend.schema_policy.columns:
                    tname = f'hostname_state_{raw_tbl}'
                    rights = sorted(StateBackend.schema_policy.table_privileges[raw_tbl])
                    if rights:
                        hs_setup.execute(sql.SQL(f'GRANT {", ".join(rights)} ON node.{tname} TO {{}}').format(sql.Identifier(role_name)))
                    updates = sorted(StateBackend.schema_policy.updates[raw_tbl])
                    if updates:
                        hs_setup.execute(sql.SQL(f'GRANT UPDATE ({", ".join(updates)}) ON node.{tname} TO {{}}').format(sql.Identifier(role_name)))
                hs_setup.execute(
                    'INSERT INTO node.hostname_state_configuration(singleton,database_identity,store,epoch,schema_version,runtime_role) '
                    'VALUES(true,%s,%s,1,2,%s)',
                    (UUID(hs_db_id), UUID(s_id), role_name),
                )

        def connect_hs(role_name):
            return lambda: psycopg.connect(
                **(st_fix.params | dict(
                    user=role_name, password=hs_pw, sslmode='verify-full',
                    sslrootcert=dezk_env.require('DEZK_TEST_POSTGRESQL_CA'), require_auth='scram-sha-256',
                )),
                dbname=hs_db, autocommit=True,
            )

        forget_verified_schemas()
        self.assertTrue(_hostname_state_is_unified(connect_hs(hs_role)))
        hs_binding = dict(database_identity=hs_db_id, store=hs_store, epoch=1, runtime_role=hs_role)
        hs_other_binding = dict(database_identity=hs_db_id, store=hs_other_store, epoch=1, runtime_role=hs_other_role)
        hs_factory = Factory(SimpleNamespace(group='state', binding=hs_binding, single_connect=connect_hs(hs_role)))
        u_world = self.root / 'unified-world'
        u_world.mkdir(mode=0o700)
        u_parent = HostnameParent(
            {'state': hs_factory}, {'state': Lease()}, {'state': {'profile_fd': 3, 'profile_sha256': 'b' * 64}},
            world_root=str(u_world), enrollment_enabled=True,
        )
        self.addCleanup(u_parent.close)
        ws_u = str(uuid4())
        ctx_u1 = generation_context(dict(owner=dict(tenant=str(uuid4()), subject=str(uuid4()), workspace=ws_u), generation=1), 'allow-all')
        ctx_u2 = generation_context(dict(owner=ctx_u1['owner'], generation=2), 'allow-all')
        req_u1 = dict(
            schema=1,
            run_owner=dict(kind='host-service', service='hostname-egress-parent', world=hs_store, context_digest=ctx_u1['context_digest']),
            attempt=str(uuid4()), context=ctx_u1, configurations=enrollment_configurations(ctx_u1, 8),
        )
        u_rec = PostgreSQLHostnameRecords(connect_hs(hs_role), group='state', kind='supervisor', **hs_binding)
        self.addCleanup(u_rec.close)
        self.assertIsInstance(u_rec.backend, UnifiedHostnameStateBackend)
        self.assertEqual(u_parent.enroll_generation(req_u1)['state'], 'complete')
        self.assertFalse(u_parent.pending_enrollment(ctx_u1))
        self.assertEqual(u_parent.current_enrollment(ctx_u1)['namespace'], ctx_u1['context_digest'])
        self.assertEqual(recorded_mode(u_parent, ws_u, 1), 'allow-all')

        u_journal = SupervisorJournal(u_parent, ctx_u1, serving=True)
        u_journal.set_state('absent')
        u_journal.close()

        # Verify ON CONFLICT upserts, store-kind triggers, retired detail detection (_HOLDS_DETAIL), and purge.
        u_pol = PostgreSQLHostnameRecords(connect_hs(hs_role), group='state', kind='policy', **hs_binding)
        self.addCleanup(u_pol.close)
        with u_pol.transaction():
            u_pol.command(HostnameOperation.POLICY_DENIAL_ADVANCE_NODE_NETWORK_DENIALS_INSERT, (ctx_u1['owner']['tenant'], 2))
            u_pol.command(HostnameOperation.POLICY_DENIAL_ADVANCE_NODE_NETWORK_DENIALS_INSERT, (ctx_u1['owner']['tenant'], 5))
            u_pol.command(HostnameOperation.POLICY_PRUNE_PRUNED_GENERATIONS_INSERT, (ws_u, 1))
            u_pol.command(HostnameOperation.POLICY_PRUNE_PRUNED_GENERATIONS_INSERT, (ws_u, 2))
            self.assertEqual(
                u_pol.command(HostnameOperation.POLICY_PRUNE_PRUNED_GENERATIONS_INSERT, (ws_u, 1)).rowcount,
                1,
            )
        with connect_hs(hs_role)() as rt_hs_db:
            self.assertEqual(rt_hs_db.execute('SELECT count(*) FROM node.hostname_state_configuration').fetchone()[0], 1)
            self.assertEqual(
                rt_hs_db.execute('SELECT count(*) FROM node.hostname_state_configuration WHERE store = %s', (UUID(hs_other_store),)).fetchone()[0],
                0,
            )
            self.assertEqual(rt_hs_db.execute('SELECT revision FROM node.hostname_state_node_network_denials').fetchone()[0], 5)
            self.assertEqual(rt_hs_db.execute('SELECT generation FROM node.hostname_state_pruned_generations').fetchone()[0], 2)

        with psycopg.connect(**st_fix.params, dbname=hs_db, autocommit=True) as hs_setup_conn_ctx:
            hs_setup_conn_ctx.execute(
                "INSERT INTO node.hostname_state_connections(kind,connection_id,workspace,generation,body,state,configuration) "
                "VALUES('connections',%s,%s,1,'{}','terminal',%s)",
                (str(uuid4()), ws_u, ctx_u1['context_digest'] + ':connections'),
            )
        self.assertEqual(u_parent.retired_generations(ctx_u2), [ctx_u1])
        # Under row security each detail table is read by its index, not once in full for each earlier generation.
        from .hostname_state import DETAIL_TABLES, _HOLDS_DETAIL, _rewrite_hostname_state_sql
        with connect_hs(hs_role)() as rt_hs_db, rt_hs_db.transaction():
            rt_hs_db.execute('SET LOCAL enable_seqscan=off')
            plan = '\n'.join(row[0] for row in rt_hs_db.execute('EXPLAIN SELECT 1 FROM ' + _rewrite_hostname_state_sql(
                'hostname_state.supervisor WHERE ' + _HOLDS_DETAIL)))
        self.assertEqual(plan.count(' Index Cond: (configuration = held.configuration)'), len(DETAIL_TABLES), plan)
        self.assertEqual(u_parent.purge_retired_generation(ctx_u1), 1)
        self.assertEqual(u_parent.retired_generations(ctx_u2), [])

        u_other_rec = PostgreSQLHostnameRecords(connect_hs(hs_other_role), group='state', kind='supervisor', **hs_other_binding)
        self.addCleanup(u_other_rec.close)
        with connect_hs(hs_other_role)() as other_hs_db:
            self.assertEqual(other_hs_db.execute('SELECT count(*) FROM node.hostname_state_supervisor').fetchone()[0], 0)
