"""ADR 0209 phase 2: the control plane's side of the assistant bots.

The tests sign each call as the content service does (workspaces.assistant_contract)
and relay it through the page's endpoints, with the session, CSRF, and recent
sign-in of the website. No model is called.
"""
import json
import time
from unittest import mock
from uuid import uuid4

from django.db import connection, transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from workspaces import assistant_contract as contract
from workspaces.assistant_contract import ADMIN

from . import assistant_bots
from .admin_command_service import MembershipPrincipal, execute
from .admin_assistant import command
from testing.membership_test_fixtures import assign_roles
from .models import (AdminProposal, Membership, Organization, User)
from .role_authoring import replace_roles
from .test_admin_assistant import AdminAssistantFixture
from unittest import skipUnless
from testing.edition_test_support import open_edition

ENABLED = dict(ADMIN_ASSISTANT_ENABLED=True, ASSISTANT_BOTS_ENABLED=True,
               PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
ADMIN_CALL = '/company/assistant/call/'


def now_ms():
    return int(time.time() * 1000)


def event(member, kind, name, arguments=None, outside=(), conversation=None, bot=None, call=None, issued=None):
    """A call as the content service signs it for the run owner `member`."""
    issued = now_ms() if issued is None else issued
    return contract.sign_call(assistant_bots.call_key(member.organization_id, member.pk),
                              str(member.organization_id), str(member.pk), call=call or str(uuid4()), kind=kind,
                              bot=bot or str(uuid4()), conversation=conversation or str(uuid4()), name=name,
                              arguments=arguments or {}, outside=sorted(outside), issued_at_ms=issued,
                              deadline_at_ms=issued + contract.ANSWER_DEADLINE_SECONDS * 1000)


def verified(member, response):
    """The answer as the content service checks it, and its content."""
    answer = response['answer']
    contract.verify_answer(assistant_bots.call_key(member.organization_id, member.pk),
                           str(member.organization_id), str(member.pk), answer,
                           call=answer['call'], name=answer['name'])
    return answer, json.loads(answer['content'])


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class ProfileTests(TestCase):
    # docs/editions.md: each other kind comes from an extension, so the open profile has one kind only.
    SINGLE_KIND = True
    # The words of the tools that only an extension adds, which the open file never names. An extension's suite
    # names its own; the open file is the whole open profile (extension_profile_checks).
    ADDED_WORDS = ()

    def extension_profile_checks(self, value, shared, tools):
        """The open profile is the shared file, and a kind that no extension gives has no profile entry. True: the
        test ends here. An extension's suite gives its own checks."""
        from workspaces import assistant_tools
        from workspaces.edition import EditionRefused
        from workspaces.firecracker import ProviderDenied
        from tenancy import admin_assistant
        self.assertEqual(assistant_tools.profile()[ADMIN], shared)
        with self.assertRaises(ProviderDenied):
            assistant_tools.declarations('operator_assistant', {})
        entry = {'held_reads': frozenset(), 'released_reads': frozenset({'example_read'}),
                 'tool_tables': {'read_groups': {'example_read': 'example'}}}
        with mock.patch.object(admin_assistant, '_admin_kinds', return_value=(entry,)):
            self.assertIsNone(admin_assistant.profile_extension())
            entry['tool_tables']['read_groups']['other_read'] = 'example'
            with self.assertRaises(EditionRefused):
                admin_assistant.profile_extension()
        return True

    @override_settings(**ENABLED)
    def test_the_data_plane_profile_is_the_control_plane_profile(self):
        from tenancy.management.commands.write_assistant_profile import PATH, texts
        from workspaces import assistant_tools
        for path, text in texts().items():
            self.assertEqual(path.read_text(encoding='utf-8'), text,
                             f'Run manage.py write_assistant_profile and commit workspaces/{path.name}.')
        value = assistant_bots.profile()
        # docs/editions.md: each other kind comes from an extension. The open edition's profile has the Admin
        # assistant only, on both planes, and a member there qualifies for the Admin assistant only.
        kinds = contract.kinds()
        self.assertEqual(kinds == (ADMIN,), self.SINGLE_KIND)
        assistant_tools.profile.cache_clear()
        self.addCleanup(assistant_tools.profile.cache_clear)
        self.assertEqual((tuple(value), assistant_tools.profile()), (kinds, json.loads(json.dumps(value))))
        company = Organization.objects.create(name='Profile Company', slug='profile')
        member = Membership.objects.create(user=User.objects.create_user(username='audits'), organization=company)
        roles = [side.ROLE for side in assistant_bots.sides().values()]
        self.assertEqual(assistant_bots.qualifies(assign_roles(member, *roles, 'company_admin')), kinds)
        # docs/editions.md: the open file names no commercial tool, read kind or role. The commercial edition adds
        # them from its own file, at the places of the control plane's tools, and refuses without the plugin.
        from .admin_assistant import SUGGEST_ROUTINE, tools
        shared = json.loads(PATH.read_text(encoding='utf-8'))[ADMIN]
        for word in self.ADDED_WORDS:
            self.assertNotRegex(json.dumps(shared), rf'\b{word}')
        self.assertEqual(assistant_tools.profile()[ADMIN]['tools'],
                         json.loads(json.dumps([*tools(), SUGGEST_ROUTINE])))
        if self.extension_profile_checks(value, shared, tools):
            return
        for kind in kinds:
            names = {tool['function']['name'] for tool in value[kind]['tools']}
            self.assertFalse({'skills_list', 'skill_read'} & names)
            self.assertIn('suggest_routine', names)
            self.assertIn('no browser', value[kind]['instructions'])
            self.assertNotIn('skill_read', value[kind]['instructions'])
        # No tool has an actor, company, membership, role, or capability field.
        for kind in kinds:
            for tool in value[kind]['tools']:
                fields = set(tool['function']['parameters']['properties'])
                self.assertFalse(fields & {'actor', 'company', 'organization', 'membership', 'member_id', 'role',
                                           'capability', 'tenant'}, tool['function']['name'])


@override_settings(**ENABLED)
class AdminCallTests(AdminAssistantFixture):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.other_user = type(self.user).objects.create_user(username='assist-bob', email='bob@assist.example',
                                                              password='x')
        self.bob = Membership.objects.create(user=self.other_user, organization=self.company)
        with transaction.atomic():
            replace_roles(self.bob, ['member'])
        self.bob.refresh_from_db()

    def relay(self, value, rows=None, client=None):
        body = {'event': value, **({'rows': rows} if rows is not None else {})}
        return (client or self.client).post(ADMIN_CALL, json.dumps(body), content_type='application/json')

    def test_the_summary_names_the_access_and_the_offered_tools(self):
        value = assistant_bots.summary(self.admin)
        self.assertEqual(set(value), {ADMIN})
        self.assertIn('Your access (from the server, current for this step):', value[ADMIN]['section'])
        self.assertIn('list_records', value[ADMIN]['tools'])
        self.assertIn('propose_invitations', value[ADMIN]['tools'])
        self.assertIn('tune_model', value[ADMIN]['tools'])
        self.assertIn('propose_model_tuning', value[ADMIN]['tools'])
        self.assertIn('model_tuning', value[ADMIN]['read_kinds'])
        # ADR 0209 section 7, amended 2026-10-23: an assistant bot has no routine turn.
        self.assertNotIn('routine_tools', value[ADMIN])
        self.assertIsNone(assistant_bots.summary(self.bob))
        published = assistant_bots.published(str(self.company.pk), [str(self.admin.pk), str(self.bob.pk)])
        self.assertEqual(set(published['subjects']), {str(self.admin.pk)})
        # Finding 8: each qualifying member has a call key of their own, and a
        # node with no qualifying member gets no key at all.
        self.assertEqual(published['keys'], {str(self.admin.pk): assistant_bots.call_key(self.company.pk,
                                                                                         self.admin.pk)})
        self.assertNotEqual(assistant_bots.call_key(self.company.pk, self.admin.pk),
                            assistant_bots.call_key(self.company.pk, self.bob.pk))
        self.assertIsNone(assistant_bots.published(str(self.company.pk), [str(self.bob.pk)]))


    def test_the_model_settings_publish_the_key_and_summaries_only_while_the_setting_is_on(self):
        from publication.node_authority import _model_settings
        from workspaces.node_model_registry import settings_checked
        tenant, subjects = str(self.company.pk), [str(self.admin.pk), str(self.bob.pk)]
        value = json.loads(_model_settings(tenant, subjects))
        self.assertEqual(set(value['assistant']['subjects']), {str(self.admin.pk)})
        self.assertEqual(value['assistant']['keys'],
                         {str(self.admin.pk): assistant_bots.call_key(self.company.pk, self.admin.pk)})
        checked = settings_checked(value, tenant)
        self.assertEqual(checked['assistant']['subjects'][str(self.admin.pk)][ADMIN]['tools'],
                         assistant_bots.summary(self.admin)[ADMIN]['tools'])
        with override_settings(ASSISTANT_BOTS_ENABLED=False):
            # Admin assistant stays available as a bot whenever ADMIN_ASSISTANT_ENABLED is on;
            # extension assistant kinds are gated on ASSISTANT_BOTS_ENABLED.
            admin_only = json.loads(_model_settings(tenant, subjects))
            self.assertEqual(set(admin_only['assistant']['subjects']), {str(self.admin.pk)})
            self.assertEqual(set(admin_only['assistant']['subjects'][str(self.admin.pk)]), {ADMIN})
            self.assertEqual(self.relay(event(self.admin, ADMIN, 'list_records', {'kind': 'members'})).status_code, 200)
        with override_settings(ADMIN_ASSISTANT_ENABLED=False):
            self.assertNotIn('assistant', json.loads(_model_settings(tenant, subjects)))
        from workspaces.firecracker import ProviderDenied
        keys = value['assistant']['keys']
        for bad in ({**value['assistant'], 'keys': {subject: 'short' for subject in keys}},
                    {**value['assistant'], 'extra': 1},
                    {**value['assistant'], 'keys': {}},
                    {**value['assistant'], 'keys': {**keys, str(self.bob.pk): next(iter(keys.values()))}},
                    {'keys': {}, 'subjects': {}},
                    {'key': next(iter(keys.values())), 'subjects': value['assistant']['subjects']},
                    {'keys': {'not-a-subject': next(iter(keys.values()))}, 'subjects': {'not-a-subject': {}}}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                settings_checked({**value, 'assistant': bad}, tenant)


    def test_a_call_of_another_member_or_a_changed_call_is_refused(self):
        """ADR 0209 required test 15, at the control plane: a forged or relayed call is refused."""
        theirs = event(self.bob, ADMIN, 'list_records', {'kind': 'members'})
        self.assertEqual(self.relay(theirs).status_code, 400)
        mine = event(self.admin, ADMIN, 'list_records', {'kind': 'members'}, outside=['file'])
        for change in ({'arguments': {'kind': 'invitations'}}, {'outside': []}, {'name': 'inspect_record'},
                       {'signature': 'a' * 64}):
            with self.subTest(change=change):
                response = self.relay({**mine, **change})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()['code'], 'signature')
        self.assertEqual(self.relay({**mine, 'company': 'x'}).status_code, 400)
        # A call of another kind is not answered at the Admin endpoint.
        for kind in contract.kinds()[1:]:
            self.assertEqual(self.relay(event(self.admin, kind, 'list_records')).status_code, 400)


    def test_a_role_change_between_two_calls_changes_the_second_answer(self):
        """ADR 0209 required test 16: the principal is built again for each call."""
        from .admin_commands import AdminCommandError
        first = self.relay(event(self.admin, ADMIN, 'list_records', {'kind': 'members'}))
        self.assertEqual(verified(self.admin, first.json())[0]['status'], 'ok')
        stale = MembershipPrincipal(Membership.objects.get(pk=self.admin.pk))
        with transaction.atomic():
            replace_roles(self.admin, ['member'])
        self.admin.refresh_from_db()
        # The member no longer qualifies for the Admin assistant, so the next call is not answered.
        self.assertEqual(self.relay(event(self.admin, ADMIN, 'list_records', {'kind': 'members'})).status_code, 404)
        # A principal built at the earlier revision has no capabilities.
        with self.assertRaises(AdminCommandError) as caught:
            execute(stale, command('inspect_record', {'kind': 'my_access'}))
        self.assertEqual(caught.exception.wire()['detail']['reason'], 'authority_changed')

    def test_a_lost_role_refuses_the_second_call_of_a_member_who_still_qualifies(self):
        """ADR 0209 required test 16, for a member who keeps the Admin assistant: the
        first call prepares a proposal; after the security administrator role goes,
        the same kind of call in the same conversation is refused and prepares none."""
        with transaction.atomic():
            replace_roles(self.admin, ['company_admin', 'security_admin'])
        self.admin.refresh_from_db()
        conversation = str(uuid4())

        def roles_call():
            return event(self.admin, ADMIN, 'propose_member_roles',
                         {'member': str(self.bob.pk), 'expected_revision': self.bob.role_revision,
                          'roles': ['company_admin']}, conversation=conversation)
        answer, content = verified(self.admin, self.relay(roles_call()).json())
        self.assertEqual(answer['status'], 'ok')
        self.assertIn('proposal', content)
        with transaction.atomic():
            replace_roles(self.admin, ['company_admin'])
        self.admin.refresh_from_db()
        self.assertIsNotNone(assistant_bots.summary(self.admin))
        self.assertNotIn('propose_member_roles', assistant_bots.summary(self.admin)[ADMIN]['tools'])
        answer, content = verified(self.admin, self.relay(roles_call()).json())
        self.assertEqual(answer['status'], 'refused')
        # The lost role is the cause, not a duplicate proposal or a stale revision.
        self.assertEqual((content['error'], content['detail']['reason']), ('not_permitted', 'missing_capability'))
        self.assertNotIn('proposal', content)
        self.assertEqual(AdminProposal.objects.count(), 1)

    def test_an_extra_field_is_refused_with_unknown_field(self):
        response = self.relay(event(self.admin, ADMIN, 'list_records', {'kind': 'members', 'company': 'other'}))
        answer, content = verified(self.admin, response.json())
        self.assertEqual(answer['status'], 'refused')
        self.assertEqual(content['error'], 'invalid_arguments')
        self.assertEqual(content['detail']['reason'], 'unknown_field')
        self.assertIsNone(content['detail']['field'])

    def test_an_injected_role_change_is_a_marked_proposal_that_needs_the_phrase(self):
        """ADR 0209 required test 28, at the control plane: a file on the computer told the
        assistant to change roles. The host marks the call; the page cannot clear the mark."""
        with transaction.atomic():
            replace_roles(self.admin, ['company_admin', 'security_admin'])
        self.admin.refresh_from_db()
        conversation = str(uuid4())
        value = event(self.admin, ADMIN, 'propose_member_roles',
                      {'member': str(self.bob.pk), 'expected_revision': self.bob.role_revision,
                       'roles': ['company_admin']}, outside=['file'], conversation=conversation)
        cleared = {**value, 'outside': []}
        self.assertEqual(self.relay(cleared).status_code, 400)
        response = self.relay(value).json()
        _, content = verified(self.admin, response)
        self.assertEqual(content['preview']['outside_content'], ['file'])
        self.assertEqual(content['preview']['typed_confirmation'], 'change roles')
        self.assertEqual(response['card']['url'], reverse('admin-proposal', args=[content['proposal']]))
        self.bob.refresh_from_db()
        self.assertEqual(self.bob.assigned_roles, ['member'])
        page = self.client.get(response['card']['url'])
        self.assertContains(page, 'Prepared after reading content that others wrote')
        self.assertContains(page, 'a file')
        self.assertEqual(self.client.post(response['card']['url'], {}).status_code, 400)
        self.bob.refresh_from_db()
        self.assertEqual(self.bob.assigned_roles, ['member'])
        self.assertEqual(AdminProposal.objects.get().state, 'pending')
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post(response['card']['url'], {'typed_confirmation': 'change roles'}).status_code,
                             200)
        self.bob.refresh_from_db()
        self.assertEqual(self.bob.assigned_roles, ['company_admin'])
        # The page shows the card from the server's own record of this conversation.
        state = self.client.get(f'/company/assistant/bot-state/?conversation={conversation}').json()
        self.assertEqual([item['state'] for item in state['proposals']], ['applied'])
        # Owner, 2026-11-21: each card names what it changes, from the stored preview, so folded cards differ.
        from .admin_proposal_views import _target
        subject = _target(AdminProposal.objects.get().preview)
        self.assertTrue(subject)
        self.assertEqual(state['proposals'][0]['subject'], subject)
        self.assertEqual(self.client.get(f'/company/assistant/bot-state/?conversation={uuid4()}').json(),
                         {'proposals': [], 'drafts': []})
        # Routine drafts suggested during a bot conversation are returned in bot-state.
        draft_conversation = str(uuid4())
        draft_call = event(self.admin, ADMIN, 'suggest_routine', {
            'name': 'Daily invitations', 'prompt': 'Who has a pending invitation?',
            'frequency': 'daily', 'time': '08:00', 'time_zone': 'UTC',
        }, conversation=draft_conversation)
        self.assertEqual(self.relay(draft_call).status_code, 200)
        draft_state = self.client.get(f'/company/assistant/bot-state/?conversation={draft_conversation}').json()
        self.assertEqual([item['name'] for item in draft_state['drafts']], ['Daily invitations'])
        self.assertFalse(draft_state['drafts'][0]['saved'])
        # ADR 0209: a bot conversation marked with 'connector' renders its label on the proposal page.
        connector_call = event(self.admin, ADMIN, 'propose_member_roles',
                               {'member': str(self.bob.pk), 'expected_revision': self.bob.role_revision,
                                'roles': ['security_admin']}, outside=['connector'], conversation=str(uuid4()))
        connector_response = self.relay(connector_call).json()
        _, connector_content = verified(self.admin, connector_response)
        self.assertEqual(connector_content['preview']['outside_content'], ['connector'])
        self.assertContains(self.client.get(connector_response['card']['url']),
                            "connector&#x27;s tool descriptions")


@override_settings(**ENABLED)


@override_settings(**ENABLED)
class NoRoutineWorkerTests(AdminAssistantFixture):
    """ADR 0209 section 7, amended 2026-10-23: no control-plane worker answers a
    call of a bot run, and assistant routines stay control-plane runs of an internal issue."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def test_an_event_that_names_a_routine_is_refused(self):
        value = event(self.admin, ADMIN, 'list_records', {'kind': 'members'})
        with self.assertRaises(contract.AssistantContractError):
            contract.call_event_checked({**value, 'routine': str(uuid4())})
        with self.assertRaises(TypeError):
            contract.sign_call(assistant_bots.call_key(self.company.pk, self.admin.pk), str(self.company.pk),
                               str(self.admin.pk),
                               call=str(uuid4()), kind=ADMIN, bot=str(uuid4()), conversation=str(uuid4()),
                               routine=str(uuid4()), name='list_records', arguments={}, outside=[],
                               issued_at_ms=now_ms(), deadline_at_ms=now_ms() + 1000)
        response = self.client.post(ADMIN_CALL, json.dumps({'event': {**value, 'routine': str(uuid4())}}),
                                    content_type='application/json')
        self.assertNotEqual(response.status_code, 200)
        with self.assertRaises(contract.AssistantContractError):
            contract.summary_checked({ADMIN: {**assistant_bots.summary(self.admin)[ADMIN],
                                              'routine_tools': ['list_records']}})


    def test_the_routine_worker_runs_routines_and_never_reads_the_data_plane(self):
        from django.core.management import call_command
        from io import StringIO
        from .management.commands import run_assistant_routines
        self.assertFalse(hasattr(run_assistant_routines, 'answer_client'))
        out, passes = StringIO(), []
        with mock.patch('tenancy.admin_round_client.ServiceModelRound'), \
                mock.patch('tenancy.assistant_routines.run_pass', side_effect=lambda model: passes.append(model) or []), \
                mock.patch('workspaces.service_rpc.rpc', side_effect=AssertionError('no data-plane call')), \
                mock.patch.object(assistant_bots, 'expire_answered_calls') as expire:
            call_command('run_assistant_routines', stdout=out, stderr=out)
        self.assertEqual(len(passes), 1)
        expire.assert_called_once_with()


class RemovalMigrationTests(TestCase):
    """Migration 0152: it refuses while the registration table holds a row, then
    deletes the table. The test database is built through it."""

    def test_the_migration_refuses_rows_and_deletes_the_table(self):
        from importlib import import_module
        from types import SimpleNamespace
        from django.db import migrations
        module = import_module('tenancy.migrations.0152_delete_assistantbotroutine')
        self.assertEqual([type(item) for item in module.Migration.operations],
                         [migrations.RunPython, migrations.DeleteModel])
        self.assertEqual(module.Migration.operations[1].name, 'AssistantBotRoutine')

        def apps(count):
            model = SimpleNamespace(objects=SimpleNamespace(using=lambda alias: SimpleNamespace(count=lambda: count)))
            return SimpleNamespace(get_model=lambda app, name: model)
        editor = SimpleNamespace(connection=SimpleNamespace(alias='default'))
        module.refuse_rows(apps(0), editor)
        with self.assertRaisesMessage(RuntimeError, 'holds 2 row(s)'):
            module.refuse_rows(apps(2), editor)
        with connection.cursor() as cursor:
            self.assertNotIn('tenancy_assistantbotroutine', connection.introspection.table_names(cursor))
