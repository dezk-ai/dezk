from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import os
from unittest import TestCase, skipUnless

from django.conf import settings

from .web_search_service import CompanyDailyCap, CapExhausted
from testing.provider_schema_test_support import ProviderDatabaseFixture
from .firecracker import ProviderDenied
from control_plane import dezk_env


class WebSearchCurrentSelectionTests(TestCase):
    def test_missing_or_invalid_capability_and_initialization_never_open_sqlite(self):
        from unittest.mock import patch
        from .connector_call_database import ConnectorCallConnectionFactory
        from .connector_host import build_web_search_service
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = dict(provider='web-search', socket=str(root / 'search.sock'),
                audit='/unused/audit.sock', custody='/unused/custody.sock', authority='/unused/authority.sock',
                quota=dict(database=str(root / 'quota.db')), allowed_uid=0,
                endpoints=dict(registry='/unused/registry.sock', registry_uid=0))
            factory = object.__new__(ConnectorCallConnectionFactory)
            factory.expected_uid = os.geteuid()
            with patch('sqlite3.connect', side_effect=AssertionError('Web search selected SQLite')):
                for selected in (object(), factory):
                    with self.assertRaises(ProviderDenied):
                        build_web_search_service(config, initialize=True, bookkeeping_factory=selected)
                with self.assertRaisesRegex(ProviderDenied, 'bookkeeping database required'):
                    build_web_search_service(config)
            self.assertFalse((root / 'quota.db').exists())


@skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'
            and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'), 'Private verified-TLS PostgreSQL required.')
class PostgreSQLWebSearchCapTests(ProviderDatabaseFixture, TestCase):
    fixture_instance=fixture_member="connector-web-search"
    fixture_schema="connector_calls_web_search"
    def setUp(self):
        from .web_search_cap_store import PostgreSQLWebSearchCapRecords
        self.bootstrap_provider()
        self.records = PostgreSQLWebSearchCapRecords(self.new_provider_records())
        self.now = [datetime(2026, 10, 25, 23, 59, tzinfo=timezone.utc).timestamp()]
        self.cap = CompanyDailyCap.from_records(self.records, clock=lambda: self.now[0])
        self.addCleanup(self.cap.close)

    def test_company_count_cap_and_bounded_refund(self):
        day = self.cap.reserve('company-a', 2)
        self.cap.reserve('company-a', 2)
        with self.assertRaises(CapExhausted):
            self.cap.reserve('company-a', 2)
        self.cap.reserve('company-b', 1)
        self.assertEqual((self.cap.used('company-a'), self.cap.used('company-b')), (2, 1))
        for _ in range(3):
            self.cap.release('company-a', day)
        self.assertEqual(self.cap.used('company-a'), 0)
        self.assertFalse(hasattr(self.cap, 'db'))

    def test_original_day_refund_and_hourly_maintenance(self):
        day = self.cap.reserve('company-a', 2)
        self.now[0] += 120
        self.cap.reserve('company-a', 2)
        self.cap.release('company-a', day)
        self.assertEqual(self.records.used(day, 'company-a'), 0)
        self.assertEqual(self.cap.used('company-a'), 1)

        self.cap.maintain()
        self.assertEqual(self.operator.execute('SELECT day,units FROM '+self.fixture_schema+'.web_search_usage').fetchall(),
                         [('2026-10-26', 1)])

    def test_lost_reservation_reply_is_not_repeated(self):
        reserve = self.records.reserve
        calls = []
        def lost(*args):
            calls.append(args)
            reserve(*args)
            raise ConnectionError('Synthetic committed reply loss')
        self.records.reserve = lost
        with self.assertRaises(ConnectionError):
            self.cap.reserve('company-a', 2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.cap.used('company-a'), 1)

    def test_current_catalog_pin(self):
        from .connector_call_postgresql import connector_schema_policy
        SCHEMA_POLICY=connector_schema_policy(self.fixture_member)
        FINGERPRINT=SCHEMA_POLICY.fingerprint
        from .runtime_postgresql_schema import schema_fingerprint
        self.operator.execute('SET search_path=pg_catalog,'+self.fixture_schema)
        actual = schema_fingerprint(self.operator, SCHEMA_POLICY.queries)
        self.assertEqual(actual, FINGERPRINT, 'Fresh migrated connector catalog: ' + actual)

    def test_reverse_migration_refuses_to_drop_retained_cap_counts(self):
        from testing.service_bootstrap_test_support import run_schema
        from .web_search_cap_store import PostgreSQLWebSearchCapRecords
        records = PostgreSQLWebSearchCapRecords(self.new_provider_records())
        self.addCleanup(records.close)
        self.assertTrue(records.reserve('2026-10-26', 'company-a', 2))
        with self.assertRaisesRegex(AssertionError, 'Web-search cap evidence exists'):
            run_schema('connector-call-log', 'django', 'migrate', 'connector_calls', '0008',
                       '--noinput', environment=self.environment)
        self.assertEqual(records.used('2026-10-26', 'company-a'), 1)
        # #1712: migration 0011 revokes the provider operation writes of this member, which only the MCP member does.
        from psycopg import sql
        table = self.fixture_schema + '.provider_operations'
        held = (f"SELECT has_table_privilege(%s,'{table}','INSERT'),has_table_privilege(%s,'{table}','DELETE'),"
                f"has_column_privilege(%s,'{table}','state','UPDATE'),has_table_privilege(%s,'{table}','SELECT')")
        run_schema('connector-call-log', 'django', 'migrate', 'connector_calls', '0010',
                   '--noinput', environment=self.environment)
        self.operator.execute(sql.SQL('GRANT INSERT,DELETE,UPDATE(state) ON {} TO {}').format(
            sql.Identifier(self.fixture_schema, 'provider_operations'), sql.Identifier(self.role)))
        self.assertEqual(self.operator.execute(held, (self.role,) * 4).fetchone(), (True, True, True, True))
        run_schema('connector-call-log', 'django', 'migrate', '--noinput', environment=self.environment)
        self.assertEqual(self.operator.execute(held, (self.role,) * 4).fetchone(), (False, False, False, True))

    @skipUnless(dezk_env.get('DEZK_NATIVE_WEB_SEARCH_PROFILE') == '1',
                'Explicit native root search exec selection required.')
    def test_protected_host_exec_uses_current_records_without_sqlite(self):
        from testing.web_search_cap_exec_fixture import verify_search_cap_exec
        verify_search_cap_exec(self)

    def test_two_connections_share_company_cap_and_refunds(self):
        from concurrent.futures import ThreadPoolExecutor
        from .web_search_cap_store import PostgreSQLWebSearchCapRecords
        first = PostgreSQLWebSearchCapRecords(self.new_provider_records())
        second = PostgreSQLWebSearchCapRecords(self.new_provider_records())
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        day = '2026-10-26'
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda record: record.reserve(day, 'company-a', 1), (first, second)))
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(second.used(day, 'company-a'), 1)
        self.assertTrue(second.reserve(day, 'company-b', 1))
        first.release(day, 'company-a')
        first.release(day, 'company-a')
        self.assertEqual(second.used(day, 'company-a'), 0)
        self.assertEqual(second.used(day, 'company-b'), 1)
        self.assertTrue(first.reserve(day, 'company-a', 1))
