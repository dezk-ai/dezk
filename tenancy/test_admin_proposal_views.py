"""ADR 0155: reviewing and confirming an assistant proposal in the website."""
from unittest import mock

from django.conf import settings
from django.core import mail
from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .admin_command_service import MembershipPrincipal, execute
from .models import Membership, Organization, CohortInvitation, User
from .role_authoring import replace_roles
from .sign_in import AUTH_AT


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
