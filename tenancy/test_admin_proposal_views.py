"""ADR 0155: reviewing and confirming an assistant proposal in the website."""
from unittest import mock

from django.core import mail
from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .admin_command_service import MembershipPrincipal, execute
from .models import Membership, Organization, CohortInvitation, User
from .role_authoring import replace_roles


def invite(principal, email):
    return execute(principal, {'schema': 1, 'operation': 'admin.propose', 'arguments': {
        'action': 'invite_members', 'changes': {'emails': [email]}}})['proposal']


@override_settings(ADMIN_ASSISTANT_ENABLED=True, PILOT_INVITATION_EMAIL=False,
                   PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class AdminProposalPageTests(TestCase):
    def setUp(self):
        self.company = Organization.objects.create(name='Page Co', slug='page-co')
        self.admin_user = User.objects.create_user(username='page-admin', email='admin@page.example', password='x')
        self.admin = Membership.objects.create(user=self.admin_user, organization=self.company)
        with transaction.atomic():
            replace_roles(self.admin, ['company_admin'])
        self.token = invite(MembershipPrincipal(Membership.objects.get(pk=self.admin.pk)), 'new@page.example')
        self.url = reverse('admin-proposal', args=[self.token])
        self.client.force_login(self.admin_user)


    def test_a_new_group_is_a_creation(self):
        token = execute(MembershipPrincipal(self.admin), {'schema': 1, 'operation': 'admin.propose', 'arguments': {
            'action': 'save_group', 'expected_revision': None, 'changes': {'name': 'Fresh', 'add': []}}})['proposal']
        response = self.client.get(reverse('admin-proposal', args=[token]))
        self.assertContains(response, 'Create a group: Fresh')
        self.assertNotContains(response, 'Not set')


    @override_settings(PILOT_INVITATION_EMAIL=True, EMAIL_HOST='smtp.example',
                       EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_invitations_are_emailed_when_mail_is_configured(self):
        response = self.client.post(self.url)
        self.assertContains(response, 'Emailed invitations to new@page.example')
        self.assertNotContains(response, '?invitation=')
        self.assertEqual(mail.outbox[0].to, ['new@page.example'])


    def test_other_people_and_unknown_tokens_see_nothing(self):
        second_user = User.objects.create_user(username='page-second', email='second@page.example', password='x')
        second = Membership.objects.create(user=second_user, organization=self.company)
        with transaction.atomic():
            replace_roles(second, ['company_admin'])
        self.client.force_login(second_user)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url).status_code, 404)
        self.client.force_login(self.admin_user)
        self.assertEqual(self.client.get(reverse('admin-proposal', args=['x' * 32])).status_code, 404)
        self.assertEqual(self.client.get(reverse('admin-proposal', args=['short'])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertFalse(CohortInvitation.objects.exists())

    def test_a_cross_site_post_is_refused(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin_user)
        with self.assertLogs('tenancy.csrf_views', 'WARNING') as logs:
            refused = client.post(self.url)
        self.assertEqual(refused.status_code, 403)
        self.assertFalse(CohortInvitation.objects.exists())
        # The refusal logs the route words of its path and Django's reason; the link's token is not in the line.
        self.assertEqual(logs.output, ["WARNING:tenancy.csrf_views:CSRF refused: path=/company/assistant/proposals/*/ "
                                       "status=403 reason='CSRF cookie not set.'"])
        self.assertNotIn(self.token, logs.output[0])
        # The refusal is marked, and the page's current token comes from csrf-token.
        self.assertEqual(refused['X-CSRF-Failure'], '1')
        answer = client.get(reverse('csrf-token'))
        self.assertEqual((answer.status_code, answer['Cache-Control'].split(',')[0]), (200, 'max-age=0'))
        token = answer.json()['token']
        self.assertNotEqual(client.post(self.url, HTTP_X_CSRFTOKEN=token).status_code, 403)
        self.assertEqual(client.post(reverse('csrf-token')).status_code, 403)

    def test_extra_fields_are_refused(self):
        response = self.client.post(self.url, {'emails': 'evil@page.example'})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(CohortInvitation.objects.exists())
        # API key fields are refused on unrelated proposals, and admitted only on add_model with key_entry.
        self.assertEqual(self.client.post(self.url, {'api_key': 'sk-unrelated'}).status_code, 400)
        with override_settings(MODEL_PROVIDER_KEYS_ENABLED=True, MODEL_PROVIDER_CUSTODY_SOCKET='/synthetic/custody'), \
                mock.patch('tenancy.model_provider_keys.custody', return_value={'ok': True}):
            bedrock_url = 'https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1'
            proposal_token = execute(MembershipPrincipal(Membership.objects.get(pk=self.admin.pk)), {
                'schema': 1, 'operation': 'admin.propose', 'arguments': {
                    'action': 'add_model', 'changes': {
                        'provider': 'openai_compatible', 'base_url': bedrock_url, 'model': 'global.amazon.ergo-1.0',
                        'name': 'Amazon Ergo 1.0', 'context_tokens': 1_000_000, 'max_output_tokens': 32_768}}})['proposal']
            url = reverse('admin-proposal', args=[proposal_token])
            page_get = self.client.get(url)
            self.assertContains(page_get, 'name="api_key"')
            self.assertContains(page_get, 'AWS Bedrock')
            bad = self.client.post(url, {'api_key': 'bad secret with spaces', 'api_key_name': 'Bedrock Key'},
                                   HTTP_ACCEPT='application/json')
            self.assertEqual((bad.status_code, bad.json()['state']), (400, 'pending'))
            ok = self.client.post(url, {'api_key': 'aaaa-aaaa-aaaa-aaaa-aaaa', 'api_key_name': 'Bedrock Key'},
                                  HTTP_ACCEPT='application/json')
            self.assertEqual((ok.status_code, ok.json()['state']), (200, 'applied'))
            self.assertIn('Saved API key "Bedrock Key".', ok.json()['saved'])
            self.assertNotIn('aaaa-aaaa-aaaa-aaaa-aaaa', ok.content.decode('utf-8'))

    def test_audit_refusal_is_reported_and_changes_nothing(self):
        from . import audit_sink

        def emit(record, *, required=False):
            if required:
                raise audit_sink.AuditUnavailable
        with mock.patch.object(audit_sink, 'emit', side_effect=emit):
            response = self.client.post(self.url)
        self.assertEqual(response.status_code, 503)
        self.assertContains(response, 'could not be recorded', status_code=503)
        self.assertFalse(CohortInvitation.objects.exists())

    @override_settings(ADMIN_ASSISTANT_ENABLED=False)
    def test_the_page_is_off_until_enabled(self):
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_a_target_names_its_member_or_model(self):
        from .admin_proposal_views import _target
        # docs/editions.md: the open page names a target by its name or model; an admin tool kind names its own.
        self.assertEqual(_target({'target': {'subject': 'x', 'name': 'Bob'}}), 'Bob')
        # A model price names its model; without a company price the card says so, not "List price",
        # because a model can have no list price either (gpt-6-luna).
        from .admin_proposal_views import TITLES, _rows, _text
        self.assertEqual(_target({'target': {'model': 'gpt-6-luna'}}), 'gpt-6-luna')
        self.assertEqual(_text('rates', None), 'No company price')
        self.assertEqual(_text('rates', {'input': 100_000, 'output': 500_000, 'cache_read': 10_000, 'cache_write': 125_000}),
                         '$0.10 in · $0.50 out · $0.01 cache read · $0.125 cache write')
        self.assertEqual(TITLES['apply_model_tuning'], 'Apply tuned model settings')
        self.assertEqual(TITLES['set_model_limits'], 'Change model limits')
        self.assertEqual(TITLES['set_model_status'], 'Change model status')
        self.assertEqual(_text('provider', 'openai_compatible'), 'OpenAI-compatible')
        self.assertEqual(_rows({'action': 'add_model', 'before': {}, 'after': {
            'provider': 'openai_compatible', 'base_url': 'https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1',
            'model': 'global.amazon.ergo-1.0'}}),
            [{'label': 'Provider', 'before': '', 'after': 'OpenAI-compatible', 'before_tools': None, 'after_tools': None},
             {'label': 'Server URL', 'before': '', 'after': 'https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1',
              'before_tools': None, 'after_tools': None},
             {'label': 'Model', 'before': '', 'after': 'global.amazon.ergo-1.0', 'before_tools': None, 'after_tools': None}])
        self.assertEqual(
            _rows({'action': 'apply_model_tuning',
                   'before': {'strict_tool_rules': True, 'skill_list': 'described', 'effort': '',
                              'max_output_tokens': 8192},
                   'after': {'strict_tool_rules': False, 'skill_list': 'matches', 'effort': 'medium',
                             'max_output_tokens': 16384}}),
            [{'label': 'Strict tool rules', 'before': 'On', 'after': 'Off', 'before_tools': None, 'after_tools': None},
             {'label': 'Skill list', 'before': 'Full list', 'after': 'Names plus matches',
              'before_tools': None, 'after_tools': None},
             {'label': 'Effort', 'before': 'Model default', 'after': 'medium',
              'before_tools': None, 'after_tools': None},
             {'label': 'Maximum response', 'before': '8,192 tokens', 'after': '16,384 tokens',
              'before_tools': None, 'after_tools': None}])
        self.assertEqual(
            _rows({'action': 'set_model_limits',
                   'before': {'models': [{'name': 'Sonnet', 'context_tokens': 128000, 'max_output_tokens': 4096},
                                         {'name': 'Local', 'context_tokens': 32768}]},
                   'after': {'models': [{'name': 'Sonnet', 'context_tokens': 200000, 'max_output_tokens': 32768},
                                        {'name': 'Local', 'context_tokens': 65536}]}}),
            [{'label': 'Sonnet · Context window', 'before': '128,000 tokens', 'after': '200,000 tokens',
              'before_tools': None, 'after_tools': None},
             {'label': 'Sonnet · Maximum response', 'before': '4,096 tokens', 'after': '32,768 tokens',
              'before_tools': None, 'after_tools': None},
             {'label': 'Local · Context window', 'before': '32,768 tokens', 'after': '65,536 tokens',
              'before_tools': None, 'after_tools': None}])
