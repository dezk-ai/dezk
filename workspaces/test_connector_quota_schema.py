"""Quota admission on real verified-TLS PostgreSQL."""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4
import psycopg
from psycopg import sql
from django.conf import settings
from django.db import connection
from testing.postgresql_test_support import create_database
from .connector_service import QuotaLedger, QuotaExhausted
from .connector_quota_postgresql import PostgreSQLQuotaRecords
from .connector_call_postgresql import PostgreSQLCallRecords
from .firecracker import ProviderDenied
from testing.provider_schema_test_support import ProviderDatabaseFixture
from control_plane import dezk_env


class QuotaContract:
    def configure_ledger(self):
        self.clock = [1_789_000_000.0]
        self.ledger = QuotaLedger.from_records(self.records, {'example':100,'mcp':20},
                                               clock=lambda:self.clock[0])
        self.addCleanup(self.ledger.close)

    def test_headroom_scope_and_utc_day(self):
        self.assertEqual(self.ledger.reserve('t','example','s',80),80)
        with self.assertRaises(QuotaExhausted):self.ledger.reserve('t','example','s',1)
        self.assertEqual(self.ledger.used('t','example','s'),80)
        self.assertEqual(self.ledger.reserve('other','example','s',1),1)
        self.assertEqual(self.ledger.reserve('t','example','other',1),1)
        self.assertEqual(self.ledger.reserve('t','mcp','s',16),16)
        with self.assertRaises(QuotaExhausted):self.ledger.reserve('t','mcp','s',1)
        self.clock[0] += 86400
        self.assertEqual(self.ledger.used('t','example','s'),0)
        self.assertEqual(self.ledger.reserve('t','example','s',2),2)
        self.clock[0] -= 86400
        self.assertEqual(self.ledger.used('t','example','s'),80)

    def test_invalid_cost_and_scope_cannot_change_units(self):
        for cost in (0,-1,True,1.5,2**63):
            with self.subTest(cost=cost), self.assertRaises(ProviderDenied):
                self.ledger.reserve('t','example','s',cost)
        for values in (('','example','s'),('t','example','bad\x00label'),('t','unknown','s')):
            with self.subTest(values=values), self.assertRaises(ProviderDenied):
                self.ledger.reserve(*values,1)
        self.assertEqual(self.ledger.used('t','example','s'),0)
        self.ledger.limits['example']=1
        with self.assertRaises(QuotaExhausted):self.ledger.reserve('t','example','s',1)
        self.assertEqual(self.ledger.used('t','example','s'),0)
        for limits,headroom in (({},0.2),({'example':0},0.2),({'example':10},1.0),({'example':10},1)):
            with self.subTest(limits=limits,headroom=headroom),self.assertRaises(ProviderDenied):
                QuotaLedger.from_records(self.records,limits,headroom=headroom)

    def test_consumption_cannot_regress(self):
        self.ledger.reserve('t','example','s',5)
        with self.assertRaises(ProviderDenied):
            with self.records.transaction():
                self.records._execute('UPDATE '+self.records.table+' SET units=1')
        self.assertEqual(self.ledger.used('t','example','s'),5)


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql'
            and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'),'Requires isolated verified-TLS PostgreSQL.')
class CurrentPostgreSQLQuotaTests(ProviderDatabaseFixture, QuotaContract, TestCase):
    def new_records(self):
        return PostgreSQLQuotaRecords(self.new_provider_records())

    def setUp(self):
        self.bootstrap_provider()
        self.records=self.new_records()
        self.configure_ledger()

    def test_concurrent_reservations_cannot_exceed_headroom(self):
        from concurrent.futures import ThreadPoolExecutor
        self.ledger.limits['example']=20
        def reserve(_):
            records=self.new_records()
            ledger=QuotaLedger.from_records(records,{'example':20},clock=lambda:self.clock[0])
            try:
                try:return ledger.reserve('t','example','s',3)
                except QuotaExhausted:return None
            finally:ledger.close()
        with ThreadPoolExecutor(max_workers=8) as workers:
            outcomes=list(workers.map(reserve,range(8)))
        self.assertEqual(sorted(value for value in outcomes if value is not None),[3,6,9,12,15])
        self.assertEqual(outcomes.count(None),3)
        self.assertEqual(self.ledger.used('t','example','s'),15)

    def test_pending_same_key_refuses_but_another_owner_can_reserve(self):
        day=self.ledger._day()
        with self.connect() as pending:
            pending.execute('BEGIN')
            pending.execute('INSERT INTO connector_calls.usage VALUES(%s,%s,%s,%s,5)',(day,'t','example','s'))
            with self.assertRaises(ProviderDenied):self.ledger.reserve('t','example','s',5)
            self.assertEqual(self.ledger.reserve('other','example','s',2),2)
            pending.execute('COMMIT')
        self.assertEqual(self.ledger.used('t','example','s'),5)
        self.assertEqual(self.ledger.reserve('t','example','s',5),10)

    def test_lost_commit_acknowledgement_never_retries(self):
        connect=self.records._records.connect
        def lose_ack():
            db=connect();atomic=db.transaction
            @contextmanager
            def lost(*args,**kwargs):
                with atomic(*args,**kwargs):yield
                raise psycopg.OperationalError('Synthetic lost acknowledgement')
            db.transaction=lost
            return db
        with patch.object(self.records._records,'connect',side_effect=lose_ack), self.assertRaises(ProviderDenied):
            self.ledger.reserve('t','example','s',5)
        self.assertEqual(self.ledger.used('t','example','s'),5)

    def test_runtime_cannot_reset_binding_keys_or_counter(self):
        self.ledger.reserve('t','example','s',5)
        for statement in ('DELETE FROM connector_calls.usage','UPDATE connector_calls.configuration SET epoch=2',
                "UPDATE connector_calls.usage SET tenant='other'", 'SELECT * FROM connector_calls.django_migrations',
                'CREATE TABLE connector_calls.forbidden(i int)'):
            with self.subTest(statement=statement), self.connect() as db:
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):db.execute(statement)
        self.assertEqual(self.ledger.used('t','example','s'),5)

    @skipUnless(dezk_env.get('DEZK_TEST_POSTGRESQL_BIN'),'Requires isolated PostgreSQL dump/restore tools.')
    def test_inactive_restore_preserves_the_consumed_quota_floor(self):
        import subprocess
        self.ledger.limits['example']=10
        self.ledger.headroom=0.0
        self.ledger.reserve('t','example','s',7)
        self.ledger.reserve('other','mcp','s',3)
        from .connector_call_log import ConnectorCallLog
        principal={key:str(uuid4()) for key in ('tenant','subject','workspace')}
        call_log=ConnectorCallLog.from_records(PostgreSQLCallRecords(self.connect,
            database_identity=self.identity,store=self.store,runtime_role=self.role),clock=lambda:self.clock[0])
        try:
            self.assertEqual(call_log.record(owner=principal,dispatch='synthetic',provider='example',operation='read',
                arguments={'id':'synthetic'},outcome='read',audit_event='synthetic-audit'),1)
        finally:call_log.close()
        from .web_search_cap_store import PostgreSQLWebSearchCapRecords
        other_member=self.new_provider_records()
        try:
            with self.assertRaises(ProviderDenied):PostgreSQLWebSearchCapRecords(other_member)
        finally:other_member.close()
        before=self.operator.execute('SELECT * FROM connector_calls.usage ORDER BY day,tenant,provider,subject').fetchall()
        copied='quota_restore_'+uuid4().hex
        self.admin.execute(create_database(copied,owner=self.owner_role))
        try:
            with tempfile.TemporaryDirectory(prefix='connector-call-log-restore-') as directory:
                dump=Path(directory)/'quota.dump'
                descriptor=os.open(dump,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                binary=Path(dezk_env.require('DEZK_TEST_POSTGRESQL_BIN'))
                environment=os.environ|{'PGPASSWORD':self.params['password'],'PGSSLMODE':'verify-full',
                                       'PGSSLROOTCERT':self.params['sslrootcert']}
                arguments=['--host',self.params['host'],'--port',str(self.params['port']),'--username',self.params['user']]
                with os.fdopen(descriptor,'wb') as output:
                    subprocess.run([str(binary/'pg_dump'),*arguments,'--format=custom','--no-owner',
                        '--schema=connector_calls','--dbname',self.database],env=environment,
                        stdout=output,stderr=subprocess.PIPE,check=True,timeout=30)
                subprocess.run([str(binary/'pg_restore'),*arguments,'--exit-on-error','--no-owner',
                    '--role',self.owner_role,'--dbname',copied,str(dump)],env=environment,
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=30)
            with psycopg.connect(**self.params,dbname=copied,autocommit=True) as db:
                db.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(copied)))
                db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
                db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(copied),sql.Identifier(self.role)))
                self.assertEqual(db.execute('SELECT * FROM connector_calls.usage ORDER BY day,tenant,provider,subject').fetchall(),before)
            def connect_restored():
                return psycopg.connect(**(self.params|dict(user=self.role,password=self.password)),dbname=copied,autocommit=True)
            records=PostgreSQLQuotaRecords(PostgreSQLCallRecords(connect_restored,database_identity=self.identity,store=self.store,runtime_role=self.role))
            restored=QuotaLedger.from_records(records,{'example':10},headroom=0.0,clock=lambda:self.clock[0])
            try:
                self.assertEqual(restored.used('t','example','s'),7)
                call_log=ConnectorCallLog.from_records(PostgreSQLCallRecords(connect_restored,
                    database_identity=self.identity,store=self.store,runtime_role=self.role),clock=lambda:self.clock[0])
                try:
                    rows=call_log.calls(principal['tenant'])
                    self.assertEqual(len(rows),1)
                    self.assertEqual((rows[0]['id'],rows[0]['arguments'],rows[0]['audit_event']),
                                     (1,{'id':'synthetic'},'synthetic-audit'))
                    self.assertEqual(call_log.record(owner=principal,dispatch='restored',provider='example',operation='read',
                        arguments={},outcome='read',audit_event='after-restore'),2)
                finally:call_log.close()
                with self.assertRaises(QuotaExhausted):restored.reserve('t','example','s',4)
                self.assertEqual(restored.reserve('t','example','s',3),10)
                with self.assertRaises(QuotaExhausted):restored.reserve('t','example','s',1)
            finally:restored.close()
        finally:self.admin.execute(sql.SQL('DROP DATABASE {} WITH(FORCE)').format(sql.Identifier(copied)))


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql'
            and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'),'Requires isolated verified-TLS PostgreSQL.')
class CurrentPostgreSQLWebSearchQuotaRestoreTests(ProviderDatabaseFixture, TestCase):
    fixture_instance = fixture_member = 'connector-web-search'
    fixture_schema = 'connector_calls_web_search'

    @skipUnless(dezk_env.get('DEZK_TEST_POSTGRESQL_BIN'),'Requires isolated PostgreSQL dump/restore tools.')
    def test_inactive_restore_preserves_the_web_search_floor(self):
        from .web_search_cap_store import PostgreSQLWebSearchCapRecords
        self.bootstrap_provider()
        tenant=str(uuid4())
        search=PostgreSQLWebSearchCapRecords(self.new_provider_records())
        try:
            for _ in range(5):self.assertTrue(search.reserve('2026-10-26',tenant,10))
            search.release('2026-10-26',tenant)
            self.assertTrue(search.reserve('2026-10-25','other-company',3))
            with self.inactive_copy() as connect:
                copied=PostgreSQLWebSearchCapRecords(PostgreSQLCallRecords(connect,
                    database_identity=self.identity,store=self.store,runtime_role=self.role,
                    member=self.fixture_member))
                try:
                    self.assertEqual(copied.used('2026-10-26',tenant),4)
                    self.assertEqual(copied.used('2026-10-25','other-company'),1)
                    self.assertEqual(copied.used('2026-10-26','other-company'),0)
                    self.assertFalse(copied.reserve('2026-10-26',tenant,4))
                    self.assertTrue(copied.reserve('2026-10-26',tenant,5))
                finally:copied.close()
            self.assertEqual(search.used('2026-10-26',tenant),4)
        finally:search.close()
