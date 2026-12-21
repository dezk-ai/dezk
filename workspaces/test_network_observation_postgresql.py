"""Real isolated service-role PostgreSQL tests for ADR 0198; no deployment."""
import hashlib
from pathlib import Path
import json
import os
import tempfile
import subprocess
import threading
import time
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import SimpleTestCase
import psycopg
from psycopg import sql

from .firecracker import ProviderDenied
from testing.postgresql_test_support import PrivateSchemaDatabase, install_service_fixture
from testing.postgresql_test_support import counted_connections
from .runtime_postgresql_schema import forget_verified_schemas
from .network_observation import REFUSAL
from .service_schema_current import CurrentNetworkObservationStore
from .network_observation import BatchedObservations, NetworkObservationService
from .network_observation_database import ObservationConnectionFactory
from .network_observation import RETENTION_SECONDS, address_destination
from .current_leaf_selection import current_binding
from .network_observation_selection import open_observation_store, publish_record
from .network_observation_fence import ObservationSourceGuard, marker_path
from .test_network_observation_database import synthetic_root_metadata
from control_plane import dezk_env


NOW = 2_000_000_000
DIGEST = "a" * 64


class ObservationBehaviorTests:
    def record(self, destination="docs.example.com", *, now=NOW, kind="hostname", reason="not-granted",
               revision=2, subject=None, tenant=None, store=None):
        return (store or self.store).record(
            tenant=tenant or self.tenant, subject=subject or self.subject, policy_revision=revision,
            policy_digest=DIGEST, kind=kind, destination=destination, reason=reason, now=now)

    def test_repeated_flows_increment_one_row_with_first_and_last_seen(self):
        self.assertEqual(self.record(now=NOW), "recorded")
        self.assertEqual(self.record(now=NOW + 5), "recorded")
        self.assertEqual(self.record(now=NOW + 2), "recorded")
        report = self.store.report(self.tenant, policy_revision=2, since=NOW)
        self.assertEqual(report, {"rows": [{
            "subject": self.subject, "kind": "hostname", "destination": "docs.example.com",
            "reason": "not-granted", "count": 3, "first_seen": NOW, "last_seen": NOW + 5}],
            "overflow": 0, "rows_total": 1})
        # The generation child counts in memory and writes one transaction at most each interval.
        batched = BatchedObservations(self.new_store(), interval=60)
        self.assertEqual(self.record(now=NOW + 7, store=batched), "pending")
        self.assertEqual(self.record(now=NOW + 6, store=batched), "pending")
        self.assertEqual(self.record("new.example.com", now=NOW + 6, store=batched), "pending")
        self.assertEqual(self.store.report(self.tenant, policy_revision=2, since=NOW)["rows_total"], 1)
        batched.close()
        rows = self.store.report(self.tenant, policy_revision=2, since=NOW)["rows"]
        self.assertEqual([(r["destination"], r["count"], r["first_seen"], r["last_seen"]) for r in rows], [
            ("docs.example.com", 5, NOW, NOW + 7), ("new.example.com", 1, NOW + 6, NOW + 6)])

    def test_the_report_orders_by_count_then_destination_and_filters_by_revision_and_since(self):
        for _ in range(2):
            self.record("b.example.com", now=NOW + 1)
        self.record("a.example.com", now=NOW + 1)
        self.record("c.example.com", now=NOW + 1)
        self.record("old.example.com", now=NOW - 1)
        self.record(address_destination("203.0.113.9", 443), kind="address", reason="restricted", revision=3,
                    now=NOW + 1)
        self.store.record(tenant=str(uuid4()), subject=self.subject, policy_revision=2, policy_digest=DIGEST,
                          kind="hostname", destination="other.example.com", reason="restricted", now=NOW + 1)
        report = self.store.report(self.tenant, policy_revision=2, since=NOW)
        self.assertEqual([(row["destination"], row["count"]) for row in report["rows"]],
                         [("b.example.com", 2), ("a.example.com", 1), ("c.example.com", 1)])
        self.assertEqual(report["rows_total"], 3)
        limited = self.store.report(self.tenant, policy_revision=2, since=NOW, limit=2)
        self.assertEqual(len(limited["rows"]), 2)
        self.assertEqual(limited["rows_total"], 3)
        self.assertEqual(self.store.report(self.tenant, policy_revision=3, since=NOW)["rows"][0]["destination"],
                         "203.0.113.9:443")

    def test_past_the_tenant_capacity_one_overflow_row_counts_instead_of_failing(self):
        names = ("a", "b", "c", "d", "e", "f")
        for name in names:
            self.record(f"{name}.example.com")
        self.assertEqual(self.record("g.example.com"), "overflow")
        self.assertEqual(self.record("h.example.com"), "overflow")
        self.assertEqual(self.record("a.example.com"), "recorded")  # an existing row still counts
        report = self.store.report(self.tenant, policy_revision=2, since=NOW)
        self.assertEqual(report["rows_total"], 6)
        self.assertEqual(report["overflow"], 2)
        self.assertEqual({row["destination"] for row in report["rows"]}, {f"{name}.example.com" for name in names})
        other = str(uuid4())
        self.assertEqual(self.record("g.example.com", tenant=other), "recorded")  # the cap is per tenant

    def test_rows_expire_after_thirty_days(self):
        self.record("a.example.com", now=NOW)
        self.record("b.example.com", now=NOW + RETENTION_SECONDS)
        self.assertEqual(self.store.expire(NOW + RETENTION_SECONDS), 1)
        self.assertEqual([row["destination"] for row in self.store.report(
            self.tenant, policy_revision=2, since=0)["rows"]], ["b.example.com"])

    def test_the_row_key_is_closed(self):
        for changes in ({"tenant": "tenant"}, {"subject": "x"}, {"kind": "overflow"}, {"reason": "Not Granted"},
                        {"destination": "a b"}, {"revision": 0}):
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                self.record(**changes)
        with self.assertRaises(ProviderDenied):
            self.store.record(tenant=self.tenant, subject=self.subject, policy_revision=2, policy_digest="xyz",
                              kind="hostname", destination="a.example.com", reason="restricted", now=NOW)
        with self.assertRaises(ProviderDenied):
            self.store.report(self.tenant, policy_revision=2, since=NOW, limit=501)

    def test_concurrent_writers_on_separate_connections_lose_nothing(self):
        stores = [self.new_store() for _ in range(4)]
        for store in stores:
            self.addCleanup(store.close)
        errors = []

        def write(store):
            try:
                for index in range(25):
                    self.record(f"host-{index % 5}.example.com", store=store, now=NOW + index)
            except Exception as exc:  # noqa: BLE001 - reported through the assertion
                errors.append(exc)
        threads = [threading.Thread(target=write, args=(store,)) for store in stores]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(errors, [])
        report = self.store.report(self.tenant, policy_revision=2, since=0)
        self.assertEqual(sum(row["count"] for row in report["rows"]), 100)
        self.assertEqual(report["rows_total"], 5)


class ObservationPostgreSQLFixture:
    record = ObservationBehaviorTests.record

    schema_version = 2

    schema_file = 'network_observation_v2.sql'

    verification_queries = 19

    access_target = 'workspaces.runtime_postgresql_schema.read_relation_access'

    records_type = CurrentNetworkObservationStore

    # A profile of this schema version and its fresh selection receipt; an extension's suite of an earlier version
    # names its own profile fields and reads its own receipt schema.
    profile_fields = {'schema_version': 2}

    fresh_selection = True

    databases = {'default'}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        private = PrivateSchemaDatabase.for_class(cls, 'network_observation', 'ap216')
        cls.other = private.login_role('ap216_x', cls.password)
        install_service_fixture(cls, 'network_observation', cls.schema_file)
        cls.operator.execute('CREATE TABLE public.unrelated (value text)')
        for role in (cls.role, cls.other):
            cls.operator.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(cls.database),sql.Identifier(role)))
        r = sql.Identifier(cls.role)
        cls.operator.execute(sql.SQL('GRANT USAGE ON SCHEMA network_observation TO {}').format(r))
        cls.operator.execute(sql.SQL('GRANT SELECT ON network_observation.configuration TO {}').format(r))
        cls.operator.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE ON network_observation.tenant_locks TO {}').format(r))
        cls.operator.execute(sql.SQL('GRANT SELECT,INSERT,DELETE ON network_observation.observations TO {}').format(r))
        cls.operator.execute(sql.SQL('GRANT UPDATE(count,last_seen) ON network_observation.observations TO {}').format(r))

    def setUp(self):
        self.tenant, self.subject = str(uuid4()), str(uuid4())
        self.identity, self.store_id = str(uuid4()), str(uuid4())
        with self.operator.transaction():
            self.operator.execute('TRUNCATE network_observation.observations,network_observation.tenant_locks,network_observation.configuration')
            self.operator.execute('INSERT INTO network_observation.configuration VALUES (%s,%s,%s,6,%s)',
                                  (self.store_id,self.identity,self.schema_version,self.role))
        self.store = self.new_store()
        self.addCleanup(self.store.close)

    def connect_runtime(self, *, role=None):
        return psycopg.connect(**(self.params | {'user':role or self.role,'password':self.password}),
                               dbname=self.database, autocommit=True, connect_timeout=2)

    def new_store(self, **changes):
        # A new store stands for a new process; a warm process does not verify again.
        forget_verified_schemas()
        return self.records_type(self.connect_runtime, **({'database_identity':self.identity,
            'store':self.store_id,'runtime_role':self.role,'capacity':6} | changes))

    def fresh_receipt(self, path, profile, descriptor):
        """The schema 3 receipt of a fresh selection of ``profile``; a further receipt schema is an extension's."""
        return {'schema': 3, 'service': 'network-observation', 'backend': 'postgresql', 'source': str(path),
            'binding': current_binding(profile, 'network-observation'), 'operator': 'operator:fixture',
            'fresh': {'profile_sha256': hashlib.sha256(os.pread(descriptor, 16385, 0)).hexdigest(),
                      'bootstrap': {'attempt': str(path.parent / 'bootstrap'), 'request_sha256': 'a' * 64,
                                    'outcome_sha256': 'b' * 64}}}

    def select(self, path, receipt):
        """Publish ``receipt`` as the selection of ``path``."""
        path.mkdir(mode=0o700)
        publish_record(path / 'selection.json', receipt)
        publish_record(marker_path(path), receipt)
        return marker_path(path)


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql','Requires isolated PostgreSQL.')
class PostgreSQLObservationTests(ObservationBehaviorTests, ObservationPostgreSQLFixture, SimpleTestCase):
    def test_runtime_transaction_arms_its_bound(self):
        from .test_runtime_postgresql_startup import assert_armed_runtime_bound
        with self.store._transaction(readonly=True) as db:
            assert_armed_runtime_bound(self, db)

    def test_batched_driver_failure_keeps_service_refusal_and_closes_connection(self):
        backend = self.store
        forget_verified_schemas()
        with counted_connections(backend) as (_, connections):
            with patch(self.access_target,
                       side_effect=psycopg.OperationalError('synthetic catalog failure')):
                with self.assertRaisesMessage(ProviderDenied, REFUSAL):
                    with backend._transaction(readonly=True):
                        pass
        self.assertEqual(len(connections), 1)
        self.assertTrue(connections[0].closed)

    def test_catalog_verification_runs_once_then_only_the_configuration_row(self):
        backend = self.store
        forget_verified_schemas()
        with counted_connections(backend) as (queries, connections):
            # A warm transaction is the settings statement and the configuration row.
            for expected, checked in ((self.verification_queries, 1), (2, 0)):
                queries.clear()
                with backend._transaction(readonly=True):
                    pass
                self.assertEqual(len(queries), expected)
                self.assertEqual(sum('pg_catalog.has_table_privilege' in q for q in queries), checked)
                self.assertEqual(sum('pg_catalog.has_column_privilege' in q for q in queries), checked)
        self.assertEqual(len(connections), 2)
        self.assertTrue(all(db.closed for db in connections))

        # Unified node.network_observation_* store detection, catalog check, operations, and fail-closed checks.
        from .network_observation_database import _network_observation_is_unified
        from .service_schema_current import UnifiedNetworkObservationStore
        from testing.postgresql_test_support import create_database

        self.assertFalse(_network_observation_is_unified(self.connect_runtime))
        u_db = 'u_obs_' + uuid4().hex
        u_role = 'u_obs_' + uuid4().hex[:16]
        u_store_id = str(uuid4())
        self.admin.execute(create_database(u_db))
        self.admin.execute(
            sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION').format(
                sql.Identifier(u_role), sql.Literal(self.password),
            )
        )
        def _cleanup_u_obs():
            self.admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(u_db)))
            self.admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(u_role)))
        self.addCleanup(_cleanup_u_obs)

        def u_obs_connect():
            return psycopg.connect(**(self.params | {'user': u_role, 'password': self.password}),
                                   dbname=u_db, autocommit=True, connect_timeout=2)

        with psycopg.connect(**self.params, dbname=u_db, autocommit=True) as setup_db:
            setup_db.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(u_db)))
            setup_db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
            setup_db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(u_db), sql.Identifier(u_role)))
            setup_db.execute('CREATE SCHEMA node')
            setup_db.execute('REVOKE ALL ON SCHEMA node FROM PUBLIC')
            setup_db.execute(
                'CREATE TABLE node.network_observation_configuration ('
                'store uuid NOT NULL PRIMARY KEY, database_identity uuid NOT NULL, '
                'schema_version integer NOT NULL, capacity bigint NOT NULL, runtime_role text NOT NULL)'
            )
            setup_db.execute(
                'CREATE TABLE node.network_observation_tenant_locks ('
                'store uuid NOT NULL, tenant text NOT NULL, PRIMARY KEY (store, tenant))'
            )
            setup_db.execute(
                'CREATE TABLE node.network_observation_observations ('
                'store uuid NOT NULL, tenant text NOT NULL, subject text NOT NULL, '
                'policy_revision bigint NOT NULL, policy_digest text NOT NULL, kind text NOT NULL, '
                'destination text NOT NULL, reason text NOT NULL, count bigint NOT NULL, '
                'first_seen bigint NOT NULL, last_seen bigint NOT NULL, '
                'PRIMARY KEY (store, tenant, subject, policy_revision, policy_digest, kind, destination, reason))'
            )
            for tbl in ('network_observation_configuration', 'network_observation_tenant_locks', 'network_observation_observations'):
                setup_db.execute(f'ALTER TABLE node.{tbl} ENABLE ROW LEVEL SECURITY')
                setup_db.execute(f'ALTER TABLE node.{tbl} FORCE ROW LEVEL SECURITY')
                if tbl == 'network_observation_configuration':
                    setup_db.execute(
                        f'CREATE POLICY {tbl}_role_isolation ON node.{tbl} AS PERMISSIVE FOR ALL '
                        'USING (runtime_role = current_user) WITH CHECK (runtime_role = current_user)'
                    )
                else:
                    setup_db.execute(
                        f'CREATE POLICY {tbl}_role_isolation ON node.{tbl} AS PERMISSIVE FOR ALL '
                        f'USING (EXISTS (SELECT 1 FROM node.network_observation_configuration cfg WHERE cfg.runtime_role = current_user AND cfg.store = node.{tbl}.store)) '
                        f'WITH CHECK (EXISTS (SELECT 1 FROM node.network_observation_configuration cfg WHERE cfg.runtime_role = current_user AND cfg.store = node.{tbl}.store))'
                    )
            setup_db.execute(sql.SQL('GRANT USAGE ON SCHEMA node TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(sql.SQL('GRANT SELECT ON node.network_observation_configuration TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(sql.SQL('GRANT SELECT, INSERT, UPDATE ON node.network_observation_tenant_locks TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(sql.SQL('GRANT SELECT, INSERT, DELETE, UPDATE(count, last_seen) ON node.network_observation_observations TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(
                'INSERT INTO node.network_observation_configuration VALUES(%s,%s,2,6,%s)',
                (u_store_id, self.identity, u_role),
            )
            self.assertTrue(_network_observation_is_unified(u_obs_connect))
            forget_verified_schemas()
            u_obs = UnifiedNetworkObservationStore(
                u_obs_connect, database_identity=self.identity, store=u_store_id, runtime_role=u_role, capacity=6,
            )
            try:
                self.assertEqual(u_obs.record(
                    tenant=self.tenant, subject=str(uuid4()), policy_revision=2, policy_digest='a' * 64,
                    kind='hostname', destination='api.example.com', reason='denied', now=100,
                ), 'recorded')
                self.assertEqual(u_obs.report(self.tenant, policy_revision=2, since=0)['rows_total'], 1)
                self.assertEqual(u_obs.expire(200), 1)
            finally:
                u_obs.close()

            setup_db.execute('CREATE POLICY evil_obs_allow ON node.network_observation_observations FOR SELECT USING (true)')
            forget_verified_schemas()
            with self.assertRaises(ProviderDenied):
                UnifiedNetworkObservationStore(
                    u_obs_connect, database_identity=self.identity, store=u_store_id, runtime_role=u_role, capacity=6,
                )

    @skipUnless(dezk_env.get('DEZK_TEST_POSTGRESQL_CA'),
                'Requires the private TLS PostgreSQL qualification server.')
    def test_tls_profile_factory_and_failed_commit_release_shared_slots(self):
        if self.params['host'] != '127.0.0.1':
            self.skipTest('Protected observation transport requires the separate loopback verified-TLS fixture.')
        with tempfile.TemporaryDirectory(prefix='observation-tls-') as temp:
            root = Path(temp)
            ca = root / 'ca.pem'
            ca.write_bytes(Path(dezk_env.require('DEZK_TEST_POSTGRESQL_CA')).read_bytes())
            ca.chmod(0o644)
            budget = root / (self.identity + '-' + self.store_id)
            budget.mkdir(mode=0o700)
            for index in range(2):
                (budget / str(index)).touch(mode=0o600)
            document = {'schema':1, 'service':'network-observation', 'database':self.database,
                'user':self.role, 'password':self.password, 'host':'127.0.0.1',
                'port':int(self.params['port']), 'sslrootcert':str(ca),
                'database_identity':self.identity, 'store':self.store_id, 'capacity':6,
                'budget_directory':str(budget), **self.profile_fields}
            path = root / 'profile.json'
            path.write_text(json.dumps(document)); path.chmod(0o600)
            source_path = root / 'network-observations.sqlite3'
            descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
            try:
                with synthetic_root_metadata(root):
                    factory = ObservationConnectionFactory(descriptor)
                    try:
                        store = factory.open_store()
                        try:
                            self.record(store=store)
                            self.assertEqual(store.report(self.tenant,policy_revision=2,since=0)['rows_total'],1)
                        finally:
                            store.close()
                        first, second = factory(), factory()
                        try:
                            self.assertTrue(first.pgconn.ssl_in_use)
                            with self.assertRaises(ProviderDenied):
                                factory()
                            first.execute('BEGIN')
                            first.execute('SELECT 1')
                            self.operator.execute('SELECT pg_terminate_backend(%s)',(first.info.backend_pid,))
                            with self.assertRaises(psycopg.Error):
                                first.__exit__(None,None,None)
                            # A failed commit releases the lease, while second stays open.
                            with factory() as replacement:
                                self.assertEqual(replacement.execute('SELECT 1').fetchone(),(1,))
                        finally:
                            first.close(); second.close()
                        original = ca.read_bytes()
                        ca.write_text('invalid certificate')
                        for _ in range(3):
                            with self.assertRaises(ProviderDenied):
                                factory()
                        ca.write_bytes(original)
                        with factory() as recovered:
                            self.assertTrue(recovered.pgconn.ssl_in_use)
                        if not self.fresh_selection:
                            return
                        self.select(source_path, self.fresh_receipt(source_path, factory.profile, descriptor))
                        selected = open_observation_store(source_path,descriptor)
                        try:
                            self.assertEqual(selected.report(self.tenant,policy_revision=2,since=0)['rows'][0]['count'],1)
                            # Selection holds the shared guard for its lifetime.
                            with self.assertRaises(ProviderDenied):
                                ObservationSourceGuard(source_path,exclusive=True)
                        finally:
                            selected.close()
                        document['capacity'] = 7
                        path.write_text(json.dumps(document))
                        refused = ObservationConnectionFactory(descriptor)
                        try:
                            with self.assertRaises(ProviderDenied):
                                refused.open_store()
                        finally:
                            refused.close()
                        wrong = os.open(path,os.O_RDONLY|os.O_CLOEXEC)
                        try:
                            with self.assertRaises(ProviderDenied):
                                open_observation_store(source_path,wrong)
                        finally:
                            os.close(wrong)
                    finally:
                        factory.close()
            finally:
                os.close(descriptor)

    def test_grant_options_and_unknown_sequence_rights_refuse(self):
        role = sql.Identifier(self.role)
        for grant, revoke in (
            ('GRANT DELETE ON network_observation.observations TO {} WITH GRANT OPTION',
             'REVOKE GRANT OPTION FOR DELETE ON network_observation.observations FROM {}'),
            ('GRANT UPDATE(count) ON network_observation.observations TO {} WITH GRANT OPTION',
             'REVOKE GRANT OPTION FOR UPDATE(count) ON network_observation.observations FROM {}'),
        ):
            self.operator.execute(sql.SQL(grant).format(role))
            try:
                with self.assertRaisesMessage(ProviderDenied, REFUSAL):
                    self.new_store()
            finally:
                self.operator.execute(sql.SQL(revoke).format(role))
            self.new_store().close()
        self.operator.execute('CREATE SEQUENCE public.validation_probe')
        try:
            self.new_store().close()
            self.operator.execute(sql.SQL('GRANT USAGE ON SEQUENCE public.validation_probe TO {}').format(role))
            with self.assertRaisesMessage(ProviderDenied, REFUSAL):
                self.new_store()
        finally:
            self.operator.execute('DROP SEQUENCE public.validation_probe')
        self.new_store().close()

    def test_wrong_binding_role_and_excess_grants_refuse_without_repair(self):
        for changes in ({'database_identity':str(uuid4())},{'store':str(uuid4())},{'runtime_role':self.other},{'capacity':7}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ProviderDenied,REFUSAL):
                self.new_store(**changes)
        with self.assertRaises(ProviderDenied):
            self.records_type(lambda:self.connect_runtime(role=self.other),
                database_identity=self.identity,store=self.store_id,runtime_role=self.other,capacity=6)
        r=sql.Identifier(self.role)
        self.operator.execute(sql.SQL('GRANT SELECT ON public.unrelated TO {}').format(r))
        try:
            # Grant drift refuses the next store open.
            with self.assertRaises(ProviderDenied):self.new_store()
            self.assertTrue(self.operator.execute('SELECT has_table_privilege(%s,%s,%s)',(self.role,'public.unrelated','SELECT')).fetchone()[0])
        finally:self.operator.execute(sql.SQL('REVOKE SELECT ON public.unrelated FROM {}').format(r))
        self.assertEqual(self.record(),'recorded')
        other_store_id=str(uuid4())
        self.operator.execute('INSERT INTO network_observation.configuration VALUES (%s,%s,%s,6,%s)',
                              (other_store_id,self.identity,self.schema_version,self.role))
        other=self.new_store(store=other_store_id);self.addCleanup(other.close)
        self.record('other-store.example.com',store=other)
        self.assertEqual(self.store.report(self.tenant,policy_revision=2,since=0)['rows_total'],1)
        self.assertEqual(self.store.expire(NOW+1),1)
        self.assertEqual(other.report(self.tenant,policy_revision=2,since=0)['rows_total'],1)

    def test_public_column_schema_and_membership_grants_cannot_expand_the_service(self):
        r, other = sql.Identifier(self.role), sql.Identifier(self.other)
        cases = [
            ('GRANT SELECT ON public.unrelated TO PUBLIC', 'REVOKE SELECT ON public.unrelated FROM PUBLIC'),
            (sql.SQL('GRANT SELECT(value) ON public.unrelated TO {}').format(r), sql.SQL('REVOKE SELECT(value) ON public.unrelated FROM {}').format(r)),
            (sql.SQL('GRANT CREATE ON SCHEMA network_observation TO {}').format(r), sql.SQL('REVOKE CREATE ON SCHEMA network_observation FROM {}').format(r)),
            (sql.SQL('GRANT {} TO {}').format(other,r), sql.SQL('REVOKE {} FROM {}').format(other,r)),
            (sql.SQL('REVOKE UPDATE(count) ON network_observation.observations FROM {}').format(r), sql.SQL('GRANT UPDATE(count) ON network_observation.observations TO {}').format(r)),
        ]
        for grant, undo in cases:
            with self.subTest(grant=str(grant)):
                self.operator.execute(grant)
                try:
                    with self.assertRaises(ProviderDenied):self.new_store()
                finally:self.operator.execute(undo)
        self.assertEqual(self.record(),'recorded')

    def test_runtime_cannot_change_schema_identity_other_tables_or_row_keys(self):
        commands = ['CREATE TABLE network_observation.forbidden(i integer)',
            'UPDATE network_observation.configuration SET capacity=100',
            'SELECT * FROM public.unrelated',
            "UPDATE network_observation.observations SET subject='foreign'",
            'TRUNCATE network_observation.observations']
        for command in commands:
            with self.subTest(command=command), self.connect_runtime() as db:
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):db.execute(command)
        self.assertEqual(self.record(),'recorded')
        with self.connect_runtime() as db:
            with self.assertRaises(psycopg.errors.CheckViolation):
                db.execute('UPDATE network_observation.observations SET count=-1')

    def test_capacity_race_overflow_and_rollback_preserve_counts(self):
        self.operator.execute('UPDATE network_observation.configuration SET capacity=1')
        stores=[self.new_store(capacity=1) for _ in range(4)]
        for store in stores:self.addCleanup(store.close)
        errors=[]
        def write(index, store):
            try:self.record(f'host-{index}.example.com',store=store)
            except Exception as exc:errors.append(type(exc).__name__)
        threads=[threading.Thread(target=write,args=(i,store)) for i,store in enumerate(stores)]
        for thread in threads:thread.start()
        for thread in threads:thread.join(timeout=15)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(errors,[])
        report=stores[0].report(self.tenant,policy_revision=2,since=0)
        self.assertEqual((report['rows_total'],report['overflow']), (1,3))
        original_lock=stores[0]._lock
        def interrupted(db, tenant):
            original_lock(db,tenant)
            raise psycopg.OperationalError('private sentinel')
        with patch.object(stores[0],'_lock',side_effect=interrupted), self.assertRaisesRegex(ProviderDenied,REFUSAL):
            self.record('not-recorded.example.com',store=stores[0])
        self.assertEqual(stores[0].report(self.tenant,policy_revision=2,since=0),report)

    def test_lost_client_transaction_rolls_back_without_creating_a_replay(self):
        db=self.connect_runtime()
        try:
            db.execute('BEGIN')
            db.execute("""INSERT INTO network_observation.observations
                VALUES (%s,%s,%s,2,%s,'hostname','not-committed.example.com','not-granted',1,%s,%s)""",
                (self.store_id,self.tenant,self.subject,DIGEST,NOW,NOW))
            pid=db.info.backend_pid
            self.assertTrue(self.operator.execute('SELECT pg_terminate_backend(%s)',(pid,)).fetchone()[0])
        finally:db.close()
        self.assertEqual(self.store.report(self.tenant,policy_revision=2,since=0)['rows_total'],0)
        self.assertEqual(self.record(),'recorded')
        # A blocked tenant lock returns a closed refusal instead of waiting indefinitely.
        with self.connect_runtime() as lock:
            with lock.transaction():
                lock.execute('SELECT tenant FROM network_observation.tenant_locks WHERE store=%s AND tenant=%s FOR UPDATE',
                             (self.store_id,self.tenant))
                with self.assertRaisesRegex(ProviderDenied,REFUSAL):self.record()
        self.assertEqual(self.store.report(self.tenant,policy_revision=2,since=0)['rows'][0]['count'],1)

    def test_report_is_one_snapshot_and_operation_connections_close(self):
        self.record()
        original=self.store._verify
        changed=[]
        # Use another adapter for the concurrent write, not this patched reader.
        other=self.new_store();self.addCleanup(other.close)
        connections=[]
        def connect():
            db=self.connect_runtime();connections.append(db);return db
        def verify(db):
            original(db)
            if db.execute('SHOW transaction_read_only').fetchone()[0]=='on' and not changed:
                changed.append(True)
                self.record('new.example.com',store=other)
        with patch.object(self.store,'connect',side_effect=connect), patch.object(other,'connect',side_effect=connect):
            with patch.object(self.store,'_verify',side_effect=verify):
                report=self.store.report(self.tenant,policy_revision=2,since=0)
            self.assertEqual(self.store.report(self.tenant,policy_revision=2,since=0)['rows_total'],2)
        self.assertEqual((len(report['rows']),report['rows_total']),(1,1))
        self.assertTrue(connections)
        self.assertTrue(all(db.closed for db in connections))
        # Client closure is immediate. The server observes socket closure later.
        deadline=time.monotonic()+2
        while True:
            active=self.operator.execute('SELECT count(*) FROM pg_stat_activity WHERE datname=%s AND usename=%s',
                                         (self.database,self.role)).fetchone()[0]
            if active==0 or time.monotonic()>=deadline:break
            time.sleep(0.01)
        self.assertEqual(active,0)

    def test_service_uses_protocol_and_connection_loss_is_closed_without_retry(self):
        service=NetworkObservationService(self.store,reader_uids=frozenset({123}),clock=lambda:NOW)
        self.record()
        self.assertEqual(service.handle({'action':'report','tenant':self.tenant,'policy_revision':2,'since':0},123)['rows_total'],1)
        with self.assertRaises(ProviderDenied):
            service.handle({'action':'report','tenant':self.tenant,'policy_revision':2,'since':0},999)
        with patch.object(self.store,'connect',side_effect=psycopg.OperationalError('secret sentinel')) as connect:
            with self.assertRaises(ProviderDenied) as failure:self.record()
            self.assertEqual(str(failure.exception),REFUSAL)
            connect.assert_called_once()
        self.assertEqual(self.store.report(str(uuid4()),policy_revision=2,since=0),{'rows':[],'rows_total':0,'overflow':0})
        self.store.close()
        with self.assertRaises(ProviderDenied):self.record()


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql','Requires isolated PostgreSQL.')
class SelectedObservationSourceTests(ObservationPostgreSQLFixture, SimpleTestCase):
    @skipUnless(dezk_env.get('DEZK_TEST_POSTGRESQL_BIN'),
                'Requires the private PostgreSQL dump and restore tools.')
    def test_isolated_dump_restore_preserves_exact_rows(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='observation-dump-'))) / 'source'
        self.record(); self.record()
        name = 'ap216_restore_' + uuid4().hex
        self.admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        try:
            dump = path.parent / 'observation.dump'
            descriptor = os.open(dump,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            environment = {**os.environ,'PGPASSWORD':self.params['password']}
            binary = Path(dezk_env.require('DEZK_TEST_POSTGRESQL_BIN'))
            arguments = ['--host',self.params['host'],'--port',str(self.params['port']),'--username',self.params['user']]
            with os.fdopen(descriptor,'wb') as output:
                subprocess.run([str(binary/'pg_dump'),*arguments,'--format=custom','--schema=network_observation',
                                '--dbname',self.database],env=environment,stdout=output,stderr=subprocess.PIPE,check=True,timeout=30)
            subprocess.run([str(binary/'pg_restore'),*arguments,'--exit-on-error','--dbname',name,str(dump)],
                           env=environment,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=30)
            with psycopg.connect(**self.params,dbname=name,autocommit=True) as restored:
                original = self.operator.execute('TABLE network_observation.observations').fetchall()
                self.assertEqual(restored.execute('TABLE network_observation.observations').fetchall(),original)
                self.assertEqual(restored.execute('TABLE network_observation.configuration').fetchall(),
                                 self.operator.execute('TABLE network_observation.configuration').fetchall())
                self.assertEqual(restored.execute('TABLE network_observation.tenant_locks').fetchall(),
                                 self.operator.execute('TABLE network_observation.tenant_locks').fetchall())
                restored.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(name)))
                restored.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
                restored.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(name),sql.Identifier(self.role)))
                def connect_restored():
                    return psycopg.connect(**(self.params|{'user':self.role,'password':self.password}),
                                           dbname=name,autocommit=True)
                adapter = self.records_type(connect_restored,database_identity=self.identity,
                    store=self.store_id,runtime_role=self.role,capacity=6)
                try:
                    self.assertEqual(adapter.report(self.tenant,policy_revision=2,since=0)['rows'][0]['count'],2)
                    with connect_restored() as runtime:
                        with self.assertRaises(psycopg.errors.CheckViolation):
                            runtime.execute('UPDATE network_observation.observations SET count=0')
                finally:
                    adapter.close()
                restored.execute('UPDATE network_observation.observations SET count=count+1')
                self.assertEqual(self.operator.execute('TABLE network_observation.observations').fetchall(),original)
        finally:
            self.admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))
