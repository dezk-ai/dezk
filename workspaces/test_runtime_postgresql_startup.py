"""Actual admitted runtime deadlines under inherited positive role defaults."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from unittest import TestCase, SkipTest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from django.conf import settings
from django.test import SimpleTestCase

from .firecracker import ProviderDenied
from .model_ledger_database import ModelLedgerConnectionFactory
from .network_observation_database import _BudgetedConnection
from .runtime_postgresql_profile import BoundedServiceConnectionFactory
from .service_schema_current import CurrentModelLedgerRecords
from testing.model_ledger_test_support import ModelLedgerPostgreSQLFixture
from control_plane import dezk_env


def require_runtime_deadline_fixture():
    ready = (os.geteuid() == 0
             and settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'
             and bool(dezk_env.get('DEZK_TEST_POSTGRESQL_CA')))
    if not ready:
        error = AssertionError if dezk_env.get('DEZK_REQUIRED_RUNTIME_DEADLINES') == '1' else SkipTest
        raise error('Runtime deadline proof requires root, PostgreSQL and its private TLS CA.')


def assert_armed_runtime_bound(case, connection, seconds=5):
    """Observe the live checked transaction, not adapter source or SQL text."""
    case.assertEqual(connection.info.transaction_status, psycopg.pq.TransactionStatus.INTRANS)
    case.assertEqual(connection.execute("SELECT current_setting('transaction_timeout')::interval = %s::interval",
                                       (f'{seconds} seconds',)).fetchone(), (True,))
    case.assertEqual(connection.execute('SELECT 1').fetchone(), (1,))


class RuntimeStartupPolicyTests(TestCase):
    def test_one_startup_policy_preserves_other_connection_arguments(self):
        for options in ({}, dict(options='')):
            with self.subTest(options=options), patch.object(psycopg.Connection, 'connect', return_value=object()) as connect:
                _BudgetedConnection.connect(dbname='fixture', user='runtime', autocommit=True,
                    sslmode='verify-full', require_auth='scram-sha-256', **options)
            self.assertEqual(connect.call_args.args, ('',))
            self.assertEqual(connect.call_args.kwargs, dict(dbname='fixture', user='runtime',
                options='-c transaction_timeout=0', autocommit=True, sslmode='verify-full', require_auth='scram-sha-256'))

    def test_competing_startup_options_refuse_before_connect(self):
        with patch.object(psycopg.Connection, 'connect') as connect:
            for arguments, options in (((), dict(options='-c transaction_timeout=20s')),
                    ((), dict(options=None)), (("options='-c transaction_timeout=20s'",), {})):
                with self.subTest(arguments=arguments, options=options), self.assertRaises(ValueError):
                    _BudgetedConnection.connect(*arguments, **options)
        connect.assert_not_called()

    def test_required_native_proof_fails_for_each_missing_prerequisite(self):
        for uid, engine, ca in ((1000, 'django.db.backends.postgresql', '/fixture/ca'),
                                (0, 'django.db.backends.sqlite3', '/fixture/ca'),
                                (0, 'django.db.backends.postgresql', '')):
            with self.subTest(uid=uid, engine=engine, ca=ca), patch('os.geteuid', return_value=uid), \
                    patch.dict(settings.DATABASES, default=dict(ENGINE=engine)), \
                    patch.dict(os.environ, DEZK_REQUIRED_RUNTIME_DEADLINES='1', DEZK_TEST_POSTGRESQL_CA=ca):
                with self.assertRaises(AssertionError):
                    require_runtime_deadline_fixture()
        with patch('os.geteuid', return_value=1000), patch.dict(os.environ, DEZK_REQUIRED_RUNTIME_DEADLINES='0'):
            with self.assertRaises(SkipTest):
                require_runtime_deadline_fixture()


class CurrentRootRuntimeDeadlineTests(ModelLedgerPostgreSQLFixture, SimpleTestCase):
    schema_version = 2
    schema_file = 'model_ledger_v2.sql'
    records_type = CurrentModelLedgerRecords

    @classmethod
    def setUpClass(cls):
        require_runtime_deadline_fixture()
        super().setUpClass()

    def admitted_factory(self, root, anchor):
        # The real root launch/probe path keeps the existing positive worker UID
        # requirement. Nothing changes the model service's credential contract.
        uid=65534
        ca=root/'ca.crt'
        ca.write_bytes(Path(dezk_env.require('DEZK_TEST_POSTGRESQL_CA')).read_bytes())
        ca.chmod(0o644)
        budget=root/(self.identity+'-'+anchor+'-1')
        budget.mkdir(mode=0o700)
        os.chown(budget,uid,uid)
        for name in ('0','1'):
            slot=budget/name
            slot.touch(mode=0o600)
            os.chown(slot,uid,uid)
        path=root/'profile.json'
        path.write_text(json.dumps(dict(schema=1,service='model-ledger',schema_version=2,
            database=self.database,user=self.role,password=self.password,host=self.params['host'],port=int(self.params['port']),
            sslrootcert=str(ca),database_identity=self.identity,store=anchor,epoch=1,budget_directory=str(budget))))
        path.chmod(0o600)
        descriptor=os.open(path,os.O_RDONLY)
        self.addCleanup(os.close,descriptor)
        factory=ModelLedgerConnectionFactory(descriptor,expected_uid=uid)
        self.addCleanup(factory.close)
        return factory

    def check_inherited(self, inherited, *, fatal):
        tenant=str(uuid4())
        anchor,store=str(uuid4()),self.namespace(tenant)
        self.operator.execute('INSERT INTO model_ledger.configuration(store,database_identity,schema_version,epoch,runtime_role) VALUES(%s,%s,2,1,%s)',(anchor,self.identity,self.role))
        self.operator.execute(sql.SQL('ALTER ROLE {} SET transaction_timeout={}').format(sql.Identifier(self.role),sql.Literal(inherited)))
        self.addCleanup(self.operator.execute,sql.SQL('ALTER ROLE {} RESET transaction_timeout').format(sql.Identifier(self.role)))
        directory=tempfile.TemporaryDirectory(prefix='runtime-deadline-')
        self.addCleanup(directory.cleanup)
        root=Path(directory.name)
        root.chmod(0o711)
        factory=self.admitted_factory(root,anchor)
        # Show that the synthetic role really has the inherited positive value.
        with psycopg.connect(**(self.params|dict(user=self.role,password=self.password,sslmode='verify-full',
                sslrootcert=str(root/'ca.crt'),require_auth='scram-sha-256')),dbname=self.database,autocommit=True) as raw:
            self.assertEqual(raw.execute('SHOW transaction_timeout').fetchone()[0],inherited)
        with factory() as admitted:
            self.assertEqual(admitted.execute('SHOW transaction_timeout').fetchone()[0],'0')
        records=factory.open_backend(store)
        self.addCleanup(records.close)
        failures=[]
        class RollbackProbe(Exception):
            pass
        with patch.object(_BudgetedConnection, 'connect', wraps=_BudgetedConnection.connect) as connections:
            with self.assertRaises(ProviderDenied if fatal else RollbackProbe):
                with records.transaction():
                    db = records._db
                    assert_armed_runtime_bound(self, db)
                    db.execute('UPDATE model_ledger.budget SET available=available-1 WHERE store=%s', (store,))
                    if not fatal:
                        # Server work must survive the inherited100ms deadline.
                        # No total elapsed-time assertion stands in for survival.
                        db.execute('SELECT pg_sleep(0.2)')
                        self.assertEqual(db.execute('SELECT 1').fetchone(), (1,))
                        raise RollbackProbe
                    # Isolate the unchanged5s transaction bound from the separate
                    # statement limit. No transaction timer is reset by this test.
                    db.execute("SET LOCAL statement_timeout='10s'")
                    try:
                        db.execute('SELECT pg_sleep(5.2)')
                    except psycopg.Error as error:
                        failures.append(error.sqlstate)
                        raise
            # The store's earlier clean session may serve this transaction.
            self.assertLessEqual(connections.call_count, 1)
        self.assertEqual(failures, ['25P04'] if fatal else [])
        self.assertEqual(self.operator.execute('SELECT available FROM model_ledger.budget WHERE store=%s',(store,)).fetchone()[0],100000)
        # Both slots are released after FATAL/rollback, then the same owning
        # record object can perform a later successful checked operation.
        with factory() as first,factory() as second:
            self.assertEqual(first.execute('SELECT 1').fetchone(),(1,))
            self.assertEqual(second.execute('SELECT 1').fetchone(),(1,))
        records.check_profile(tenant,'tokens',10)
        return factory

    def check_pool_reuse(self, factory):
        # A released clean connection serves the next call of any factory
        # of the same profile and name. It gives its slot back while kept, so other
        # clients can take both slots; a reuse waits for a slot and refuses without
        # one, and the kept connections stay for the next call. They close after the idle hold.
        # A single-threaded process keeps none.
        factory=BoundedServiceConnectionFactory(factory.profile,expected_uid=factory.expected_uid,
            application_name='agent-platform-runtime-reuse',refusal='Runtime reuse unavailable.')
        self.addCleanup(factory.close)
        if threading.active_count()==1:
            first=factory();factory.release(first)
            self.assertTrue(first.closed)
        stop=threading.Event();service=threading.Thread(target=stop.wait)
        service.start();self.addCleanup(service.join);self.addCleanup(stop.set)
        first=factory();factory.release(first)
        other=BoundedServiceConnectionFactory(factory.profile,expected_uid=factory.expected_uid,
            application_name='agent-platform-runtime-reuse',refusal='Runtime reuse unavailable.')
        self.addCleanup(other.close)
        self.assertIs(other(),first)
        # Concurrent threads keep one released connection for each slot, and reuse them all.
        spare=other()
        self.assertIsNot(spare,first)
        other.release(spare);other.release(first)
        self.assertIs(factory(),first)
        self.assertIs(factory(),spare)
        factory.release(spare);factory.release(first)
        held=[factory.budget.acquire(),factory.budget.acquire()]
        try:
            with self.assertRaises(ProviderDenied):factory()
            self.assertFalse(first.closed or spare.closed)
        finally:
            for descriptor in held:os.close(descriptor)
        factory.idle_seconds=0.25
        second=factory();factory.release(second)
        time.sleep(factory.idle_seconds*2)
        self.assertTrue(second.closed)
        third=factory()
        self.assertIsNot(third,second)
        third.close()

    def test_shorter_positive_inherited_timer_uses_actual_writer_bound(self):
        self.check_inherited('100ms', fatal=False)

    def test_longer_positive_inherited_timer_uses_actual_writer_bound(self):
        factory = self.check_inherited('15s', fatal=True)
        self.check_pool_reuse(factory)
