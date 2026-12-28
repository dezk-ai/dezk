"""Scheduled turns: every bound is the host's, and a wake is one turn."""
from contextlib import contextmanager
import json
import time
import unittest
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings

from .firecracker import ProviderDenied
from .schedule_store import (EARLIEST_SECONDS, HORIZON_SECONDS, INTERVAL_MIN_SECONDS, LATE_SECONDS, PER_CONVERSATION,
                             PROMPT_LIMIT, RECALL_BYTES, RECALL_PROMPT, RECALL_SECONDS, UNTIL_HORIZON_SECONDS, ScheduleStore, next_calendar_due, parse_due, readable_utc, rfc3339)
from .schedule_records_postgresql import PostgreSQLScheduleRecords
from .schedule_tools import DECLARATIONS, ScheduleToolExecutor, schedule_host_tools
from testing.service_schema_test_support import ContentServiceFixture
from control_plane import dezk_env


NATIVE = (settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'
          and bool(dezk_env.get('DEZK_TEST_POSTGRESQL_CA')))
current = skipUnless(NATIVE, 'Requires isolated verified-TLS PostgreSQL.')


class _ScheduleStoreFixture(ContentServiceFixture):
    """Schedules in a private content database (an internal issue removed the SQLite file)."""

    def backend(self, **changes):
        return PostgreSQLScheduleRecords(self.content_records(**changes))

    def setUp(self):
        self.store = self.current_schedules()
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.conversation, self.run = str(uuid4()), str(uuid4())
        self.now = 1_800_000_000.0

    def inspect(self, statement, values=()):
        return self.content_rows(statement, values)

    def other_store(self):
        other = ScheduleStore.from_records(self.backend())
        self.addCleanup(other.close)
        return other

    def propose(self, spec, **overrides):
        values = dict(session_digest='a' * 64, permission_revision=1, run=self.run, spec=spec, now=self.now)
        values.update(overrides)
        return self.store.propose(self.owner, self.conversation, **values)


@current
class ScheduleStoreTests(_ScheduleStoreFixture, unittest.TestCase):
    def test_independent_connections_cannot_exceed_pending_capacity(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from .schedule_store import ScheduleRefused
        for index in range(PER_CONVERSATION - 1):
            self.propose({'due': 600, 'prompt': 'Existing ' + str(index)})
        other = self.other_store()
        self.addCleanup(other.close)
        barrier = Barrier(2)
        def propose(store):
            barrier.wait(timeout=5)
            try:
                store.propose(self.owner, self.conversation, session_digest='a' * 64,
                    permission_revision=1, run=self.run, spec={'due': 600, 'prompt': 'Racing'}, now=self.now)
                return True
            except ScheduleRefused:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            accepted = list(pool.map(propose, (self.store, other)))
        self.assertEqual(sorted(accepted), [False, True])
        self.assertEqual(len(self.store.list(self.owner, self.conversation)), PER_CONVERSATION)


    def test_preload_hints_persist_and_invalid_hint_metadata_refuses_proposal(self):
        spec = {'due': 600, 'prompt': 'report', 'preload_tools': ['connector.gmail', 'device.file.read', 'connector.gmail']}
        proposed = self.propose(spec)
        self.assertEqual(proposed['preload_tools'], ['connector.gmail', 'device.file.read'])
        reopened = self.other_store()
        self.assertEqual(reopened.list(self.owner, self.conversation)[0]['preload_tools'], proposed['preload_tools'])
        # In a live run a model sent the list as JSON text; it is read as that list.
        self.assertEqual(self.propose({**spec, 'preload_tools': '["terminal", "web_search"]'})['preload_tools'],
                         ['terminal', 'web_search'])
        for hints in ('connector.gmail', '["x", ', ['x'] * 17, ['bad/name']):
            with self.subTest(hints=hints), self.assertRaises(ProviderDenied):
                self.propose({**spec, 'preload_tools': hints})

    def test_bounds_are_the_hosts(self):
        good = self.propose({'due': 600, 'prompt': 'summarise overnight mail'})
        self.assertEqual((good['state'], good['due'], good['every_seconds'], good['fired_count']),
                         ('pending', rfc3339(self.now + 600), None, 0))
        for spec, reason in (
                ({'due': EARLIEST_SECONDS - 1, 'prompt': 'x'}, 'too soon'),
                ({'due': HORIZON_SECONDS + 1, 'prompt': 'x'}, 'out of bounds'),
                ({'due': rfc3339(self.now + HORIZON_SECONDS + 60), 'prompt': 'x'}, 'beyond the horizon'),
                ({'due': 600, 'prompt': ' '}, 'empty or too long'),
                ({'due': 600, 'prompt': 'x' * (PROMPT_LIMIT + 1)}, 'empty or too long'),
                ({'due': 600, 'prompt': 'x', 'every': INTERVAL_MIN_SECONDS - 1}, 'interval'),
                ({'due': 600, 'prompt': 'x', 'every': True}, 'interval'),
                ({'due': 600, 'prompt': 'x', 'until': 300}, 'end is out of bounds'),
                ({'due': 'soon', 'prompt': 'x'}, 'Invalid schedule due time'),
                ({'due': 600, 'prompt': 'x', 'extra': 1}, 'Invalid schedule proposal'),
                ({'due': 600, 'prompt': 'x', 'check': {'kind': 'new-messages'}}, 'Only a repeating routine'),
                ({'due': True, 'prompt': 'x'}, 'Invalid schedule due time')):
            with self.subTest(spec=spec), self.assertRaisesRegex(ProviderDenied, reason):
                self.propose(spec)
        with self.assertRaisesRegex(ProviderDenied, 'Invalid schedule owner'):
            self.store.propose({'tenant': 'x'}, self.conversation, session_digest='a' * 64,
                               permission_revision=1, run=self.run, spec={'due': 600, 'prompt': 'x'})
        # RFC 3339 with and without a zone, and seconds as a float.
        self.assertEqual(parse_due('2027-01-01T08:00:00Z', self.now), parse_due('2027-01-01T08:00:00+00:00', self.now))
        self.assertEqual(parse_due(90.5, self.now), self.now + 90.5)

    def test_the_models_list_names_schedules_that_ended_this_week(self):
        # 2026-10-11: a bot said a canceled routine "isn't set up yet"; the
        # model's list now names ended schedules with how and when they ended.
        self.now = time.time()
        kept = self.propose({'due': 600, 'prompt': 'kept'})
        canceled = self.propose({'due': 600, 'prompt': 'canceled ' + 'x' * 400})
        once = self.propose({'due': 600, 'prompt': 'once'})
        old = self.propose({'due': 600, 'prompt': 'old'})
        elsewhere = self.store.propose(self.owner, str(uuid4()), session_digest='a' * 64, permission_revision=1,
                                       run=self.run, spec={'due': 600, 'prompt': 'other conversation'}, now=self.now)
        self.store.cancel(self.owner, self.conversation, canceled['id'])
        self.store.fired(once['id'], str(uuid4()), now=self.now + 600)
        self.store.cancel(self.owner, self.conversation, old['id'])
        self.inspect('UPDATE schedules SET ended_at=? WHERE id=?', (self.now - RECALL_SECONDS - 1, old['id']))
        self.store.cancel(self.owner, elsewhere['conversation'], elsewhere['id'])
        recalled = self.store.recall(self.owner, self.conversation, now=self.now + 700)
        self.assertEqual([(item['id'], item['state']) for item in recalled],
                         [(kept['id'], 'pending'), (once['id'], 'fired'), (canceled['id'], 'canceled')])
        self.assertEqual(len(recalled[2]['prompt']), RECALL_PROMPT)
        self.assertEqual((recalled[2]['reason'], recalled[1]['ended']), ('canceled', readable_utc(self.now + 600)))
        # Another owner sees none of them; the page's list stays pending only.
        stranger = {**self.owner, 'subject': str(uuid4())}
        self.assertEqual(self.store.recall(stranger, self.conversation, now=self.now + 700), [])
        self.assertEqual([item['id'] for item in self.store.list(self.owner, self.conversation)], [kept['id']])
        # Ended entries are bounded so the tool result stays within its limit.
        for _ in range(30):
            self.store.cancel(self.owner, self.conversation, self.propose({'due': 600, 'prompt': 'y' * 300})['id'])
        recalled = self.store.recall(self.owner, self.conversation, now=self.now + 700)
        self.assertLessEqual(sum(len(json.dumps(item).encode()) for item in recalled[1:]), RECALL_BYTES)


    def test_a_woken_turn_cannot_cancel_the_schedule_that_woke_it(self):
        from .schedule_store import ScheduleRefused
        self.propose({'due': 60, 'every': 3600, 'prompt': 'review'})
        schedule = self.store.list(self.owner, self.conversation)[0]['id']
        woken = str(uuid4())
        self.store.fired(schedule, woken, now=self.now + 60)
        with self.assertRaisesRegex(ScheduleRefused, 'cannot cancel itself'):
            self.store.cancel(self.owner, self.conversation, schedule, running_message=woken)
        self.assertEqual(self.store.list(self.owner, self.conversation)[0]['id'], schedule)
        # Another turn, or the page, still cancels it.
        self.store.cancel(self.owner, self.conversation, schedule, running_message=str(uuid4()))
        self.assertEqual(self.store.list(self.owner, self.conversation), [])

    def test_due_fires_once_or_re_arms_and_never_bursts(self):
        once = self.propose({'due': 600, 'prompt': 'once'})
        repeat = self.propose({'due': 600, 'prompt': 'again', 'every': 3600, 'until': 5 * 3600})
        self.assertEqual(self.store.due(self.now + 599), [])
        due = self.store.due(self.now + 600)
        self.assertEqual({row['id'] for row in due}, {once['id'], repeat['id']})
        self.store.fired(once['id'], 'message-1', now=self.now + 600)
        with self.assertRaises(ProviderDenied):
            self.store.fired(once['id'], 'message-1', now=self.now + 600)  # not pending any more
        self.assertEqual(self.store.list(self.owner, self.conversation)[0]['prompt'], 'again')
        # The repeat was missed for three periods; it re-arms once, ahead of now.
        self.store.fired(repeat['id'], 'message-2', now=self.now + 600 + 3 * 3600 + 5)
        row = self.inspect('SELECT * FROM schedules WHERE id=?', (repeat['id'],)).fetchone()
        self.assertEqual((row['state'], row['fired_count']), ('pending', 1))
        self.assertEqual(row['due'], self.now + 600 + 4 * 3600)
        # Past its end it retires instead of re-arming.
        self.store.fired(repeat['id'], 'message-3', now=row['due'])
        row = self.inspect('SELECT * FROM schedules WHERE id=?', (repeat['id'],)).fetchone()
        self.assertEqual((row['state'], row['fired_count'], row['fired_message']), ('fired', 2, 'message-3'))
        self.assertGreater(LATE_SECONDS, 0)
        self.store.expire(once['id'], 'missed')  # a fired one is left alone
        self.assertEqual(self.inspect('SELECT state FROM schedules WHERE id=?', (once['id'],)).fetchone()[0], 'fired')


@current
class SchedulePauseTests(_ScheduleStoreFixture, unittest.TestCase):
    """ADR 0042, 2026-10-12: the owner pauses and resumes a repeating routine."""


    def test_resuming_past_its_end_ends_it(self):
        view = self.propose({'due': 600, 'every': 3600, 'prompt': 'hourly check', 'until': rfc3339(self.now + 7200)})
        self.store.pause(self.owner, self.conversation, view['id'], True, now=self.now)
        ended = self.store.pause(self.owner, self.conversation, view['id'], False, now=self.now + 9000)
        self.assertEqual(ended['state'], 'expired')
        self.assertNotIn('paused', ended)
        self.assertEqual(self.store.list(self.owner, self.conversation), [])
        self.assertEqual(self.store.recall(self.owner, self.conversation, now=self.now + 9000)[0]['reason'],
                         'ended-while-paused')


    def test_only_the_owners_pending_repeating_routine_in_its_conversation_pauses(self):
        repeating = self.propose({'due': 600, 'every': 3600, 'prompt': 'hourly check'})
        once = self.propose({'due': 600, 'prompt': 'once'})
        with self.assertRaisesRegex(ProviderDenied, 'cannot be paused'):
            self.store.pause(self.owner, self.conversation, once['id'], True)
        stranger = {**self.owner, 'subject': str(uuid4())}
        for owner, conversation, identifier in ((stranger, self.conversation, repeating['id']),
                                                (self.owner, str(uuid4()), repeating['id']),
                                                (self.owner, self.conversation, str(uuid4()))):
            with self.subTest(owner=owner, conversation=conversation), self.assertRaisesRegex(ProviderDenied, 'not found'):
                self.store.pause(owner, conversation, identifier, True)
        with self.assertRaises(ProviderDenied):
            self.store.pause(self.owner, self.conversation, repeating['id'], 'yes')
        self.store.cancel(self.owner, self.conversation, repeating['id'])
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.pause(self.owner, self.conversation, repeating['id'], True)


class ScheduleToolTests(unittest.TestCase):
    def test_table_is_reviewed_automation_called_by_the_guest(self):
        calls = []
        def content(grant, action, **values):
            calls.append((grant['run'], action, values))
            return {'id': 'schedule-1', 'state': 'pending'} if action != 'schedule.list' else []
        table = schedule_host_tools(ScheduleToolExecutor(content))
        self.assertEqual(set(table), set(DECLARATIONS))
        table_room = table['schedule.propose']['declaration']['function']['parameters']['properties']['room']
        for entry in table.values():
            self.assertEqual((entry['action_class'], entry['execution']), ('automation', 'guest-called'))
            self.assertFalse(entry['declaration']['function']['parameters']['additionalProperties'])
        grant = {'run': str(uuid4())}
        result = table['schedule.propose']['execute'](grant, {}, {
            'name': 'schedule.propose', 'id': str(uuid4()),
            'arguments': {'due': '600', 'prompt': 'summarise', 'every_seconds': 3600}})
        self.assertEqual(json.loads(result)['id'], 'schedule-1')
        self.assertEqual(calls[-1], (grant['run'], 'schedule.propose',
                                     {'spec': {'due': 600, 'prompt': 'summarise', 'every': 3600}}))
        table['schedule.propose']['execute'](grant, {}, {'name': 'schedule.propose', 'id': str(uuid4()),
                                                          'arguments': {'due': '2027-01-01T08:00:00Z', 'prompt': 'p'}})
        self.assertEqual(calls[-1][2], {'spec': {'due': '2027-01-01T08:00:00Z', 'prompt': 'p'}})
        calendar = {'weekdays': [0, 1, 2, 3, 4], 'start_local': '09:00',
                    'end_local': '17:00', 'timezone': 'America/New_York'}
        table['schedule.propose']['execute'](grant, {}, {'name': 'schedule.propose', 'id': str(uuid4()),
                                                          'arguments': {'calendar': calendar, 'prompt': 'report',
                                                                        'every_seconds': 3600}})
        self.assertEqual(calls[-1][2], {'spec': {'calendar': calendar, 'prompt': 'report', 'every': 3600}})
        table['schedule.list']['execute'](grant, {}, {'name': 'schedule.list', 'id': str(uuid4()), 'arguments': {}})
        table['schedule.cancel']['execute'](grant, {}, {'name': 'schedule.cancel', 'id': str(uuid4()), 'arguments': {'id': 'schedule-1'}})
        self.assertEqual([call[1] for call in calls[-2:]], ['schedule.list', 'schedule.cancel'])
        # A missing or foreign argument runs nothing and the model reads the
        # names (iteration 515); a non-object is still denied.
        before = len(calls)
        for arguments, missing, foreign in (({'due': '600'}, ['prompt'], []),
                                            ({'due': '600', 'prompt': 'p', 'owner': 'x'}, [], ['owner'])):
            with self.subTest(arguments=arguments):
                result = json.loads(table['schedule.propose']['execute'](grant, {}, {
                    'name': 'schedule.propose', 'id': str(uuid4()), 'arguments': arguments}))
                self.assertEqual((result['refused'], result['missing'], result['not_taken']),
                                 ('invalid-arguments', missing, foreign))
                self.assertIn('calendar', result['accepted'])
                self.assertEqual(len(calls), before)
        with self.assertRaises(ProviderDenied):
            table['schedule.propose']['execute'](grant, {}, {'name': 'schedule.propose', 'id': str(uuid4()),
                                                              'arguments': 'not a dict'})
        for arguments in ({'due': '600', 'calendar': calendar, 'prompt': 'p', 'every_seconds': 3600},
                          {'prompt': 'p'}):
            with self.subTest(arguments=arguments):
                result = table['schedule.propose']['execute'](grant, {}, {
                    'name': 'schedule.propose', 'id': str(uuid4()), 'arguments': arguments})
                self.assertEqual(json.loads(result), {'refused': 'Specify exactly one of due or calendar for a schedule, '
                                                                 'or every_seconds alone for a plain repeat.'})
                self.assertEqual(len(calls), before)
        # ADR 0133, 2026-10-11: every_seconds alone is a plain repeat; the host's spec check starts it one interval out.
        table['schedule.propose']['execute'](grant, {}, {'name': 'schedule.propose', 'id': str(uuid4()),
                                                          'arguments': {'prompt': 'p', 'every_seconds': 3600}})
        self.assertEqual(calls[-1][2], {'spec': {'prompt': 'p', 'every': 3600}})
        # The model may suggest a name; the host checks it at the store.
        table['schedule.propose']['execute'](grant, {}, {'name': 'schedule.propose', 'id': str(uuid4()),
                                                          'arguments': {'prompt': 'p', 'every_seconds': 3600,
                                                                        'name': 'Hourly check'}})
        self.assertEqual(calls[-1][2], {'spec': {'prompt': 'p', 'every': 3600, 'name': 'Hourly check'}})
        self.assertIn('name', DECLARATIONS['schedule.propose']['properties'])
        self.assertNotIn('name', DECLARATIONS['schedule.propose']['required'])
        with self.assertRaises(ProviderDenied):
            ScheduleToolExecutor(None)
        # ADR 0230 slice 8: a private turn's one tool takes Hermes's name and a narrowed schema, and
        # runs on the same run-bound content effects; the owner's actions are refused before any effect.
        from .schedule_tools import CronjobToolExecutor, cronjob_host_tools
        table = {**table, **cronjob_host_tools(CronjobToolExecutor(content))}
        self.assertEqual(set(table) - set(DECLARATIONS), {'cronjob_manage'})
        entry = table['cronjob_manage']
        self.assertEqual((entry['action_class'], entry['execution']), ('automation', 'guest-called'))
        parameters = entry['declaration']['function']['parameters']
        self.assertEqual((parameters['required'], parameters['properties']['action']['enum']),
                         (['action'], ['create', 'list', 'update', 'remove']))
        self.assertEqual(set(parameters['properties']), {'action', 'job_id', 'prompt', 'schedule', 'name', 'timezone',
                                                         'until', 'room', 'preload_tools', 'check', 'check_max_hours'})
        # The room descriptions take the edition's words for a chat space (workspaces.model_wording).
        from .model_wording import wording
        for room in (parameters['properties']['room'], table_room):
            self.assertIn(f'posted there. A room is not {wording("chat_space")}. The user approves', room['description'])

        def cron(**arguments):
            return json.loads(entry['execute'](grant, {}, {'name': 'cronjob_manage', 'arguments': arguments}))
        for schedule, spec in (
                ('30m', {'every': 1800}), ('every 2h', {'every': 7200}), ('in 30m', {'due': 1800}),
                ('2027-01-01T08:00:00Z', {'due': '2027-01-01T08:00:00Z'}),
                ('weekdays at 9am', {'calendar': {'weekdays': [0, 1, 2, 3, 4], 'start_local': '09:00',
                                                  'end_local': '09:00'}}),
                ('every sunday 6:30pm', {'calendar': {'weekdays': [6], 'start_local': '18:30', 'end_local': '18:30'}}),
                # "every hour 9 to 5 on weekdays" is one routine.
                ('0 9-17 * * 1-5', {'calendar': {'weekdays': [0, 1, 2, 3, 4], 'start_local': '09:00',
                                                 'end_local': '17:00'}, 'every': 3600}),
                ('*/15 9-17 * * 1-5', {'calendar': {'weekdays': [0, 1, 2, 3, 4], 'start_local': '09:00',
                                                    'end_local': '17:45'}, 'every': 900}),
                ('0 */6 * * 0', {'calendar': {'weekdays': [6], 'start_local': '00:00', 'end_local': '18:00'},
                                 'every': 21600}),
                # Live run, 2026-11-25: "every 2 hours on weekdays from 7 AM to 6 PM" is one routine.
                ('0 7-18/2 * * 1-5', {'calendar': {'weekdays': [0, 1, 2, 3, 4], 'start_local': '07:00',
                                                   'end_local': '17:00'}, 'every': 7200})):
            with self.subTest(schedule=schedule):
                result = cron(action='create', schedule=schedule, prompt='p')
                self.assertEqual((result['success'], result['job_id']), (True, 'schedule-1'))
                self.assertEqual(calls[-1], (grant['run'], 'schedule.propose', {'spec': {**spec, 'prompt': 'p'}}))
        cron(action='create', schedule='every monday 9am', prompt='p', timezone='Asia/Kathmandu', name='Weekly',
             room='TEST', until='2027-06-01T00:00:00Z', preload_tools=['terminal'])
        self.assertEqual(calls[-1][2]['spec'], {
            'calendar': {'weekdays': [0], 'start_local': '09:00', 'end_local': '09:00', 'timezone': 'Asia/Kathmandu'},
            'prompt': 'p', 'name': 'Weekly', 'room': 'TEST', 'until': '2027-06-01T00:00:00Z',
            'preload_tools': ['terminal']})
        self.assertEqual(cron(action='list'), {'success': True, 'count': 0, 'jobs': []})
        self.assertEqual(cron(action='remove', job_id='schedule-1'),
                         {'success': True, 'removed_job': {'job_id': 'schedule-1'}})
        self.assertEqual(calls[-2:], [(grant['run'], 'schedule.list', {}),
                                      (grant['run'], 'schedule.cancel', {'schedule': 'schedule-1'})])
        # ADR 0042, amendment of 2026-12-28: the agent sets and removes the check, and changes nothing else.
        cron(action='create', schedule='30m', prompt='p', check='new-messages', check_max_hours='48')
        self.assertEqual(calls[-1][2]['spec'], {'every': 1800, 'prompt': 'p',
                                                'check': {'kind': 'new-messages', 'max_seconds': 48 * 3600}})
        self.assertEqual(cron(action='update', job_id='schedule-1', check='new-messages')['updated_job']['job_id'], 'schedule-1')
        cron(action='update', job_id='schedule-1', check='none')
        self.assertEqual(calls[-2:], [
            (grant['run'], 'schedule.check', {'schedule': 'schedule-1', 'check': {'kind': 'new-messages'}}),
            (grant['run'], 'schedule.check', {'schedule': 'schedule-1', 'check': None})])
        table['schedule.propose']['execute'](grant, {}, {'name': 'schedule.propose', 'id': str(uuid4()), 'arguments': {
            'every_seconds': 3600, 'prompt': 'p', 'check': 'new-messages', 'check_max_hours': 24}})
        self.assertEqual(calls[-1][2]['spec'], {'every': 3600, 'prompt': 'p',
                                                'check': {'kind': 'new-messages', 'max_seconds': 86400}})
        before = len(calls)
        for arguments, error in (
                ({'action': 'update', 'job_id': 'schedule-1', 'prompt': 'q', 'check': 'none'}, 'Only the user can'),
                ({'action': 'update', 'job_id': 'schedule-1'}, 'invalid-arguments'),
                ({'action': 'create', 'schedule': '30m', 'prompt': 'p', 'check_max_hours': 24}, 'only with check'),
                ({'action': 'create', 'schedule': '30m', 'prompt': 'p', 'check': 'new-messages', 'check_max_hours': 1.5},
                 'whole number of hours'),
                ({'action': 'pause', 'job_id': 'schedule-1'}, 'Only the user can pause, resume or edit'),
                ({'action': 'run', 'job_id': 'schedule-1'}, 'Only the user can pause, resume or edit'),
                ({'action': 'create', 'schedule': 'every 2h', 'prompt': 'p', 'deliver': 'origin'}, 'invalid-arguments'),
                ({'action': 'create', 'prompt': 'p'}, 'invalid-arguments'),
                ({'action': 'remove'}, 'invalid-arguments'),
                ({'action': 'create', 'schedule': '0 9 1 * *', 'prompt': 'p'}, 'day of the month'),
                ({'action': 'create', 'schedule': '*/7 9-17 * * *', 'prompt': 'p'}, 'not supported'),
                ({'action': 'create', 'schedule': 'tomorrow', 'prompt': 'p'}, 'not supported'),
                ({'action': 'create', 'schedule': 'in 2h', 'prompt': 'p', 'timezone': 'UTC'}, 'only with a day')):
            with self.subTest(arguments=arguments):
                result = cron(**arguments)
                self.assertFalse(result['success'])
                self.assertIn(error, result['error'])
        self.assertEqual(len(calls), before)
        self.assertEqual(cron(action='create', schedule='in 2h', prompt='p', deliver='origin')['not_taken'], ['deliver'])
        # Live run, 2026-11-25: eight routines with long prompts list with shortened prompts, not a refused turn.
        long = [{'id': f'schedule-{n}', 'prompt': 'p' * 2000, 'calendar': {'weekdays': [0]}} for n in range(8)]
        listing = CronjobToolExecutor(lambda grant, action, **values: long)
        listed = json.loads(listing.execute(grant, {}, {'name': 'cronjob_manage', 'arguments': {'action': 'list'}}))
        self.assertEqual((listed['count'], listed['jobs'][7], listed['note']),
                         (8, {'job_id': 'schedule-7', 'prompt': 'p' * 200, 'calendar': {'weekdays': [0]}},
                          'Each prompt is shortened to its first 200 characters.'))
        # A host refusal reaches the model in Hermes's error shape.
        refusing = CronjobToolExecutor(lambda grant, action, **values: {'refused': 'Too many pending schedules.'})
        self.assertEqual(json.loads(refusing.execute(grant, {}, {'name': 'cronjob_manage', 'arguments': {
            'action': 'create', 'schedule': '1h', 'prompt': 'p'}})), {'success': False, 'error': 'Too many pending schedules.'})
        with self.assertRaises(ProviderDenied):
            entry['execute'](grant, {}, {'name': 'schedule.propose', 'arguments': {}})


@current
class ScheduleStoreZoneTests(_ScheduleStoreFixture, unittest.TestCase):
    """ADR 0071: a schedule keeps the zone it was proposed in and re-arms in it."""

    def test_the_zone_is_stored_shown_and_used_to_re_arm_a_daily_repeat(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        ny = ZoneInfo('America/New_York')
        self.now = datetime(2027, 3, 12, 8, tzinfo=ny).timestamp()
        view = self.store.propose(self.owner, self.conversation, session_digest='a' * 64, permission_revision=0,
                                  run=self.run, spec={'due': '2027-03-13T09:00:00', 'prompt': 'stand-up', 'every': 86400},
                                  now=self.now, timezone='America/New_York')
        self.assertEqual(view['timezone'], 'America/New_York')
        self.assertEqual(view['due'], '2027-03-13T14:00:00Z')  # 09:00 EST
        first = datetime(2027, 3, 13, 9, tzinfo=ny).timestamp()
        self.store.fired(view['id'], 'm1', now=first + 1)
        row = self.inspect('SELECT * FROM schedules WHERE id=?', (view['id'],)).fetchone()
        self.assertEqual(datetime.fromtimestamp(row['due'], ny).strftime('%Y-%m-%d %H:%M'), '2027-03-14 09:00')  # EDT now
        self.assertEqual(self.store.list(self.owner, self.conversation)[0]['due'], '2027-03-14T13:00:00Z')

    def test_an_unknown_zone_is_stored_as_none_and_naive_times_stay_utc(self):
        view = self.store.propose(self.owner, self.conversation, session_digest='a' * 64, permission_revision=0,
                                  run=self.run, spec={'due': 600, 'prompt': 'x'}, now=self.now, timezone='Nowhere/Nope')
        self.assertIsNone(view['timezone'])

@current
class CalendarScheduleTests(_ScheduleStoreFixture, unittest.TestCase):


    def test_skipped_civil_date_does_not_end_a_weekly_rule(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        apia = ZoneInfo('Pacific/Apia')
        self.now = datetime(2011, 12, 23, 17, tzinfo=apia).timestamp()
        rule = {'weekdays': [4], 'start_local': '09:00', 'end_local': '17:00',
                'timezone': 'Pacific/Apia'}
        view = self.propose({'prompt': 'x', 'every': 3600, 'calendar': rule})
        self.assertEqual(view['due'], '2012-01-05T19:00:00Z')
        self.store.fired(view['id'], str(uuid4()),
                         now=datetime(2012, 1, 6, 9, tzinfo=apia).timestamp())
        self.assertEqual(self.store.list(self.owner, self.conversation)[0]['due'],
                         '2012-01-05T20:00:00Z')

    def test_weekday_business_hours_rearm_across_weekend_and_spring_forward(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        eastern = ZoneInfo('America/New_York')
        self.now = datetime(2027, 3, 12, 16, 30, tzinfo=eastern).timestamp()  # Friday before DST Sunday.
        rule = {'weekdays': [0, 1, 2, 3, 4], 'start_local': '09:00',
                'end_local': '17:00', 'timezone': 'America/New_York'}
        view = self.propose({'prompt': 'Regenerate the finance report', 'every': 3600, 'calendar': rule})
        self.assertEqual(view['due'], rfc3339(datetime(2027, 3, 12, 17, tzinfo=eastern).timestamp()))
        self.assertEqual(view['calendar'], rule)
        self.assertEqual(view['when'], 'Mon, Tue, Wed, Thu, Fri at 09:00 to 17:00 America/New_York; first run Fri 2027-03-12 17:00')
        self.assertIsNone(view['until'])
        self.store.fired(view['id'], str(uuid4()), now=datetime(2027, 3, 12, 17, tzinfo=eastern).timestamp())
        next_slot = self.store.list(self.owner, self.conversation)[0]
        self.assertEqual(next_slot['due'], rfc3339(datetime(2027, 3, 15, 9, tzinfo=eastern).timestamp()))
        self.store.fired(view['id'], str(uuid4()), now=datetime(2027, 3, 15, 9, 5, tzinfo=eastern).timestamp())
        self.assertEqual(self.store.list(self.owner, self.conversation)[0]['due'],
                         rfc3339(datetime(2027, 3, 15, 10, tzinfo=eastern).timestamp()))
        self.assertEqual(len(self.store.list(self.owner, self.conversation)), 1)


    def test_invalid_calendar_forms_and_long_recurring_end(self):
        from .schedule_store import ScheduleRefused
        rule = {'weekdays': [0, 1, 2, 3, 4], 'start_local': '09:00',
                'end_local': '17:00', 'timezone': 'America/New_York'}
        for changed in ({'weekdays': [True]}, {'weekdays': [1, 1]}, {'start_local': '25:00'},
                        {'end_local': '08:00'}, {'timezone': 'Mars/Olympus_Mons'}, {'extra': 'x'}):
            with self.subTest(changed=changed), self.assertRaises(ScheduleRefused):
                self.propose({'prompt': 'x', 'every': 3600, 'calendar': {**rule, **changed}})
        with self.assertRaisesRegex(ScheduleRefused, 'interval'):
            self.propose({'prompt': 'x', 'every': 3599, 'calendar': rule})
        with self.assertRaisesRegex(ScheduleRefused, 'interval'):
            self.propose({'prompt': 'x', 'every': None, 'calendar': rule})
        with self.assertRaisesRegex(ProviderDenied, 'proposal'):
            self.propose({'due': 600, 'prompt': 'x', 'every': 3600, 'calendar': rule})
        self.propose({'prompt': 'x', 'every': 3600, 'calendar': rule,
                      'until': rfc3339(self.now + 180 * 86400)})
        with self.assertRaisesRegex(ScheduleRefused, 'out of bounds'):
            self.propose({'prompt': 'x', 'every': 3600, 'calendar': rule,
                          'until': rfc3339(self.now + UNTIL_HORIZON_SECONDS + 60)})


@current
class ScheduleRetentionTests(_ScheduleStoreFixture, unittest.TestCase):
    """ADR 0094 amendment 2026-10-10: ended routines expire; pending ones keep their prompt."""

    def ended(self, state, at):
        self.inspect('UPDATE schedules SET ended_at=? WHERE id=?', (at, state['id']))

    def test_cancel_expire_and_a_last_wake_record_when_the_routine_ended(self):
        canceled = self.propose({'due': 600, 'prompt': 'one'})
        self.store.cancel(self.owner, self.conversation, canceled['id'])
        once = self.propose({'due': 600, 'prompt': 'two'})
        message = str(uuid4())
        self.store.fired(once['id'], message, now=self.now + 700)
        expired = self.propose({'due': 600, 'prompt': 'three'})
        self.store.expire(expired['id'], 'late')
        ended = {row['id']: row['ended_at'] for row in self.inspect('SELECT id, ended_at FROM schedules')}
        self.assertIsNotNone(ended[canceled['id']])
        self.assertEqual(ended[once['id']], self.now + 700)
        self.assertIsNotNone(ended[expired['id']])
        # A routine from before ended_at existed counts from its last wake.
        old = self.propose({'due': 600, 'prompt': 'legacy'})
        self.store.cancel(self.owner, self.conversation, old['id'])
        self.inspect('UPDATE schedules SET ended_at=NULL, fired_at=50.0 WHERE id=?', (old['id'],))
        self.assertEqual([row[2] for row in self.store.expired_schedules_page(self.owner['tenant'], 60.0)], [old['id']])

    def test_only_ended_routines_before_the_cutoff_are_listed_and_deleted_with_their_links(self):
        old = self.propose({'due': 600, 'prompt': 'old private text'})
        self.store.fired(old['id'], str(uuid4()), now=self.now + 700)
        recent = self.propose({'due': 600, 'prompt': 'recent'})
        self.store.cancel(self.owner, self.conversation, recent['id'])
        pending = self.propose({'due': 600, 'prompt': 'standing'})
        self.ended(old, 100.0)
        self.ended(recent, 300.0)
        cutoff = 200.0
        rows = self.store.expired_schedules_page(self.owner['tenant'], cutoff)
        self.assertEqual(rows, [(self.owner['subject'], self.conversation, old['id'], 100.0)])
        self.assertEqual(self.store.expired_schedules_page(str(uuid4()), cutoff), [])
        for refused in (recent['id'], pending['id']):
            with self.assertRaises(ProviderDenied):
                self.store.expire_schedule(self.owner['tenant'], refused, cutoff)
        self.store.expire_schedule(self.owner['tenant'], old['id'], cutoff)
        stored = lambda schedule: self.inspect('SELECT COUNT(*) FROM schedules WHERE id=?', (schedule,)).fetchone()[0]
        self.assertEqual((stored(old['id']), stored(pending['id'])), (0, 1))
        self.assertEqual(self.inspect('SELECT COUNT(*) FROM schedule_turns').fetchone()[0], 0)
        # A deleted member's schedules go, a pending one too, and no other member's.
        self.assertEqual(self.store.erase_member(self.owner['tenant'], str(uuid4())), 0)
        self.assertEqual(stored(pending['id']), 1)
        self.assertEqual(self.store.erase_member(self.owner['tenant'], self.owner['subject']), 2)
        self.assertEqual(stored(pending['id']), 0)

    def test_pending_link_mutations_preserve_the_prompt_and_recent_turns(self):
        routine = self.propose({'due': 600, 'prompt': 'hourly', 'every': 3600})
        old, recent = str(uuid4()), str(uuid4())
        self.store.fired(routine['id'], old, now=100.0)
        self.inspect('UPDATE schedules SET state=?, due=? WHERE id=?', ('pending', self.now + 600, routine['id']))
        self.store.fired(routine['id'], recent, now=300.0)
        self.inspect('UPDATE schedules SET fired_at=150.0 WHERE id=?', (routine['id'],))
        tenant = self.owner['tenant']
        rows = self.store.expired_schedule_links_page(tenant, 200.0)
        self.assertEqual([row[2] for row in rows], [old])
        self.store.forget_schedule_link(tenant, self.owner['subject'], self.conversation, old, 200.0)
        self.store.forget_schedule_link(tenant, self.owner['subject'], self.conversation, recent, 200.0, fired=True)
        kept = self.inspect('SELECT message FROM schedule_turns').fetchall()
        self.assertEqual([row[0] for row in kept], [recent])
        row = self.inspect('SELECT prompt, state, fired_message FROM schedules WHERE id=?',
                                    (routine['id'],)).fetchone()
        self.assertEqual((row['prompt'], row['state'], row['fired_message']), ('hourly', 'pending', None))

    def test_an_ended_routines_old_links_are_forgotten_before_the_routine_is(self):
        # An ended routine is kept until its end passes the cutoff,
        # but its links to older turns go with the turns.
        routine = self.propose({'due': 600, 'prompt': 'hourly', 'every': 3600})
        old = str(uuid4())
        self.store.fired(routine['id'], old, now=100.0)
        self.store.cancel(self.owner, self.conversation, routine['id'])
        self.ended(routine, 300.0)
        tenant, subject = self.owner['tenant'], self.owner['subject']
        self.assertEqual(self.store.expired_schedules_page(tenant, 200.0), [])
        self.assertEqual([row[2] for row in self.store.expired_schedule_links_page(tenant, 200.0)], [old])
        self.assertEqual([row[2] for row in self.store.expired_schedule_links_page(tenant, 200.0, fired=True)], [old])
        self.store.forget_schedule_link(tenant, subject, self.conversation, old, 200.0)
        self.store.forget_schedule_link(tenant, subject, self.conversation, old, 200.0, fired=True)
        self.assertEqual(self.store.expired_schedule_links_page(tenant, 200.0), [])
        self.assertEqual(self.store.expired_schedule_links_page(tenant, 200.0, fired=True), [])
        self.assertEqual(self.inspect('SELECT COUNT(*) FROM schedules WHERE id=?', (routine['id'],)).fetchone()[0], 1)


@current
class ScheduleEditTests(_ScheduleStoreFixture, unittest.TestCase):
    """The owner edits a pending routine in place."""

    def edit(self, view, spec, timezone='UTC', revision=None, now=None):
        return self.store.edit(self.owner, self.conversation, view['id'],
                               view['revision'] if revision is None else revision, spec, timezone,
                               now=self.now if now is None else now)

    def test_an_edit_keeps_the_identity_and_history_and_counts_a_revision(self):
        view = self.propose({'due': 600, 'every': 3600, 'prompt': 'hourly check'})
        self.assertEqual(view['revision'], 0)
        message = str(uuid4())
        self.store.fired(view['id'], message, now=self.now + 600)
        result = self.edit(view, {'prompt': 'Check the queue and the inbox', 'every': 7200},
                           now=self.now + 700)
        self.assertTrue(result['saved'])
        routine = result['routine']
        self.assertEqual((routine['id'], routine['prompt'], routine['every_seconds'], routine['revision']),
                         (view['id'], 'Check the queue and the inbox', 7200.0, 1))
        self.assertEqual(routine['due'], rfc3339(self.now + 700 + 7200))
        self.assertEqual(routine['fired_count'], 1)
        self.assertNotIn('continuations', routine)  # ADR 0131, amendment: no limits to show
        self.assertEqual(self.store.chain(message)['schedule']['id'], view['id'])
        self.assertEqual(self.store.list(self.owner, self.conversation), [routine])
        # An edit from an older revision is a conflict that changes nothing.
        self.assertEqual(self.edit(view, {'prompt': 'second edit from an old form', 'every': 600}),
                         {'saved': False, 'conflict': True, 'routine': routine})
        self.assertEqual(self.store.list(self.owner, self.conversation), [routine])
        # ADR 0042, amendment of 2026-12-28: the default span of a check is longer than the interval. An edit that does
        # not name the check keeps it, with a span that fits. Null removes it, and a one-time routine has none.
        for check, every, span in (({'kind': 'new-messages'}, 3600, 86400), (..., 7200, 86400),
                                   (..., 7 * 86400, 30 * 86400), ({'kind': 'new-messages'}, 86400, 7 * 86400),
                                   (None, 3600, None), ({'kind': 'new-messages'}, 3600, 86400), (..., None, None)):
            spec = {'prompt': 'Check the queue', **({'due': 600} if every is None else {'every': every}),
                    **({} if check is ... else {'check': check})}
            with self.subTest(check=check, every=every):
                previewed = self.store.preview(self.owner, self.conversation, view['id'], spec, 'UTC', now=self.now)
                routine = self.edit(routine, spec)['routine']
                self.assertEqual(routine.get('check'),
                                 None if span is None else {'kind': 'new-messages', 'max_seconds': span})
                self.assertEqual(previewed.get('check'), routine.get('check'))

    def test_bounds_refuse_with_the_field_at_fault(self):
        from .schedule_store import ScheduleRefused
        view = self.propose({'due': 600, 'every': 3600, 'prompt': 'hourly check'})
        rule = {'weekdays': [0], 'start_local': '09:00', 'end_local': '09:00', 'timezone': 'UTC'}
        cases = (({'prompt': ' ', 'every': 3600}, 'UTC', 'prompt'),
                 ({'prompt': 'x', 'every': 60}, 'UTC', 'every'),
                 ({'prompt': 'x', 'due': 30}, 'UTC', 'due'),
                 ({'prompt': 'x', 'due': HORIZON_SECONDS + 1}, 'UTC', 'due'),
                 ({'prompt': 'x', 'every': 3600, 'until': rfc3339(self.now + 600)}, 'UTC', 'until'),
                 ({'prompt': 'x', 'calendar': {**rule, 'start_local': '9am'}}, 'UTC', 'calendar'),
                 ({'prompt': 'x', 'every': 3600}, 'Mars/Olympus', 'timezone'),
                 ({'prompt': 'a daily report', 'due': 600}, 'UTC', 'every'),
                 *(({'prompt': 'x', 'every': 3600, 'check': check}, 'UTC', 'check') for check in (
                     'new-messages', {'kind': 'new-mail'}, {'kind': 'new-messages', 'seen': 7},
                     {'kind': 'new-messages', 'max_seconds': 3600}, {'kind': 'new-messages', 'max_seconds': 30 * 86400 + 1},
                     {'kind': 'new-messages', 'max_seconds': True})))
        for spec, zone_id, field in cases:
            with self.subTest(spec=spec, zone=zone_id), self.assertRaises(ScheduleRefused) as caught:
                self.edit(view, spec, zone_id)
            self.assertEqual(caught.exception.field, field)
        self.assertEqual(self.store.list(self.owner, self.conversation)[0]['revision'], 0)

    def test_the_page_cannot_set_other_fields_or_edit_another_owners_routine(self):
        view = self.propose({'due': 600, 'every': 3600, 'prompt': 'hourly check'})
        for spec in ({'prompt': 'x', 'every': 3600, 'preload_tools': ['connector.gmail']},
                     {'prompt': 'x', 'every': 3600, 'continuations': 3}, ['prompt']):
            with self.subTest(spec=spec), self.assertRaisesRegex(ProviderDenied, 'Invalid schedule edit'):
                self.edit(view, spec)
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.edit({**self.owner, 'subject': str(uuid4())}, self.conversation, view['id'], 0,
                            {'prompt': 'x', 'every': 3600}, 'UTC', now=self.now)
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.edit(self.owner, str(uuid4()), view['id'], 0, {'prompt': 'x', 'every': 3600}, 'UTC',
                            now=self.now)
        self.store.cancel(self.owner, self.conversation, view['id'])
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.edit(view, {'prompt': 'x', 'every': 3600})

    def test_a_zone_change_reads_the_new_local_time_and_keeps_it_across_daylight_saving(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        eastern, london = ZoneInfo('America/New_York'), ZoneInfo('Europe/London')
        self.now = datetime(2027, 3, 10, 12, tzinfo=eastern).timestamp()
        view = self.propose({'due': '2027-03-11T09:00:00', 'every': 86400, 'prompt': 'morning note'},
                            timezone='America/New_York')
        edited = self.edit(view, {'due': '2027-03-11T09:00:00', 'every': 86400, 'prompt': 'morning note'},
                           'Europe/London')['routine']
        self.assertEqual((edited['timezone'], edited['due']),
                         ('Europe/London', rfc3339(datetime(2027, 3, 11, 9, tzinfo=london).timestamp())))
        # London moves its clocks on 28 March; the routine stays at 09:00 local.
        self.store.fired(view['id'], str(uuid4()), now=datetime(2027, 3, 27, 9, tzinfo=london).timestamp())
        self.assertEqual(self.store.list(self.owner, self.conversation)[0]['due'],
                         rfc3339(datetime(2027, 3, 28, 9, tzinfo=london).timestamp()))

    def test_a_calendar_rule_names_its_own_zone(self):
        view = self.propose({'due': 600, 'prompt': 'once'})
        rule = {'weekdays': [0, 1, 2, 3, 4], 'start_local': '09:00', 'end_local': '09:00',
                'timezone': 'Asia/Tokyo'}
        edited = self.edit(view, {'prompt': 'weekday note', 'calendar': rule}, 'UTC')['routine']
        self.assertEqual((edited['timezone'], edited['calendar'], edited['every_seconds']),
                         ('Asia/Tokyo', rule, 86400.0))
        self.assertEqual(edited['due'], rfc3339(next_calendar_due(self.now + EARLIEST_SECONDS - 0.000001,
                                                                  rule, 86400)))

    def test_a_paused_routine_stays_paused_and_must_keep_repeating(self):
        from .schedule_store import ScheduleRefused
        view = self.propose({'due': 600, 'every': 3600, 'prompt': 'hourly check'})
        self.store.pause(self.owner, self.conversation, view['id'], True, now=self.now)
        edited = self.edit(view, {'prompt': 'two-hourly check', 'every': 7200})['routine']
        self.assertEqual(edited['paused'], rfc3339(self.now))
        self.assertEqual(self.store.due(self.now + 10 * 3600), [])
        with self.assertRaises(ScheduleRefused) as caught:
            self.edit(edited, {'prompt': 'once', 'due': 600})
        self.assertEqual(caught.exception.field, 'every')

    def test_a_preview_shows_the_next_run_and_records_nothing(self):
        view = self.propose({'due': 600, 'every': 3600, 'prompt': 'hourly check'})
        preview = self.store.preview(self.owner, self.conversation, view['id'],
                                     {'prompt': 'later', 'every': 3600, 'due': 7200}, 'UTC', now=self.now + 60)
        self.assertEqual((preview['prompt'], preview['due'], preview['revision']),
                         ('later', rfc3339(self.now + 60 + 7200), 0))
        self.assertEqual(self.store.list(self.owner, self.conversation), [view])

@current
class ScheduleNameTests(_ScheduleStoreFixture, unittest.TestCase):
    """A routine's optional name, a label the proposal suggests and the owner changes."""

    def edit(self, view, spec, revision=None):
        return self.store.edit(self.owner, self.conversation, view['id'],
                               view['revision'] if revision is None else revision, spec, 'UTC', now=self.now)

    def test_a_proposal_keeps_a_trimmed_name_and_one_without_a_name_has_none(self):
        named = self.propose({'due': 600, 'prompt': 'Summarise the inbox', 'name': '  Morning inbox  '})
        plain = self.propose({'due': 900, 'prompt': 'Check the queue'})
        blank = self.propose({'due': 1200, 'prompt': 'Check the build', 'name': '   '})
        self.assertEqual(named['name'], 'Morning inbox')
        self.assertNotIn('name', plain)
        self.assertNotIn('name', blank)
        self.assertEqual([item.get('name') for item in self.store.list(self.owner, self.conversation)],
                         ['Morning inbox', None, None])
        self.assertEqual(self.store.recall(self.owner, self.conversation)[0]['name'], 'Morning inbox')
        self.store.cancel(self.owner, self.conversation, named['id'])
        ended = [item for item in self.store.recall(self.owner, self.conversation) if item['id'] == named['id']]
        self.assertEqual(ended[0]['name'], 'Morning inbox')

    def test_an_invalid_name_is_refused_with_its_field_and_records_nothing(self):
        from .schedule_store import NAME_LIMIT, ScheduleRefused
        self.assertEqual(self.propose({'due': 600, 'prompt': 'p', 'name': 'é' * NAME_LIMIT})['name'], 'é' * NAME_LIMIT)
        for name in ('x' * (NAME_LIMIT + 1), 'two\nlines', 'tab\there', 'bell\x07', 'right\u202eto left',
                     'line\u2028separator', 42, ['a'], {'a': 1}):
            with self.subTest(name=name), self.assertRaises(ScheduleRefused) as caught:
                self.propose({'due': 600, 'prompt': 'p', 'name': name})
            self.assertEqual(caught.exception.field, 'name')
            self.assertNotIn('\n', caught.exception.member)
        self.assertEqual(len(self.store.list(self.owner, self.conversation)), 1)
        markup = '<img src=x onerror=alert(1)> **bold**'  # Markup is kept as text.
        self.assertEqual(self.propose({'due': 600, 'prompt': 'p', 'name': markup})['name'], markup)

    def test_the_owner_names_renames_and_clears_with_a_revision_and_the_conflict_check(self):
        from .schedule_store import ScheduleRefused
        view = self.propose({'due': 600, 'every': 3600, 'prompt': 'Check the queue'})
        named = self.edit(view, {'prompt': 'Check the queue', 'every': 3600, 'name': 'Queue check'})['routine']
        self.assertEqual((named['name'], named['revision']), ('Queue check', 1))
        # An edit without a name keeps it, so an older page cannot clear it by accident.
        kept = self.edit(named, {'prompt': 'Check the queue', 'every': 3600})['routine']
        self.assertEqual((kept['name'], kept['revision']), ('Queue check', 2))
        stale = self.edit(named, {'prompt': 'Check the queue', 'every': 3600, 'name': 'From an old form'})
        self.assertEqual(stale, {'saved': False, 'conflict': True, 'routine': kept})
        with self.assertRaises(ScheduleRefused) as caught:
            self.edit(kept, {'prompt': 'Check the queue', 'every': 3600, 'name': 'x' * 61})
        self.assertEqual(caught.exception.field, 'name')
        cleared = self.edit(kept, {'prompt': 'Check the queue', 'every': 3600, 'name': ''})['routine']
        self.assertNotIn('name', cleared)
        self.assertEqual(cleared['revision'], 3)
        preview = self.store.preview(self.owner, self.conversation, view['id'],
                                     {'prompt': 'Check the queue', 'every': 3600, 'name': 'Previewed'}, 'UTC',
                                     now=self.now)
        self.assertEqual((preview['name'], preview['revision']), ('Previewed', 3))
        self.assertNotIn('name', self.store.list(self.owner, self.conversation)[0])

    def test_a_host_message_names_the_routine_or_its_shortened_task(self):
        from .schedule_store import routine_label
        self.assertEqual(routine_label('Inbox', 'anything'), 'Inbox')
        self.assertEqual(routine_label(None, 'Check\n  the   queue'), 'Check the queue')
        self.assertEqual(routine_label(None, 'word ' * 40), ('word ' * 16).strip() + '…')
        self.assertEqual(routine_label('N' * 60, 'x', limit=40), 'N' * 39 + '…')  # A name is cut too


@current
class CurrentScheduleQualificationTests(_ScheduleStoreFixture, unittest.TestCase):
    def test_wrong_binding_refuses(self):
        for changes in (dict(database_identity=str(uuid4())), dict(store=str(uuid4())), dict(epoch=2)):
            with self.assertRaises(ProviderDenied):
                self.backend(**changes)

    def test_inactive_copy_keeps_revision_authority_and_retention_links(self):
        schedule = self.propose({'due': 600, 'every': 3600, 'prompt': 'First'})
        edited = self.store.edit(self.owner, self.conversation, schedule['id'], 0,
            {'due': 1200, 'every': 3600, 'prompt': 'Edited'}, 'UTC', now=self.now)['routine']
        self.store.bind(schedule['id'], 'b' * 64, self.conversation)
        message = str(uuid4())
        self.store.fired(schedule['id'], message, now=self.now + 1200)
        with self.inactive_copy() as connect:
            restored = ScheduleStore.from_records(self.backend(connect=connect))
            try:
                row = restored.list(self.owner, self.conversation)[0]
                self.assertEqual((row['prompt'], row['revision']), ('Edited', edited['revision']))
                self.assertEqual(restored.chain(message)['schedule']['id'], schedule['id'])
                standing = next(row for row in restored.standing(now=self.now + 1200) if row['id'] == schedule['id'])
                self.assertEqual((standing['authority_digest'], standing['proposer_session_digest']), ('b' * 64, 'a' * 64))
                self.assertEqual(restored.list(self.owner | {'tenant': str(uuid4())}, self.conversation), [])
                restored.cancel(self.owner, self.conversation, schedule['id'])
            finally:
                restored.close()
        self.assertEqual(len(self.store.list(self.owner, self.conversation)), 1)
        # The reset repair reads only routines outside their bot's active conversation.
        self.assertEqual([row['id'] for row in self.store.repairs()], [schedule['id']])
        self.inspect('INSERT INTO conversation_namespaces(tenant) VALUES (?) ON CONFLICT DO NOTHING',
                     (self.owner['tenant'],))
        self.inspect('INSERT INTO active_conversations(tenant,subject,bot,conversation,created_id) '
            'VALUES (?,?,?,?,1)', (self.owner['tenant'], self.owner['subject'], str(uuid4()), self.conversation))
        self.assertEqual(self.store.repairs(), [])

    def test_lost_proposal_reply_is_not_retried(self):
        records = self.store.records._records
        transaction = records.transaction
        @contextmanager
        def lost_reply(*, readonly=False):
            with transaction(readonly=readonly):
                yield
            if not readonly:
                raise OSError('Synthetic lost durable schedule reply.')
        with patch.object(records, 'transaction', lost_reply), self.assertRaises(OSError):
            self.propose({'due': 600, 'prompt': 'Uncertain acknowledgement'})
        self.assertEqual(len(self.store.list(self.owner, self.conversation)), 1)
