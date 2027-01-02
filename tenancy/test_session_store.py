"""The session store keeps a membership index on every write."""
from importlib import import_module
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore as DatabaseSessionStore
from django.contrib.sessions.models import Session
from django.test import TestCase

from .models import Membership, Organization, SessionMembership, User


class SessionStoreIndexTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name='Bank', slug='bank')
        self.user = User.objects.create_user(username='worker@bank.example', email='worker@bank.example')
        self.member = Membership.objects.create(organization=self.organization, user=self.user)

    def store(self):
        return import_module(settings.SESSION_ENGINE).SessionStore()

    def signed_in(self):
        session = self.store()
        session['_auth_user_id'] = str(self.user.pk)
        session['company_membership'] = str(self.member.pk)
        session.save()
        return session


    def test_save_rotation_change_and_flush_keep_the_index_exact(self):
        self.assertEqual(settings.SESSION_ENGINE, 'tenancy.session_store')
        session = self.signed_in()
        self.assertEqual(list(SessionMembership.objects.values_list('session_key', 'membership', 'user')),
                         [(session.session_key, str(self.member.pk), str(self.user.pk))])
        first_row = SessionMembership.objects.get(session_key=session.session_key)
        self.assertIsNotNone(first_row.public_id)
        self.assertIsNotNone(first_row.expires_at)
        session['auth_method'] = 'password'
        session.save()
        updated_row = SessionMembership.objects.get(session_key=session.session_key)
        self.assertEqual(updated_row.public_id, first_row.public_id)
        self.assertEqual(updated_row.auth_method, 'password')
        SessionMembership.objects.filter(session_key=session.session_key).update(
            sign_in_ip='203.0.113.10',
            last_ip='203.0.113.11',
            sign_in_country='PL',
            last_country='DE',
            client_label='Chrome · macOS',
        )
        old = session.session_key
        session.cycle_key()
        self.assertEqual(list(SessionMembership.objects.values_list('session_key', flat=True)),
                         [session.session_key])
        self.assertNotEqual(session.session_key, old)
        rotated_row = SessionMembership.objects.get(session_key=session.session_key)
        self.assertNotEqual(rotated_row.public_id, first_row.public_id)
        self.assertEqual(rotated_row.sign_in_ip, '203.0.113.10')
        self.assertEqual(rotated_row.last_ip, '203.0.113.11')
        self.assertEqual(rotated_row.sign_in_country, 'PL')
        self.assertEqual(rotated_row.last_country, 'DE')
        self.assertEqual(rotated_row.client_label, 'Chrome · macOS')
        self.assertEqual(rotated_row.auth_method, 'password')
        del session['company_membership']
        session.save()
        self.assertFalse(SessionMembership.objects.exists())
        session['company_membership'] = str(self.member.pk)
        session.save()
        session.flush()
        self.assertFalse(SessionMembership.objects.exists())

    def test_a_web_sign_in_is_indexed(self):
        self.client.force_login(self.user)
        session = self.client.session
        session['company_membership'] = str(self.member.pk)
        session.save()
        self.assertTrue(SessionMembership.objects.filter(
            session_key=session.session_key, membership=str(self.member.pk)).exists())

    def test_deactivation_decodes_only_this_memberships_sessions(self):
        from .session_end import end_web_sessions
        mine, other_user = self.signed_in(), User.objects.create_user(username='other@bank.example')
        other = Membership.objects.create(organization=self.organization, user=other_user)
        theirs = self.store()
        theirs['_auth_user_id'] = str(other_user.pk)
        theirs['company_membership'] = str(other.pk)
        theirs.save()
        for _ in range(5):
            unrelated = self.store()
            unrelated['note'] = 'not signed in'
            unrelated.save()
        with mock.patch.object(Session, 'get_decoded', autospec=True,
                               side_effect=Session.get_decoded) as decoded:
            self.assertEqual(end_web_sessions(self.member), 1)
        self.assertEqual(decoded.call_count, 1)
        self.assertFalse(Session.objects.filter(session_key=mine.session_key).exists())
        self.assertTrue(Session.objects.filter(session_key=theirs.session_key).exists())
        self.assertFalse(SessionMembership.objects.filter(membership=str(self.member.pk)).exists())

    def test_an_index_row_that_disagrees_with_the_session_ends_nothing(self):
        from .session_end import end_web_sessions
        session = self.signed_in()
        stranger = Membership.objects.create(
            organization=self.organization, user=User.objects.create_user(username='x@bank.example'))
        SessionMembership.objects.filter(session_key=session.session_key).update(membership=str(stranger.pk))
        self.assertEqual(end_web_sessions(stranger), 0)
        self.assertTrue(Session.objects.filter(session_key=session.session_key).exists())

    def test_the_migration_backfill_indexes_sessions_written_before_the_store(self):
        from django.apps import apps
        migration = import_module('tenancy.migrations.0062_sessionmembership')
        legacy = DatabaseSessionStore()
        legacy['_auth_user_id'] = str(self.user.pk)
        legacy['company_membership'] = str(self.member.pk)
        legacy.save()
        self.assertFalse(SessionMembership.objects.exists())
        migration.index_live_sessions(apps, None)
        self.assertTrue(SessionMembership.objects.filter(
            session_key=legacy.session_key, membership=str(self.member.pk)).exists())

    def test_each_save_copies_the_activity_stamp_in_the_same_write(self):
        session = self.signed_in()
        self.assertIsNone(SessionMembership.objects.get().last_seen)
        session['auth_seen'] = 1234
        session.save()
        self.assertEqual(SessionMembership.objects.get().last_seen, 1234.0)
        session['auth_seen'] = True
        session.save()
        self.assertIsNone(SessionMembership.objects.get().last_seen)
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as unstamped:
            session.save()
        session['auth_seen'] = 99.5
        with CaptureQueriesContext(connection) as stamped:
            session.save()
        self.assertEqual(len(stamped), len(unstamped))
        self.assertEqual(SessionMembership.objects.get().last_seen, 99.5)

    def test_the_migration_backfill_copies_live_stamps_only(self):
        from datetime import timedelta
        from django.apps import apps
        from django.utils import timezone
        migration = import_module('tenancy.migrations.0127_sessionmembership_last_seen')
        live, expired = self.signed_in(), self.signed_in()
        for session, seen in ((live, 50.0), (expired, 60.0)):
            session['auth_seen'] = seen
            session.save()
        SessionMembership.objects.update(last_seen=None)
        Session.objects.filter(session_key=expired.session_key).update(
            expire_date=timezone.now() - timedelta(seconds=1))
        migration.copy_live_stamps(apps, None)
        self.assertEqual(dict(SessionMembership.objects.values_list('session_key', 'last_seen')),
                         {live.session_key: 50.0, expired.session_key: None})

    def test_no_application_code_builds_sessions_around_the_store(self):
        """Every session write must go through the configured store."""
        root = Path(settings.BASE_DIR)
        allowed = {root / 'tenancy' / 'session_store.py'}
        found = []
        for directory in ('tenancy', 'workspaces', 'publication', 'control_plane', 'scripts'):
            for path in (root / directory).rglob('*.py'):
                if (path in allowed or path.name.startswith('test_') or 'migrations' in path.parts):
                    continue
                text = path.read_text(encoding='utf-8')
                if 'backends.db import SessionStore' in text or 'Session.objects.create' in text:
                    found.append(str(path.relative_to(root)))
        self.assertEqual(found, [])
