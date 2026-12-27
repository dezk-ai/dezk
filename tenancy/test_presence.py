"""The presence read covers one company in one query (ADR 0178 step 0)."""
from datetime import timedelta
from importlib import import_module

from django.conf import settings
from django.contrib.sessions.models import Session
from django.test import TestCase
from django.utils import timezone

from .models import Membership, Organization, SessionMembership, User
from .presence import last_seen_by_membership
from .session_store import SEEN_KEY
from .sign_in import AUTH_SEEN


class PresenceTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name='Bank', slug='bank')
        self.other_company = Organization.objects.create(name='Mill', slug='mill')
        # Recent stamps: a session idle past the sign-in limit is not current.
        self.base = timezone.now().timestamp() - 100

    def member(self, name, organization=None, **fields):
        user = User.objects.create_user(username=f'{name}@example.test', email=f'{name}@example.test')
        return Membership.objects.create(organization=organization or self.organization, user=user, **fields)

    def session(self, member, seen):
        session = import_module(settings.SESSION_ENGINE).SessionStore()
        session['_auth_user_id'] = str(member.user_id)
        session['company_membership'] = str(member.pk)
        if seen is not None:
            session[AUTH_SEEN] = seen
        session.save()
        return session


    def test_a_whole_company_is_read_in_one_query(self):
        self.assertEqual(SEEN_KEY, AUTH_SEEN)
        members = [self.member(f'worker{index}') for index in range(50)]
        now = timezone.now().timestamp()
        for index, member in enumerate(members):
            for offset in range(3):
                self.session(member, now - index - offset * 100)
        with self.assertNumQueries(1):
            seen = last_seen_by_membership(self.organization)
        self.assertEqual(seen, {member.pk: now - index for index, member in enumerate(members)})

    def test_another_companys_sessions_are_never_returned(self):
        mine, theirs = self.member('mine'), self.member('theirs', self.other_company)
        self.session(mine, self.base + 10.0)
        self.session(theirs, self.base + 20.0)
        self.assertEqual(last_seen_by_membership(self.organization), {mine.pk: self.base + 10.0})
        self.assertEqual(last_seen_by_membership(self.other_company), {theirs.pk: self.base + 20.0})

    def test_an_index_row_naming_another_companys_member_counts_only_there(self):
        theirs = self.member('theirs', self.other_company)
        self.session(theirs, self.base + 20.0)
        self.assertEqual(last_seen_by_membership(self.organization), {})

    def test_only_active_memberships_count(self):
        active = self.member('active')
        self.session(active, self.base + 1.0)
        for status in ('suspended', 'setup', 'provisioned', 'deleted'):
            self.session(self.member(status, status=status), self.base + 2.0)
        self.assertEqual(last_seen_by_membership(self.organization), {active.pk: self.base + 1.0})

    def test_expired_sessions_are_ignored(self):
        member = self.member('worker')
        fresh, stale = self.session(member, self.base + 5.0), self.session(member, self.base + 9.0)
        Session.objects.filter(session_key=stale.session_key).update(
            expire_date=timezone.now() - timedelta(seconds=1))
        self.assertTrue(SessionMembership.objects.filter(session_key=stale.session_key).exists())
        self.assertEqual(last_seen_by_membership(self.organization), {member.pk: self.base + 5.0})
        later = timezone.now() + timedelta(seconds=settings.SESSION_COOKIE_AGE + 60)
        self.assertEqual(last_seen_by_membership(self.organization, now=later), {})
        self.assertTrue(Session.objects.filter(session_key=fresh.session_key).exists())

    def test_sign_out_removes_presence(self):
        member = self.member('worker')
        session = self.session(member, self.base + 5.0)
        session.flush()
        self.assertEqual(last_seen_by_membership(self.organization), {})
        self.assertFalse(SessionMembership.objects.exists())

    def test_a_session_without_a_stamp_shows_no_presence(self):
        member = self.member('worker')
        self.session(member, None)
        self.session(self.member('odd'), 'yesterday')
        self.assertEqual(last_seen_by_membership(self.organization), {})

    def test_a_new_stamp_reaches_the_read_on_the_next_save(self):
        member = self.member('worker')
        session = self.session(member, self.base + 5.0)
        session[AUTH_SEEN] = self.base + 40.0
        session.save()
        self.assertEqual(last_seen_by_membership(self.organization), {member.pk: self.base + 40.0})

    def test_a_session_idle_past_the_sign_in_limit_is_offline(self):
        # With the default idle limit off, an old live session stays present.
        from django.test import override_settings
        from .models import SessionLimitPolicy
        member = self.member('worker')
        now = timezone.now()
        old = self.session(member, now.timestamp() - 8 * 3600 - 5)
        self.assertEqual(list(last_seen_by_membership(self.organization, now=now)), [member.pk])
        # Under a finite idle limit, an idle session is not current (ADR 0098), so it shows no presence.
        with override_settings(SIGN_IN_IDLE_SECONDS=28800, SIGN_IN_IDLE_CEILING=48 * 3600):
            self.assertEqual(last_seen_by_membership(self.organization, now=now), {})
            fresh = self.session(member, now.timestamp() - 28800 + 5)
            self.assertEqual(list(last_seen_by_membership(self.organization, now=now)), [member.pk])
            fresh.flush()
        # A company policy turning idle logout off overrides a finite default setting in one query.
        SessionLimitPolicy.objects.create(
            organization=self.organization, revision=1, idle_seconds=None, absolute_seconds=None, created_by=member)
        with override_settings(SIGN_IN_IDLE_SECONDS=28800, SIGN_IN_IDLE_CEILING=None):
            with self.assertNumQueries(1):
                self.assertEqual(list(last_seen_by_membership(self.organization, now=now)), [member.pk])
        self.assertTrue(SessionMembership.objects.filter(session_key=old.session_key).exists())
