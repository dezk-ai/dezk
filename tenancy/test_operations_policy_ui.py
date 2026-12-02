"""The Security initializer is scoped, explicit, and cannot replace policy."""

from django.conf import settings
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from publication.models import AuthorityRecord
from .membership_test_fixtures import assign_roles
from .models import Membership, Organization, PolicyProfile, User
from .operations_policy import initialize
from .sign_in import AUTH_AT


class OperationsPolicyUiTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='First', slug='first')
        self.other = Organization.objects.create(name='Second', slug='second')
        self.user = User.objects.create_user(username='owner', email='owner@example.test')
        self.member = Membership.objects.create(organization=self.org, user=self.user,
                                               role=Membership.Role.SECURITY_ADMIN)
        self.client.force_login(self.user)
        session = self.client.session
        session['company_membership'] = str(self.member.pk)
        session[AUTH_AT] = timezone.now().timestamp()
        session.save()
        self.url = reverse('security-api-action', args=['operations-policy-initialize'])


    def test_repeat_and_existing_custom_policy_are_preserved(self):
        self.assertEqual(self.client.post(self.url).status_code, 200)
        profile = PolicyProfile.objects.get(organization=self.org)
        custom = [{'name': 'operations', 'type': 'allowed-set', 'value': []}]
        PolicyProfile.objects.filter(pk=profile.pk).update(company_defaults=custom)
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('No settings were changed', response.json()['notice'])
        profile.refresh_from_db()
        self.assertEqual(profile.company_defaults, custom)
        self.assertEqual(PolicyProfile.objects.filter(organization=self.org).count(), 1)
        self.assertEqual(AuthorityRecord.objects.filter(organization=self.org).count(), 1)

    def test_ordinary_suspended_and_setup_members_cannot_initialize(self):
        from django.core.exceptions import ValidationError
        for role, status in ((Membership.Role.MEMBER, Membership.Status.ACTIVE),
                             (Membership.Role.SECURITY_ADMIN, Membership.Status.SUSPENDED),
                             (Membership.Role.SECURITY_ADMIN, Membership.Status.SETUP)):
            Membership.objects.filter(pk=self.member.pk).update(status=status)
            assign_roles(self.member, role)
            with self.subTest(role=role, status=status), self.assertRaises(ValidationError):
                initialize(self.member)
        self.assertFalse(PolicyProfile.objects.exists())
        self.assertFalse(AuthorityRecord.objects.exists())
