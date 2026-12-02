"""ADR 0147 slice 4: the company retention period."""
import json
from unittest import skipUnless
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from testing.edition_test_support import open_edition

from . import entitlements
from .models import Membership, Organization, OrganizationEntitlement, User
from .retention import save_period


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class RetentionTests(TestCase):
    def hold_request_checks(self, body, post):
        """docs/editions.md owner decision of 2026-11-25: legal hold comes from an extension. The open answer has no hold
        field, and the open edition refuses a hold request as an invalid request. An extension's suite checks holds
        in its own tests."""
        self.assertEqual(set(body), {'schema', 'revision', 'conversation_days', 'changed_at', 'changed_by',
                                     'minimum_days', 'maximum_days'})
        for value in ({'action': 'place', 'scope': 'member', 'target': str(self.member.pk), 'reason': 'Matter'},
                      {'action': 'release', 'hold': str(uuid4()), 'reason': 'Closed'}):
            self.assertEqual(post(value).status_code, 400)

    def setUp(self):
        self.company = Organization.objects.create(name='Keep Co', slug='keep-co')
        self.admin = Membership.objects.create(user=User.objects.create_user(username='keep-admin', password='x'),
                                               organization=self.company, role=Membership.Role.SECURITY_ADMIN)
        self.member = Membership.objects.create(user=User.objects.create_user(username='keep-member', password='x'),
                                                organization=self.company)
        self.billing = Membership.objects.create(user=User.objects.create_user(username='keep-billing', password='x'),
                                                 organization=self.company, role=Membership.Role.BILLING_ADMIN)

    def tier(self, tier):
        OrganizationEntitlement.objects.filter(organization=self.company).update(tier=tier)


    def test_only_a_security_administrator_changes_retention(self):
        for member in (self.member, self.billing):
            with self.subTest(roles=member.assigned_roles), self.assertRaisesMessage(ValidationError, 'security administrator'):
                save_period(member, conversation_days=120, reason='No', expected_revision=None)
        policy = save_period(self.admin, conversation_days=120, reason='Policy', expected_revision=None)
        self.assertEqual((policy.created_by_id, policy.conversation_days), (self.admin.pk, 120))

    def test_the_open_edition_keeps_the_longest_period(self):
        self.tier('small_business')
        # docs/editions.md: the open edition has no tiers. It writes no record and ignores one that an upgrade kept:
        # each company keeps the longest period.
        self.assertFalse(OrganizationEntitlement.objects.filter(organization=self.company).exists())
        OrganizationEntitlement.objects.create(organization=self.company, tier='small_business', add_ons=[],
                                               catalog_revision=4, revision=1)
        self.assertEqual(entitlements.retention_maximum(self.company, 3650), 3650)
        self.assertEqual(save_period(self.admin, conversation_days=3650, reason='Ten years',
                                     expected_revision=None).conversation_days, 3650)

    def test_api_is_for_security_administrators_of_their_own_company(self):
        self.tier('enterprise')
        url = reverse('retention-api')
        for username in ('keep-member', 'keep-billing'):
            self.client.login(username=username, password='x')
            self.assertEqual(self.client.get(url).status_code, 404)
        self.client.login(username='keep-admin', password='x')
        body = self.client.get(url).json()
        self.assertEqual((body['revision'], body['minimum_days'], body['maximum_days']), (None, 90, 3650))
        post = lambda value: self.client.post(url, json.dumps(value), content_type='application/json')
        response = post({'action': 'period', 'conversation_days': 400, 'reason': 'Policy', 'expected_revision': None})
        self.assertEqual((response.status_code, response.json()['conversation_days']), (200, 400))
        self.assertEqual(post({'action': 'period', 'conversation_days': 400, 'reason': 'x', 'expected_revision': 1,
                               'organization': str(uuid4())}).status_code, 400)
        self.hold_request_checks(body, post)
