"""ADR 0155: the built-in administrative assistant's conversation and API."""
import json
from datetime import timedelta
from unittest import mock
from uuid import uuid4

from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .admin_assistant import _context, answer, command, say, view
from .admin_command_service import confirm
from .admin_command_service import MembershipPrincipal
from .admin_commands import AdminCommandError, Failure, checked_call
from .test_admin_commands import FakeAdminModelRound
from .models import AdminConversation, AdminProposal, Membership, ModelSelection, Organization, CohortInvitation, User
from .role_authoring import replace_roles
from unittest import skipUnless
from testing.edition_test_support import open_edition


def call(name, **arguments):
    return {'id': str(uuid4()), 'name': name, 'arguments': arguments}


@override_settings(ADMIN_ASSISTANT_ENABLED=True, PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class AdminAssistantFixture(TestCase):
    def setUp(self):
        self.company = Organization.objects.create(name='Assist Co', slug='assist-co')
        self.user = User.objects.create_user(username='assist-admin', email='admin@assist.example', password='x')
        self.admin = Membership.objects.create(user=self.user, organization=self.company)
        with transaction.atomic():
            replace_roles(self.admin, ['company_admin'])
        self.admin.refresh_from_db()
        # ADR 0200: the company model is a registered Anthropic endpoint with the company's key.
        from .test_review_model import anthropic_key, review_endpoint
        anthropic_key(self.admin)
        ModelSelection.objects.create(organization=self.company, revision=1, transport='endpoint',
                                      endpoint=review_endpoint(self.admin, label='Sonnet', model='claude-sonnet-5',
                                                               tested=None),
                                      created_by=self.admin)
        self.principal = MembershipPrincipal(self.admin)

    def run_turn(self, replies, text='Who is here?', conversation=None):
        model = FakeAdminModelRound(replies=replies)
        return say(self.principal, self.admin, model, text, conversation), model


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class AdminAssistantTests(AdminAssistantFixture):
    # The open drawer has only the open tabs; an extension's suite names the tabs that its pages add.
    ADDED_TABS = {}
    # The kind of a dated list and the detail of the refusal of its dates: only an extension's usage read takes dates,
    # so here the contract refuses them as unknown fields.
    DATED_LIST = ('members', {'field': None, 'reason': 'unknown_field'})

    def dated_refusal_checks(self, error):
        """docs/editions.md: the open edition checks the wire detail of a dated list only. An extension's suite checks
        its own refusal text."""

    def extension_tool_checks(self):
        """docs/editions.md: an operation that this edition does not declare is unknown, however it is named, because
        each tool of a feature group comes from an extension. An extension's suite checks its own tools."""
        from .admin_assistant import tools
        name = 'propose_not_declared'
        self.assertNotIn(name, {tool['function']['name'] for tool in tools()})
        with self.assertRaises(AdminCommandError) as caught:
            command(name, {'expected_revision': 3, 'scope': 'model', 'label': 'crm', 'reason': 'r'})
        self.assertEqual(caught.exception.code, Failure.UNKNOWN_OPERATION)

    def mcp_keys_checks(self):
        """docs/editions.md: the keys tab comes from an extension, so the open edition never offers it. An extension's suite
        checks its own switch and address."""
        self.assertNotIn('keys', self.client.get('/api/bootstrap').json()['shell']['company_tabs'])

    def test_a_proposal_is_listed_with_its_review_link_and_changes_nothing(self):
        result, _ = self.run_turn([
            {'text': '', 'tool_calls': [call('propose_invitations', emails=['new@assist.example'])]},
            {'text': 'Review the proposal to invite them.', 'tool_calls': []}], text='Invite new@assist.example')
        proposal, = result['proposals']
        self.assertEqual(proposal['title'], 'invite_members')
        self.assertTrue(proposal['url'].startswith('/company/assistant/proposals/'))
        self.assertEqual(AdminProposal.objects.get().state, 'pending')
        self.assertFalse(CohortInvitation.objects.exists())

    def test_refusals_reach_the_model_as_closed_tool_results(self):
        self.run_turn([
            {'text': '', 'tool_calls': [
                call('propose_network_hosts', list='company_defaults', expected_revision=0, add=['example.com']),
                call('apply_proposal', proposal='x' * 32),
                call('list_records', kind='members', actor='someone-else')]},
            {'text': 'I cannot do that.', 'tool_calls': []}])
        results = [json.loads(message['content']) for message in AdminConversation.objects.get().messages
                   if message['role'] == 'tool']
        self.assertEqual([item['error'] for item in results], ['not_permitted', 'unknown_operation', 'invalid_arguments'])


    def test_command_mapping_is_closed(self):
        self.assertEqual(command('propose_model', {'provider': 'openai', 'model': 'gpt-6.2-sol', 'name': 'GPT-6.2 Sol',
                                                   'context_tokens': 262144, 'max_output_tokens': 32768}
                                 )['arguments']['action'], 'add_model')
        bedrock = command('propose_model', {
            'provider': 'openai_compatible',
            'base_url': 'https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1',
            'model': 'global.amazon.ergo-1.0', 'name': 'Amazon Ergo 1.0',
            'model_key': '11111111-1111-4111-8111-111111111111',
            'context_tokens': 1_000_000, 'max_output_tokens': 32_768})['arguments']
        self.assertEqual((bedrock['action'], bedrock['changes']['provider'], bedrock['changes']['base_url']),
                         ('add_model', 'openai_compatible', 'https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1'))
        status = command('propose_model_status', {
            'endpoint': '6a1f0d58-3c8e-4e36-9a45-8f3b9b1c2e10', 'expected_revision': 2, 'enabled': True})['arguments']
        self.assertEqual(status, {'action': 'set_model_status', 'target': '6a1f0d58-3c8e-4e36-9a45-8f3b9b1c2e10',
                                  'expected_revision': 2, 'changes': {'enabled': True}})
        limits = command('propose_model_limits', {'models': [
            {'endpoint': '6a1f0d58-3c8e-4e36-9a45-8f3b9b1c2e10', 'expected_revision': 2,
             'context_tokens': 262144, 'max_output_tokens': 32768}]})['arguments']
        self.assertEqual(limits['action'], 'set_model_limits')
        # docs/editions.md owner decision of 2026-11-25: the company price tool; remove leaves the model unpriced.
        price = command('propose_model_price', {'expected_revision': 0, 'model': 'gpt-6-luna', 'remove': True,
                                                'reason': 'r'})['arguments']
        self.assertEqual((price['action'], price['expected_revision'], price['changes']),
                         ('set_model_rate', None, {'model': 'gpt-6-luna', 'rates': None, 'reason': 'r'}))
        for arguments in ({'expected_revision': 2, 'model': 'm', 'reason': 'r'},
                          {'expected_revision': 2, 'model': 'm', 'rates': {}, 'remove': True, 'reason': 'r'}):
            with self.subTest(arguments=arguments), self.assertRaises(AdminCommandError):
                command('propose_model_price', arguments)
        self.extension_tool_checks()


    def test_the_api_and_tab_follow_the_switch_and_capabilities(self):
        self.client.force_login(self.user)
        url = reverse('admin-assistant-api')
        self.assertEqual(self.client.get(url).json()['messages'], [])
        with mock.patch('tenancy.admin_assistant_views.model',
                        return_value=FakeAdminModelRound(replies=[{'text': 'Hello.', 'tool_calls': []}])):
            response = self.client.post(url, {'message': 'Hi'}, content_type='application/json')
        self.assertEqual(response.json()['messages'][-1]['text'], 'Hello.')
        self.assertEqual(self.client.post(url, {'message': 'Hi', 'actor': 'x'},
                                          content_type='application/json').status_code, 400)
        from workspaces.models import Workspace
        Workspace.objects.create(organization=self.company, subject=self.admin, observed_state=Workspace.State.ACTIVE)
        with override_settings(ASSISTANT_BOTS_ENABLED=True, BOT_CHAT_CONFIGURED=True):
            home = self.client.get('/api/bootstrap').json()['shell']
            self.assertTrue(home['admin_assistant'])
        with override_settings(ASSISTANT_BOTS_ENABLED=False, BOT_CHAT_CONFIGURED=True):
            self.assertFalse(self.client.get('/api/bootstrap').json()['shell']['admin_assistant'])
        self.assertNotIn('assistant', home['company_tabs'])
        # The keys tab of an extension follows its own switch, which is off here.
        self.assertNotIn('keys', home['company_tabs'])
        # The open drawer has only the open tabs. An extension adds the tabs of its own pages after Overview,
        # each with the label that it gives, for a member who holds the permission of the tab.
        added = list(self.ADDED_TABS)
        self.assertEqual(home['company_tabs'][:len(added) + 2], ['overview', *added, 'models'])
        self.assertEqual(set(home['company_tab_labels']), set(home['company_tabs']))
        self.assertEqual({tab: home['company_tab_labels'].get(tab) for tab in added}, self.ADDED_TABS)
        # An extension adds the keys tab and its address to the shell.
        self.mcp_keys_checks()
        with override_settings(ADMIN_ASSISTANT_ENABLED=False):
            self.assertEqual(self.client.get(url).status_code, 404)
        plain = User.objects.create_user(username='assist-plain', email='plain@assist.example', password='x')
        Membership.objects.create(user=plain, organization=self.company)
        self.client.force_login(plain)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_spend_dates_are_refused_with_a_clear_message_and_the_model_knows_today(self):
        # docs/editions.md: only the usage read of an extension takes dates, and only the extension names it.
        kind, detail = self.DATED_LIST
        with self.assertRaises(AdminCommandError) as caught:
            checked_call(command('list_records', {'kind': kind, 'start': '2026-10-01', 'end': '2026-10-12'}))
        self.assertEqual(caught.exception.wire_detail, detail)
        self.dated_refusal_checks(caught.exception)
        self.assertIn(f'Today is {timezone.now().date().isoformat()} (UTC).',
                      _context([{'role': 'user', 'content': 'Hi'}])['instructions'])


    def test_proposal_cards_follow_their_state(self):
        result, _ = self.run_turn([
            {'text': '', 'tool_calls': [call('propose_invitations', emails=['state@assist.example'])]},
            {'text': 'Review it.', 'tool_calls': []}], text='Invite state@assist.example')
        self.assertEqual(result['proposals'][0]['state'], 'pending')
        token = result['proposals'][0]['url'].rstrip('/').rsplit('/', 1)[-1]
        confirm(self.principal, token)
        later, _ = self.run_turn([{'text': 'Done.', 'tool_calls': []}], text='And now?',
                                 conversation=result['conversation'])
        self.assertEqual(later['proposals'][0]['state'], 'applied')
        # The card stays after the question that proposed it, not after later turns.
        self.assertEqual(later['proposals'][0]['after'], 1)
        self.assertEqual(len(later['messages']), 4)
        AdminConversation.objects.filter(pk=result['conversation']).update(proposals=[
            {**later['proposals'][0], 'state': 'pending'}, {'title': 'invite_members', 'url': '/old/', 'expires_at': ''}])
        AdminProposal.objects.update(state='pending', outcome=None, decided_at=None,
                                     created_at=timezone.now() - timedelta(minutes=20),
                                     expires_at=timezone.now() - timedelta(minutes=1))
        states = [item['state'] for item in view(AdminConversation.objects.get(pk=result['conversation']))['proposals']]
        self.assertEqual(states, ['expired', 'closed'])

    # An internal change findings.


    def test_a_superseded_turn_saves_nothing_and_stops(self):
        first, _ = self.run_turn([{'text': 'Hello.', 'tool_calls': []}])
        conversation = first['conversation']

        class TakenOver:
            grants = []

            def round(inner, grant, context):
                inner.grants.append(grant)
                AdminConversation.objects.filter(pk=conversation).update(pending={'running': 'another'})
                return {'text': '', 'tool_calls': [call('list_records', kind='groups')]}
        model = TakenOver()
        result = say(self.principal, self.admin, model, 'Slow', conversation)
        self.assertEqual(len(model.grants), 1)
        self.assertEqual(AdminConversation.objects.get(pk=conversation).pending, {'running': 'another'})
        self.assertTrue(result['running'])


    def test_an_unexpected_failure_saves_the_conversation_and_releases_it(self):
        class Broken:
            def round(self, grant, context):
                raise RuntimeError('boom')
        with self.assertRaises(RuntimeError):
            say(self.principal, self.admin, Broken(), 'Who is here?')
        saved = AdminConversation.objects.get()
        self.assertIsNone(saved.pending)
        self.assertEqual([message['role'] for message in saved.messages], ['user', 'assistant'])

    def test_the_context_trims_tool_output_first_and_keeps_the_question(self):
        calls = [call('list_records', kind='groups') for _ in range(6)]
        messages = [{'role': 'user', 'content': 'Old question'}, {'role': 'assistant', 'content': 'Old answer'},
                    {'role': 'user', 'content': 'Show everything'},
                    {'role': 'assistant', 'tool_calls': [
                        {'id': item['id'], 'type': 'function', 'function': {'name': item['name'], 'arguments': {}}}
                        for item in calls]}]
        messages += [{'role': 'tool', 'tool_call_id': item['id'], 'name': item['name'], 'content': 'x' * 11_000}
                     for item in calls]
        kept = _context(messages)['messages']
        self.assertIn({'role': 'user', 'content': 'Show everything'}, kept)
        self.assertEqual(kept[0], {'role': 'user', 'content': 'Old question'})
        self.assertEqual(len([message for message in kept if message['role'] == 'tool']), 6)
        self.assertLessEqual(len(json.dumps(kept)), 48_000)
        self.assertEqual(kept[-1]['content'], 'x' * 11_000)
        # Older exchanges go before the newest question, and the protocol's message count holds.
        many = [{'role': role, 'content': 'm'} for _ in range(100) for role in ('user', 'assistant')]
        kept = _context([*many, {'role': 'user', 'content': 'Latest'}])['messages']
        self.assertLessEqual(len(kept), 120)
        self.assertEqual(kept[-1]['content'], 'Latest')
        self.assertEqual(kept[0]['role'], 'user')

    def test_an_incomplete_response_is_an_honest_error_and_runs_no_tool(self):
        result, _ = self.run_turn([{'text': 'Partial answ', 'incomplete': True,
                                    'tool_calls': [call('propose_invitations', emails=['cut@assist.example'])]}])
        self.assertIn('cut off', result['messages'][-1]['text'])
        self.assertNotIn('Partial answ', json.dumps(result))
        self.assertFalse(AdminProposal.objects.exists())

    def test_a_malformed_conversation_identifier_is_not_found(self):
        for identifier in ('not-a-uuid', 7, ['x'], str(uuid4())):
            with self.subTest(identifier=identifier), self.assertRaises(AdminCommandError) as caught:
                say(self.principal, self.admin, FakeAdminModelRound(), 'Hi', identifier)
            self.assertIs(caught.exception.code, Failure.NOT_FOUND)
            with self.assertRaises(AdminCommandError) as caught:
                answer(self.principal, self.admin, FakeAdminModelRound(), identifier, [])
            self.assertIs(caught.exception.code, Failure.NOT_FOUND)
        self.client.force_login(self.user)
        response = self.client.post(reverse('admin-assistant-api'), {'message': 'Hi', 'conversation': 'nope'},
                                    content_type='application/json')
        self.assertEqual(response.status_code, 404)


    def test_a_group_can_return_to_the_company_catalog(self):
        mapped = command('propose_group_models', {'group': str(uuid4()), 'expected_revision': 1, 'allowed_models': [],
                                                  'default_model': '', 'company_catalog': True})
        self.assertIsNone(mapped['arguments']['changes']['allowed_models'])
        self.assertNotIn('company_catalog', mapped['arguments']['changes'])
        from .admin_commands import checked_call
        self.assertIsNone(checked_call(mapped).arguments['changes']['allowed_models'])
        for bad in ({'allowed_models': ['a'], 'company_catalog': True}, {'allowed_models': [], 'company_catalog': 'yes'}):
            with self.subTest(bad=bad), self.assertRaises(AdminCommandError):
                command('propose_group_models', {'group': 'g', 'expected_revision': 1, 'default_model': '', **bad})
        # The round protocol's closed schema admits the declared tools.
        from workspaces.anthropic_model import AnthropicProfileV2
        AnthropicProfileV2().request(_context([{'role': 'user', 'content': 'Hi'}]))


@override_settings(ADMIN_ASSISTANT_ENABLED=True, PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class NewConversationTests(AdminAssistantFixture):
    """The administrator starts a new conversation; the old one is kept."""

    def member(self, name, organization=None, roles=('company_admin',)):
        user = User.objects.create_user(username=name, email=f'{name}@assist.example', password='x')
        member = Membership.objects.create(user=user, organization=organization or self.company)
        with transaction.atomic():
            replace_roles(member, list(roles))
        member.refresh_from_db()
        return user, member

    def post(self, body):
        return self.client.post(reverse('admin-assistant-api'), body, content_type='application/json')


    def test_only_the_owner_can_start_a_new_conversation(self):
        old, _ = self.run_turn([{'text': 'Hello.', 'tool_calls': []}])
        other_user, _ = self.member('assist-other')
        other_company = Organization.objects.create(name='Other Co', slug='other-co')
        foreign_user, _ = self.member('assist-foreign', organization=other_company)
        for user in (other_user, foreign_user):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                self.assertEqual(self.post({'conversation': old['conversation'], 'new': True}).status_code, 404)
        self.client.force_login(self.user)
        for body in ({'conversation': 'nope', 'new': True}, {'conversation': str(uuid4()), 'new': True},
                     {'conversation': None, 'new': True}):
            with self.subTest(body=body):
                self.assertEqual(self.post(body).status_code, 404)
        for body in ({'conversation': old['conversation'], 'new': 'yes'},
                     {'conversation': old['conversation'], 'new': True, 'message': 'Hi'}):
            with self.subTest(body=body):
                self.assertEqual(self.post(body).status_code, 400)
        self.assertIsNone(AdminConversation.objects.get(pk=old['conversation']).closed_at)
        self.assertEqual(AdminConversation.objects.count(), 1)

    def test_the_post_needs_a_csrf_token(self):
        old, _ = self.run_turn([{'text': 'Hello.', 'tool_calls': []}])
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(reverse('admin-assistant-api'), {'conversation': old['conversation'], 'new': True},
                               content_type='application/json')
        self.assertEqual(response.status_code, 403)
        self.assertIsNone(AdminConversation.objects.get(pk=old['conversation']).closed_at)

    def test_a_turn_in_progress_refuses_and_an_abandoned_one_is_closed(self):
        old, _ = self.run_turn([{'text': 'Hello.', 'tool_calls': []}])
        self.client.force_login(self.user)
        for pending in ({'running': 'marker'}, [{'id': 'c1', 'name': 'list_records', 'kind': 'usage', 'filters': {}}]):
            with self.subTest(pending=pending):
                AdminConversation.objects.filter(pk=old['conversation']).update(pending=pending, updated_at=timezone.now())
                response = self.post({'conversation': old['conversation'], 'new': True})
                self.assertEqual(response.status_code, 400)
                self.assertIn('Wait for the current answer', response.json()['error'])
                self.assertIsNone(AdminConversation.objects.get(pk=old['conversation']).closed_at)
        AdminConversation.objects.filter(pk=old['conversation']).update(
            updated_at=timezone.now() - timedelta(minutes=10))
        self.assertEqual(self.post({'conversation': old['conversation'], 'new': True}).status_code, 200)
        kept = AdminConversation.objects.get(pk=old['conversation'])
        self.assertIsNone(kept.pending)
        self.assertIsNotNone(kept.closed_at)
        self.assertEqual(kept.messages[-2]['role'], 'tool')
        self.assertEqual(kept.messages[-1]['content'], 'The earlier answer did not finish.')
