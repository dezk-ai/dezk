"""ADR 0133, 2026-10-10: room routines, set up in a room and approved by the bot's owner."""
import json
from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from .conversation_service_parts.rooms_and_activity import RoomAndActivityMixin
from .firecracker import ProviderDenied
from .room_store import ROUTINES_PER_ROOM
from .schedule_store import ScheduleRefused, rfc3339
from testing.service_schema_test_support import ContentServiceFixture
from .test_room_store import RoomStoreTests, current

NOW = 1_800_000_000.0


@current
class RoomRoutineTests(ContentServiceFixture, TestCase):
    record = RoomStoreTests.record

    def setUp(self):
        RoomStoreTests.setUp(self)
        self.room_bot = {'id': str(uuid4()), 'owner': self.finance, 'bot': str(uuid4()), 'owner_name': 'Finance',
                         'profile': [], 'profile_version': 0}
        self.members = [self.sales, self.finance]
        self.sync()

    def sync(self, members=None, bots=None, **changes):
        self.members = self.members if members is None else members
        self.store.sync(self.tenant, [self.record(self.members, bots=[self.room_bot] if bots is None else bots,
                                                  **changes)], now=NOW)

    def running_turn(self, asker=None):
        """A room turn of the bot, asked by Sales, woken and running."""
        post = self.store.post(self.tenant, asker or self.sales, self.room, str(uuid4()), 'Post the open issues weekly',
                               now=NOW, ask=self.room_bot['id'], bot_name='Ledger')
        self.store.bind(post['turn'], 'a' * 64, str(uuid4()))
        self.store.woken(post['turn'], str(uuid4()), str(uuid4()))
        return post['turn']

    def propose(self, spec=None, turn=None):
        return self.store.propose_routine(turn or self.running_turn(), spec or {
            'prompt': 'Post the open GitLab issues.', 'due': 3600, 'every': 7 * 86400}, now=NOW)

    def routine(self, identifier, subject=None):
        routines = self.store.history(self.tenant, subject or self.sales, self.room)['routines']
        return next(item for item in routines if item['id'] == identifier)

    def decide(self, routine, decision, subject=None, now=NOW):
        return self.store.routine_decision(self.tenant, subject or self.finance, self.room, routine, decision, now=now)

    def row(self, routine):
        return self.content_rows('SELECT * FROM routines WHERE id=?', (routine,)).fetchone()

    def test_a_proposal_waits_for_the_bot_owners_approval_and_every_member_sees_it(self):
        proposed = self.propose()
        self.assertEqual(proposed['state'], 'approval')
        seen = self.routine(proposed['id'])
        self.assertEqual((seen['state'], seen['creator'], seen['owner'], seen['created_by_me'], seen['mine']),
                         ('approval', 'Sales', 'Finance', True, False))
        self.assertNotIn('approve', seen)
        # The owner sees exactly what they would approve: the sources and the members now.
        owner_view = self.routine(proposed['id'], self.finance)
        self.assertEqual(owner_view['approve'], {'sources': [], 'members': ['Sales', 'Finance']})
        # Nothing runs before the approval.
        self.assertEqual(self.store.fire_due(NOW + 7200), [])
        # A member of another company, or a non-member, finds no such routine.
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.routine_decision(self.other_tenant, self.finance, self.room, proposed['id'], 'approve')
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.routine_decision(self.tenant, self.auditor, self.room, proposed['id'], 'cancel')

    def test_only_the_owner_approves_or_declines_and_the_creator_or_owner_cancels(self):
        proposed = self.propose()
        for decision in ('approve', 'decline'):
            with self.subTest(decision=decision), self.assertRaisesRegex(ProviderDenied, "agent's owner"):
                self.decide(proposed['id'], decision, self.sales)
        self.assertEqual(self.decide(proposed['id'], 'decline')['reason'], 'declined')
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.decide(proposed['id'], 'approve')
        for canceler in (self.sales, self.finance):
            other = self.propose()
            with self.subTest(canceler=canceler):
                self.assertEqual(self.decide(other['id'], 'cancel', canceler)['reason'], 'canceled')
        self.sync(members=[self.sales, self.finance, self.auditor])
        third = self.propose()
        with self.assertRaisesRegex(ProviderDenied, 'creator or'):
            self.decide(third['id'], 'cancel', self.auditor)
        with self.assertRaises(ProviderDenied):
            self.decide(third['id'], 'pause')

    def test_a_room_turn_sees_the_rooms_routines_and_those_that_ended_this_week(self):
        # 2026-10-11: a room bot said a canceled routine "isn't set up yet".
        turn = self.store.turn(self.running_turn())
        self.assertIn('This room has no routine now, and none ended in the last 7 days.', self.store.prompt(turn))
        active = self.propose({'prompt': 'Post the open GitLab issues.', 'due': 3600, 'every': 86400})
        self.decide(active['id'], 'approve')
        waiting = self.propose({'prompt': 'Summarise the week.', 'due': 3600, 'every': 7 * 86400})
        canceled = self.propose({'prompt': 'Read my Drive folder and post new files.', 'due': 3600, 'every': 3600})
        self.decide(canceled['id'], 'cancel', self.sales, now=NOW + 60)
        declined = self.propose({'prompt': 'Post the payroll.', 'due': 3600})
        self.decide(declined['id'], 'decline', now=NOW + 120)
        old = self.propose({'prompt': 'An old routine.', 'due': 3600})
        self.decide(old['id'], 'cancel', self.sales, now=NOW - 8 * 86400)
        listed = self.store.routines(self.room, now=NOW + 300)
        self.assertEqual([(item['id'], item['state'], item['reason']) for item in listed],
                         [(active['id'], 'active', None), (waiting['id'], 'approval', None),
                          (declined['id'], 'ended', 'declined'), (canceled['id'], 'ended', 'canceled')])
        self.assertEqual(listed[3]['ended'], '2027-01-15 08:01 UTC')
        prompt = self.store.prompt(turn, now=NOW + 300)
        self.assertRegex(prompt, r'- "Post the open GitLab issues\." \(every 1 day\(s\)\): active, next run \d{4}-\d\d-\d\d \d\d:\d\d UTC\n')
        self.assertIn('- "Summarise the week." (every 7 day(s)): waiting for the agent owner\'s approval', prompt)
        self.assertIn('- "Read my Drive folder and post new files." (every 1 hour(s)): canceled on 2027-01-15 08:01 UTC',
                      prompt)
        self.assertIn('- "Post the payroll." (once): declined by the agent\'s owner', prompt)
        # People read these times back, so the prompt gives none in RFC 3339 form.
        self.assertNotRegex(prompt.split('Routines of this room')[1], r'\d{4}-\d\d-\d\dT')
        # The listed states are current, whatever an earlier post said.
        self.assertIn('These states, days and times are current: an earlier post that says a routine waits for approval, '
                      'or gives it other days or times, may be out of date. Give the days listed here. '
                      'Before you say when a routine runs, call schedule.list', prompt)
        self.assertIn('not that it was never set up', prompt)
        self.assertNotIn('An old routine.', prompt)
        # The tool lists the same, so the bot can check before it answers.
        from .bot_effects import BotEffectsService
        effects = SimpleNamespace(content=SimpleNamespace(wall=lambda: NOW + 300))
        self.assertEqual(BotEffectsService.room_routine_effect(effects, self.store, turn, 'schedule.list', {}, {}), listed)
        # A routine's own run is not told the room's routines.
        run = self.store.prompt(self.store.turn(self.store.fire_due(NOW + 3600)[0]['turn']))
        self.assertNotIn('Routines of this room', run)
        self.assertNotIn('This room has no routine', run)

    def test_a_checked_routine_waits_for_a_new_post(self):
        """ADR 0042, amendment of 2026-12-28: the host looks for a new post that the run could read, with no model call."""
        spec = {'prompt': 'List the open decisions.', 'due': 3600, 'every': 3600,
                'check': {'kind': 'new-messages', 'max_seconds': 6 * 3600}}
        proposed, now = self.propose(spec), NOW
        self.decide(proposed['id'], 'approve')
        check = lambda: self.routine(proposed['id'])['check']

        def slot(answer='Two decisions are open.'):
            """An hour later: whether the routine ran. A run answers, or fails with no answer."""
            nonlocal now
            now += 3600
            fired = self.store.fire_due(now)
            self.assertEqual([item['routine'] for item in fired], [proposed['id']])  # The room's page hears of a skip too.
            turn = fired[0]['turn']
            if turn is None:
                return False
            self.store.bind(turn, 'f' * 64, str(uuid4()))
            self.store.woken(turn, str(uuid4()), str(uuid4()))
            if answer is None:
                self.store.failed(turn, 'model-service-error', now=now)
            else:
                self.store.answer_routine(turn, answer, [], now=now)
            return True

        self.assertTrue(slot())
        # The run's own post and answer are not new to it.
        self.assertFalse(slot())
        self.assertEqual(check(), {'kind': 'new-messages', 'max_seconds': 21600, 'checked': rfc3339(now), 'skipped': 1})
        self.assertIn('"check": {', json.dumps(self.store.routines(self.room)))
        # A question of a member is new, and so is the answer that another turn posts after the run.
        asked = self.running_turn()
        self.assertTrue(slot(None))
        self.assertTrue(slot())  # The run before this one failed, so it saw to nothing.
        self.assertFalse(slot())
        self.store.answered(asked, 'Decision 4 is closed.', now=now)
        self.assertTrue(slot())
        # A post that the agent's owner may not read is not the routine's to notice.
        post = self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'For later', now=now)
        self.content_rows('UPDATE posts SET audience=? WHERE id=?', (json.dumps([self.sales]), post['id']))
        # At least one run in each chosen span.
        self.assertEqual([slot() for _ in range(6)], [False] * 5 + [True])
        # Only the agent's owner changes the check. With none, the routine runs at each due time.
        changed = []
        service = SimpleNamespace(rooms=self.store, capabilities=None, consumer=SimpleNamespace(check=lambda content: None),
                                  wall=lambda: now, room_changed=lambda tenant, room: changed.append(room))
        change = lambda subject, value, decision='check': RoomAndActivityMixin.room_action(
            service, 'room_routine', {'room': self.room, 'routine': proposed['id'], 'decision': decision, 'check': value},
            {'tenant': self.tenant, 'subject': subject}, None)
        with self.assertRaisesRegex(ProviderDenied, "agent's owner"):
            change(self.sales, None)
        with self.assertRaisesRegex(ScheduleRefused, 'check'):
            change(self.finance, {'kind': 'new-mail'})
        with self.assertRaises(ProviderDenied):
            change(self.finance, None, 'approve')
        self.assertEqual(changed, [])
        self.assertEqual((change(self.finance, None), changed), ({'state': 'active'}, [self.room]))
        self.assertNotIn('check', self.routine(proposed['id']))
        self.assertTrue(slot())
        self.assertTrue(slot())
        change(self.finance, {'kind': 'new-messages'})
        # A check that this version cannot make runs the routine, and the room is told once.
        self.content_rows("UPDATE routines SET run_check=replace(run_check, 'new-messages', 'later-kind')")
        told = lambda: sum('check before each run does not work' in post['text'] for post in self.store.history(
            self.tenant, self.sales, self.room)['posts'])
        self.assertEqual([(slot(), told()) for _ in range(4)], [(True, 0), (True, 0), (True, 1), (True, 1)])
        self.assertTrue(check()['failing'])

    def test_an_approved_routine_runs_as_a_room_turn_asked_by_its_creator(self):
        proposed = self.propose()
        self.assertEqual(self.decide(proposed['id'], 'approve')['state'], 'active')
        self.assertEqual(self.store.fire_due(NOW + 3599), [])
        fired = self.store.fire_due(NOW + 3600)
        self.assertEqual(len(fired), 1)
        turn = self.store.turn(fired[0]['turn'])
        # Run as the bot's owner, charged to the creator (ADR 0148), naming its routine.
        self.assertEqual((turn['owner'], turn['asker'], turn['routine'], turn['state']),
                         (self.finance, self.sales, proposed['id'], 'requested'))
        post = self.store.history(self.tenant, self.sales, self.room)['posts'][-1]
        self.assertEqual((post['author_kind'], post['author_name'], post['text']),
                         ('routine', 'Routine by Sales', 'Post the open GitLab issues.'))
        self.assertIn('running a routine', self.store.prompt(turn))
        self.assertIn('(the routine you are running)', self.store.prompt(turn))
        # The next occurrence is a week on; a run still unanswered then skips it, never replays it.
        row = self.row(proposed['id'])
        self.assertEqual((row['fired_count'], row['due']), (1, NOW + 3600 + 7 * 86400))
        self.assertEqual(self.store.fire_due(row['due']), [])
        self.assertEqual(self.row(proposed['id'])['due'], NOW + 3600 + 14 * 86400)
        # A run cannot set up another routine.
        self.store.bind(turn['id'], 'b' * 64, str(uuid4()))
        self.store.woken(turn['id'], str(uuid4()), str(uuid4()))
        with self.assertRaisesRegex(ScheduleRefused, 'cannot set up routines'):
            self.propose(turn=turn['id'])

    def test_a_one_time_routine_ends_done_after_its_run_and_a_late_run_is_skipped(self):
        once = self.propose({'prompt': 'Post the release notes.', 'due': 600})
        self.decide(once['id'], 'approve')
        self.assertEqual(len(self.store.fire_due(NOW + 600)), 1)
        self.assertEqual((self.row(once['id'])['state'], self.row(once['id'])['reason']), ('ended', 'done'))
        late = self.propose({'prompt': 'Post the release notes.', 'due': 600})
        self.decide(late['id'], 'approve')
        self.assertEqual(self.store.fire_due(NOW + 600 + 3601), [])
        # A skipped one-time run ends as missed, not as having run.
        self.assertEqual((self.row(late['id'])['reason'], self.row(late['id'])['fired_count']), ('missed', 0))
        line = self.store._routine_line({**next(item for item in self.store.routines(self.room, now=NOW + 600 + 3601)
                                                if item['id'] == late['id']), 'ended': 'Oct 13'})
        self.assertIn('ended because its last run was skipped', line)
        self.assertNotIn('finished', line)

    def test_the_routine_cadence_told_to_the_model_is_not_rounded_down(self):
        # Every 30 seconds read as "every 0 minute(s)".
        from .room_store import RoomStore
        base = {'prompt': 'Check', 'state': 'active', 'due': NOW}
        cadence = {every: RoomStore._routine_line({**base, 'every_seconds': every})
                   for every in (30.0, 90.0, 300.0, 7200.0, 172800.0)}
        self.assertIn('(every 30 second(s))', cadence[30.0])
        self.assertIn('(every 90 second(s))', cadence[90.0])
        self.assertIn('(every 5 minute(s))', cadence[300.0])
        self.assertIn('(every 2 hour(s))', cadence[7200.0])
        self.assertIn('(every 2 day(s))', cadence[172800.0])

    def test_a_sourced_routine_pauses_when_the_members_or_the_sources_change(self):
        self.room_bot['profile'], self.room_bot['profile_version'] = ['mail'], 1
        self.sync()
        proposed = self.propose()
        self.assertEqual(self.routine(proposed['id'], self.finance)['approve']['sources'], ['mail'])
        self.decide(proposed['id'], 'approve')
        # Anyone joining pauses it at once, before its time comes.
        self.sync(members=[self.sales, self.finance, self.auditor])
        self.assertEqual((self.routine(proposed['id'])['state'], self.routine(proposed['id'])['reason']),
                         ('paused', 'audience-changed'))
        self.assertEqual(self.store.fire_due(NOW + 3600), [])
        approved = self.decide(proposed['id'], 'approve', now=NOW + 3700)
        self.assertEqual(approved['state'], 'active')
        self.assertEqual(self.routine(proposed['id'])['state'], 'active')
        # A changed room profile pauses it too.
        self.room_bot['profile_version'] = 2
        self.sync()
        self.assertEqual(self.routine(proposed['id'])['reason'], 'sources-changed')
        # Adding sources after an approval that had none also pauses.
        self.room_bot['profile'], self.room_bot['profile_version'] = [], 3
        self.sync()
        plain = self.propose()
        self.decide(plain['id'], 'approve')
        self.room_bot['profile'], self.room_bot['profile_version'] = ['drive'], 4
        self.sync()
        self.assertEqual(self.routine(plain['id'])['reason'], 'sources-changed')

    def test_a_routine_without_sources_keeps_running_when_members_change(self):
        proposed = self.propose()
        self.decide(proposed['id'], 'approve')
        self.sync(members=[self.sales, self.finance, self.auditor])
        self.assertEqual(self.routine(proposed['id'])['state'], 'active')
        self.assertEqual(len(self.store.fire_due(NOW + 3600)), 1)

    def test_the_bot_leaving_the_creator_leaving_or_the_room_going_ends_it(self):
        bot_gone = self.propose()
        self.decide(bot_gone['id'], 'approve')
        self.sync(bots=[])
        self.assertEqual(self.row(bot_gone['id'])['reason'], 'bot-removed')
        self.sync(bots=[self.room_bot])
        creator_gone, pending = self.propose(), self.propose()
        self.decide(creator_gone['id'], 'approve')
        self.sync(members=[self.finance])
        self.assertEqual(self.row(creator_gone['id'])['reason'], 'creator-left')
        self.assertEqual(self.row(pending['id'])['reason'], 'creator-left')
        self.sync(members=[self.sales, self.finance])
        last = self.propose()
        self.store.sync(self.tenant, [], now=NOW)
        self.assertEqual(self.row(last['id'])['reason'], 'room-gone')
        self.assertEqual(self.store.fire_due(NOW + 86400 * 30), [])
        # A deleted owner's ended routine loses its prompt; the row stays for the room's history.
        self.assertTrue(self.row(last['id'])['prompt'])
        self.store.erase_member(self.tenant, self.row(last['id'])['owner'])
        self.assertEqual(self.row(last['id'])['prompt'], '')

    def test_an_answer_posts_unattended_only_to_the_approved_audience(self):
        self.room_bot['profile'], self.room_bot['profile_version'] = ['mail'], 1
        self.sync()
        proposed = self.propose()
        self.decide(proposed['id'], 'approve')
        first = self.store.fire_due(NOW + 3600)[0]['turn']
        self.store.bind(first, 'c' * 64, str(uuid4()))
        self.store.woken(first, str(uuid4()), str(uuid4()))
        self.assertTrue(self.store.answer_routine(first, 'Three open issues.', ['mail'])['posted'])
        self.assertEqual(self.store.history(self.tenant, self.sales, self.room)['posts'][-1]['text'], 'Three open issues.')
        # The members change while a run is in flight: its answer waits for the owner, and the routine pauses.
        second = self.store.fire_due(NOW + 3600 + 7 * 86400)[0]['turn']
        self.store.bind(second, 'd' * 64, str(uuid4()))
        self.store.woken(second, str(uuid4()), str(uuid4()))
        self.content_rows('UPDATE rooms SET members=? WHERE id=?', (
            '[{"subject": "%s", "name": "Sales"}, {"subject": "%s", "name": "Finance"}, '
            '{"subject": "%s", "name": "Auditor"}]' % (self.sales, self.finance, self.auditor), self.room))
        self.assertEqual(self.store.answer_routine(second, 'Two open issues.', ['mail']), {'posted': False, 'review': True})
        self.assertEqual(self.store.turn(second)['state'], 'consent')
        self.assertEqual((self.row(proposed['id'])['state'], self.row(proposed['id'])['reason']),
                         ('paused', 'audience-changed'))
        # A canceled routine's run in flight is not posted unattended either.
        third_routine = self.propose()
        self.decide(third_routine['id'], 'approve', now=NOW)
        self.content_rows('UPDATE routines SET approved_audience=? WHERE id=?',
                              (self.row(proposed['id'])['approved_audience'], third_routine['id']))
        self.content_rows('UPDATE rooms SET members=? WHERE id=?', (
            '[{"subject": "%s", "name": "Sales"}, {"subject": "%s", "name": "Finance"}]' % (self.sales, self.finance),
            self.room))
        run = self.store.fire_due(NOW + 3600)[0]['turn']
        self.store.bind(run, 'e' * 64, str(uuid4()))
        self.store.woken(run, str(uuid4()), str(uuid4()))
        self.decide(third_routine['id'], 'cancel', self.sales)
        self.assertFalse(self.store.answer_routine(run, 'Late answer.', ['mail'])['posted'])

    def test_an_answer_from_a_routine_canceled_mid_run_is_not_reviewed_or_posted(self):
        # It used to land in the owner's consent review, or post when it had no sources.
        for profile in (['mail'], []):
            with self.subTest(profile=profile):
                self.room_bot['profile'], self.room_bot['profile_version'] = profile, len(profile)
                self.sync()
                proposed = self.propose({'prompt': 'Post the open issues.', 'due': 600})
                self.decide(proposed['id'], 'approve')
                self.content_rows('UPDATE routines SET due=? WHERE id=?', (NOW + 600, proposed['id']))
                run = next(item['turn'] for item in self.store.fire_due(NOW + 600) if item['routine'] == proposed['id'])
                self.store.bind(run, 'e' * 64, str(uuid4()))
                self.store.woken(run, str(uuid4()), str(uuid4()))
                # A one-time routine ends as done when its run starts; a repeating
                # one is canceled. Either way, cancel the next one mid-run.
                repeating = self.propose({'prompt': 'Post the open issues daily.', 'due': 1200, 'every': 86400})
                self.decide(repeating['id'], 'approve')
                turn = next(item['turn'] for item in self.store.fire_due(NOW + 1200)
                            if item['routine'] == repeating['id'])
                self.store.bind(turn, 'f' * 64, str(uuid4()))
                self.store.woken(turn, str(uuid4()), str(uuid4()))
                self.decide(repeating['id'], 'cancel', self.sales)
                self.assertEqual(self.store.answer_routine(turn, 'Late answer.', profile),
                                 {'posted': False, 'ended': True})
                self.assertEqual(tuple(self.content_rows('SELECT state, reason FROM turns WHERE id=?', (turn,)).fetchone()),
                                 ('failed', 'routine-ended'))
                self.assertEqual([item for item in self.store.pending(self.room, self.finance) if item['state'] == 'consent'], [])
                posts = self.store.history(self.tenant, self.sales, self.room)['posts']
                self.assertNotIn('Late answer.', [post['text'] for post in posts])
                self.assertEqual(posts[-1]['text'], 'Ledger couldn\u2019t answer this. Ask again, or ask another agent.')
                # The one-time routine that ended as done still posts its run's answer.
                self.assertTrue(self.store.answer_routine(run, 'On time.', [])['posted'])

    def test_history_keeps_ended_routines_for_a_day_by_the_callers_clock(self):
        # The window used the system clock rather than the given one.
        proposed = self.propose()
        self.decide(proposed['id'], 'cancel', self.sales, now=NOW)
        shown = lambda now: [item['id'] for item in self.store.history(self.tenant, self.sales, self.room, now=now)['routines']]
        self.assertEqual(shown(NOW + 3600), [proposed['id']])
        self.assertEqual(shown(NOW + 86401), [])

    def test_a_room_holds_a_bounded_number_of_routines_and_the_spec_bounds_apply(self):
        with self.assertRaisesRegex(ScheduleRefused, 'interval'):
            self.propose({'prompt': 'x', 'due': 3600, 'every': 60})
        with self.assertRaisesRegex(ScheduleRefused, 'too soon'):
            self.propose({'prompt': 'x', 'due': 10})
        for _ in range(ROUTINES_PER_ROOM):
            self.propose()
        with self.assertRaisesRegex(ScheduleRefused, 'most routines'):
            self.propose()
        self.assertEqual(len(self.store.routines(self.room)), ROUTINES_PER_ROOM)


@current
class RoomRoutineEffectTests(ContentServiceFixture, TestCase):
    """The bot effects: a room turn's schedule tools are the room's routines,
    and a run's answer posts through `answer_routine`."""
    record = RoomStoreTests.record

    def setUp(self):
        RoomRoutineTests.setUp(self)
        from .bot_effects import BotEffectsService
        self.changed, self.reviewers = [], []
        def changed(tenant, room, owner=None):
            self.changed.append(room)
            if owner is not None:
                self.reviewers.append(owner)
        self.effects = SimpleNamespace(
            content=SimpleNamespace(rooms=self.store, wall=lambda: NOW, room_changed=changed),
            session_zone=lambda grant: None, room_sources_read=BotEffectsService.room_sources_read)
        self.service = BotEffectsService

    sync = RoomRoutineTests.sync
    running_turn = RoomRoutineTests.running_turn
    row = RoomRoutineTests.row

    def effect(self, action, **values):
        turn = self.store.turn(self.turn)
        return self.service.room_routine_effect(self.effects, self.store, turn, action, {'action': action, **values}, {})

    def test_propose_records_a_routine_list_shows_it_and_cancel_is_refused(self):
        self.turn = self.running_turn()
        proposed = self.effect('schedule.propose', spec={'prompt': 'Post the open issues.', 'due': 3600,
                                                         'every': 86400})
        self.assertEqual((proposed['state'], self.changed), ('approval', [self.room]))
        self.assertEqual([item['id'] for item in self.effect('schedule.list')], [proposed['id']])
        self.assertIn('refused', self.effect('schedule.cancel', schedule=proposed['id']))
        self.assertEqual(self.row(proposed['id'])['state'], 'approval')
        refused = self.effect('schedule.propose', spec={'prompt': 'Too often.', 'due': 3600, 'every': 60})
        self.assertIn('interval', refused['refused'])
        # The result names the days the model set, so [1..5] reads Tuesday to Saturday.
        weekly = self.effect('schedule.propose', spec={'prompt': 'Post the digest.', 'calendar': {
            'weekdays': [1, 2, 3, 4, 5], 'start_local': '08:00', 'end_local': '08:00', 'timezone': 'America/New_York'}})
        self.assertEqual(weekly['when'], 'Tue, Wed, Thu, Fri, Sat at 08:00 America/New_York; first run Fri 2027-01-15 08:00')
        # The list and the prompt line name the days too, not only the cadence.
        listed = next(item for item in self.effect('schedule.list') if item['id'] == weekly['id'])
        self.assertEqual(listed['when'], 'Tue, Wed, Thu, Fri, Sat at 08:00 America/New_York; next run Fri 2027-01-15 08:00')
        self.assertIn('(Tue, Wed, Thu, Fri, Sat at 08:00 America/New_York; next run', self.store._routine_line(listed))

    def publish(self, turn, text, calls=(), *, discarded=(), working=(), outcome='completed', failure=None):
        row = self.store.turn(turn)
        records = [{'record': {'type': 'tool_call', 'name': name}} for name in calls]
        conversation_store = SimpleNamespace(
            history_turn=lambda subject, conversation, message, *, include_details, required: (
                {'message': message, 'chunks': [*discarded, *working, text], 'set_aside': len(discarded),
                 **({'working': len(discarded) + len(working)} if working else {}),
                 **({'failure': failure} if failure else {}),
                 'outcome': outcome} if message == row['message'] else None),
            agent_records=lambda subject, conversation, message: records)
        self.service.publish_room_answer(self.effects, conversation_store, {'subject': row['owner']},
                                         row['conversation'], row['message'])

    def test_an_approved_runs_answer_from_sources_posts_and_an_unapproved_one_waits(self):
        self.room_bot['profile'], self.room_bot['profile_version'] = ['mail'], 1
        self.sync()
        proposed = self.store.propose_routine(self.running_turn(), {'prompt': 'Mail digest.', 'due': 600, 'every': 86400},
                                              now=NOW)
        self.store.routine_decision(self.tenant, self.finance, self.room, proposed['id'], 'approve', now=NOW)
        run = self.store.fire_due(NOW + 600)[0]['turn']
        self.store.bind(run, 'f' * 64, str(uuid4()))
        self.store.woken(run, str(uuid4()), str(uuid4()))
        # The post is the published answer. An extension that names its route references by their
        # service checks that in its own suite (docs/editions.md).
        answer = 'Two mails today. Source: the inbox.'
        self.publish(run, answer, calls=['connector.mail'], discarded=['Wrong mail count.'])
        self.assertEqual(self.store.turn(run)['state'], 'answered')
        self.assertEqual(self.reviewers, [])
        self.assertEqual(self.store.history(self.tenant, self.sales, self.room)['posts'][-1]['text'], answer)
        # An ordinary sourced room answer still waits for the owner, whose review queue wakes (ADR 0225).
        asked = self.running_turn()
        # The text written between tool calls is not part of the answer under review.
        self.publish(asked, '\n\nFrom the mail.', calls=['connector.mail'], discarded=['Discarded claim.'],
                     working=["I'll read the inbox first. "], outcome='unverified')
        self.assertEqual(self.store.turn(asked)['state'], 'consent')
        self.assertEqual(self.reviewers, [self.store.turn(asked)['owner']])
        review = next(item for item in self.store.history(self.tenant, self.finance, self.room)['pending']
                      if item['turn'] == asked)
        self.assertEqual(review['answer'], 'From the mail.')
        # A model outage is named; a repeating routine's run says that the routine goes on.
        for turn, notice in ((self.running_turn(), 'Ask again in a few minutes.'),
                             (self.store.fire_due(NOW + 600 + 86400)[0]['turn'], 'The routine runs again at its next time.')):
            row = self.store.turn(turn)
            if row['state'] != 'running':
                self.store.bind(turn, 'f' * 64, str(uuid4()))
                self.store.woken(turn, str(uuid4()), str(uuid4()))
            self.publish(turn, '', outcome='failed', failure='model-service-error')
            text = self.store.history(self.tenant, self.sales, self.room)['posts'][-1]['text']
            self.assertIn('because the AI model service was unavailable', text)
            self.assertTrue(text.endswith(notice), text)
        approved = self.store.consent(self.tenant, self.finance, asked, 'approve', now=NOW)
        self.assertTrue(approved['posted'])
        self.assertEqual(approved['post']['text'], 'From the mail.')
        # A turn that used only the room posts the corrected text immediately.
        self.room_bot['profile'], self.room_bot['profile_version'] = [], 2
        self.sync()
        plain = self.running_turn()
        self.publish(plain, 'From the room.', discarded=['Discarded claim.'])
        self.assertEqual(self.store.turn(plain)['state'], 'answered')
        self.assertEqual(self.store.history(self.tenant, self.sales, self.room)['posts'][-1]['text'], 'From the room.')
        empty = self.running_turn()
        self.publish(empty, '   ', discarded=['Discarded claim.'])
        self.assertEqual(self.store.turn(empty)['state'], 'failed')
