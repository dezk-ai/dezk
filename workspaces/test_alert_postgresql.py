"""Real PostgreSQL alert behavior and service-role refusal; no live selection."""
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4
import threading

from django.conf import settings
from django.test import SimpleTestCase
import psycopg
from psycopg import sql

from .alert_postgresql import REFUSAL
from .firecracker import ProviderDenied
from testing.postgresql_test_support import counted_connections
from .runtime_postgresql_schema import forget_verified_schemas
from .stream_wake import owner_key
from .test_alert_notifier import _AlertNotifierFixture
from .test_alert_storage import AlertStorageBehavior


@skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql',
            'Requires an isolated PostgreSQL test server.')
class PostgreSQLAlertStorageTests(AlertStorageBehavior, _AlertNotifierFixture, SimpleTestCase):
    def test_runtime_transaction_arms_its_bound(self):
        from .test_runtime_postgresql_startup import assert_armed_runtime_bound
        with self.store.operations(readonly=True) as records:
            assert_armed_runtime_bound(self, records.db)

    def test_batched_driver_failure_keeps_service_refusal_and_closes_connection(self):
        backend = self.store
        forget_verified_schemas()
        with counted_connections(backend) as (_, connections):
            with patch(self.access_target,
                       side_effect=psycopg.OperationalError('synthetic catalog failure')):
                with self.assertRaisesMessage(ProviderDenied, REFUSAL):
                    with backend.operations(readonly=True):
                        pass
        self.assertEqual(len(connections), 1)
        self.assertTrue(connections[0].closed)

    def test_verification_batches_proofs_on_each_fresh_connection(self):
        backend = self.store
        forget_verified_schemas()
        with counted_connections(backend) as (queries, connections):
            for expected in (self.verification_queries, self.warm_verification_queries):
                queries.clear()
                with backend.operations(readonly=True):
                    pass
                self.assertEqual(len(queries), expected)
                checked = int(expected == self.verification_queries)
                self.assertEqual(sum('pg_catalog.has_table_privilege' in q for q in queries), checked)
                self.assertEqual(sum('pg_catalog.has_column_privilege' in q for q in queries), checked)
        self.assertEqual(len(connections), 2)
        self.assertTrue(all(db.closed for db in connections))

    def test_binding_wrong_role_excess_grants_and_disabled_trigger_refuse(self):
        for change in ({'database_identity': str(uuid4())}, {'store': str(uuid4())}, {'epoch': 2},
                       {'epoch': True}, {'runtime_role': self.other_role}):
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                self.backend(**change)
        for grant, revoke in (
            ('GRANT UPDATE ON alert_notifier.events TO {}', 'REVOKE UPDATE ON alert_notifier.events FROM {}'),
            ('GRANT SELECT ON public.unrelated TO {}', 'REVOKE SELECT ON public.unrelated FROM {}')):
            self.operator.execute(sql.SQL(grant).format(sql.Identifier(self.role)))
            try:
                with self.assertRaises(ProviderDenied):
                    self.backend()
            finally:
                self.operator.execute(sql.SQL(revoke).format(sql.Identifier(self.role)))
                self.operator.execute(sql.SQL('GRANT UPDATE(read_at,resolved_at) ON alert_notifier.events TO {}').format(sql.Identifier(self.role)))
        self.operator.execute('ALTER TABLE alert_notifier.configuration DISABLE TRIGGER alert_binding')
        try:
            with self.assertRaises(ProviderDenied):
                self.backend()
        finally:
            self.operator.execute('ALTER TABLE alert_notifier.configuration ENABLE TRIGGER alert_binding')

    def test_runtime_cannot_change_binding_rewind_cursor_or_access_other_tables(self):
        with self.store.operations() as records:
            records.start_cursor('synthetic', 10)
        with self.connect_runtime() as db:
            for query in ('UPDATE alert_notifier.configuration SET epoch=2',
                          'DELETE FROM alert_notifier.configuration',
                          'UPDATE alert_notifier.events SET tenant=\'foreign\'',
                          'CREATE TABLE alert_notifier.forbidden(value int)', 'SELECT * FROM public.unrelated'):
                with self.subTest(query=query), self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    db.execute(query)
            with self.assertRaises(psycopg.errors.CheckViolation):
                db.execute("UPDATE alert_notifier.cursors SET position=9 WHERE source='synthetic'")
        with self.connect_runtime(self.other_role) as db:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                db.execute('SELECT * FROM alert_notifier.events')

    def test_concurrent_registrations_keep_device_cap(self):
        # Each write waits for the configuration row lock for at most 1 s (lock_timeout), so on a loaded
        # runner the last of 12 queued registrations may be refused. A browser registers again on its next page;
        # the cap must hold either way, and a refusal that repeats still fails.
        errors = []
        def register():
            for _ in range(5):
                try:
                    self.register()
                    return
                except ProviderDenied as error:
                    refused = error
                except Exception as error:
                    errors.append(type(error).__name__)
                    return
            errors.append(type(refused).__name__)
        threads = [threading.Thread(target=register) for _ in range(12)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(20); self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.operator.execute('SELECT count(*) FROM alert_notifier.subscriptions').fetchone(), (10,))

    def test_closed_store_fails_without_reopening_sqlite(self):
        self.store.close()
        with self.assertRaisesMessage(ProviderDenied, REFUSAL):
            self.history()

    def test_interrupted_write_rolls_back_event_and_history_counter(self):
        # A committed alert wakes the member's pages; a rolled-back one does not.
        listening = self.connect_runtime(); self.addCleanup(listening.close)
        listening.execute('LISTEN runtime_change')
        with self.store.operations() as records:
            records.insert_event((str(uuid4()), 'synthetic', 1, self.tenant, self.subject, 'bot-requested',
                                  None, self.clock(), 'Synthetic alert', None, 'info', None, None))
        self.assertEqual([notice.payload for notice in listening.notifies(timeout=2, stop_after=1)],
                         [owner_key({'tenant': self.tenant, 'subject': self.subject})])
        with self.store.operations() as records:
            records.delete_all(self.tenant, self.subject)
        self.assertEqual(len(list(listening.notifies(timeout=2, stop_after=1))), 1)
        event = str(uuid4())
        with self.assertRaisesMessage(ProviderDenied, REFUSAL):
            with self.store.operations() as records:
                records.insert_event((event, 'synthetic', 1, self.tenant, self.subject, 'bot-requested',
                                      None, self.clock(), 'Synthetic alert', None, 'info', None, None))
                self.operator.execute('SELECT pg_terminate_backend(%s)', (records.db.info.backend_pid,))
        self.assertEqual(self.history()['events'], [])
        self.assertEqual(self.operator.execute('SELECT next_position FROM alert_notifier.configuration').fetchone(), (1,))
        self.assertEqual(list(listening.notifies(timeout=.2)), [])

    def test_unknown_schema_public_grant_and_history_floor_refuse(self):
        self.operator.execute('GRANT SELECT ON alert_notifier.events TO PUBLIC')
        try:
            with self.assertRaises(ProviderDenied):
                self.backend()
        finally:
            self.operator.execute('REVOKE SELECT ON alert_notifier.events FROM PUBLIC')
        self.operator.execute('ALTER TABLE alert_notifier.events ADD COLUMN unexpected text')
        try:
            with self.assertRaises(ProviderDenied):
                self.backend()
        finally:
            self.operator.execute('ALTER TABLE alert_notifier.events DROP COLUMN unexpected')
        self.operator.execute('''INSERT INTO alert_notifier.events
            (id,source,source_row,tenant,subject,kind,created,position)
            VALUES(%s,'synthetic',1,%s,%s,'bot-requested',%s,5)''',
            (str(uuid4()), self.tenant, self.subject, self.clock()))
        with self.assertRaises(ProviderDenied):
            self.backend()
