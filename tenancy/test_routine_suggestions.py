"""Owner request 2026-10-23: the assistants suggest routine drafts and save nothing.

ADR 0155 and ADR 0207 amendments of 2026-10-23, Routine suggestions.
"""
import json
from uuid import uuid4

from django.utils import timezone

from . import assistant_routines as routines
from .admin_assistant import view as admin_view
from .admin_command_service import MembershipPrincipal
from .models import AdminConversation, AssistantRoutine
from .test_admin_assistant import AdminAssistantFixture
from .test_assistant_routines import Model, spec

DAILY = {'name': 'Daily active users', 'prompt': 'List the members with status active.', 'frequency': 'daily',
         'time': '08:00'}


def suggest_call(arguments):
    return {'id': str(uuid4()), 'name': 'suggest_routine', 'arguments': arguments}


def tool_names(context):
    return [tool['function']['name'] for tool in context['tools']]


class AdminSuggestionTests(AdminAssistantFixture):
    def setUp(self):
        super().setUp()
        self.user.timezone = 'America/New_York'
        self.user.save(update_fields=['timezone'])

    def turn(self, arguments, text='Every day at 8AM send me the list of active users'):
        from .admin_assistant import say
        model = Model([{'text': '', 'tool_calls': [suggest_call(arguments)]},
                       {'text': 'Here is a routine you can save.', 'tool_calls': []}])
        return say(self.principal, self.admin, model, text), model

    def test_a_draft_is_checked_shown_as_a_card_and_saves_nothing(self):
        result, model = self.turn(DAILY)
        self.assertIn('suggest_routine', tool_names(model.contexts[0]))
        self.assertIn('call suggest_routine', model.contexts[0]['instructions'])
        self.assertIn('members with status active', model.contexts[0]['instructions'])
        draft, = result['drafts']
        self.assertEqual((draft['name'], draft['schedule_text'], draft['saved'], draft['after']),
                         ('Daily active users', 'Every day at 08:00 (America/New_York)', False, 1))
        self.assertEqual(draft['schedule'], {'frequency': 'daily', 'days': [], 'month_day': None, 'time': '08:00',
                                             'time_zone': 'America/New_York'})
        self.assertFalse(AssistantRoutine.objects.exists())
        tool = next(message for message in AdminConversation.objects.get().messages if message['role'] == 'tool')
        self.assertEqual(json.loads(tool['content'])['saved'], False)
        # The person saves it through the routine create path; the card then says it is saved.
        routines.create(self.admin, 'admin', {'name': draft['name'], 'prompt': draft['prompt'],
                                              'schedule': draft['schedule']})
        self.assertTrue(admin_view(AdminConversation.objects.get())['drafts'][0]['saved'])


    def test_invalid_drafts_are_refused_with_the_field_and_a_reason(self):
        cases = [
            ({**DAILY, 'name': ''}, 'name', 'bad_format'),
            ({**DAILY, 'name': 'x' * 61}, 'name', 'bad_format'),
            ({**DAILY, 'prompt': ' '}, 'prompt', 'bad_format'),
            ({**DAILY, 'frequency': 'hourly'}, 'frequency', 'not_allowed_value'),
            ({**DAILY, 'frequency': 'weekly'}, 'days', 'missing'),
            ({**DAILY, 'frequency': 'weekly', 'days': ['funday']}, 'days', 'not_allowed_value'),
            ({**DAILY, 'days': ['monday']}, 'days', 'conflict'),
            ({**DAILY, 'frequency': 'monthly', 'month_day': 32}, 'month_day', 'bad_format'),
            ({**DAILY, 'time': '8AM'}, 'time', 'bad_format'),
            ({**DAILY, 'time': '25:00'}, 'time', 'bad_format'),
            ({**DAILY, 'time_zone': 'Mars/Olympus'}, 'time_zone', 'bad_format'),
            ({key: value for key, value in DAILY.items() if key != 'time'}, 'time', 'missing'),
            ({**DAILY, 'owner': 'someone'}, None, 'unknown_field'),
        ]
        for arguments, field, reason in cases:
            with self.subTest(arguments=arguments):
                value = routines.suggestion_result(self.admin, 'admin', arguments)
                self.assertEqual((value['error'], value['detail']), ('invalid_arguments', {'field': field, 'reason': reason}))
                self.assertNotIn('someone', json.dumps(value))
        self.assertFalse(AssistantRoutine.objects.exists())

    def test_weekly_and_monthly_drafts_follow_the_form_rules(self):
        weekly = routines.suggest(self.admin, 'admin', {**DAILY, 'frequency': 'weekly', 'days': ['friday', 'monday'],
                                                        'time_zone': 'Europe/Berlin'})
        self.assertEqual((weekly['schedule']['days'], weekly['schedule_text']),
                         ([0, 4], 'Every Monday and Friday at 08:00 (Europe/Berlin)'))
        monthly = routines.suggest(self.admin, 'admin', {**DAILY, 'frequency': 'monthly', 'month_day': 31})
        self.assertEqual(monthly['schedule_text'], 'Monthly on day 31 at 08:00 (America/New_York)')

    def test_a_draft_is_refused_at_the_routine_limit(self):
        for _ in range(routines.ROUTINES_PER_ASSISTANT):
            routines.create(self.admin, 'admin', spec())
        value = routines.suggestion_result(self.admin, 'admin', DAILY)
        self.assertEqual(value['error'], 'not_permitted')
        self.assertIn('Delete one', value['message'])

    def test_a_routine_run_does_not_offer_the_tool_and_refuses_a_call(self):
        routine = routines.create(self.admin, 'admin', spec())
        AssistantRoutine.objects.filter(pk=routine.pk).update(next_run_at=timezone.now())
        model = Model([{'text': '', 'tool_calls': [suggest_call(DAILY)]},
                       {'text': 'Nothing to report.', 'tool_calls': []}])
        taken, = routines.claim_due()
        self.assertEqual(routines.run_claimed(taken, model), 'ready')
        self.assertNotIn('suggest_routine', tool_names(model.contexts[0]))
        routine.refresh_from_db()
        tool = next(message for message in routine.admin_conversation.messages if message['role'] == 'tool')
        self.assertEqual(json.loads(tool['content'])['error'], 'not_permitted')
        self.assertEqual(AssistantRoutine.objects.count(), 1)


class PrincipalTests(AdminAssistantFixture):
    def test_a_principal_whose_roles_changed_gets_no_draft(self):
        from django.db import transaction
        from .admin_assistant import _run_tool
        from .role_authoring import replace_roles
        conversation = AdminConversation.objects.create(organization=self.company, membership=self.admin)
        stale = MembershipPrincipal(self.admin)
        with transaction.atomic():
            replace_roles(self.admin, ['company_admin', 'network_admin'])
        content, waiting, _ = _run_tool(stale, conversation, 'c1', 'suggest_routine', DAILY)
        self.assertIsNone(waiting)
        self.assertEqual(json.loads(content)['error'], 'not_permitted')
