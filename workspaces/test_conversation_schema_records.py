"""Current conversation database invariants, not runtime adapter qualification."""
import os
from unittest import skipUnless
from uuid import uuid4

import psycopg
from django.conf import settings
from django.test import SimpleTestCase

from testing.service_schema_test_support import ServiceDatabaseFixture
from control_plane import dezk_env


class ConversationSchemaCases:
    def prepare_namespaces(self):
        self.tenant, self.foreign, self.conversation, self.message = [str(uuid4()) for _ in range(4)]
        for tenant in (self.tenant, self.foreign):
            self.execute('INSERT INTO content_service.conversation_namespaces(tenant) VALUES (%s)', (tenant,))

    def execute(self, statement, values=()):
        return self.db.execute(statement, values)

    def record(self, tenant):
        return self.execute('''INSERT INTO content_service.content
            (tenant,conversation,subject,message,kind,sequence,nonce,ciphertext)
            VALUES (%s,%s,'member',%s,'user',0,%s,%s) RETURNING id''',
            (tenant, self.conversation, self.message, b'nonce', b'encrypted')).fetchone()[0]

    def test_same_opaque_content_identity_is_independent_between_tenants(self):
        first, second = self.record(self.tenant), self.record(self.foreign)
        self.assertNotEqual(first, second)
        with self.assertRaises(self.conflict), self.atomic():
            self.record(self.tenant)
        for tenant, expected in ((self.tenant, first), (self.foreign, second)):
            row = self.execute('SELECT id,ciphertext FROM content_service.content WHERE tenant=%s', (tenant,)).fetchone()
            self.assertEqual((row[0], bytes(row[1])), (expected, b'encrypted'))

    def test_insertion_id_does_not_restart_after_content_deletion(self):
        first = self.record(self.tenant)
        self.execute('DELETE FROM content_service.content WHERE tenant=%s', (self.tenant,))
        self.assertGreater(self.record(self.tenant), first)

    def test_request_deduplication_is_scoped_to_tenant_and_subject(self):
        statement = '''INSERT INTO content_service.requests(tenant,subject,request,conversation,message)
            VALUES (%s,%s,'same-request',%s,%s)'''
        for tenant, subject in ((self.tenant, 'member'), (self.foreign, 'member'), (self.tenant, 'other')):
            self.execute(statement, (tenant, subject, self.conversation, self.message))
        with self.assertRaises(self.conflict), self.atomic():
            self.execute(statement, (self.tenant, 'member', str(uuid4()), str(uuid4())))
        self.assertEqual(self.execute('SELECT count(*) FROM content_service.requests').fetchone()[0], 3)

    def test_expired_cursor_cannot_reopen_change_or_be_reused_and_floor_cannot_decrease(self):
        self.execute('''INSERT INTO content_service.conversation_cursors(tenant,conversation,subject,last_cursor)
            VALUES (%s,%s,'member',2)''', (self.tenant, self.conversation))
        self.execute('''INSERT INTO content_service.conversation_turns(tenant,conversation,subject,message,cursor,position,expired_at)
            VALUES (%s,%s,'member',%s,1,1,100)''', (self.tenant, self.conversation, self.message))
        for end in (None, 101):
            with self.subTest(end=end), self.assertRaises(self.conflict), self.atomic():
                self.execute('UPDATE content_service.conversation_turns SET expired_at=%s WHERE tenant=%s', (end, self.tenant))
        with self.assertRaises(self.conflict), self.atomic():
            self.execute('''INSERT INTO content_service.conversation_turns(tenant,conversation,subject,message,cursor,position)
                VALUES (%s,%s,'member',%s,1,2)''', (self.tenant, self.conversation, str(uuid4())))
        with self.assertRaises(self.conflict), self.atomic():
            self.execute('UPDATE content_service.conversation_cursors SET last_cursor=1 WHERE tenant=%s', (self.tenant,))
        self.execute('UPDATE content_service.conversation_cursors SET last_cursor=3 WHERE tenant=%s', (self.tenant,))
        self.assertEqual(self.execute('SELECT last_cursor FROM content_service.conversation_cursors WHERE tenant=%s',
            (self.tenant,)).fetchone()[0], 3)

    def test_content_namespace_is_enforced_at_commit(self):
        with self.assertRaises(self.conflict), self.atomic():
            self.record(str(uuid4()))


@skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'
    and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'), 'Requires isolated verified-TLS PostgreSQL.')
class ConversationSchemaPostgreSQLTests(ServiceDatabaseFixture, ConversationSchemaCases, SimpleTestCase):
    fixture_service, fixture_schema = 'content-service', 'content_service'
    databases = {'default'}
    conflict = psycopg.IntegrityError

    def setUp(self):
        super().setUp()
        self.bootstrap_service()
        self.db = self.connect()
        self.addCleanup(self.db.close)
        self.prepare_namespaces()

    def atomic(self):
        return self.db.transaction()
