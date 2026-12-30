"""ADR 0120 tests 10-12 at the editor level: the revision delta in the company
and group editors, the preview and confirmation step, the platform-range
refusal, and the compile bound."""
import json
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from workspaces.hostname_policy import FINDING_CLASSES

from .connector_endpoints import register_connector
from .hostname_policy import create_hostname_policy, current_hostname_policy
from .model_endpoints import register_model_endpoint
from .models import HostnamePolicyDocument, Membership, Organization, PolicyTeamMembership, Team, User
from .network_delta import (
    candidate_document, confirm_token, counts_summary, credentialed_reach, policy_delta,
)
from testing.membership_test_fixtures import cutover_roles

COMPANY_FORM = {'mode': 'team-only', 'company_defaults': '', 'company_restrictions': '', 'company_locks': '',
                'team_grants': '{}'}


def classes(result):
    return sorted((item['class'], item['subject'], item['value']) for item in result['findings'])


@override_settings(NETWORK_PLATFORM_RANGES=())
class NetworkDeltaTests(TestCase):
    def setUp(self):
        self.company = Organization.objects.create(name='Fixture', slug='fixture')
        self.admin = cutover_roles(Membership.objects.create(
            organization=self.company, role=Membership.Role.SECURITY_ADMIN,
            user=User.objects.create_user(username='sec')))
        self.alice = Membership.objects.create(organization=self.company, user=User.objects.create_user(username='alice'))
        self.bob = Membership.objects.create(organization=self.company, user=User.objects.create_user(username='bob'))
        self.engineering = Team.objects.create(organization=self.company, name='Engineering', revision=1)
        self.support = Team.objects.create(organization=self.company, name='Support', revision=1)
        self.join(self.engineering, self.alice)
        self.join(self.support, self.bob)
        self.client.force_login(self.admin.user)

    def join(self, team, member, **fields):
        return PolicyTeamMembership.objects.create(
            team=team, subject=member, revision=1, starts_at=timezone.now() - timedelta(days=1), **fields)

    def policy(self, **changes):
        fields = {'mode': 'team-only', 'company_defaults': [], 'company_restrictions': [], 'company_locks': [],
                  'team_grants': {}}
        return create_hostname_policy(self.admin, **{**fields, **changes})

    def candidate(self, **changes):
        document = current_hostname_policy(self.company)
        fields = {'mode': document.mode, 'company_defaults': document.company_defaults,
                  'company_restrictions': document.company_restrictions, 'company_locks': document.company_locks,
                  'team_grants': document.team_grants, 'company_address_grants': document.company_address_grants,
                  'company_address_restrictions': document.company_address_restrictions,
                  'company_address_locks': document.company_address_locks,
                  'team_address_grants': document.team_address_grants}
        return candidate_document(self.company, **{**fields, **changes})

    def preview(self, form):
        return self.client.post(reverse('network-policy-preview'), form)

    def save(self, form):
        """ADR 0084 step 4b: a save, then the bootstrap the standalone page reads after its redirect."""
        self.assertEqual(self.client.post(reverse('hostname-policy-update'), form).status_code, 302)
        data = self.client.get(reverse('api-bootstrap')).json()
        data['text'] = ' '.join(text for text in (data['notices']['network'], data['notices']['settings']) if text)
        return data

    # --- test 10 -------------------------------------------------------------


    def test_the_group_preview_compares_the_posted_membership_and_a_new_group(self):
        network = self.policy()
        # Bob is being added to Engineering in the same save: he gains the hostname too.
        form = {'group': str(self.engineering.pk), 'revision': self.engineering.revision, 'name': 'Engineering',
                'subjects': [str(self.alice.pk), str(self.bob.pk)], 'hostnames': 'new.example.com',
                'network_revision': network.revision}
        body = self.preview(form).json()
        self.assertEqual(sorted(item['subject'] for item in body['delta']['findings']),
                         sorted([str(self.alice.pk), str(self.bob.pk)]))
        saved = self.client.post(reverse('company-groups'), {**form, 'confirm': body['confirm']})
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(current_hostname_policy(self.company).delta_counts['new-hostname'], 2)
        # A group being created has no id yet; the preview and the save agree on its members.
        network = current_hostname_policy(self.company)
        form = {'name': 'Research', 'subjects': [str(self.bob.pk)], 'hostnames': 'research.example.com',
                'network_revision': network.revision}
        body = self.preview(form).json()
        self.assertEqual(classes(body['delta']), [('new-hostname', str(self.bob.pk), 'research.example.com')])
        saved = self.client.post(reverse('company-groups'), {**form, 'confirm': body['confirm']})
        self.assertEqual(saved.status_code, 302)
        research = Team.objects.get(organization=self.company, name='Research')
        self.assertEqual(current_hostname_policy(self.company).team_grants[str(research.pk)], ['research.example.com'])
        # Unchanged hostnames need no confirmation.
        network = current_hostname_policy(self.company)
        unchanged = self.client.post(reverse('company-groups'), {
            'group': str(research.pk), 'revision': research.revision, 'name': 'Research',
            'subjects': [str(self.bob.pk)], 'hostnames': 'research.example.com', 'network_revision': network.revision})
        self.assertEqual(unchanged.status_code, 302)
        self.assertEqual(current_hostname_policy(self.company).revision, network.revision)


    # --- test 11 -------------------------------------------------------------

    def test_an_address_rule_naming_a_model_endpoint_address_is_credentialed_reach(self):
        self.policy()
        register_model_endpoint(self.admin, label='lab', kind='ollama', base_url='http://10.20.30.40:11434',
                                model='gemma4:26b', context_tokens=65536, max_output_tokens=1024)
        self.assertEqual(credentialed_reach(self.company), ((), ('10.20.30.40',)))
        rule = {'cidr': '10.20.30.0/24', 'protocol': 'tcp', 'port_start': 11434, 'port_end': 11434}
        result = policy_delta(self.company, self.candidate(company_address_grants=[rule]))
        self.assertEqual(result['counts']['credentialed-reach'], 3)
        self.assertEqual(result['counts']['new-address'], 3)
        self.assertEqual(result['counts']['private-reach'], 3)
        reach = next(item for item in result['findings'] if item['class'] == 'credentialed-reach')
        self.assertEqual((reach['kind'], reach['value']), ('address', '10.20.30.0/24'))
        self.assertIn('10.20.30.40', reach['detail'])

    def test_a_hostname_naming_a_connector_origin_or_its_pin_is_credentialed_reach(self):
        self.policy()
        register_connector(self.admin, label='code', kind='mcp', origin='https://git.example.test',
                           addresses='93.184.216.34', credential_mode='none')
        self.assertEqual(credentialed_reach(self.company), (('git.example.test',), ('93.184.216.34',)))
        result = policy_delta(self.company, self.candidate(
            team_grants={str(self.support.pk): ['git.example.test', 'docs.example.test']}))
        self.assertEqual(classes(result), [
            ('credentialed-reach', str(self.bob.pk), 'git.example.test'),
            ('new-hostname', str(self.bob.pk), 'docs.example.test'),
            ('new-hostname', str(self.bob.pk), 'git.example.test'),
        ])

    # --- test 12 -------------------------------------------------------------

    @override_settings(NETWORK_PLATFORM_RANGES=('10.9.0.0/16',))
    def test_an_address_rule_inside_a_platform_range_is_refused_and_saves_nothing(self):
        network = self.policy()
        form = {**COMPANY_FORM,
                'company_address_grants': json.dumps([{'cidr': '10.9.1.0/24', 'protocol': 'tcp',
                                                       'port_start': 443, 'port_end': 443}]),
                'company_address_restrictions': '[]', 'company_address_locks': '[]', 'team_address_grants': '{}'}
        body = self.preview(form).json()
        self.assertTrue(body['delta']['refused'])
        self.assertEqual(body['delta']['counts']['platform-adjacent'], 3)
        response = self.save({**form, 'confirm': body['confirm']})
        self.assertIn("10.9.1.0/24 overlaps addresses the platform itself uses, so it can't be allowed.", response['text'])
        self.assertEqual(current_hostname_policy(self.company).revision, network.revision)
        # The save path itself is bounded, whoever calls it.
        with self.assertRaises(ValidationError):
            self.policy(delta_counts={'platform-adjacent': 1})
        self.assertEqual(current_hostname_policy(self.company).revision, network.revision)

    # --- bounds and the preview interface ------------------------------------


    def test_the_preview_is_for_network_roles_and_returns_the_delta_and_its_confirmation(self):
        self.policy()
        self.client.force_login(self.alice.user)
        self.assertEqual(self.preview(COMPANY_FORM).status_code, 404)
        self.client.force_login(self.admin.user)
        self.assertEqual(self.client.get(reverse('network-policy-preview')).status_code, 405)
        response = self.preview({**COMPANY_FORM, 'mode': 'allow-all'})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), {'delta', 'confirm'})
        self.assertEqual(set(body['delta']), {'schema', 'findings', 'counts', 'refused', 'truncated'})
        self.assertEqual(set(body['delta']['counts']), set(FINDING_CLASSES))
        self.assertEqual(body['confirm'], confirm_token(body['delta']))
        self.assertEqual(len(body['confirm']), 32)
        bad = self.preview({**COMPANY_FORM, 'team_grants': 'not-json'})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json(), {'error': 'Team grants must be valid JSON.'})

    def test_the_company_save_requires_the_matching_confirmation_and_stores_the_counts(self):
        self.policy()
        form = {**COMPANY_FORM, 'mode': 'allow-all'}
        response = self.save(form)
        self.assertIn('Review the network change and confirm.', response['text'])
        self.assertEqual(current_hostname_policy(self.company).revision, 1)
        stale = confirm_token(policy_delta(self.company, self.candidate(
            team_grants={str(self.engineering.pk): ['other.example.com']})))
        response = self.save({**form, 'confirm': stale})
        self.assertIn('Review the network change and confirm.', response['text'])
        self.assertEqual(current_hostname_policy(self.company).revision, 1)
        token = self.preview(form).json()['confirm']
        response = self.save({**form, 'confirm': token})
        self.assertIn('Network rules saved: the default rule allows more.', response['text'])
        document = current_hostname_policy(self.company)
        self.assertEqual(document.delta_counts, {**{cls: 0 for cls in FINDING_CLASSES}, 'mode-widened': 3})
        self.assertEqual(response['snapshots']['network']['preview'], reverse('network-policy-preview'))
        next_form = {**COMPANY_FORM, 'mode': 'team-only'}
        next_token = self.preview({**next_form, 'base_revision': '2'}).json()['confirm']
        stale_preview = self.preview({**next_form, 'base_revision': '1'})
        self.assertEqual(stale_preview.status_code, 400)
        self.assertIn('changed since you opened this form', stale_preview.json()['error'])
        stale_save = self.save({**next_form, 'base_revision': '1', 'confirm': next_token})
        self.assertIn('changed since you opened this form', stale_save['text'])
        self.assertEqual(current_hostname_policy(self.company).revision, 2)
        current_save = self.save({**next_form, 'base_revision': '2', 'confirm': next_token})
        self.assertIn('Network rules saved:', current_save['text'])
        self.assertEqual(current_hostname_policy(self.company).revision, 3)

    def test_delta_counts_are_validated_on_the_revision(self):
        self.assertEqual(self.policy().delta_counts, {})
        base = dict(organization=self.company, revision=9, mode='team-only', created_by=self.admin)
        for bad in ({'bogus': 1}, {'new-hostname': -1}, {'new-hostname': 10000}, {'new-hostname': '1'}, [1]):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                HostnamePolicyDocument(**base, delta_counts=bad).full_clean()
        HostnamePolicyDocument(**base, delta_counts={'new-hostname': 9999}).full_clean()
        self.assertEqual(counts_summary({'new-hostname': 2, 'restriction': 1}), 'delta new-hostname=2 restriction=1')
        self.assertEqual(counts_summary({}), 'delta none')
        self.assertEqual(counts_summary({'platform-adjacent': 1}), 'delta platform-adjacent=1 refused')
