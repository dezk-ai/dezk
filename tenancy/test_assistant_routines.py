"""Routines of the Admin assistant; an extension's suite tests the routines of its own assistants."""
import json
import os
import threading
from datetime import datetime, time as clock_time, timedelta, timezone as dt_timezone
from unittest import mock, skipUnless
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from testing.edition_test_support import open_edition

from . import assistant_routines as routines
from .admin_assistant import ROUTINE_INSTRUCTIONS, say
from .admin_command_service import MembershipPrincipal
from .admin_commands import AdminCommandError, Failure
from .models import (AdminConversation, AdminProposal, AssistantRoutine, Membership,
                     MembershipRoleChange, Organization, CohortInvitation, User)
from .role_authoring import replace_roles
from .audit_sink import AuditUnavailable
from .test_admin_assistant import AdminAssistantFixture, call
from workspaces.test_alert_notifier import AlertPostgreSQLFixture

UTC = dt_timezone.utc
WEEKLY = {'frequency': 'weekly', 'days': [0], 'time': '08:00', 'time_zone': 'Europe/Berlin'}
ADMIN_API = '/company/assistant/routines/'


def at(*parts):
    return datetime(*parts, tzinfo=UTC)


def spec(**schedule):
    return {'name': 'Weekly people summary', 'prompt': 'List new members and pending invitations.',
            'schedule': {**WEEKLY, **schedule}}


class Model:
    """Scripted model rounds that record each grant and context."""

    def __init__(self, replies=(), failure=None):
        self.replies, self.failure = list(replies), failure
        self.grants, self.contexts = [], []

    def round(self, grant, context):
        self.grants.append(grant)
        self.contexts.append(json.loads(json.dumps(context)))
        if self.failure is not None:
            raise AdminCommandError(self.failure)
        if not self.replies:
            raise AssertionError('The model was called without a scripted reply.')
        return self.replies.pop(0)


def schedule(frequency='daily', days=(), month_day=None, hour=8, minute=0, zone='UTC'):
    return {'frequency': frequency, 'days': list(days), 'month_day': month_day,
            'local_time': clock_time(hour, minute), 'time_zone': zone}


class ScheduleTests(TestCase):

    def test_a_daily_time_keeps_its_wall_clock_across_a_daylight_saving_change(self):
        berlin = schedule(zone='Europe/Berlin')
        self.assertEqual(routines.next_due(berlin, at(2026, 10, 24, 7, 0)), at(2026, 10, 25, 7, 0))
        self.assertEqual(routines.next_due(berlin, at(2026, 10, 23, 7, 0)), at(2026, 10, 24, 6, 0))


    def test_weekly_days_and_a_monthly_day_past_the_end_of_a_short_month(self):
        weekly = schedule('weekly', days=[0, 3], zone='UTC')
        self.assertEqual(routines.next_due(weekly, at(2026, 10, 23, 9, 0)), at(2026, 10, 26, 8, 0))
        self.assertEqual(routines.next_due(weekly, at(2026, 10, 26, 8, 0)), at(2026, 10, 29, 8, 0))
        monthly = schedule('monthly', month_day=31)
        self.assertEqual(routines.next_due(monthly, at(2027, 2, 1, 0, 0)), at(2027, 2, 28, 8, 0))
        self.assertEqual(routines.next_due(monthly, at(2028, 2, 1, 0, 0)), at(2028, 2, 29, 8, 0))
        self.assertEqual(routines.next_due(monthly, at(2027, 3, 1, 0, 0)), at(2027, 3, 31, 8, 0))


class ValidationTests(TestCase):
    def test_names_prompts_and_schedules_are_closed(self):
        for bad in ('', '   ', 'x' * 61, 'two\nlines', 'bidi‮eman', 7):
            with self.subTest(name=bad), self.assertRaises(ValidationError):
                routines.checked_name(bad)
        self.assertEqual(routines.checked_name('  Weekly spend  '), 'Weekly spend')
        for bad in ('', 'x' * 2001, 'bell\x07', None):
            with self.subTest(prompt=bad), self.assertRaises(ValidationError):
                routines.checked_prompt(bad)
        self.assertEqual(routines.checked_prompt('Line one\nLine two'), 'Line one\nLine two')
        for bad in ({**WEEKLY, 'frequency': 'hourly'}, {**WEEKLY, 'days': []}, {**WEEKLY, 'days': [0, 0]},
                    {**WEEKLY, 'days': [7]}, {**WEEKLY, 'days': ['1']},
                    {'frequency': 'monthly', 'month_day': 0, 'time': '08:00', 'time_zone': 'UTC'},
                    {'frequency': 'monthly', 'month_day': 32, 'time': '08:00', 'time_zone': 'UTC'},
                    {**WEEKLY, 'time': '8:00'}, {**WEEKLY, 'time': '24:00'}, {**WEEKLY, 'time_zone': 'Mars/Base'},
                    {**WEEKLY, 'time_zone': '../../etc/passwd'}, {**WEEKLY, 'time_zone': 'localtime'},
                    {**WEEKLY, 'cron': '* * * * *'}, None):
            with self.subTest(schedule=bad), self.assertRaises(ValidationError):
                routines.checked_schedule(bad)


class AlertCapture:
    """Capture the owner's alerts as the notifier would receive them."""

    def setUp(self):
        super().setUp()
        self.alerts = []
        overrides = override_settings(ALERT_NOTIFIER_SOCKET='/nonexistent/alerts.sock', ALERT_NOTIFIER_UID=0)
        overrides.enable()
        self.addCleanup(overrides.disable)
        patcher = mock.patch.object(routines, '_post', side_effect=lambda request: self.alerts.append(
            request) or {'posted': True})
        patcher.start()
        self.addCleanup(patcher.stop)


class AdminRoutineFixture(AlertCapture, AdminAssistantFixture):
    def make(self, member=None, **schedule_values):
        member = member or self.admin
        return routines.create(member, 'admin', spec(**schedule_values))

    def due(self, routine, now=None):
        AssistantRoutine.objects.filter(pk=routine.pk).update(next_run_at=(now or timezone.now()) - timedelta(minutes=1))

    def run_due(self, model, now=None):
        return [routines.run_claimed(taken, model) for taken in routines.claim_due(now)]


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class AdminRoutineTests(AdminRoutineFixture):
    # docs/editions.md: the open edition has no dated read kind, so the date fields of a list of an undeclared kind
    # refuse before the routine check; it has no panel read, so an undeclared read is an unknown operation; and its
    # alert of a cost stop has no text of its own. An extension's suite gives its own values: its dated kind, the
    # panel read kinds that a routine is not offered, a panel read and its texts of a cost stop.
    DATED_KIND = 'not_declared'
    DATED_LIST_ERROR = 'invalid_arguments'
    PANEL_KINDS = frozenset()
    PANEL_READ_KIND = 'not_declared'
    PANEL_READ_FAILURE = Failure.UNKNOWN_OPERATION
    STOP_ALERT = 'stopped because it reached a cost limit'
    BUDGET_TEXT = 'The assistant reached the cost limit of one step.'

    def not_found_checks(self):
        """A member without an admin capability gets not found from the routine pages of an extension too. An
        extension's suite names its pages."""

    def cost_estimate_checks(self, estimate, rates):
        """docs/editions.md owner decision of 2026-11-25: the open edition has no list price, so a model without a company
        price has no estimate. The open edition keeps the company's own prices apart from spend caps
        (tenancy.company_prices). An extension's suite gives its own checks."""
        self.assertIsNone(estimate['estimate_micro_usd'])
        from .company_prices import save
        save(self.admin, model='claude-sonnet-5', rates=rates, expected_revision=None)
        self.company.refresh_from_db()
        self.assertEqual(routines.cost_estimate(self.company)['estimate_micro_usd'], 60_000)

    def test_create_sets_the_next_run_and_the_limit_is_twenty(self):
        now = at(2026, 10, 23, 9, 0)
        routine = routines.create(self.admin, 'admin', spec(), now=now)
        self.assertEqual(routine.next_run_at, at(2026, 10, 26, 7, 0))
        self.assertEqual((routine.name, routine.days, routine.time_zone), ('Weekly people summary', [0], 'Europe/Berlin'))
        for _ in range(19):
            routines.create(self.admin, 'admin', spec())
        with self.assertRaisesMessage(ValidationError, 'at most 20'):
            routines.create(self.admin, 'admin', spec())

    def test_edit_needs_the_current_revision_and_recomputes_the_next_run(self):
        routine = self.make()
        with self.assertRaises(ValidationError):
            routines.edit(self.admin, 'admin', str(routine.pk), routine.revision + 1, spec())
        changed = routines.edit(self.admin, 'admin', str(routine.pk), routine.revision,
                                {**spec(), 'name': 'Daily', 'schedule': {'frequency': 'daily', 'time': '06:00',
                                                                         'time_zone': 'UTC'}},
                                now=at(2026, 10, 23, 9, 0))
        self.assertEqual((changed.name, changed.revision, changed.next_run_at), ('Daily', 2, at(2026, 10, 24, 6, 0)))

    def test_a_due_time_is_claimed_once(self):
        routine = self.make()
        self.due(routine)
        stale = AssistantRoutine.objects.get(pk=routine.pk)
        first = routines.claim_due()
        self.assertEqual([item.routine for item in first], [str(routine.pk)])
        self.assertEqual(routines.claim_due(), [])
        # A second worker that read the row before the first claim committed takes nothing.
        self.assertIsNone(routines.claim(stale, timezone.now()))
        self.assertEqual(AssistantRoutine.objects.get(pk=routine.pk).run_count, 1)

    def test_a_missed_routine_runs_once_and_moves_to_its_next_time(self):
        routine = self.make(frequency='daily')
        now = timezone.now()
        AssistantRoutine.objects.filter(pk=routine.pk).update(next_run_at=now - timedelta(days=21))
        taken, = routines.claim_due(now)
        self.assertTrue(taken.scheduled)
        routine.refresh_from_db()
        self.assertGreater(routine.next_run_at, now)
        self.assertLessEqual(routine.next_run_at, now + timedelta(days=1))
        AssistantRoutine.objects.filter(pk=routine.pk).update(running_since=None)
        self.assertEqual(routines.claim_due(now), [])

    def test_run_now_is_claimed_once_and_keeps_the_schedule(self):
        routine = self.make()
        before = routine.next_run_at
        routines.run_now(self.admin, 'admin', str(routine.pk))
        routines.run_now(self.admin, 'admin', str(routine.pk))
        taken, = routines.claim_due()
        self.assertFalse(taken.scheduled)
        routine.refresh_from_db()
        self.assertEqual((routine.next_run_at, routine.run_requested_at), (before, None))
        with self.assertRaisesMessage(ValidationError, 'running now'):
            routines.run_now(self.admin, 'admin', str(routine.pk))

    def test_a_run_reads_with_current_authority_and_answers_in_its_own_conversation(self):
        routine = self.make()
        self.due(routine)
        model = Model([{'text': '', 'tool_calls': [call('list_records', kind='members')]},
                       {'text': 'One member, no invitations.', 'tool_calls': []}])
        self.assertEqual(self.run_due(model), ['ready'])
        routine.refresh_from_db()
        self.assertEqual((routine.last_status, routine.run_count), ('ready', 1))
        conversation = routine.admin_conversation
        self.assertIsNotNone(conversation.closed_at)
        self.assertEqual([message.get('content') for message in conversation.messages if 'content' in message
                          and message['role'] != 'tool'],
                         ['List new members and pending invitations.', 'One member, no invitations.'])
        self.assertEqual({grant.membership for grant in model.grants}, {str(self.admin.pk)})
        self.assertIn(ROUTINE_INSTRUCTIONS, model.contexts[0]['instructions'])
        alert, = self.alerts
        self.assertEqual((alert['action'], alert['kind'], alert['routine'], alert['run'], alert['severity']),
                         ('alerts.post', 'admin-routine', str(routine.pk), 1, 'info'))
        self.assertEqual(alert['text'], 'Weekly people summary is ready.')
        self.assertEqual(alert['owner'], {'tenant': str(self.company.pk), 'subject': str(self.admin.pk)})
        shown = routines.results(self.admin, 'admin', str(routine.pk))
        self.assertEqual([run['index'] for run in shown['runs']], [0])
        self.assertEqual(shown['messages'][-1]['text'], 'One member, no invitations.')

    def test_the_page_never_shows_or_continues_a_routine_conversation(self):
        routine = self.make()
        self.due(routine)
        self.run_due(Model([{'text': 'Done.', 'tool_calls': []}]))
        routine.refresh_from_db()
        self.client.force_login(self.user)
        page = self.client.get('/company/assistant/api/').json()
        self.assertIsNone(page['conversation'])
        with self.assertRaisesMessage(AdminCommandError, 'closed'):
            say(self.principal, self.admin, Model([]), 'More?', str(routine.admin_conversation_id))

    def test_a_routine_is_offered_no_propose_tool_and_refuses_one(self):
        routine = self.make()
        self.due(routine)
        model = Model([
            {'text': '', 'tool_calls': [call('propose_invitations', emails=['new@assist.example']),
                                        call('list_records', kind=self.DATED_KIND, start='2026-10-01', end='2026-10-07'),
                                        call('proposal_result', proposal='x' * 32)]},
            {'text': 'You could invite them; ask me directly.', 'tool_calls': []}])
        self.assertEqual(self.run_due(model), ['ready'])
        names = {tool['function']['name'] for tool in model.contexts[0]['tools']}
        self.assertEqual(names, {'list_records', 'inspect_record'})
        kinds = {kind for tool in model.contexts[0]['tools'] for kind in tool['function']['parameters']['properties']['kind']['enum']}
        self.assertFalse(kinds & self.PANEL_KINDS)
        self.assertIn('Propose tools you can use: none.', model.contexts[0]['instructions'])
        self.assertEqual({tool['function']['name'] for tool in model.contexts[1]['tools']}, names)
        self.assertNotIn('propose_invitations', json.dumps(model.contexts[1]['messages']))
        routine.refresh_from_db()
        results = [json.loads(message['content']) for message in routine.admin_conversation.messages
                   if message['role'] == 'tool']
        self.assertEqual([item['error'] for item in results], ['not_permitted', self.DATED_LIST_ERROR, 'not_permitted'])
        self.assertFalse(AdminProposal.objects.exists())
        self.assertFalse(CohortInvitation.objects.exists())

    def test_the_command_service_refuses_proposals_and_panel_reads_for_a_routine_principal(self):
        from .admin_command_service import execute
        from .admin_commands import Adapter
        principal = MembershipPrincipal(self.admin, adapter=Adapter.ROUTINE)
        for value in ({'schema': 1, 'operation': 'admin.propose', 'arguments': {
                          'action': 'invite_members', 'changes': {'emails': ['x@assist.example']}}},
                      {'schema': 1, 'operation': 'admin.list', 'arguments': {'kind': self.PANEL_READ_KIND}}):
            with self.subTest(value=value['operation']), self.assertRaises(AdminCommandError) as refused:
                execute(principal, value)
            self.assertIs(refused.exception.code, self.PANEL_READ_FAILURE if value['operation'] == 'admin.list'
                          else Failure.NOT_PERMITTED)
        self.assertEqual(execute(principal, {'schema': 1, 'operation': 'admin.list',
                                             'arguments': {'kind': 'members'}})['kind'], 'members')

    def test_the_principal_is_rebuilt_from_the_membership_at_each_run(self):
        routine = self.make(frequency='daily')
        self.due(routine)
        first = Model([{'text': 'One.', 'tool_calls': []}])
        self.run_due(first)
        with transaction.atomic():
            replace_roles(self.admin, ['company_admin', 'network_admin'])
        self.admin.refresh_from_db()
        AssistantRoutine.objects.filter(pk=routine.pk).update(running_since=None)
        self.due(routine)
        second = Model([{'text': 'Two.', 'tool_calls': []}])
        self.run_due(second)
        self.assertNotEqual(first.grants[0].role_revision, second.grants[0].role_revision)
        self.assertEqual(second.grants[0].role_revision, Membership.objects.get(pk=self.admin.pk).role_revision)
        self.assertIn('Network administrator', second.contexts[0]['instructions'])

    def test_a_lost_role_a_suspension_and_leaving_pause_the_routine_without_a_model_call(self):
        for change, reason in ((lambda: replace_roles(self.admin, ['member']), 'role'),
                               (lambda: Membership.objects.filter(pk=self.admin.pk).update(status='suspended'), 'suspended'),
                               (lambda: Membership.objects.filter(pk=self.admin.pk).update(status='deleted'), 'left')):
            with self.subTest(reason=reason):
                with transaction.atomic():
                    replace_roles(self.admin, ['company_admin'])
                Membership.objects.filter(pk=self.admin.pk).update(status='active')
                self.admin.refresh_from_db()
                routine = self.make()
                self.due(routine)
                self.alerts.clear()
                with transaction.atomic():
                    change()
                self.assertEqual(self.run_due(Model([])), ['paused'])
                routine.refresh_from_db()
                self.assertEqual((routine.paused, routine.pause_reason, routine.next_run_at), (True, reason, None))
                self.assertIsNone(routine.admin_conversation_id)
                alert, = self.alerts
                self.assertEqual(alert['severity'], 'warning')
                self.assertIn('is paused', alert['text'])
                AssistantRoutine.objects.all().delete()

    def test_only_the_owner_resumes_and_only_while_they_qualify(self):
        routine = self.make()
        with transaction.atomic():
            replace_roles(self.admin, ['member'])
        self.due(routine)
        self.run_due(Model([]))
        with transaction.atomic():
            replace_roles(self.admin, ['company_admin'])
        self.admin.refresh_from_db()
        routine = routines.resume(self.admin, 'admin', str(routine.pk))
        self.assertFalse(routine.paused)
        self.assertGreater(routine.next_run_at, timezone.now())

    def test_a_cost_limit_and_the_round_limit_stop_the_run_with_an_alert(self):
        routine = self.make(frequency='daily')
        self.due(routine)
        self.assertEqual(self.run_due(Model(failure=Failure.BUDGET)), ['spend_cap'])
        routine.refresh_from_db()
        self.assertEqual(routine.last_status, 'spend_cap')
        self.assertEqual(routine.admin_conversation.messages[-1]['content'], self.BUDGET_TEXT)
        self.assertIn(self.STOP_ALERT, self.alerts[-1]['text'])
        AssistantRoutine.objects.filter(pk=routine.pk).update(running_since=None)
        self.due(routine)
        looping = Model([{'text': '', 'tool_calls': [call('list_records', kind='members')]}] * 8)
        self.assertEqual(self.run_due(looping), ['round_limit'])
        self.assertEqual(len(looping.grants), 8)
        self.assertIn('too many steps', self.alerts[-1]['text'])

    def test_another_member_and_another_company_cannot_see_or_change_a_routine(self):
        routine = self.make()
        other_company = Organization.objects.create(name='Other', slug=f'other-{uuid4().hex[:6]}')
        for company in (self.company, other_company):
            user = User.objects.create_user(username=f'other-{uuid4().hex[:6]}', password='x')
            other = Membership.objects.create(user=user, organization=company)
            with transaction.atomic():
                replace_roles(other, ['company_admin'])
            with self.subTest(company=company.name):
                self.client.force_login(user)
                self.assertEqual(self.client.get(ADMIN_API).json()['routines'], [])
                self.assertEqual(self.client.get(f'{ADMIN_API}{routine.pk}/').status_code, 404)
                for action in ('pause', 'resume', 'delete', 'run_now'):
                    response = self.client.post(ADMIN_API, {'action': action, 'routine': str(routine.pk)},
                                                content_type='application/json')
                    self.assertEqual(response.status_code, 404, action)
        self.assertTrue(AssistantRoutine.objects.filter(pk=routine.pk, paused=False).exists())

    def test_a_member_without_an_admin_capability_gets_not_found(self):
        user = User.objects.create_user(username='plain-member', password='x')
        member = Membership.objects.create(user=user, organization=self.company)
        with transaction.atomic():
            replace_roles(member, ['member'])
        self.client.force_login(user)
        self.assertEqual(self.client.get(ADMIN_API).status_code, 404)
        self.not_found_checks()

    def test_the_api_creates_edits_pauses_resumes_runs_and_deletes(self):
        self.client.force_login(self.user)
        post = lambda body: self.client.post(ADMIN_API, body, content_type='application/json')
        created = post({'action': 'create', **spec()})
        self.assertEqual(created.status_code, 200, created.content)
        routine = created.json()['routine']
        self.assertEqual(routine['schedule_text'], 'Every Monday at 08:00 (Europe/Berlin)')
        refused = post({'action': 'create', **spec(), 'name': ''})
        self.assertEqual((refused.status_code, refused.json()['error']), (400, 'Enter a name.'))
        self.assertEqual(post({'action': 'create', **spec(), 'owner': 'x'}).status_code, 400)
        edited = post({'action': 'edit', 'routine': routine['id'], 'revision': 1, **spec(), 'name': 'Renamed'})
        self.assertEqual(edited.json()['routine']['name'], 'Renamed')
        self.assertTrue(post({'action': 'pause', 'routine': routine['id']}).json()['routine']['paused'])
        self.assertEqual(post({'action': 'run_now', 'routine': routine['id']}).json()['error'],
                         'Resume the routine first.')
        self.assertFalse(post({'action': 'resume', 'routine': routine['id']}).json()['routine']['paused'])
        self.assertTrue(post({'action': 'run_now', 'routine': routine['id']}).json()['routine']['queued'])
        listed = self.client.get(ADMIN_API).json()
        self.assertEqual([item['name'] for item in listed['routines']], ['Renamed'])
        self.assertEqual(listed['time_zone'], 'UTC')
        self.assertTrue(listed['starters'])
        self.assertEqual(post({'action': 'delete', 'routine': routine['id']}).json(), {'deleted': True})
        self.assertFalse(AssistantRoutine.objects.exists())

    def test_admin_starters_follow_the_reads_the_access_allows(self):
        names = {item['label'] for item in routines.starters(self.admin, 'admin')}
        self.assertIn('People and invitations', names)
        with transaction.atomic():
            replace_roles(self.admin, ['network_admin'])
        self.admin.refresh_from_db()
        names = {item['label'] for item in routines.starters(self.admin, 'admin')}
        self.assertNotIn('People and invitations', names)

    def test_the_cost_estimate_uses_the_company_model_price(self):
        estimate = routines.cost_estimate(self.company)
        self.assertEqual(estimate['max_steps'], 8)
        # A company price replaces the list price: 4 steps x (12,000 x $1 + 600 x $5) per million tokens = $0.06.
        rates = {'input': 1_000_000, 'output': 5_000_000, 'cache_read': 0, 'cache_write': 0}
        self.cost_estimate_checks(estimate, rates)

    def test_the_listing_uses_a_fixed_number_of_queries(self):
        self.make()
        routines.listing(self.admin, 'admin')
        with CaptureQueriesContext(connection) as one:
            routines.listing(self.admin, 'admin')
        for _ in range(5):
            self.make()
        with CaptureQueriesContext(connection) as six:
            routines.listing(self.admin, 'admin')
        self.assertEqual(len(one), len(six))

    def test_a_claim_pass_uses_a_fixed_number_of_queries_per_routine(self):
        for _ in range(3):
            self.due(self.make())
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(len(routines.claim_due()), 3)
        self.assertLessEqual(len(queries), 3 + 3)

    def test_old_runs_leave_the_conversation(self):
        routine = self.make(frequency='daily')
        for number in range(routines.RUNS_KEPT + 2):
            AssistantRoutine.objects.filter(pk=routine.pk).update(running_since=None)
            self.due(routine)
            self.run_due(Model([{'text': f'Answer {number}.', 'tool_calls': []}]))
        routine.refresh_from_db()
        messages = routine.admin_conversation.messages
        self.assertLessEqual(len(messages), 2 * routines.RUNS_KEPT)
        self.assertEqual(messages[-1]['content'], f'Answer {routines.RUNS_KEPT + 1}.')
        self.assertEqual(routine.runs[0]['start'], 0)
        self.assertTrue(all(messages[run['start']]['role'] == 'user' for run in routine.runs))


@skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql',
            'Requires an isolated PostgreSQL test server.')
class AlertNotifierPostTests(AlertPostgreSQLFixture, TestCase):
    def setUp(self):
        from workspaces.alert_notifier import AlertNotifier
        self.store = self.open_alert_store()
        self.notifier = AlertNotifier(self.store, key=None, contact='mailto:ops@example.test', web_uid=os.getuid())
        self.owner = {'tenant': str(uuid4()), 'subject': str(uuid4())}
        self.routine = str(uuid4())

    def post(self, **changes):
        return self.notifier.handle({'action': 'alerts.post', 'owner': self.owner, 'kind': 'admin-routine',
                                     'routine': self.routine, 'run': 1, 'text': 'Weekly summary is ready.',
                                     'severity': 'info', **changes}, os.getuid())

    def test_a_run_posts_once_and_the_history_links_the_routine(self):
        self.assertEqual(self.post(), {'posted': True})
        self.assertEqual(self.post(), {'posted': False})
        self.assertEqual(self.post(run=2, severity='warning', text='Weekly summary stopped.'), {'posted': True})
        page = self.notifier.handle({'action': 'alerts.history', 'owner': self.owner, 'before': None}, os.getuid())
        self.assertEqual([(event['kind'], event['routine'], event['severity']) for event in page['events']],
                         [('admin-routine', self.routine, 'warning'), ('admin-routine', self.routine, 'info')])
        other = {'tenant': str(uuid4()), 'subject': self.owner['subject']}
        self.assertEqual(self.notifier.handle({'action': 'alerts.history', 'owner': other, 'before': None},
                                              os.getuid())['events'], [])

    def test_only_the_web_uid_posts_and_the_request_is_closed(self):
        from workspaces.firecracker import ProviderDenied
        with self.assertRaises(ProviderDenied):
            self.notifier.handle({'action': 'alerts.post', 'owner': self.owner, 'kind': 'admin-routine',
                                  'routine': self.routine, 'run': 1, 'text': 'x', 'severity': 'info'}, os.getuid() + 1)
        for changes in ({'kind': 'bot-requested'}, {'severity': 'critical'}, {'text': 'two\nlines'},
                        {'text': 'x' * 201}, {'run': 0}, {'run': '1'}, {'routine': 'not-a-routine'}):
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                self.post(**changes)


@skipUnless(connection.vendor == 'postgresql', 'Row locks need PostgreSQL.')
class ClaimConcurrencyTests(TransactionTestCase):
    """Two workers claim at the same moment; only one takes the due time."""

    def test_two_workers_claim_one_due_time_once(self):
        company = Organization.objects.create(name='Race', slug='race-routines')
        user = User.objects.create_user(username='race-admin', password='x')
        member = Membership.objects.create(user=user, organization=company)
        now = timezone.now()
        routine = AssistantRoutine.objects.create(
            organization=company, membership=member, assistant='admin', name='Race', prompt='p', frequency='daily',
            local_time=clock_time(8, 0), time_zone='UTC', next_run_at=now - timedelta(minutes=1))
        barrier, claims = threading.Barrier(2), []

        def worker():
            try:
                barrier.wait(timeout=5)
                claims.extend(routines.claim_due(now))
            finally:
                connection.close()
        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual([item.routine for item in claims], [str(routine.pk)])
        self.assertEqual(AssistantRoutine.objects.get(pk=routine.pk).run_count, 1)


class CommandTests(AdminRoutineFixture):
    def test_one_pass_runs_the_due_routines_through_the_round_service(self):
        from io import StringIO
        from django.core.management import call_command
        routine = self.make()
        self.due(routine)
        model = Model([{'text': 'Done.', 'tool_calls': []}])
        with mock.patch('tenancy.admin_round_client.ServiceModelRound', return_value=model):
            out = StringIO()
            call_command('run_assistant_routines', stdout=out)
        self.assertEqual(out.getvalue().strip(), 'routine ready')
        with override_settings(ADMIN_ASSISTANT_ENABLED=False):
            self.due(routine)
            AssistantRoutine.objects.filter(pk=routine.pk).update(running_since=None)
            self.assertEqual(routines.run_pass(Model([])), [])
