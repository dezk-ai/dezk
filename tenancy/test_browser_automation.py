from datetime import timedelta
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from publication.models import AuthorityRecord, TenantAuthority
from .browser_automation import (CAPABILITY, delegate_browser_automation, delegated,
                                 grant_group_browser_automation, newest_profile)
from .groups import save_group
from .managed_policy import resolve_subject_policy
from .models import ManagedPolicyRule, Membership, Organization, PolicyProfile, Team, User

BOT = ['bot:dispatch', 'conversation:access', 'model:respond']


class GroupBrowserAutomationTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='Company', slug='company')
        self.admin = Membership.objects.create(organization=self.org, role=Membership.Role.SECURITY_ADMIN,
            user=User.objects.create_user(username='admin'))
        self.person = Membership.objects.create(organization=self.org, user=User.objects.create_user(username='person'))
        self.other = Membership.objects.create(organization=self.org, user=User.objects.create_user(username='other'))
        dims = [{'name': 'operations', 'type': 'allowed-set', 'value': BOT}]
        PolicyProfile.objects.create(organization=self.org, revision=1, company_defaults=dims,
            platform_envelope=dims, team_delegation_ceiling=dims)
        TenantAuthority.objects.create(organization=self.org, current_revision=1)
        self.group = save_group(self.admin, name='Researchers', subjects=[str(self.person.pk)])

    def operations(self, member, **options):
        policy = resolve_subject_policy(member, **options).policy
        return set(next(d.value for d in policy.dimensions if d.name == 'operations'))

    def grant(self, **options):
        return grant_group_browser_automation(
            self.admin, str(self.group.pk), **{'reason': 'Read the supplier portal.', **options})

    def test_delegation_keeps_the_capability_out_of_company_defaults(self):
        profile = delegate_browser_automation(self.org)
        self.assertTrue(delegated(profile))
        self.assertGreater(profile.revision, 1)
        self.assertEqual(profile.company_defaults[0]['value'], BOT)
        self.assertIn(CAPABILITY, profile.team_delegation_ceiling[0]['value'])
        self.assertIn(CAPABILITY, profile.platform_envelope[0]['value'])
        self.assertEqual(delegate_browser_automation(self.org), profile)
        # docs/editions.md: only an extension adds the provider write operations; the open edition adds none.
        from .test_managed_policy import connector_write_operations
        self.assertEqual(self.operations(self.person), set(BOT) | connector_write_operations())
        self.assertEqual(AuthorityRecord.objects.latest('revision').payload['operation'],
                         'browser-automation-delegation')


    def test_a_group_grant_reaches_only_its_members_until_expiry(self):
        delegate_browser_automation(self.org)
        rule = self.grant(days=7)
        self.assertEqual((rule.tier, rule.operation, rule.owner), ('team', 'grant', self.group.pk))
        self.assertIn(CAPABILITY, self.operations(self.person))
        self.assertNotIn(CAPABILITY, self.operations(self.other))
        later = timezone.now() + timedelta(days=8)
        self.assertNotIn(CAPABILITY, self.operations(self.person, evaluation_time=later))
        record = AuthorityRecord.objects.latest('revision')
        self.assertEqual((record.payload['operation'], record.payload['group']),
                         ('browser-automation-grant', str(self.group.pk)))


    def test_grants_require_delegation_an_administrator_a_live_group_and_bounds(self):
        with self.assertRaisesRegex(ValidationError, 'does not delegate'):
            self.grant()
        delegate_browser_automation(self.org)
        count = ManagedPolicyRule.objects.count()
        with self.assertRaisesRegex(ValidationError, 'administrator'):
            grant_group_browser_automation(self.person, str(self.group.pk), reason='x')
        foreign = Team.objects.create(organization=Organization.objects.create(name='Other', slug='other'),
                                      name='Elsewhere', revision=1)
        for group in (str(uuid4()), str(foreign.pk), 'not-a-group'):
            with self.subTest(group=group), self.assertRaisesRegex(ValidationError, 'Group unavailable'):
                grant_group_browser_automation(self.admin, group, reason='x')
        for days in (0, 91, '7', None):
            with self.subTest(days=days), self.assertRaises(ValidationError):
                self.grant(days=days)
        for reason in ('', ' ', 'x' * 513, None):
            with self.subTest(reason=reason), self.assertRaises(ValidationError):
                self.grant(reason=reason)
        Team.objects.filter(pk=self.group.pk).update(active=False)
        with self.assertRaisesRegex(ValidationError, 'Group unavailable'):
            self.grant()
        self.assertEqual(ManagedPolicyRule.objects.count(), count)

    def test_without_a_saved_profile_the_operator_supplies_defaults(self):
        other = Organization.objects.create(name='Fresh', slug='fresh')
        TenantAuthority.objects.create(organization=other, current_revision=1)
        with self.assertRaises(ValidationError):
            delegate_browser_automation(other)
        dims = [{'name': 'operations', 'type': 'allowed-set', 'value': BOT}]
        profile = delegate_browser_automation(other, defaults=dims)
        self.assertTrue(delegated(profile))
        self.assertEqual(newest_profile(other), profile)


class GroupBrowserAutomationViewTests(TestCase):
    def setUp(self):
        from django.urls import reverse
        self.url = reverse('company-groups')
        self.bootstrap = reverse('api-bootstrap')
        self.org = Organization.objects.create(name='Company', slug='company')
        self.admin = Membership.objects.create(organization=self.org, role=Membership.Role.SECURITY_ADMIN,
            user=User.objects.create_user(username='admin'))
        self.person = Membership.objects.create(organization=self.org, user=User.objects.create_user(username='person'))
        dims = [{'name': 'operations', 'type': 'allowed-set', 'value': BOT}]
        PolicyProfile.objects.create(organization=self.org, revision=1, company_defaults=dims,
            platform_envelope=dims, team_delegation_ceiling=dims)
        TenantAuthority.objects.create(organization=self.org, current_revision=1)
        self.group = save_group(self.admin, name='Researchers', subjects=[str(self.person.pk)])
        self.client.force_login(self.admin.user)

    def snapshot(self):
        return self.client.get(self.bootstrap).json()['snapshots']['groups']

    def post(self, **changes):
        self.group.refresh_from_db()
        return self.client.post(self.url, {'group': str(self.group.pk), 'revision': str(self.group.revision),
                                           'name': self.group.name, 'subjects': [str(self.person.pk)],
                                           'browser_policy': '1', 'browser_revision': '', **changes})


    def test_stale_group_form_and_company_actions_are_refused(self):
        self.assertRedirects(self.post(), reverse('home'), fetch_redirect_response=False)
        self.assertIn('Browser tools are now always included', self.client.session['settings_notice'])
        self.assertFalse(self.group.browser_policies.exists())
        for action in ('browser-tools-enable', 'browser-tools-disable'):
            self.assertEqual(self.client.post('/company/security/api/' + action + '/').status_code, 404)
