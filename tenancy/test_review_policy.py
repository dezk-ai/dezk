from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from publication.models import AuthorityRecord, TenantAuthority
from testing.edition_test_support import open_edition
from workspaces.firecracker import ProviderDenied
from .groups import save_group
from .models import Membership, Organization, PolicyProfile, ReviewPolicy, User
from .review_policy import REVIEW_CLASSES, effective_review, save_review_policy
from .test_review_model import select_supported_review_model
from .membership_test_fixtures import cutover_roles


class ReviewPolicyTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='Company', slug='company')
        self.admin = cutover_roles(Membership.objects.create(organization=self.org, role=Membership.Role.SECURITY_ADMIN,
            user=User.objects.create_user(username='admin')))
        self.person = Membership.objects.create(organization=self.org, user=User.objects.create_user(username='member'))
        self.other = Membership.objects.create(organization=self.org, user=User.objects.create_user(username='other'))
        dims = [{'name': 'operations', 'type': 'allowed-set', 'value': ['bot:dispatch']}]
        PolicyProfile.objects.create(organization=self.org, revision=1, company_defaults=dims,
            platform_envelope=dims, team_delegation_ceiling=dims)
        TenantAuthority.objects.create(organization=self.org, current_revision=1)
        # The configurable classes are off without a review model (ADR 0083 amendment, 2026-10-02).
        self.review_model = select_supported_review_model(self.admin)

    def group(self, name, subjects):
        return save_group(self.admin, name=name, subjects=[str(item.pk) for item in subjects])

    def company(self, modes, expected=None):
        return save_review_policy(self.admin, modes=modes, expected_revision=expected)


    def test_invalid_stale_and_unauthorized_saves_change_nothing(self):
        current = self.company({'shell': 'off', 'connector': 'required'})
        count = AuthorityRecord.objects.count()
        for actor, change in (
                (self.person, {'modes': {'shell': 'off', 'connector': 'off'}, 'expected_revision': current.revision}),
                (self.admin, {'modes': {'shell': 'off', 'connector': 'off'}, 'expected_revision': None}),
                (self.admin, {'modes': {'shell': 'off'}, 'expected_revision': current.revision}),
                (self.admin, {'modes': {'shell': 'off', 'connector': 'maybe'}, 'expected_revision': current.revision}),
                (self.admin, {'modes': {'shell': 'off', 'connector': 'off', 'browser': 'off'},
                              'expected_revision': current.revision}),
                (self.admin, {'modes': {'connector': 'off'}, 'team': '00000000-0000-0000-0000-000000000000'})):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                save_review_policy(actor, **change)
        self.assertEqual(AuthorityRecord.objects.count(), count)
        self.assertEqual(ReviewPolicy.objects.count(), 1)

    def test_failed_outbox_writes_no_revision(self):
        with patch('tenancy.review_policy.reserve_authority_change', side_effect=RuntimeError('outbox unavailable')):
            with self.assertRaises(RuntimeError):
                self.company({'shell': 'off', 'connector': 'off'})
        self.assertFalse(ReviewPolicy.objects.exists())

    def test_save_records_a_restriction_and_unchanged_save_is_a_no_op(self):
        saved = self.company({'shell': 'required', 'connector': 'off'})
        record = AuthorityRecord.objects.latest('revision')
        self.assertEqual(record.kind, AuthorityRecord.Kind.RESTRICTION)
        self.assertEqual(record.payload['operation'], 'review-policy-update')
        self.assertEqual(record.payload['modes'], {'connector': 'off', 'shell': 'required'})
        self.assertEqual(self.company({'connector': 'off', 'shell': 'required'}, saved.revision), saved)
        self.assertEqual(AuthorityRecord.objects.latest('revision'), record)
        with self.assertRaises(ValidationError):
            ReviewPolicy.objects.filter(pk=saved.pk).first().save()


    def test_group_page_saves_both_forms_and_the_effective_view_names_sources(self):
        self.client.force_login(self.admin.user)
        url = reverse('company-groups')
        response = self.client.post(url, {'company_review': '1', 'review_revision': '',
                                           'review_shell': 'off', 'review_connector': 'off'})
        self.assertEqual(response.status_code, 302)
        company = ReviewPolicy.objects.get(team=None)
        team = self.group('Strict', [self.person])
        response = self.client.post(url, {
            'group': str(team.pk), 'revision': team.revision, 'name': 'Strict',
            'subjects': [str(self.person.pk)], 'review_policy': '1', 'review_revision': '',
            'review_shell': 'inherit', 'review_connector': 'required'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ReviewPolicy.objects.get(team=team).modes, {'connector': 'required'})
        snapshot = self.client.get(reverse('api-bootstrap')).json()['snapshots']['groups']
        self.assertEqual(snapshot['company_review'], {'connector': 'off', 'shell': 'off'})
        self.assertEqual(snapshot['company_review_revision'], company.revision)
        self.assertEqual(snapshot['groups'][0]['review'], {'connector': 'required'})
        effective = self.client.get(url, {'format': 'json', 'subject': str(self.person.pk)}).json()
        self.assertEqual(effective['review'], {'modes': {'shell': 'off', 'connector': 'required'},
                                               'sources': {'shell': ['company'], 'connector': ['Strict']}})
        # ADR 0157 item 8: the reviewer control of the restricting company controls requires every class. The open
        # edition names the source itself; an extension's presets part names it in its own suite.
        from .models import RegulatedProfileRevision
        from .security_control_contract import DEFAULTS
        RegulatedProfileRevision.objects.create(
            organization=self.admin.organization, revision=1, state=RegulatedProfileRevision.State.ON,
            controls={**DEFAULTS, 'automated_review': True}, reason='Review', created_by=self.admin)
        effective = self.client.get(url, {'format': 'json', 'subject': str(self.person.pk)}).json()
        source = 'company-controls' if open_edition() else effective['review']['sources']['shell'][0]
        self.assertEqual(effective['review'], {'modes': {'shell': 'required', 'connector': 'required'},
                                               'sources': {'shell': [source], 'connector': ['Strict', source]}})
        stale = self.client.post(url, {'company_review': '1', 'review_revision': '',
                                       'review_shell': 'required', 'review_connector': 'required'})
        self.assertRedirects(stale, reverse('home'), fetch_redirect_response=False)
        self.assertEqual(self.client.session['settings_notice'], 'The review settings changed. Reload before saving.')
        self.assertEqual(ReviewPolicy.objects.filter(team=None).count(), 1)
