"""The company review model setting (ADR 0083 amendment, 2026-10-02)."""
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from publication.models import AuthorityRecord, TenantAuthority
from workspaces.review_model import SUPPORTED_REVIEW_MODELS, profile_digest
from .model_endpoints import register_model_endpoint, set_enabled
from .models import (Membership, ModelEndpointTest, ModelProviderKey, Organization, PolicyProfile,
                     ReviewModelSelection, ReviewPolicy, User)
from .review_model import current_review_model_selection, published_review_model, select_review_model
from .review_policy import REVIEW_CLASSES, effective_review, save_review_policy
from .membership_test_fixtures import cutover_roles

HAIKU = SUPPORTED_REVIEW_MODELS[0]


def anthropic_key(admin, key_id='first', version=1):
    return ModelProviderKey.objects.create(organization_id=admin.organization_id, provider='anthropic',
        provider_workspace='workspace', key_id=key_id, key_version=version, registered_by=admin)


def review_endpoint(admin, *, label='Haiku', model=HAIKU, base_url='https://api.anthropic.com', tested='reachable'):
    record = register_model_endpoint(admin, label=label, kind='anthropic', base_url=base_url, model=model,
                                     context_tokens=200000, max_output_tokens=4096, use_key=True)
    if tested:
        ModelEndpointTest.objects.create(organization_id=admin.organization_id, endpoint=record,
                                         outcome=tested, tested_by=admin)
    return record


def select_supported_review_model(admin):
    """Register a key and a tested Haiku endpoint, and select it as the review model."""
    from .model_provider_keys import current_key
    if current_key(admin.organization) is None:
        anthropic_key(admin)
    return select_review_model(admin, endpoint=review_endpoint(admin, label='Review'),
        expected_revision=getattr(current_review_model_selection(admin.organization), 'revision', None))


class ReviewModelSelectionTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='Company', slug='company')
        self.admin = cutover_roles(Membership.objects.create(organization=self.org, role=Membership.Role.SECURITY_ADMIN,
            user=User.objects.create_user(username='admin')))
        self.person = Membership.objects.create(organization=self.org, user=User.objects.create_user(username='member'))
        dims = [{'name': 'operations', 'type': 'allowed-set', 'value': ['bot:dispatch']}]
        PolicyProfile.objects.create(organization=self.org, revision=1, company_defaults=dims,
            platform_envelope=dims, team_delegation_ceiling=dims)
        TenantAuthority.objects.create(organization=self.org, current_revision=1)


    def test_selection_is_refused_without_a_current_key(self):
        key = anthropic_key(self.admin)
        endpoint = review_endpoint(self.admin)
        ModelProviderKey.objects.filter(pk=key.pk).update(state=ModelProviderKey.State.RETIRED)
        with self.assertRaisesMessage(ValidationError, 'Anthropic API key'):
            select_review_model(self.admin, endpoint=endpoint)
        self.assertFalse(ReviewModelSelection.objects.exists())

    def test_selection_needs_an_enabled_tested_supported_endpoint_with_the_current_key(self):
        key = anthropic_key(self.admin)
        refused = {
            'untested': review_endpoint(self.admin, label='Untested', tested=None),
            'failed test': review_endpoint(self.admin, label='Refused', tested='key-refused'),
            'unsupported model': review_endpoint(self.admin, label='Opus', model='claude-opus-4-1-20250805'),
            'disabled': set_enabled(self.admin, review_endpoint(self.admin, label='Off'), False),
        }
        # An Anthropic endpoint at another origin is refused when saved, so it never holds the key.
        with self.assertRaises(ValidationError):
            review_endpoint(self.admin, label='Proxy', base_url='https://proxy.example.com')
        ModelEndpointTest.objects.create(organization=self.org, endpoint=refused['disabled'],
                                         outcome='reachable', tested_by=self.admin)
        ollama = register_model_endpoint(self.admin, label='Local', kind='ollama', base_url='http://127.0.0.1:11434',
                                         model='qwen3', context_tokens=8192, max_output_tokens=1024)
        replaced = review_endpoint(self.admin, label='Replaced')
        review_endpoint(self.admin, label='Replaced')
        old_key = review_endpoint(self.admin, label='Old key')
        anthropic_key(self.admin, key_id='second', version=2)
        refused.update({'ollama': ollama, 'replaced revision': replaced, 'previous key': old_key})
        for reason, endpoint in refused.items():
            with self.subTest(reason=reason), self.assertRaises(ValidationError):
                select_review_model(self.admin, endpoint=endpoint)
        with self.assertRaises(ValidationError):
            select_review_model(self.admin, endpoint='not-an-id')
        self.assertFalse(ReviewModelSelection.objects.exists())
        accepted = select_review_model(self.admin, endpoint=review_endpoint(self.admin, label='Haiku'))
        self.assertEqual(accepted.endpoint.model, HAIKU)

    def test_only_an_active_security_administrator_selects_and_another_company_is_absent(self):
        anthropic_key(self.admin)
        endpoint = review_endpoint(self.admin)
        other_org = Organization.objects.create(name='Other', slug='other')
        other_admin = cutover_roles(Membership.objects.create(organization=other_org, role=Membership.Role.SECURITY_ADMIN,
            user=User.objects.create_user(username='other-admin')))
        anthropic_key(other_admin)
        suspended = cutover_roles(Membership.objects.create(organization=self.org, role=Membership.Role.SECURITY_ADMIN,
            status=Membership.Status.SUSPENDED, user=User.objects.create_user(username='suspended')))
        billing = Membership.objects.create(organization=self.org, role=Membership.Role.BILLING_ADMIN,
            user=User.objects.create_user(username='billing'))
        for actor in (self.person, suspended, billing, other_admin, None):
            with self.subTest(actor=actor), self.assertRaises(ValidationError):
                select_review_model(actor, endpoint=endpoint)
        self.assertFalse(ReviewModelSelection.objects.exists())

    def test_selection_and_clearing_are_restrictions_through_the_outbox(self):
        selected = select_supported_review_model(self.admin)
        record = AuthorityRecord.objects.latest('revision')
        self.assertEqual(selected.revision, record.revision)
        self.assertEqual(record.kind, AuthorityRecord.Kind.RESTRICTION)
        self.assertEqual(record.payload['operation'], 'review-model-update')
        self.assertEqual(record.payload['model'], HAIKU)
        # Selecting the same endpoint again is a no-op; a stale revision is refused.
        self.assertEqual(select_review_model(self.admin, endpoint=selected.endpoint,
                                             expected_revision=selected.revision), selected)
        with self.assertRaises(ValidationError):
            select_review_model(self.admin, endpoint=None, expected_revision=None)
        cleared = select_review_model(self.admin, endpoint=None, expected_revision=selected.revision)
        self.assertIsNone(cleared.endpoint)
        latest = AuthorityRecord.objects.latest('revision')
        self.assertEqual((latest.kind, latest.payload['model'], latest.payload['previous_revision']),
                         (AuthorityRecord.Kind.RESTRICTION, None, selected.revision))
        with self.assertRaises(ValidationError):
            ReviewModelSelection.objects.get(pk=selected.pk).save()

    def test_failed_outbox_writes_no_revision(self):
        anthropic_key(self.admin)
        endpoint = review_endpoint(self.admin)
        with patch('tenancy.review_model.reserve_authority_change', side_effect=RuntimeError('outbox unavailable')):
            with self.assertRaises(RuntimeError):
                select_review_model(self.admin, endpoint=endpoint)
        self.assertFalse(ReviewModelSelection.objects.exists())

    def test_without_a_review_model_shell_and_connector_are_off_and_revisions_are_kept(self):
        effective = effective_review(self.person)
        self.assertEqual(effective['modes'], dict.fromkeys(REVIEW_CLASSES, 'off'))
        self.assertEqual(effective['sources'], dict.fromkeys(REVIEW_CLASSES, ['no-review-model']))
        # Advisory and required are not offered without a review model; off is.
        for modes in ({'shell': 'required', 'connector': 'off'}, {'shell': 'advisory', 'connector': 'advisory'}):
            with self.subTest(modes=modes), self.assertRaisesMessage(ValidationError, 'Choose a review model'):
                save_review_policy(self.admin, modes=modes)
        self.assertIsNotNone(save_review_policy(self.admin, modes={'shell': 'off', 'connector': 'off'}))
        selected = select_supported_review_model(self.admin)
        stored = save_review_policy(self.admin, modes={'shell': 'required', 'connector': 'advisory'},
            expected_revision=ReviewPolicy.objects.latest('revision').revision)
        self.assertEqual(effective_review(self.person)['modes'], {'shell': 'required', 'connector': 'advisory'})
        cleared = select_review_model(self.admin, endpoint=None, expected_revision=selected.revision)
        effective = effective_review(self.person)
        self.assertEqual(effective['modes'], dict.fromkeys(REVIEW_CLASSES, 'off'))
        self.assertEqual(effective['revision'], cleared.revision)
        self.assertTrue(ReviewPolicy.objects.filter(pk=stored.pk).exists())
        select_supported_review_model(self.admin)
        self.assertEqual(effective_review(self.person)['modes'], {'shell': 'required', 'connector': 'advisory'})


    def test_group_page_selects_clears_and_states_the_review_model(self):
        self.client.force_login(self.admin.user)
        url = reverse('company-groups')
        snapshot = self.client.get(reverse('api-bootstrap')).json()['snapshots']['groups']['review_model']
        self.assertEqual((snapshot['selected'], snapshot['revision'], snapshot['choices']), (None, None, []))
        anthropic_key(self.admin)
        endpoint = review_endpoint(self.admin)
        untested = review_endpoint(self.admin, label='Untested', tested=None)
        snapshot = self.client.get(reverse('api-bootstrap')).json()['snapshots']['groups']['review_model']
        self.assertEqual([(row['label'], row['eligible'], row['reason']) for row in snapshot['choices']],
                         [('Haiku', True, ''), ('Untested', False, 'Test required')])
        self.assertEqual(snapshot['supported'], [f'Claude Haiku 4.5 ({HAIKU})'])
        refused = self.client.post(url, {'review_model_select': '1', 'review_model_revision': '',
                                         'review_model_endpoint': str(untested.pk)})
        self.assertRedirects(refused, reverse('home'), fetch_redirect_response=False)
        self.assertFalse(ReviewModelSelection.objects.exists())
        response = self.client.post(url, {'review_model_select': '1', 'review_model_revision': '',
                                          'review_model_endpoint': str(endpoint.pk)})
        self.assertEqual(response.status_code, 302)
        snapshot = self.client.get(reverse('api-bootstrap')).json()['snapshots']['groups']['review_model']
        self.assertEqual(snapshot['selected'], {'id': str(endpoint.pk), 'label': 'Haiku', 'model': HAIKU,
                                                'name': f'Claude Haiku 4.5 ({HAIKU})', 'warning': ''})
        effective = self.client.get(url, {'format': 'json', 'subject': str(self.person.pk)}).json()
        self.assertEqual(effective['review']['modes'], dict.fromkeys(REVIEW_CLASSES, 'required'))
        # Disabling the endpoint is a new revision; the selection keeps naming
        # the earlier one, and the page says so.
        set_enabled(self.admin, endpoint, False)
        warning = self.client.get(reverse('api-bootstrap')).json()['snapshots']['groups']['review_model']['selected']['warning']
        self.assertIn('replaced by a newer revision', warning)
        self.assertIn('Reviews keep using it', warning)
        response = self.client.post(url, {'review_model_select': '1', 'review_model_revision': snapshot['revision'],
                                          'review_model_endpoint': ''})
        self.assertEqual(response.status_code, 302)
        effective = self.client.get(url, {'format': 'json', 'subject': str(self.person.pk)}).json()
        self.assertEqual(effective['review'], {'modes': dict.fromkeys(REVIEW_CLASSES, 'off'),
            'sources': dict.fromkeys(REVIEW_CLASSES, ['no review model selected'])})
