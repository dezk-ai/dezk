"""ADR 0178: the Activity viewer role, the company presence settings, and the member notice."""
import json

from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from .activity_settings import set_presence, set_retention
from .models import ActivitySettingChange, Membership, Organization, User
from .role_authoring import replace_roles, set_roles
from importlib import import_module
from django.conf import settings
from django.utils import timezone
from .sign_in import AUTH_SEEN


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ActivitySettingsTests(TestCase):
    def setUp(self):
        self.company = Organization.objects.create(name='Watch Company', slug='watch')
        self.other = Organization.objects.create(name='Elsewhere', slug='elsewhere-watch')
        self.admin = self.member('watch-admin', self.company, ['security_admin'])
        self.viewer = self.member('watch-viewer', self.company, ['member'])
        self.plain = self.member('watch-plain', self.company, ['member'])
        self.stranger = self.member('watch-stranger', self.other, ['security_admin'])

    def member(self, name, company, roles):
        member = Membership.objects.create(user=User.objects.create_user(username=name, password='x', email=f'{name}@example.test'),
                                           organization=company)
        with transaction.atomic():
            replace_roles(member, sorted(roles))
        return member

    def post(self, **body):
        return self.client.post(reverse('company-activity-settings'), json.dumps(body), content_type='application/json')


    def test_presence_and_retention_changes_are_recorded_and_audited(self):
        self.assertTrue(set_presence(self.admin, False))
        self.assertFalse(set_presence(self.admin, False))
        self.assertTrue(set_retention(self.admin, 30))
        with self.assertRaises(ValidationError):
            set_retention(self.admin, 3)
        with self.assertRaises(ValidationError):
            set_presence(self.admin, 'off')
        presence, retention = ActivitySettingChange.objects.order_by('created_at')
        self.assertEqual((presence.setting, presence.previous, presence.current), ('presence', 'on', 'off'))
        self.assertEqual((retention.setting, retention.previous, retention.current), ('retention', '7', '30'))
        self.assertEqual((presence.actor_id, retention.actor_id), (self.admin.pk, self.admin.pk))
        with self.assertRaises(ValueError):
            presence.save()

    def test_only_a_security_administrator_changes_the_settings(self):
        set_roles(self.admin, self.viewer.pk, roles=['activity_viewer'], expected_revision=self.viewer.role_revision)
        for username in ('watch-viewer', 'watch-plain'):
            self.client.login(username=username, password='x')
            self.assertEqual(self.post(presence=False).status_code, 404)
        self.client.login(username='watch-admin', password='x')
        self.assertEqual(self.post(presence='no').status_code, 400)
        self.assertEqual(self.post(unknown=True).status_code, 400)
        body = self.post(presence=False, retention_days=1).json()
        self.assertEqual((body['notice']['presence'], body['notice']['retention_days']), (False, 1))
        self.assertEqual([viewer['email'] for viewer in body['viewers']], ['watch-viewer@example.test'])
        # Another company's administrator changes only their own company.
        self.client.login(username='watch-stranger', password='x')
        self.assertEqual(self.post(presence=False).json()['viewers'], [])
        self.company.refresh_from_db(); self.other.refresh_from_db()
        self.assertEqual((self.company.activity_retention_days, self.other.activity_presence), (1, False))
        self.assertEqual(ActivitySettingChange.objects.filter(organization=self.company).count(), 2)


# --- Merged from tenancy/test_activity_view.py ---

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
