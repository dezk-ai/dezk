"""Current connector call contracts on model-defined PostgreSQL."""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
from unittest import TestCase, skipUnless
from uuid import uuid4

import psycopg
from psycopg import sql
from django.conf import settings
from django.db import connection

from testing.postgresql_test_support import create_database
from .connector_call_log import ConnectorCallLog
from .connector_call_records import CallObservation
from .connector_call_postgresql import PostgreSQLCallRecords
from .test_connector_call_log import ConnectorCallLogContract
from testing.provider_schema_test_support import ConnectorRecordsFixture
from control_plane import dezk_env


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql'
            and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'), 'Requires isolated verified-TLS PostgreSQL.')
class CurrentPostgreSQLCallTests(ConnectorRecordsFixture, ConnectorCallLogContract, TestCase):
    databases = {'default'}

    def new_records(self):
        return self.new_provider_records()

    def setUp(self):
        self.bootstrap_provider()
        self.clock = [1_789_000_000.0]
        self.owner = {key:str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.records = self.new_records()
        self.log = ConnectorCallLog.from_records(self.records, clock=lambda:self.clock[0])
        self.addCleanup(self.log.close)

    @contextmanager
    def trace_call_reads(self):
        from testing.postgresql_test_support import counted_connections
        statements = []
        with counted_connections(self.records) as (queries, _):
            yield statements
        statements.extend(query for query in queries if 'FROM connector_calls.calls' in query)

    def test_id_allocation_cannot_pass_a_pending_call_and_floor_survives_purge(self):
        from .firecracker import ProviderDenied
        from .retention import RETENTION_SECONDS
        second = ConnectorCallLog.from_records(self.new_records(), clock=lambda:self.clock[0])
        self.addCleanup(second.close)
        with self.records.transaction():
            observation = CallObservation(self.clock[0], **self.owner, dispatch='pending', provider='example',
                operation='read', arguments='{}', outcome='read', failure=None, citation=None, truncated=0,
                result=None, result_sha256=None, audit_event='pending', grant_handle=None)
            self.assertEqual(self.records.append(observation), 1)
            with self.assertRaises(ProviderDenied):
                second.record(owner=self.owner, dispatch='later', provider='example', operation='read',
                    arguments={}, outcome='read', audit_event='later')
            self.assertEqual(self.operator.execute('SELECT count(*) FROM connector_calls.calls').fetchone()[0], 0)
        self.assertEqual(self.record(), 2)
        self.clock[0] += RETENTION_SECONDS + 1
        self.assertEqual(self.log.purge(), 2)
        self.assertEqual(self.record(), 3)
        with self.connect() as db:
            with self.assertRaises(psycopg.errors.CheckViolation):
                db.execute('UPDATE connector_calls.configuration SET next_id=0')
        self.assertEqual(self.record(), 4)

    def test_append_failure_rolls_back_counter_and_runtime_cannot_change_call_bytes(self):
        from unittest.mock import patch
        from .firecracker import ProviderDenied
        from .runtime_postgresql_profile import BoundedServiceConnectionFactory
        released = []
        class Factory(BoundedServiceConnectionFactory):
            # A clean transaction hands its connection back; a failed one closes it.
            def __init__(self, connect):self.connect = connect
            def __call__(self):return self.connect()
            def release(self, connection):released.append(connection)
        self.records.connect = Factory(self.records.connect)
        execute = self.records._execute
        def fail_insert(query, values=()):
            if query.startswith('INSERT INTO'):raise psycopg.OperationalError('Synthetic insert failure')
            return execute(query, values)
        with patch.object(self.records, '_execute', side_effect=fail_insert), self.assertRaises(ProviderDenied):
            self.record()
        self.assertEqual(released, [])
        self.assertEqual(self.record(), 1)
        self.assertTrue(released and all(not db.closed for db in released))
        for db in released:db.close()
        # Owner decision Q58: migration 0010 revokes the rule and review rights that the release before
        # granted, so the runtime role of an open instance can neither read nor write them.
        # After a rollback the release before grants them again, and 0010 does not run again when the install goes
        # forward: the grant step of this release revokes each right that its contract does not name (review S1).
        from types import SimpleNamespace
        from scripts.demo_root_service_schemas import grant
        from testing.service_bootstrap_test_support import run_schema
        # #1712: migration 0011 also revokes the web search usage writes, which only the web search member does.
        former = sql.SQL('GRANT INSERT,SELECT,UPDATE(active) ON connector_calls.google_approval_rules TO {0};'
            'GRANT UPDATE(review) ON connector_calls.provider_operations TO {0};'
            'GRANT INSERT,DELETE,UPDATE(units) ON connector_calls.web_search_usage TO {0}').format(sql.Identifier(self.role))
        held = ("SELECT has_table_privilege(%s,'connector_calls.google_approval_rules','SELECT'),"
                "has_column_privilege(%s,'connector_calls.provider_operations','review','UPDATE'),"
                "has_table_privilege(%s,'connector_calls.web_search_usage','INSERT'),"
                "has_table_privilege(%s,'connector_calls.web_search_usage','DELETE'),"
                "has_column_privilege(%s,'connector_calls.web_search_usage','units','UPDATE'),"
                "has_table_privilege(%s,'connector_calls.web_search_usage','SELECT')")
        run_schema('connector-call-log','django','migrate','connector_calls','0009','--noinput',environment=self.environment)
        self.operator.execute(former)
        run_schema('connector-call-log','django','migrate','--noinput',environment=self.environment)
        self.assertEqual(self.operator.execute(held,(self.role,)*6).fetchone(),(False,False,False,False,False,True))
        self.operator.execute(former)
        grant(SimpleNamespace(connection=self.operator),'connector-mcp','connector-call-log','connector_calls',self.role)
        for statement in ("UPDATE connector_calls.calls SET arguments='{}'", 'DELETE FROM connector_calls.configuration',
                          'UPDATE connector_calls.configuration SET epoch=2', 'CREATE TABLE connector_calls.forbidden(i int)',
                          'SELECT * FROM connector_calls.django_migrations', 'SELECT * FROM connector_calls.google_approval_rules',
                          'UPDATE connector_calls.google_approval_rules SET active=false',
                          'UPDATE connector_calls.provider_operations SET review=NULL',
                          "INSERT INTO connector_calls.web_search_usage VALUES ('2026-12-07','t',1)",
                          'UPDATE connector_calls.web_search_usage SET units=0', 'DELETE FROM connector_calls.web_search_usage'):
            with self.subTest(statement=statement), self.connect() as db:
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):db.execute(statement)

    def test_lost_commit_acknowledgement_does_not_retry_the_append(self):
        from unittest.mock import patch
        from .firecracker import ProviderDenied
        connect = self.records.connect
        def lost_acknowledgement():
            db = connect()
            atomic = db.transaction
            @contextmanager
            def lost(*args, **kwargs):
                with atomic(*args, **kwargs):yield
                raise psycopg.OperationalError('Synthetic lost commit acknowledgement')
            db.transaction = lost
            return db
        with patch.object(self.records, 'connect', side_effect=lost_acknowledgement), self.assertRaises(ProviderDenied):
            self.record()
        self.assertEqual([row['id'] for row in self.log.calls(self.owner['tenant'])], [1])
        self.assertEqual(self.operator.execute('SELECT next_id FROM connector_calls.configuration').fetchone()[0], 1)
        self.assertEqual(self.record(), 2)

    @skipUnless(dezk_env.get('DEZK_TEST_POSTGRESQL_BIN'), 'Requires isolated PostgreSQL dump/restore tools.')
    def test_inactive_restore_keeps_counter_and_exact_observation_bytes(self):
        import subprocess
        from .retention import RETENTION_SECONDS
        self.assertEqual(self.record(), 1)
        self.clock[0] += RETENTION_SECONDS + 1
        self.assertEqual(self.log.purge(), 1)
        self.assertEqual(self.record(arguments={'message_id':'synthetic-\u03b1'},
            result={'truncated':False,'untrusted':True,'fields':{'body':'synthetic result'}}), 2)
        original = self.operator.execute('SELECT id,arguments,result,result_sha256,audit_event FROM connector_calls.calls').fetchall()
        copied = 'call_restore_' + uuid4().hex
        self.admin.execute(create_database(copied, owner=self.owner_role))
        try:
            with tempfile.TemporaryDirectory(prefix='connector-call-restore-') as directory:
                dump = Path(directory) / 'calls.dump'
                descriptor = os.open(dump, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
                binary = Path(dezk_env.require('DEZK_TEST_POSTGRESQL_BIN'))
                environment = os.environ | {'PGPASSWORD':self.params['password'], 'PGSSLMODE':'verify-full',
                                             'PGSSLROOTCERT':self.params['sslrootcert']}
                arguments = ['--host',self.params['host'],'--port',str(self.params['port']),'--username',self.params['user']]
                with os.fdopen(descriptor, 'wb') as output:
                    subprocess.run([str(binary/'pg_dump'), *arguments, '--format=custom','--no-owner',
                        '--schema=connector_calls','--dbname',self.database], env=environment,
                        stdout=output, stderr=subprocess.PIPE, check=True, timeout=30)
                subprocess.run([str(binary/'pg_restore'), *arguments, '--exit-on-error','--no-owner',
                    '--role',self.owner_role,'--dbname',copied,str(dump)], env=environment,
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=30)
            with psycopg.connect(**self.params, dbname=copied, autocommit=True) as db:
                db.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(copied)))
                db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
                db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(copied),sql.Identifier(self.role)))
                self.assertEqual(db.execute('SELECT id,arguments,result,result_sha256,audit_event FROM connector_calls.calls').fetchall(), original)
                self.assertEqual(db.execute('SELECT next_id FROM connector_calls.configuration').fetchone(), (2,))
            def connect_restored():
                return psycopg.connect(**(self.params|dict(user=self.role,password=self.password)),dbname=copied,autocommit=True)
            records = PostgreSQLCallRecords(connect_restored,database_identity=self.identity,store=self.store,runtime_role=self.role)
            restored = ConnectorCallLog.from_records(records,clock=lambda:self.clock[0])
            try:
                self.assertEqual(restored.calls(self.owner['tenant']),self.log.calls(self.owner['tenant']))
                self.assertEqual(restored.record(owner=self.owner,dispatch='after-restore',provider='example',operation='read',
                    arguments={},outcome='read',audit_event='after-restore'),3)
            finally:restored.close()
        finally:
            self.admin.execute(sql.SQL('DROP DATABASE {} WITH(FORCE)').format(sql.Identifier(copied)))
