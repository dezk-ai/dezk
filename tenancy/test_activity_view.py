"""ADR 0178: the people of the company activity view, for Activity viewers only."""
from importlib import import_module

from django.conf import settings
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .activity_view import presence_state
from .models import Membership, Organization, User
from .role_authoring import replace_roles
from .sign_in import AUTH_SEEN


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ActivityPeopleTests(TestCase):
    def setUp(self):
        self.company = Organization.objects.create(name='Bank', slug='bank-activity')
        self.other = Organization.objects.create(name='Mill', slug='mill-activity')
        self.viewer = self.member('viewer', self.company, ['activity_viewer'])
        self.admin = self.member('admin', self.company, ['security_admin', 'auditor'])
        self.worker = self.member('worker', self.company, ['member'])
        self.away = self.member('away', self.company, ['member'])
        self.stranger = self.member('stranger', self.other, ['member'])

    def member(self, name, company, roles):
        user = User.objects.create_user(username=name, email=f'{name}@example.test', password='x', first_name=name.title())
        member = Membership.objects.create(organization=company, user=user)
        with transaction.atomic():
            replace_roles(member, sorted(roles))
        return member

    def session(self, member, seen):
        session = import_module(settings.SESSION_ENGINE).SessionStore()
        session['_auth_user_id'] = str(member.user_id)
        session['company_membership'] = str(member.pk)
        session[AUTH_SEEN] = seen
        session.save()

    def read(self, username):
        self.client.login(username=username, password='x')
        return self.client.get(reverse('company-activity-people'))

    def test_only_an_activity_viewer_reads_the_people_of_their_own_company(self):
        now = timezone.now().timestamp()
        self.session(self.worker, now - 60)
        self.session(self.stranger, now - 60)
        for username in ('admin', 'worker'):
            self.assertEqual(self.read(username).status_code, 404)
        body = self.read('viewer').json()
        names = {person['name']: person for person in body['people']}
        self.assertEqual(set(names), {'Viewer', 'Admin', 'Worker', 'Away'})
        self.assertEqual(names['Worker']['state'], 'active')
        self.assertEqual(names['Worker']['subject'], str(self.worker.pk))
        self.assertEqual(names['Away']['state'], 'offline')
        self.assertTrue(body['presence'])
        self.assertEqual(set(body['rules']), {'active', 'idle', 'no_signal', 'offline'})
        # Metadata only: a name, a state, and a time.
        self.assertTrue(all(set(person) <= {'subject', 'name', 'state', 'last_seen'} for person in body['people']))
