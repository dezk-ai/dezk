"""ADR 0178: the Activity viewer role, the company presence settings, and the member notice."""
import json
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from .activity_settings import NOT_SHARED, SHARED, notice, set_presence, set_retention, shared_fields
from .capabilities import ROLE_CAPABILITIES
from .capability_contract import Capability as C
from .models import ActivitySettingChange, Membership, MembershipRoleChange, Organization, User
from .role_authoring import replace_roles, set_roles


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

    def shell(self, username):
        self.client.login(username=username, password='x')
        with patch('tenancy.views.current_model_selection', return_value=None):
            return self.client.get(reverse('api-bootstrap')).json()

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
