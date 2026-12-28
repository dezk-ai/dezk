"""The alert notifier (ADR 0097): registration, events, delivery and resolution."""
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from django.conf import settings
import psycopg
from psycopg import sql
from cryptography.hazmat.primitives.asymmetric import ec

from .alert_notifier import (ATTENDED_PUSH_SECONDS, PUSH_TTL, RETRY_DELAYS, AlertNotifier, connector_source,
                             content_source, load_vapid_key, served_companies, served_sources)
from .conversation_service import ConversationService
from .mcp_write_approval import APPROVAL_SECONDS
from .service_schema_current import CurrentAlertStore
from .firecracker import ProviderDenied
from testing.postgresql_test_support import PrivateSchemaDatabase, install_service_fixture
from .runtime_postgresql_schema import forget_verified_schemas
from testing.service_schema_test_support import content_database
from .test_web_push import decrypt
from .web_push import b64url

WEB = 1000


# The column grants of the runtime role on the notification tables.
RUNTIME_UPDATES = {'configuration': {'next_position'},
                   'subscriptions': {'endpoint', 'p256dh', 'auth', 'session', 'expires'},
                   'events': {'read_at', 'resolved_at'},
                   'deliveries': {'attempts', 'next_at', 'state'}, 'cursors': {'position'}}


class AlertPostgreSQLFixture:
    schema_version = 2
    schema_file = 'alert_notifier_v2.sql'
    verification_queries = 19
    # One settings statement and the configuration row; no catalog query.
    warm_verification_queries = 2
    access_target = 'workspaces.runtime_postgresql_schema.read_relation_access'
    records_type = CurrentAlertStore
    databases = {'default'}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        private = PrivateSchemaDatabase.for_class(cls, 'alert_notifier', 'alerts')
        cls.other_role = private.login_role('alerts_x', cls.password)
        install_service_fixture(cls, 'alert_notifier', cls.schema_file)
        cls.operator.execute('CREATE TABLE public.unrelated(value text)')
        for role in (cls.role, cls.other_role):
            cls.operator.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(cls.database), sql.Identifier(role)))
        r = sql.Identifier(cls.role)
        cls.operator.execute(sql.SQL('GRANT USAGE ON SCHEMA alert_notifier TO {}').format(r))
        cls.operator.execute(sql.SQL('GRANT SELECT ON alert_notifier.configuration TO {}').format(r))
        for name, columns in RUNTIME_UPDATES.items():
            if name != 'configuration':
                cls.operator.execute(sql.SQL('GRANT SELECT,INSERT,DELETE ON alert_notifier.{} TO {}').format(sql.Identifier(name), r))
            cls.operator.execute(sql.SQL('GRANT UPDATE({}) ON alert_notifier.{} TO {}').format(
                sql.SQL(',').join(map(sql.Identifier, sorted(columns))), sql.Identifier(name), r))

    def open_alert_store(self):
        self.identity, self.store_id = str(uuid4()), str(uuid4())
        with self.operator.transaction():
            self.operator.execute('TRUNCATE alert_notifier.subscriptions,alert_notifier.events,alert_notifier.deliveries,alert_notifier.cursors,alert_notifier.configuration')
            self.operator.execute('INSERT INTO alert_notifier.configuration(store,database_identity,schema_version,epoch,runtime_role) VALUES(%s,%s,%s,1,%s)',
                                  (self.store_id, self.identity, self.schema_version, self.role))
        store = self.backend()
        self.addCleanup(store.close)
        return store

    def query(self, statement, parameters=()):
        """Read or change the notification tables directly, as the operator."""
        with self.operator.transaction():
            self.operator.execute('SET LOCAL search_path=alert_notifier')
            cursor = self.operator.execute(statement.replace('?', '%s'), parameters)
            return cursor.fetchall() if cursor.description else []

    def query_row(self, statement, parameters=()):
        return self.query(statement, parameters)[0]

    def insert_event(self, values):
        """Insert one event row at the next history position."""
        with self.operator.transaction():
            position = self.operator.execute(
                'UPDATE alert_notifier.configuration SET next_position=next_position+1 RETURNING next_position').fetchone()[0]
            self.operator.execute('INSERT INTO alert_notifier.events '
                '(id,source,source_row,tenant,subject,kind,conversation,created,position) '
                'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)', (*values, position))

    def connect_runtime(self, role=None):
        return psycopg.connect(**(self.params | {'user': role or self.role, 'password': self.password}),
                               dbname=self.database, autocommit=True, connect_timeout=2)

    def backend(self, **changes):
        # A new store stands for a new process; a warm process does not verify again.
        forget_verified_schemas()
        return self.records_type(self.connect_runtime, **({'database_identity': self.identity,
            'store': self.store_id, 'runtime_role': self.role} | changes))


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def browser():
    """A synthetic browser subscription on an allowlisted push service."""
    key = ec.generate_private_key(ec.SECP256R1())
    auth = b64url(os.urandom(16))
    return key, auth, {'endpoint': f'https://fcm.googleapis.com/fcm/send/{uuid4()}', 'keys': {
        'p256dh': b64url(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)),
        'auth': auth}}


@skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql',
            'Requires an isolated PostgreSQL test server.')
class _AlertNotifierFixture(AlertPostgreSQLFixture):
    """Notifier tests on the PostgreSQL notification records (ADR 0198)."""

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'alerts'
        self.root.mkdir(mode=0o700)
        self.clock = Clock()
        self.store = self.open_alert_store()
        self.tenant, self.subject, self.other = (str(uuid4()) for _ in range(3))
        self.owner = {'tenant': self.tenant, 'subject': self.subject}
        self.session = 'a' * 64
        self.rows, self.latest, self.sent, self.status = [], 0, [], 201
        def read(after):
            if after is None:
                return {'latest': self.latest, 'rows': []}
            return {'latest': max([after] + [row['id'] for row in self.rows]),
                    'rows': [row for row in self.rows if row['id'] > after]}
        def send(url, headers, body):
            self.sent.append((url, headers, body))
            if isinstance(self.status, Exception):
                raise self.status
            return self.status
        self.notifier = AlertNotifier(self.store, key=load_vapid_key(self.root), contact='mailto:ops@example.com',
                                      web_uid=WEB, sources=[('content:t', read)], send=send, clock=self.clock)

    def call(self, request, uid=WEB):
        return self.notifier.handle(request, uid)

    def register(self, owner=None, device=None, session=None):
        key, auth, subscription = browser()
        device = device or str(uuid4())
        self.call({'action': 'alerts.register', 'owner': owner or self.owner, 'device': device,
                   'subscription': subscription, 'session': session or self.session})
        return key, auth, device

    def finished(self, row_id, outcome='completed', subject=None):
        self.rows.append({'id': row_id, 'tenant': self.tenant, 'subject': subject or self.subject,
                          'kind': {'completed': 'turn-finished', 'failed': 'turn-failed',
                                   'requested': 'bot-requested'}.get(outcome),
                          'conversation': str(uuid4())})


class AlertNotifierTests(_AlertNotifierFixture, TestCase):
    def test_clarification_questions_raise_no_alert(self):
        self.register()
        self.notifier.ingest()
        conversation = str(uuid4())
        self.rows.extend([
            {'id': 1, 'tenant': self.tenant, 'subject': self.subject,
             'kind': 'clarification-required', 'conversation': conversation, 'text': 'Which Alex?'},
            {'id': 2, 'tenant': self.tenant, 'subject': self.subject,
             'kind': 'clarification-required', 'conversation': conversation},
            {'id': 3, 'tenant': self.tenant, 'subject': self.subject,
             'kind': 'clarification-required', 'conversation': conversation, 'text': 'Invalid\nquestion'},
            {'id': 4, 'tenant': self.tenant, 'subject': self.other,
             'kind': 'clarification-required', 'conversation': conversation, 'text': 'Which time?'},
        ])
        self.assertEqual(self.notifier.ingest(), 0)
        self.assertEqual(self.query_row('SELECT position FROM cursors WHERE source=?', ('content:t',))[0], 4)
        history = self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})
        self.assertEqual(history['events'], [])
        self.assertEqual(history['unread'], 0)
        self.notifier.deliver()
        self.assertEqual(self.sent, [])
        _, read = content_source(lambda request: {
            'latest': 3,
            'rows': [
                {'id': 1, 'subject': self.subject, 'outcome': 'clarification', 'conversation': conversation, 'text': 'Which Alex?'},
                {'id': 2, 'subject': self.subject, 'outcome': 'bot-requested', 'conversation': conversation, 'text': 'Check now'},
                {'id': 3, 'subject': self.subject, 'outcome': 'paused', 'conversation': conversation, 'text': 'Paused'},
                *asked,
            ],
        }, self.tenant)
        # ADR 0316 amendment of 2026-12-28: background work that waits for an answer raises one alert for its question,
        # with no text of it. The answer or the end of the turn resolves that alert, and no other one.
        turn, other_turn = str(uuid4()), str(uuid4())
        asked = [{'id': 5 + index, 'subject': self.subject, 'outcome': outcome, 'conversation': conversation, 'turn': name}
                 for index, (outcome, name) in enumerate((
                     ('question-asked', turn), ('question-asked', other_turn), ('question-closed', turn)))]
        page = read(0)
        self.assertEqual(page['latest'], 3)
        self.assertEqual([row['kind'] for row in page['rows']], [
            'bot-requested', 'turn-paused', 'clarification-required', 'clarification-required', 'question-closed'])
        self.rows.extend(page['rows'][2:4])
        self.assertEqual((self.notifier.ingest(), self.notifier.ingest()), (2, 0))
        self.notifier.deliver()
        self.assertEqual(len(self.sent), 2)
        events = self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})['events']
        self.assertEqual({(event['kind'], event['conversation'], event['text']) for event in events},
                         {('clarification-required', conversation, None)})
        self.rows.extend([{**page['rows'][4], 'id': 8, 'subject': self.other}, {**page['rows'][4], 'id': 9}])
        self.assertEqual(self.notifier.ingest(), 0)
        self.assertEqual([row[0] for row in self.query(
            'SELECT routine FROM events WHERE resolved_at IS NOT NULL')], [turn])

    def test_key_file_is_private_and_stable(self):
        path = self.root / 'vapid.pem'
        self.assertEqual(oct(path.stat().st_mode & 0o777), '0o600')
        first = self.call({'action': 'alerts.key'})['public_key']
        self.assertEqual(AlertNotifier(self.store, key=load_vapid_key(self.root), contact='mailto:x@example.com',
                                       web_uid=WEB).handle({'action': 'alerts.key'}, WEB)['public_key'], first)

    def test_only_djangos_uid_and_closed_requests_are_accepted(self):
        _, _, subscription = browser()
        with self.assertRaises(ProviderDenied):
            self.call({'action': 'alerts.key'}, uid=WEB + 1)
        for request in (
                {'action': 'alerts.register', 'owner': self.owner, 'device': str(uuid4()), 'session': self.session,
                 'subscription': {**subscription, 'endpoint': 'https://169.254.169.254/latest'}},
                {'action': 'alerts.register', 'owner': {**self.owner, 'workspace': str(uuid4())}, 'device': str(uuid4()),
                 'subscription': subscription, 'session': self.session},
                {'action': 'alerts.register', 'owner': self.owner, 'device': 'not-a-uuid', 'subscription': subscription,
                 'session': self.session},
                {'action': 'alerts.resolve', 'owner': self.owner}, {'action': 'alerts.unknown'},
                # The open notifier refuses the desktop-app poll.
                {'action': 'alerts.recent', 'owner': self.owner, 'after': None}):
            with self.subTest(request=request), self.assertRaises(ProviderDenied):
                self.call(request)
        self.assertEqual(self.query('SELECT COUNT(*) FROM subscriptions')[0][0], 0)


    def test_failed_turns_raise_no_alert_and_explicit_alerts_reach_only_their_owner(self):
        self.finished(1)
        self.latest = 1
        receiver, auth, device = self.register()
        self.register(owner={'tenant': self.tenant, 'subject': self.other})
        self.assertEqual(self.notifier.ingest(), 0)
        self.finished(2, outcome='failed')
        self.finished(3, outcome='canceled')
        self.finished(4, subject=self.other, outcome='failed')
        self.assertEqual(self.notifier.ingest(), 0)
        self.assertEqual(self.query_row('SELECT position FROM cursors WHERE source=?', ('content:t',))[0], 4)
        self.finished(5, outcome='requested')
        self.finished(6, subject=self.other, outcome='requested')
        self.assertEqual(self.notifier.ingest(), 2)
        self.assertEqual(self.notifier.ingest(), 0)
        self.notifier.deliver()
        self.assertEqual(len(self.sent), 2)
        payloads = [json.loads(decrypt(body, receiver, auth)) for _, _, body in self.sent[:1]]
        self.assertEqual(set(payloads[0]), {'v', 'event', 'kind'})
        self.assertEqual(payloads[0]['kind'], 'bot-requested')
        resolved = self.call({'action': 'alerts.resolve', 'owner': self.owner, 'event': payloads[0]['event']})
        self.assertEqual(resolved['conversation'], self.rows[4]['conversation'])
        for owner in ({'tenant': self.tenant, 'subject': self.other}, {'tenant': str(uuid4()), 'subject': self.subject}):
            with self.assertRaises(ProviderDenied):
                self.call({'action': 'alerts.resolve', 'owner': owner, 'event': payloads[0]['event']})
        with self.assertRaises(ProviderDenied):
            self.call({'action': 'alerts.resolve', 'owner': self.owner, 'event': str(uuid4())})
        self.clock.now += 8 * 86400
        with self.assertRaises(ProviderDenied):
            self.call({'action': 'alerts.resolve', 'owner': self.owner, 'event': payloads[0]['event']})

    def test_gone_ends_a_subscription_and_server_errors_retry_then_stop(self):
        receiver, auth, _ = self.register()
        self.notifier.ingest()
        self.finished(1, outcome='requested')
        self.notifier.ingest()
        self.status = 410
        self.notifier.deliver()
        self.assertEqual(self.query('SELECT COUNT(*) FROM subscriptions')[0][0], 0)
        self.register()
        self.finished(2, outcome='requested')
        self.notifier.ingest()
        self.sent.clear()
        self.status = 503
        for delay in RETRY_DELAYS:
            self.notifier.deliver()
            self.clock.now += delay
        self.status = OSError('unreachable')
        self.notifier.deliver()
        self.assertEqual(len(self.sent), len(RETRY_DELAYS) + 1)
        self.assertEqual(self.query("SELECT state FROM deliveries WHERE state!='ended'"), [('failed',)])
        self.clock.now += 86400
        self.notifier.deliver()
        self.assertEqual(len(self.sent), len(RETRY_DELAYS) + 1)

    def test_sign_out_ends_its_session_and_suspension_ends_every_device(self):
        self.register(session='a' * 64)
        kept = self.register(session='b' * 64)[2]
        self.assertEqual(self.call({'action': 'alerts.end', 'owner': self.owner, 'session': 'a' * 64})['ended'], 1)
        self.assertEqual([row[0] for row in self.query('SELECT device FROM subscriptions')], [kept])
        self.register(owner={'tenant': self.tenant, 'subject': self.other})
        self.call({'action': 'alerts.end', 'owner': self.owner})
        self.assertEqual(self.query('SELECT COUNT(*) FROM subscriptions WHERE subject=?', (self.subject,))[0][0], 0)
        self.assertEqual(self.query('SELECT COUNT(*) FROM subscriptions')[0][0], 1)
        self.clock.now += 31 * 86400
        self.notifier.purge()
        self.assertEqual(self.query('SELECT COUNT(*) FROM subscriptions')[0][0], 0)


class RecentAlertTests(_AlertNotifierFixture, TestCase):
    """The member-scoped history, read state and deletion of events (ADR 0097)."""

    def test_markdown_history_and_read_state_are_member_scoped_and_push_stays_content_free(self):
        receiver, auth, _ = self.register()
        self.notifier.ingest()
        self.rows.append({'id': 1, 'tenant': self.tenant, 'subject': self.subject,
                          'kind': 'bot-requested', 'conversation': str(uuid4()),
                          'text': 'Quarterly report', 'markdown': '# Quarterly report\n\n**Ready**',
                          'severity': 'critical'})
        self.notifier.ingest()
        first = self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})
        self.assertEqual(first['unread'], 1)
        self.assertEqual(first['events'][0]['markdown'], '# Quarterly report\n\n**Ready**')
        self.assertEqual(first['events'][0]['severity'], 'critical')
        event = first['events'][0]['event']
        foreign = {'tenant': self.tenant, 'subject': self.other}
        self.assertEqual(self.call({'action': 'alerts.history', 'owner': foreign, 'before': None})['events'], [])
        with self.assertRaises(ProviderDenied):
            self.call({'action': 'alerts.read', 'owner': foreign, 'event': event})
        self.call({'action': 'alerts.read', 'owner': self.owner, 'event': event})
        self.assertEqual(self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})['unread'], 0)
        self.assertTrue(self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})['events'][0]['read'])
        self.notifier.deliver()
        self.assertEqual(json.loads(decrypt(self.sent[0][2], receiver, auth)),
                         {'v': 1, 'event': event, 'kind': 'bot-requested'})
        self.clock.now += 8 * 86400
        self.assertEqual(self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})['events'], [])
        with self.assertRaises(ProviderDenied):
            self.call({'action': 'alerts.read', 'owner': self.owner, 'event': event})

    def test_deleting_an_alert_is_owner_scoped_and_cancels_pending_delivery(self):
        self.register()
        self.notifier.ingest()
        self.rows.append({'id': 1, 'tenant': self.tenant, 'subject': self.subject,
                          'kind': 'bot-requested', 'conversation': str(uuid4()),
                          'text': 'Synthetic report', 'markdown': '# Synthetic report'})
        self.assertEqual(self.notifier.ingest(), 1)
        event = self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})['events'][0]['event']
        foreign = {'tenant': self.tenant, 'subject': self.other}
        with self.assertRaises(ProviderDenied):
            self.call({'action': 'alerts.delete', 'owner': foreign, 'event': event})
        self.assertEqual(self.call({'action': 'alerts.delete', 'owner': self.owner, 'event': event}),
                         {'deleted': True})
        self.assertEqual(self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None}),
                         {'events': [], 'before': None, 'unread': 0})
        self.assertEqual(self.query('SELECT COUNT(*) FROM deliveries')[0][0], 0)
        self.assertEqual(self.notifier.ingest(), 0)
        with self.assertRaises(ProviderDenied):
            self.call({'action': 'alerts.delete', 'owner': self.owner, 'event': event})
        with self.assertRaises(ProviderDenied):
            self.call({'action': 'alerts.resolve', 'owner': self.owner, 'event': event})

    def test_delete_all_clears_only_owner_events_and_deliveries_without_replaying_sources(self):
        self.register()
        foreign = {'tenant': self.tenant, 'subject': self.other}
        self.register(owner=foreign)
        self.notifier.ingest()
        self.finished(1)
        self.finished(2, subject=self.other)
        self.finished(3)
        self.assertEqual(self.notifier.ingest(), 3)
        events = self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})['events']
        self.call({'action': 'alerts.read', 'owner': self.owner, 'event': events[0]['event']})
        with self.assertRaises(ProviderDenied):
            self.call({'action': 'alerts.delete_all', 'owner': self.owner, 'event': events[0]['event']})
        self.assertEqual(self.call({'action': 'alerts.delete_all', 'owner': self.owner}), {'deleted': 2})
        self.assertEqual(self.call({'action': 'alerts.delete_all', 'owner': self.owner}), {'deleted': 0})
        self.assertEqual(self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})['events'], [])
        self.assertEqual(len(self.call({'action': 'alerts.history', 'owner': foreign, 'before': None})['events']), 1)
        self.assertEqual(self.query_row('SELECT COUNT(*) FROM deliveries WHERE subject=?',
                                        (self.subject,))[0], 0)
        self.assertEqual(self.query_row('SELECT COUNT(*) FROM deliveries WHERE subject=?',
                                        (self.other,))[0], 1)
        self.assertEqual(self.query_row('SELECT COUNT(*) FROM subscriptions WHERE subject=?',
                                        (self.subject,))[0], 1)
        self.assertEqual(self.notifier.ingest(), 0)
        self.finished(4)
        self.assertEqual(self.notifier.ingest(), 1)
        self.assertEqual(len(self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})['events']), 1)


class ContentAlertReadTests(TestCase):
    def setUp(self):
        self.tenant, self.subject = str(uuid4()), str(uuid4())
        self.store = content_database(self).current_conversations(
            self.tenant, resolve_key=lambda *args: os.urandom(32))

    def test_completed_and_unverified_replies_advance_cursor_without_alerts(self):
        conversation = str(uuid4())
        with self.store.transaction():
            self.store.record_activity(self.subject, 'turn.finished', 'completed', conversation, str(uuid4()))
            self.store.record_activity(self.subject, 'turn.finished', 'unverified', conversation, str(uuid4()))
        _, read = content_source(lambda request: self.store.alert_rows(request['after']), self.tenant)
        page = read(0)
        self.assertEqual(page['latest'], 2)
        self.assertEqual(page['rows'], [])


class ConnectorAlertSourceTests(_AlertNotifierFixture, TestCase):
    """Expired credentials (ADR 0097)."""

    def test_reconnects_are_quiet_for_a_day(self):
        pages = {'reconnects': {'latest': 9, 'rows': [{'id': 8, 'subject': self.subject, 'provider': 'example'},
                                                      {'id': 9, 'subject': self.subject, 'provider': 'example'}]}}
        asked = []
        def call(request):
            asked.append(request)
            if request['after'] is None:
                return {'latest': 0, 'rows': []}
            page = pages[request['source']]
            return {'latest': page['latest'], 'rows': [row for row in page['rows'] if row['id'] > request['after']]}
        def failing(request):
            raise OSError('connector service restarting')
        # A notifier subclass may read further connector sources (``source_kinds``, ``added_kinds``); the open
        # notifier reads only expired credentials.
        self.notifier.sources = (connector_source(failing, self.tenant, 'gitlab', 'reconnects'),
                                 connector_source(call, self.tenant, 'example', 'reconnects'))
        receiver, auth, _ = self.register()
        self.notifier.ingest()
        self.assertEqual(self.notifier.ingest(), 1)
        self.assertEqual({request['source'] for request in asked}, {'reconnects'})
        self.assertTrue(all(set(request) == {'action', 'tenant', 'source', 'after'} for request in asked))
        kinds = dict(self.query('SELECT kind, conversation FROM events'))
        self.assertEqual(kinds, {'reconnect-required': None})
        history = self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})
        self.assertEqual({row['kind']: row['conversation'] for row in history['events']}, kinds)
        self.assertEqual(self.call({'action': 'alerts.history',
                                    'owner': {'tenant': self.tenant, 'subject': self.other},
                                    'before': None})['events'], [])
        pages['reconnects'] = {'latest': 10, 'rows': [{'id': 10, 'subject': self.subject, 'provider': 'example'}]}
        self.assertEqual(self.notifier.ingest(), 0)
        self.clock.now += 86401
        self.assertEqual(self.notifier.ingest(), 0)
        pages['reconnects'] = {'latest': 11, 'rows': [{'id': 11, 'subject': self.subject, 'provider': 'example'}]}
        self.assertEqual(self.notifier.ingest(), 1)
        for source in ('history', 'approvals'):
            with self.subTest(source=source), self.assertRaises(ProviderDenied):
                connector_source(call, self.tenant, 'example', source)

    def test_a_write_approval_alerts_while_it_waits_and_an_unattended_one_says_that_it_expired(self):
        requests, asked, conversation = {}, [], str(uuid4())
        def call(request):
            asked.append(request)
            if request['after'] is None:
                return {'latest': 0, 'rows': []}
            rows = [{'id': row, 'subject': self.subject, 'conversation': conversation, **fields}
                    for row, fields in requests.items()
                    if row in request['open'] and fields['outcome'] != 'waiting' or row > request['after']]
            return {'latest': max([request['after'], *requests]), 'rows': rows}
        self.notifier.sources = (connector_source(call, self.tenant, 'mcp', 'write-approvals'),)
        source = self.notifier.sources[0][0]
        history = lambda: [(row['kind'], row['severity'], row['conversation'], row['text']) for row in
                           self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})['events']]
        def delivered():
            self.sent.clear()
            self.notifier.deliver()
            return [(json.loads(decrypt(body, receiver, auth)), headers['TTL'], headers['Urgency'])
                    for _url, headers, body in self.sent]
        receiver, auth, _ = self.register()
        self.notifier.ingest()
        # The member's own turn: the open page shows the card, so the push waits a moment and a decision ends it.
        requests[1] = {'outcome': 'waiting'}
        self.assertEqual(self.notifier.ingest(), 1)
        waiting = ('write-approval', 'warning', conversation, None)
        self.assertEqual((history(), delivered()), ([waiting], []))
        requests[1] = {'outcome': 'decided'}
        # A source with an open approval is read on each pass, though no feed names it.
        self.assertEqual(self.notifier.ingest(set()), 0)
        self.clock.now += 3600
        self.assertEqual((history(), delivered()), ([], []))
        asked.clear()
        self.assertEqual((self.notifier.ingest(set()), asked), (0, []))
        # Undecided, the push goes out: content-free, urgent, and only for as long as the request can still wait.
        # The notifier read this one 40 seconds late.
        requests[2] = {'outcome': 'waiting', 'expires_at': self.clock.now + APPROVAL_SECONDS - 40}
        self.notifier.ingest({source})
        self.clock.now += ATTENDED_PUSH_SECONDS
        (payload, ttl, urgency), = delivered()
        self.assertEqual((set(payload), payload['kind'], ttl, urgency),
                         ({'v', 'event', 'kind'}, 'write-approval', str(APPROVAL_SECONDS - 40 - ATTENDED_PUSH_SECONDS), 'high'))
        # The member's own turn that expires only ends its alert. The link of an ended alert still opens the chat.
        requests[2] = {'outcome': 'expired'}
        self.assertEqual((self.notifier.ingest(set()), history()), (0, []))
        self.assertEqual(self.call({'action': 'alerts.resolve', 'owner': self.owner, 'event': payload['event']}),
                         {'conversation': conversation, 'kind': 'write-approval'})
        # No member watches a routine, a background job or a goal: the push goes at once, and an expiry is told once.
        requests[3] = {'outcome': 'waiting', 'unattended': True}
        self.notifier.ingest({source})
        self.assertEqual([push[0]['kind'] for push in delivered()], ['write-approval'])
        # A restarted notifier finds the open approval in its own records.
        self.notifier.cursors.clear(); self.notifier.waiting.clear()
        requests[3] = {'outcome': 'expired', 'unattended': True}
        self.assertEqual(self.notifier.ingest(), 1)
        self.assertEqual(asked[-1], {'action': 'alerts.since', 'tenant': self.tenant, 'source': 'write-approvals',
                                     'after': 3, 'open': [3]})
        expired = ('write-approval-expired', 'warning', conversation, None)
        self.assertEqual(history(), [expired])
        self.assertEqual([(push[0]['kind'], push[1:]) for push in delivered()],
                         [('write-approval-expired', (str(PUSH_TTL), 'normal'))])
        # A pushed approval whose push service answers too late is not sent again after its request ended.
        requests[4] = {'outcome': 'waiting', 'unattended': True}
        self.notifier.ingest({source})
        self.status = 503
        self.assertEqual(len(delivered()), 1)
        self.clock.now += APPROVAL_SECONDS
        self.status = 201
        self.assertEqual(delivered(), [])
        # An approval that the member deleted stays deleted, and its expiry is not told.
        self.call({'action': 'alerts.delete_all', 'owner': self.owner})
        requests[4] = {'outcome': 'expired', 'unattended': True}
        self.assertEqual((self.notifier.ingest(), history()), (0, []))
        # One that expired while the notifier was down is still told.
        requests[5] = {'outcome': 'expired', 'unattended': True}
        self.assertEqual((self.notifier.ingest({source}), history()), (1, [expired]))


class GrantReconnectAlertTests(_AlertNotifierFixture, TestCase):
    """ADR 0097 amendment 2026-10-11: a reconnect alert is one grant's, and clears."""

    def source(self, pages):
        def call(request):
            if request['after'] is None:
                return {'latest': 0, 'rows': []}
            rows = [row for row in pages if row['id'] > request['after']]
            return {'latest': max([request['after']] + [row['id'] for row in rows]), 'rows': rows}
        self.notifier.sources = (connector_source(call, self.tenant, 'example', 'reconnects'),)
        self.notifier.ingest()

    def open_alerts(self):
        return [(row['kind'], row.get('grant')) for row in
                self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})['events']]

    def test_each_grant_alerts_once_and_a_later_read_resolves_it(self):
        first, second = str(uuid4()), str(uuid4())
        pages = []
        self.source(pages)
        expired = lambda row, grant: {'id': row, 'subject': self.subject, 'provider': 'example',
                                      'outcome': 'credential-expired', 'grant': grant}
        pages += [expired(1, first), expired(2, first), expired(3, second)]
        self.assertEqual(self.notifier.ingest(), 2)
        self.assertEqual(sorted(self.open_alerts()), sorted([('reconnect-required', first), ('reconnect-required', second)]))
        pages.append({'id': 4, 'subject': self.subject, 'provider': 'example', 'outcome': 'read', 'grant': first})
        self.assertEqual(self.notifier.ingest(), 0)
        self.assertEqual(self.open_alerts(), [('reconnect-required', second)])
        # The same grant expiring again the same day stays quiet; a day later it alerts.
        pages.append(expired(5, first))
        self.assertEqual(self.notifier.ingest(), 0)
        self.clock.now += 86401
        pages.append(expired(6, first))
        self.assertEqual(self.notifier.ingest(), 1)

    def test_django_resolves_the_alerts_of_a_replaced_grant_for_its_own_member_only(self):
        grant = str(uuid4())
        pages = [{'id': 1, 'subject': self.subject, 'provider': 'example', 'outcome': 'credential-expired', 'grant': grant}]
        self.source(pages)
        self.assertEqual(self.notifier.ingest(), 1)
        self.assertEqual(self.open_alerts(), [('reconnect-required', grant)])
        other = {'tenant': self.tenant, 'subject': self.other}
        self.assertEqual(self.call({'action': 'alerts.resolve_grants', 'owner': other, 'grants': [grant]}), {'resolved': 0})
        self.assertEqual(self.call({'action': 'alerts.resolve_grants', 'owner': self.owner, 'grants': [grant]}), {'resolved': 1})
        self.assertEqual(self.open_alerts(), [])
        for grants in ([], ['x'], [grant] * 33, grant):
            with self.subTest(grants=grants), self.assertRaises(ProviderDenied):
                self.call({'action': 'alerts.resolve_grants', 'owner': self.owner, 'grants': grants})
        with self.assertRaises(ProviderDenied):
            self.call({'action': 'alerts.resolve_grants', 'owner': self.owner, 'grants': [grant]}, uid=WEB + 1)


class AlertNotifierConcurrencyTests(_AlertNotifierFixture, TestCase):
    """The serve thread and the ingest loop share one connection."""


    def test_a_malformed_source_row_is_skipped_and_the_page_still_lands(self):
        self.notifier.ingest()
        self.rows.append({'id': 1, 'kind': 'turn-finished'})  # no tenant or subject
        self.finished(2)
        self.assertEqual(self.notifier.ingest(), 1)
        self.assertEqual(self.query('SELECT source_row FROM events'), [(2,)])
        self.assertEqual(self.query('SELECT position FROM cursors')[0][0], 2)
        # A row that is not a record at all is skipped the same way.
        self.notifier.sources = [('content:t', lambda after: {'latest': 3, 'rows': ['not a row']})]
        self.assertEqual(self.notifier.ingest(), 0)
        self.assertEqual(self.query('SELECT position FROM cursors')[0][0], 3)
        # A malformed page is a source failure: the cursor waits and nothing raises.
        self.notifier.sources = [('content:t', lambda after: {'rows': []})]
        self.assertEqual(self.notifier.ingest(), 0)
        self.assertEqual(self.query('SELECT position FROM cursors')[0][0], 3)


@skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql',
            'Requires an isolated PostgreSQL test server.')
class MultiCompanyAlertTests(AlertPostgreSQLFixture, TestCase):
    """ADR 0097 amendment 2026-10-12: the notifier serves every company the
    world serves, and each company's alerts reach only that company's member."""

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.content_root = Path(directory.name) / 'content'
        self.content_root.mkdir(mode=0o700)
        alerts = Path(directory.name) / 'alerts'
        alerts.mkdir(mode=0o700)
        self.clock = Clock()
        self.store = self.open_alert_store()
        self.launch, self.second, self.unserved = (str(uuid4()) for _ in range(3))
        self.members = {tenant: str(uuid4()) for tenant in (self.launch, self.second, self.unserved)}
        # The node's companies: the content service answers only for these.
        self.node = {self.launch, self.second}
        self.stores, self.reads = {}, []
        service = object.__new__(ConversationService)
        # The content service reads the companies' conversations from its content database.
        self.content_database = content_database(self)
        service.content_database = self.content_database.serve_content_database()
        service.role, service.root, service.alerts_uid, service.caller_uid = 'content', self.content_root, 7, 8
        service.publisher_uid, service.rooms = 9, None
        service.consumer = type('Consumer', (), {'node_sessions': True, 'authority': staticmethod(
            lambda tenant: {} if tenant in self.node else None)})()
        self.service = service
        self.sent = []
        self.notifier = AlertNotifier(self.store, key=load_vapid_key(alerts), contact='mailto:ops@example.com',
                                      web_uid=WEB, send=lambda url, headers, body: self.sent.append(url) or 201,
                                      clock=self.clock)

    def content(self, request):
        # The notifier's uid reaches the real content service's alert read.
        self.reads.append(request.get('tenant'))
        return self.service._handle_once(request, 7)

    def company_store(self, tenant):
        store = self.content_database.current_conversations(tenant, resolve_key=lambda *args: os.urandom(32))
        self.stores[tenant] = store
        return store

    def bot_alert(self, tenant, text):
        conversation = str(uuid4())
        store = self.stores[tenant]
        with store.transaction():
            store.record_activity(self.members[tenant], 'bot.alert', 'requested', conversation, str(uuid4()))
        self.content_database.content_rows(
            'UPDATE tenant_activity SET alert_text=? WHERE id=(SELECT MAX(id) FROM tenant_activity WHERE tenant=?)',
            (text, tenant))
        return conversation

    def serve(self, tenants):
        self.notifier.serve(served_sources(self.content, tenants))

    def history(self, tenant, subject=None):
        owner = {'tenant': tenant, 'subject': subject or self.members[tenant]}
        return self.notifier.handle({'action': 'alerts.history', 'owner': owner, 'before': None}, WEB)['events']

    def register(self, tenant):
        _, _, subscription = browser()
        self.notifier.handle({'action': 'alerts.register', 'owner': {'tenant': tenant, 'subject': self.members[tenant]},
                              'device': str(uuid4()), 'subscription': subscription, 'session': 'a' * 64}, WEB)
        return subscription['endpoint']

    def quiet(self):
        return patch('sys.stderr', new_callable=io.StringIO)


    def test_a_company_ready_while_the_world_runs_raises_its_first_chats_alert(self):
        self.company_store(self.launch)
        self.serve([self.launch])
        self.notifier.ingest()
        # The launcher adds a company; its first chat has not created its store.
        self.serve([self.launch, self.second])
        self.assertEqual(self.notifier.ingest(), 0)
        self.assertEqual(self.query_row('SELECT position FROM cursors WHERE source=?',
                                        (f'content:{self.second}',))[0], 0)
        self.company_store(self.second)
        conversation = self.bot_alert(self.second, 'First chat.')
        self.assertEqual(self.notifier.ingest(), 1)
        self.assertEqual([(event['text'], event['conversation']) for event in self.history(self.second)],
                         [('First chat.', conversation)])
        self.assertEqual(self.history(self.launch), [])
        # The content change feed names only marked companies, so an
        # idle company's sources are not read and an unchanged one writes no cursor.
        from . import alert_changes
        tenants = [self.launch, self.second]
        self.notifier.serve(**AlertNotifier.served(self.content, tenants))
        with patch.object(alert_changes, 'GRACE_SECONDS', 0):
            self.assertEqual(len(self.notifier.changed_sources()), 4)  # A new feed names every source.
            self.assertEqual(self.notifier.changed_sources(), set())
            self.reads.clear()
            self.assertEqual(self.notifier.ingest(set()), 0)
            self.assertEqual(self.reads, [])
            self.bot_alert(self.launch, 'Second chat.')
            names = self.notifier.changed_sources()
            self.assertEqual(names, {f'content:{self.launch}', f'routines:{self.launch}'})
            self.assertEqual(self.notifier.ingest(names), 1)
            self.assertEqual(set(self.reads) - {None}, {self.launch})
        with patch.object(self.store, 'operations', wraps=self.store.operations) as operations:
            self.notifier.ingest()
        operations.assert_not_called()
        # An unavailable feed names all of its sources.
        self.notifier.feeds = (('content', Mock(side_effect=ProviderDenied('down')), {self.launch: ['x']}),)
        with self.quiet():
            self.assertEqual(self.notifier.changed_sources(), {'x'})


class ServedCompanySetTests(TestCase):
    """ADR 0097 amendment 2026-10-12: the launcher's private company set file."""

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / 'alert-companies.json'
        self.launch, self.second = str(uuid4()), str(uuid4())

    def write(self, value, mode=0o600):
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.path.unlink(missing_ok=True)
        self.path.write_bytes(data)
        self.path.chmod(mode)

    def test_only_a_private_well_formed_file_grows_the_set_and_it_never_drops_a_company(self):
        self.assertEqual(served_companies(None, [self.launch]), [self.launch])
        self.assertEqual(served_companies(self.path, [self.launch]), [self.launch])
        self.write({'tenants': [self.launch, self.second]})
        self.assertEqual(served_companies(self.path, [self.launch]), [self.launch, self.second])
        self.write({'tenants': [self.second]})
        self.assertEqual(served_companies(self.path, [self.launch]), [self.launch, self.second])
        # A malformed or shared file leaves the set unchanged.
        for value, mode in (({'tenants': [self.second]}, 0o640), ({'tenants': [self.second]}, 0o604),
                            (b'{', 0o600), ({'tenants': [self.second], 'extra': 1}, 0o600),
                            ({'tenants': self.second}, 0o600), ({'tenants': ['not-a-company']}, 0o600),
                            ({'tenants': [self.second.upper()]}, 0o600), ([self.second], 0o600)):
            with self.subTest(value=value, mode=oct(mode)), patch('sys.stderr', new_callable=io.StringIO):
                self.write(value, mode)
                self.assertEqual(served_companies(self.path, [self.launch]), [self.launch])
        target = self.root / 'target.json'
        target.write_text(json.dumps({'tenants': [self.second]}))
        target.chmod(0o600)
        self.path.unlink()
        self.path.symlink_to(target)
        with patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(served_companies(self.path, [self.launch]), [self.launch])
