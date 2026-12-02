"""ADR 0133, 2026-10-11: private routines whose finished answers post to a room."""
import os
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

import psycopg
from uuid import uuid4

from django.conf import settings

from .firecracker import ProviderDenied
from .schedule_store import ScheduleRefused, rfc3339
from testing.service_schema_test_support import ContentServiceFixture
from .test_room_store import RoomStoreTests
from control_plane import dezk_env

NOW = 1_800_000_000.0
NATIVE = (settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'
          and bool(dezk_env.get('DEZK_TEST_POSTGRESQL_CA')))
# Rooms and schedules are only in the content database.
current = skipUnless(NATIVE, 'Requires isolated verified-TLS PostgreSQL.')


def one_turn(message, **record):
    """A conversation store that answers only for one turn, never the whole history."""
    return SimpleNamespace(history_turn=lambda subject, conversation, wanted, *, include_details, required: (
        {'message': message, **record} if wanted == message and not include_details and not required else None))


@current
class RoomRelayTests(ContentServiceFixture, TestCase):
    record = RoomStoreTests.record

    def setUp(self):
        RoomStoreTests.setUp(self)
        self.members = [self.sales, self.finance]
        self.sync()
        self.schedule, self.conversation = str(uuid4()), str(uuid4())

    def sync(self, members=None, rooms=None):
        self.members = self.members if members is None else members
        self.store.sync(self.tenant, [self.record(self.members)] if rooms is None else rooms, now=NOW)

    def propose(self, schedule=None):
        return self.store.propose_relay(self.tenant, self.sales, schedule or self.schedule, self.conversation,
                                        self.room, 'Assistant', now=NOW)

    def approve(self, schedule=None):
        schedule = schedule or self.schedule
        view = self.store.relay_view(self.tenant, self.sales, schedule)
        return self.store.relay_decision(self.tenant, self.sales, schedule, 'approve', view['digest'], now=NOW)

    def posts(self, subject=None):
        return self.store.history(self.tenant, subject or self.finance, self.room)['posts']

    def test_a_room_is_found_by_its_name_only_among_the_owners_rooms(self):
        for name in ('Deals', 'deals', 'Deals room', 'the Deals room', self.room):
            with self.subTest(name=name):
                self.assertEqual(self.store.resolve_room(self.tenant, self.sales, name)['id'], self.room)
        with self.assertRaisesRegex(ScheduleRefused, r'not in a room named "TEST"\. Their rooms: "Deals"'):
            self.store.resolve_room(self.tenant, self.sales, 'TEST')
        with self.assertRaisesRegex(ScheduleRefused, 'Their rooms: none'):
            self.store.resolve_room(self.tenant, self.auditor, 'Deals')
        with self.assertRaisesRegex(ScheduleRefused, 'Their rooms: none'):
            self.store.resolve_room(self.other_tenant, self.sales, 'Deals')
        self.assertEqual(self.store.relay_rooms(self.tenant, self.sales), ['Deals'])
        self.assertEqual(self.store.relay_rooms(self.tenant, self.auditor), [])

    def test_nothing_posts_until_the_owner_approves_the_room_and_its_members(self):
        proposed = self.propose()
        self.assertEqual(proposed, {'name': 'Deals', 'members': ['Sales', 'Finance'], 'state': 'approval'})
        self.assertEqual(self.store.relay_state(self.schedule), 'approval')
        # A real lock refusal keeps the public error closed, but retains safe diagnostics.
        logger = 'workspaces.runtime_postgresql_records'
        with self.operator.transaction():
            self.operator.execute('LOCK TABLE content_service.relays IN ACCESS EXCLUSIVE MODE')
            with self.assertLogs(logger, level='WARNING') as captured:
                with self.assertRaisesRegex(ProviderDenied, r'^Content storage unavailable or conflicting\.$') as failure:
                    self.store.relay_state(self.schedule)
        self.assertEqual(failure.exception.__context__.sqlstate, '55P03')
        self.assertEqual(captured.output, [
            'WARNING:' + logger + ':Service transaction refused: service=content_service '
            'phase=operation error=LockNotAvailable sqlstate=55P03'])
        self.assertNotIn(self.schedule, captured.output[0])
        self.assertEqual(self.store.relay_state(self.schedule), 'approval')
        # Driver text and non-driver error text can contain credentials or tenant data.
        secret = 'synthetic-password-and-room-content'
        records = self.store.records._records
        class InvalidState(psycopg.OperationalError):
            sqlstate = secret
        for error in (psycopg.OperationalError(secret), OSError(secret), InvalidState(secret)):
            with self.subTest(error=type(error).__name__), self.assertLogs(logger, level='WARNING') as captured:
                with self.assertRaisesRegex(ProviderDenied, r'^Content storage unavailable or conflicting\.$'):
                    with records.transaction(readonly=True):
                        raise error
            self.assertEqual(captured.output, [
                'WARNING:' + logger + ':Service transaction refused: service=content_service '
                'phase=operation error=' + type(error).__name__ + ' sqlstate=none'])
            self.assertNotIn(secret, '\n'.join(captured.output))
        self.assertEqual(self.store.relay_state(self.schedule), 'approval')
        self.assertEqual(self.store.relay_post(self.schedule, str(uuid4()), 'Thu Oct 11', now=NOW), {'posted': False})
        self.assertEqual(self.posts(), [])
        # Only the owner sees or decides it.
        self.assertIsNone(self.store.relay_view(self.tenant, self.finance, self.schedule))
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.relay_decision(self.tenant, self.finance, self.schedule, 'approve', 'a' * 64)
        # An approval for members that changed since the owner looked is refused.
        stale = self.store.relay_view(self.tenant, self.sales, self.schedule)['digest']
        self.sync(members=[self.sales, self.finance, self.auditor])
        refused = self.store.relay_decision(self.tenant, self.sales, self.schedule, 'approve', stale, now=NOW)
        self.assertEqual((refused['approved'], refused['room']['members']), (False, ['Sales', 'Finance', 'Auditor']))
        self.assertEqual(self.store.relay_state(self.schedule), 'approval')
        approved = self.approve()
        self.assertEqual((approved['approved'], approved['room']['state']), (True, 'active'))
        message = str(uuid4())
        posted = self.store.relay_post(self.schedule, message, 'Thu Oct 11 10:00:00 UTC 2026', now=NOW)
        self.assertTrue(posted['posted'])
        post = self.posts(self.auditor)[-1]
        self.assertEqual((post['author_kind'], post['author_name'], post['shared_from'], post['text']),
                         ('member', 'Sales', 'Assistant', 'Thu Oct 11 10:00:00 UTC 2026'))
        # The same run posts once.
        self.assertEqual(self.store.relay_post(self.schedule, message, 'Thu Oct 11 10:00:00 UTC 2026', now=NOW)['post']['id'],
                         post['id'])
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual(self.store.relay_view(self.tenant, self.sales, self.schedule)['posted_count'], 1)

    def test_a_member_change_or_the_owner_leaving_pauses_it_until_approved_again(self):
        self.propose()
        self.approve()
        self.sync(members=[self.sales])
        self.assertEqual(self.store.relay_state(self.schedule), 'paused')
        view = self.store.relay_view(self.tenant, self.sales, self.schedule)
        self.assertEqual((view['reason'], view['members']), ('audience-changed', ['Sales']))
        self.assertFalse(self.store.relay_post(self.schedule, str(uuid4()), 'Hidden', now=NOW)['posted'])
        self.approve()
        self.assertTrue(self.store.relay_post(self.schedule, str(uuid4()), 'Seen', now=NOW)['posted'])
        # The owner leaving pauses it; they cannot approve a room they are not in.
        self.sync(members=[self.finance])
        view = self.store.relay_view(self.tenant, self.sales, self.schedule)
        self.assertEqual((view['state'], view['reason']), ('paused', 'owner-left'))
        self.assertNotIn('digest', view)
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.relay_decision(self.tenant, self.sales, self.schedule, 'approve', 'a' * 64)
        # A room that is gone ends it.
        self.sync(rooms=[])
        self.assertEqual(self.store.relay_state(self.schedule), 'ended')

    def test_a_named_routine_names_its_posts_and_alerts_and_a_rename_follows(self):
        """Room posts and pause alerts name the routine as its owner does, as text."""
        self.store.propose_relay(self.tenant, self.sales, self.schedule, self.conversation, self.room, 'Assistant',
                                 now=NOW, routine_name='Deal <b>digest</b>')
        self.approve()
        self.store.relay_post(self.schedule, str(uuid4()), 'First', now=NOW)
        self.store.relay_named(self.schedule, 'Deal summary')
        self.store.relay_post(self.schedule, str(uuid4()), 'Second', now=NOW)
        self.assertEqual([(post['shared_from'], post['shared_routine']) for post in self.posts()],
                         [('Assistant', 'Deal <b>digest</b>'), ('Assistant', 'Deal summary')])
        latest = self.store.alert_rows(self.tenant, None, now=NOW)['latest']
        self.sync(members=[self.sales])
        rows = self.store.alert_rows(self.tenant, latest, now=NOW)['rows']
        self.assertTrue(rows[-1]['text'].startswith('Your routine "Deal summary" with Assistant that posts to Deals'))
        self.store.relay_named(self.schedule, None)
        self.approve()
        self.store.relay_post(self.schedule, str(uuid4()), 'Third', now=NOW)
        self.assertNotIn('shared_routine', self.posts(self.sales)[-1])
        with self.assertRaises(ScheduleRefused):
            self.store.relay_named(self.schedule, 'two\nlines')

    def test_a_canceled_relay_ends_and_an_owner_holds_a_bounded_number(self):
        from .room_store import RELAYS_PER_OWNER
        self.propose()
        self.assertEqual(self.store.relay_decision(self.tenant, self.sales, self.schedule, 'cancel', now=NOW),
                         {'state': 'ended'})
        self.assertEqual(self.store.relay_state(self.schedule), 'ended')
        for _ in range(RELAYS_PER_OWNER):
            self.propose(str(uuid4()))
        with self.assertRaisesRegex(ScheduleRefused, 'most routines posting to rooms'):
            self.propose(str(uuid4()))
        other = str(uuid4())
        self.store.end_relay(other, 'canceled', now=NOW)  # No relay: nothing changes.
        self.assertIsNone(self.store.relay_state(other))


@current
class ScheduleSkipTests(ContentServiceFixture, TestCase):
    def setUp(self):
        self.schedules = self.current_schedules()
        self.owner = {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}

    def propose(self, spec):
        return self.schedules.propose(self.owner, str(uuid4()), session_digest='a' * 64, permission_revision=1,
                                      run=str(uuid4()), spec=spec, now=NOW)

    def test_a_held_repeating_run_moves_to_its_next_time_and_a_one_time_run_keeps_its_time(self):
        repeating = self.propose({'prompt': 'Post the date.', 'due': 300, 'every': 300})
        once = self.propose({'prompt': 'Post the date once.', 'due': 300})
        self.assertFalse(self.schedules.skip(repeating['id'], NOW + 100))  # Not due yet.
        self.assertTrue(self.schedules.skip(repeating['id'], NOW + 301))
        self.assertFalse(self.schedules.skip(once['id'], NOW + 301))
        rows = {row['id']: row for row in self.schedules.pending()}
        self.assertEqual((rows[repeating['id']]['due'], rows[repeating['id']]['fired_count']), (NOW + 600, 0))
        self.assertEqual(rows[once['id']]['due'], NOW + 300)


@current
class RelayEffectTests(ContentServiceFixture, TestCase):
    """The bot effects: a proposal naming a room, and a finished run's answer."""

    def setUp(self):
        from .bot_effects import BotEffectsService
        self.rooms = self.current_rooms()
        self.schedules = self.current_schedules()
        self.owner = {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}
        self.other, self.room, self.conversation = str(uuid4()), str(uuid4()), str(uuid4())
        self.rooms.sync(self.owner['tenant'], [{
            'id': self.room, 'name': 'TEST', 'visibility': 'company', 'instructions': '', 'instructions_version': 0,
            'members': [{'subject': self.owner['subject'], 'name': 'Alex'}, {'subject': self.other, 'name': 'Sam'}],
            'bots': []}], now=NOW)
        self.changed = []
        self.effects = SimpleNamespace(
            capabilities=None,
            content=SimpleNamespace(rooms=self.rooms, schedules=self.schedules, wall=lambda: NOW,
                                    room_changed=lambda tenant, room: self.changed.append(room),
                                    changed=lambda owner, conversation: None),
            session_zone=lambda grant: None)
        self.service = BotEffectsService

    def propose(self, spec, run=None):
        grant = {'session_digest': 'a' * 64, 'permission_revision': 1, 'run': run or str(uuid4())}
        try:
            from .bot_effects import BotEffectsService
            return BotEffectsService.propose_schedule(self.effects, self.schedules, self.rooms, self.owner,
                                                 self.conversation, grant, {'bot': str(uuid4()), 'name': 'Assistant'},
                                                 spec)
        except ScheduleRefused as exc:
            return {'refused': str(exc)}

    def finish(self, message, text, outcome='completed', *, discarded=()):
        store = one_turn(message, chunks=[*discarded, text], set_aside=len(discarded), outcome=outcome)
        self.service.publish_relay_answer(self.effects, store, self.owner, self.conversation, message)

    def woken(self, schedule):
        message = str(uuid4())
        self.schedules.fired(schedule, message, now=NOW + 300)
        return message


    def test_a_proposal_naming_a_room_the_owner_is_not_in_records_nothing(self):
        refused = self.propose({'prompt': 'Run date.', 'due': 300, 'every': 300, 'room': 'Ops'})
        self.assertEqual(refused['refused'], 'The user is not in a room named "Ops". Their rooms: "TEST".')
        self.assertEqual(self.schedules.list(self.owner, self.conversation), [])

    def test_an_approved_routines_completed_answer_posts_and_nothing_else_does(self):
        proposed = self.propose({'prompt': 'Run date and report it.', 'due': 300, 'every': 300, 'room': 'the TEST room'})
        self.assertEqual(proposed['room'], {'name': 'TEST', 'members': ['Alex', 'Sam'], 'state': 'approval'})
        self.assertIn('approves this room', proposed['note'])
        schedule = proposed['id']
        # Before the owner approves, a run posts nothing.
        self.finish(self.woken(schedule), 'Thu Oct 11 10:05 UTC 2026')
        self.assertEqual(self.rooms.history(self.owner['tenant'], self.other, self.room)['posts'], [])
        view = self.rooms.relay_view(self.owner['tenant'], self.owner['subject'], schedule)
        self.rooms.relay_decision(self.owner['tenant'], self.owner['subject'], schedule, 'approve', view['digest'])
        # A failed or unverified run posts nothing; a completed one posts as the owner's shared post.
        self.finish(self.woken(schedule), 'Partial', outcome='unverified')
        self.finish(self.woken(schedule), 'Nothing', outcome='failed')
        self.assertEqual(self.rooms.history(self.owner['tenant'], self.other, self.room)['posts'], [])
        self.finish(self.woken(schedule), 'Thu Oct 11 10:20 UTC 2026', discarded=['Discarded date.'])
        posts = self.rooms.history(self.owner['tenant'], self.other, self.room)['posts']
        self.assertEqual([(post['author_name'], post['shared_from'], post['text']) for post in posts],
                         [('Alex', 'Assistant', 'Thu Oct 11 10:20 UTC 2026')])
        self.assertNotIn('shared_routine', posts[0])
        self.assertEqual(self.changed, [self.room])
        # A turn no routine woke is left alone.
        self.finish(str(uuid4()), 'A private answer')
        self.assertEqual(len(self.rooms.history(self.owner['tenant'], self.other, self.room)['posts']), 1)

    def test_a_final_round_answer_posts_with_a_line_that_says_it_may_be_incomplete(self):
        """ADR 0133, amendment (owner decision 2026-10-25): a run that answered
        in its final round still posts, and a short line before the answer says it
        stopped at its limits. A full answer at the post limit keeps the line."""
        from .bot_effects import RELAY_PARTIAL_MARK
        from .room_store import POST_LIMIT
        schedule = self.propose({'prompt': 'Prepare the brief.', 'due': 300, 'every': 300, 'room': 'TEST'})['id']
        view = self.rooms.relay_view(self.owner['tenant'], self.owner['subject'], schedule)
        self.rooms.relay_decision(self.owner['tenant'], self.owner['subject'], schedule, 'approve', view['digest'])
        posts = lambda: self.rooms.history(self.owner['tenant'], self.other, self.room)['posts']
        message = self.woken(schedule)
        store = one_turn(message, chunks=['Discarded draft.', 'Two of three sections are done.'], set_aside=1, outcome='completed', final_round=True)
        self.service.publish_relay_answer(self.effects, store, self.owner, self.conversation, message)
        self.assertEqual(RELAY_PARTIAL_MARK, 'This run stopped at its limits. The answer may be incomplete.')
        self.assertEqual(posts()[-1]['text'], RELAY_PARTIAL_MARK + '\n\nTwo of three sections are done.')
        # An answer with no final-round mark posts as it is.
        self.finish(self.woken(schedule), 'All three sections are done.')
        self.assertEqual(posts()[-1]['text'], 'All three sections are done.')
        # A long final-round answer is cut at the post limit after the line, never the line.
        message = self.woken(schedule)
        store = one_turn(message, chunks=['x' * POST_LIMIT], outcome='completed', final_round=True)
        self.service.publish_relay_answer(self.effects, store, self.owner, self.conversation, message)
        text = posts()[-1]['text']
        self.assertTrue(text.startswith(RELAY_PARTIAL_MARK + '\n\nxxx'))
        self.assertTrue(text.endswith(' …'))
        self.assertLessEqual(len(text.encode('utf-8')), POST_LIMIT)

    def test_a_named_relay_routine_posts_with_its_name(self):
        """The proposal's name reaches the room post."""
        proposed = self.propose({'prompt': 'Run date.', 'due': 300, 'every': 300, 'room': 'TEST', 'name': 'Clock'})
        schedule = proposed['id']
        view = self.rooms.relay_view(self.owner['tenant'], self.owner['subject'], schedule)
        self.rooms.relay_decision(self.owner['tenant'], self.owner['subject'], schedule, 'approve', view['digest'])
        self.finish(self.woken(schedule), 'Thu Oct 11 10:20 UTC 2026', discarded=['Discarded date.'])
        posts = self.rooms.history(self.owner['tenant'], self.other, self.room)['posts']
        self.assertEqual(posts[-1]['shared_routine'], 'Clock')


    def test_a_room_turn_names_only_its_own_room(self):
        # Naming the room the turn is in adds nothing; another room is refused.
        turn = {'id': 'turn-1', 'room': self.room, 'tenant': self.owner['tenant'], 'asker': self.owner['subject']}
        with patch.object(self.rooms, 'propose_routine', return_value={'state': 'approval'}) as propose:
            for name, refused in (('TEST', False), ('the TEST room', False), ('Elsewhere', True), (7, True)):
                result = self.service.room_routine_effect(self.effects, self.rooms, turn, 'schedule.propose',
                                                          {'spec': {'prompt': 'x', 'due': 300, 'room': name}}, {})
                with self.subTest(name=name):
                    self.assertEqual('omit room' in str(result.get('refused', '')), refused)
        self.assertEqual([call.args[1] for call in propose.call_args_list], [{'prompt': 'x', 'due': 300}] * 2)


@current
class RelayDueTests(ContentServiceFixture, TestCase):
    """The content service holds back a routine whose room is not approved."""

    def setUp(self):
        RelayEffectTests.setUp(self)
        from .conversation_service import ConversationService
        self.expired = []
        self.service = SimpleNamespace(schedules=self.schedules, rooms=self.rooms, wall=lambda: NOW + 301,
                                       reconcile_schedules=lambda *args, **kwargs: None, access=lambda digest: None)
        self.service.end_finished_relays = lambda now: ConversationService.end_finished_relays(self.service, now)
        self.due = lambda: ConversationService.wake(self.service, 'schedule.due', {'action': 'schedule.due'})

    propose = RelayEffectTests.propose

    def test_an_unapproved_routine_does_not_wake_and_moves_on_and_a_gone_room_ends_it(self):
        schedule = self.propose({'prompt': 'Run date.', 'due': 300, 'every': 300, 'room': 'TEST'})['id']
        self.assertEqual(self.due(), [])
        row = self.schedules.pending()[0]
        self.assertEqual((row['due'], row['state'], row['fired_count']), (NOW + 600, 'pending', 0))
        self.rooms.sync(self.owner['tenant'], [], now=NOW)
        self.content_rows('UPDATE schedules SET due=? WHERE id=?', (NOW + 300, schedule))
        self.assertEqual(self.due(), [])
        self.assertEqual(self.content_rows('SELECT state, reason FROM schedules WHERE id=?',
                                                   (schedule,)).fetchone()[:], ('expired', 'room-gone'))

    def state(self, schedule):
        return tuple(self.content_rows('SELECT state, reason FROM schedules WHERE id=?', (schedule,)).fetchone())


    def test_a_finished_routine_ends_its_relay_and_frees_the_owners_relay_limit(self):
        # Only an explicit cancel ended a relay, so finished ones counted forever.
        from .room_store import RELAYS_PER_OWNER
        from .schedule_store import FIRED_GRACE_SECONDS
        def propose(spec):
            self.conversation = str(uuid4())  # A conversation holds at most eight pending routines.
            return self.propose(spec)
        once, missed, suspended, *rest = [
            propose({'prompt': f'Run date {index}.', 'due': 3000, **({'every': 300} if index else {}),
                     'room': 'TEST'})['id'] for index in range(RELAYS_PER_OWNER)]
        self.assertIn('most routines posting', propose({'prompt': 'One more.', 'due': 3000, 'room': 'TEST'})['refused'])
        for schedule in (once, missed, suspended):
            view = self.rooms.relay_view(self.owner['tenant'], self.owner['subject'], schedule)
            self.rooms.relay_decision(self.owner['tenant'], self.owner['subject'], schedule, 'approve', view['digest'])
        message = str(uuid4())
        self.schedules.fired(once, message, now=NOW + 3000)
        self.schedules.expire(missed, 'missed')
        self.content_rows("UPDATE schedules SET state='expired', reason='bot-suspended' WHERE id=?", (suspended,))
        self.service.wall = lambda: NOW + 3000
        self.due()
        # The one-time run may still finish and post, so its relay stands for now.
        self.assertEqual([self.rooms.relay_state(item) for item in (once, missed, suspended)],
                         ['active', 'ended', 'ended'])
        from .bot_effects import BotEffectsService
        store = one_turn(message, chunks=['Thu Oct 11 10:50 UTC 2026'], outcome='completed')
        BotEffectsService.publish_relay_answer(self.effects, store, self.owner, self.conversation, message)
        self.assertEqual(len(self.rooms.history(self.owner['tenant'], self.other, self.room)['posts']), 1)
        # ADR 0131, amendment: no continuation follows, so the woken turn's grace alone.
        self.service.wall = lambda: NOW + 3000 + FIRED_GRACE_SECONDS - 1
        self.due()
        self.assertEqual(self.rooms.relay_state(once), 'active')
        self.service.wall = lambda: NOW + 3000 + FIRED_GRACE_SECONDS
        self.due()
        self.assertEqual(self.rooms.relay_state(once), 'ended')
        self.assertEqual({row[0]: row[1] for row in self.content_rows(
            'SELECT id, reason FROM relays WHERE id IN (?,?,?)', (once, missed, suspended))},
            {once: 'done', missed: 'missed', suspended: 'bot-suspended'})
        self.assertEqual([self.rooms.relay_state(item) for item in rest], ['approval'] * len(rest))
        self.assertIn('room', propose({'prompt': 'One more.', 'due': 3000, 'room': 'TEST'}))


@current
class RelayOwnerActionTests(ContentServiceFixture, TestCase):
    """The owner's approval through the content service, and the bot's note of the owner's rooms."""

    def setUp(self):
        RelayEffectTests.setUp(self)
        from .conversation_service import ConversationService
        self.changes = []
        self.content = SimpleNamespace(schedules=self.schedules, rooms=self.rooms, capabilities=None, wall=lambda: NOW,
                                       changed=lambda owner, conversation: self.changes.append(conversation))
        self.decide = lambda **values: ConversationService.schedule_room(
            self.content, self.owner, {'conversation': self.conversation, **values})

    propose = RelayEffectTests.propose

    def test_the_owner_approves_or_cancels_only_a_routine_of_this_conversation(self):
        schedule = self.propose({'prompt': 'Run date.', 'due': 300, 'every': 300, 'room': 'TEST'})['id']
        digest = self.rooms.relay_view(self.owner['tenant'], self.owner['subject'], schedule)['digest']
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            from .conversation_service import ConversationService
            ConversationService.schedule_room(self.content, self.owner, {
                'conversation': str(uuid4()), 'schedule': schedule, 'decision': 'approve', 'digest': digest})
        self.assertTrue(self.decide(schedule=schedule, decision='approve', digest=digest)['approved'])
        self.assertEqual(self.rooms.relay_state(schedule), 'active')
        self.assertEqual(self.decide(schedule=schedule, decision='cancel'), {'state': 'ended'})
        self.assertEqual(self.schedules.list(self.owner, self.conversation), [])
        self.assertEqual(self.changes, [self.conversation, self.conversation])


    def test_the_private_bot_is_told_the_owners_rooms_by_name_and_a_room_turn_is_not(self):
        from .bot_effects import BotEffectsService
        effects = SimpleNamespace(content=self.content, capabilities=None, _relay_run_note=lambda rooms, message: '')
        note = BotEffectsService._rooms_note_text(effects, self.owner)
        self.assertIn('The user is in these rooms on this platform: "TEST".', note)
        # The open edition names no chat service; an edition gives its own words (workspaces.model_wording).
        from .model_wording import wording
        self.assertIn(f'of their company, not {wording("chat_space")}. When', note)
        from .model_wording import WORDING
        self.assertEqual(wording('chat_space') == WORDING['chat_space'], 'not a space in another chat service.' in note)
        self.assertIn('Never show identifiers, tool names, tool arguments or how the tools work.', note)
        self.assertIn('one or two plain sentences', note)
        # Decision D: the room names are kept until a write of the room store commits.
        with patch.object(self.rooms, 'relay_rooms', wraps=self.rooms.relay_rooms) as listed:
            self.assertEqual(BotEffectsService._rooms_note_text(effects, self.owner), note)
            self.assertEqual(listed.call_count, 0)
            mark = self.rooms.write_mark
            self.rooms.sync(self.owner['tenant'], [{
                'id': self.room, 'name': 'Renamed', 'visibility': 'company', 'instructions': '', 'instructions_version': 0,
                'members': [{'subject': self.owner['subject'], 'name': 'Alex'}, {'subject': self.other, 'name': 'Sam'}],
                'bots': []}], now=NOW)
            self.assertGreater(self.rooms.write_mark, mark)
            self.assertIn('these rooms on this platform: "Renamed".', BotEffectsService._rooms_note_text(effects, self.owner))
            self.assertEqual(listed.call_count, 1)
        self.assertEqual(BotEffectsService._rooms_note_text(effects, {**self.owner, 'subject': str(uuid4())}), '')
        effects.capabilities = {'shared_publication': False}
        self.assertEqual(BotEffectsService._rooms_note_text(effects, self.owner), '')


@current
class RelayRunNoteTests(ContentServiceFixture, TestCase):
    """A run of a routine that posts to a room is told the platform posts its answer."""

    def setUp(self):
        RelayEffectTests.setUp(self)

    propose = RelayEffectTests.propose

    def test_a_relay_run_is_told_not_to_post_and_another_turn_gets_the_room_list(self):
        from .bot_effects import BotEffectsService
        schedule = self.propose({'prompt': 'Run the date command.', 'due': 300, 'every': 300, 'room': 'TEST'})['id']
        message = str(uuid4())
        self.schedules.fired(schedule, message, now=NOW + 300)
        effects = SimpleNamespace(content=SimpleNamespace(rooms=self.rooms, schedules=self.schedules), capabilities=None)
        effects._relay_run_note = lambda rooms, message: BotEffectsService._relay_run_note(effects, rooms, message)
        note = BotEffectsService._rooms_note_text(effects, self.owner, message)
        self.assertIn('the platform posts to the room "TEST"', note)
        self.assertIn('Do not post it yourself', note)
        self.assertIn('do not set up, change or cancel routines in this run', note)
        from .model_wording import wording
        self.assertIn(f'look for the room in {wording("chat_services")}, and', note)
        other = BotEffectsService._rooms_note_text(effects, self.owner, str(uuid4()))
        self.assertIn('The user is in these rooms on this platform: "TEST".', other)
        # An ended routine's run is an ordinary turn again.
        self.rooms.end_relay(schedule, 'canceled', now=NOW)
        self.assertNotIn('Do not post it yourself', BotEffectsService._rooms_note_text(effects, self.owner, message))


@current
class RelayLiveFindingTests(ContentServiceFixture, TestCase):
    """Live findings of 2026-10-11: a plain repeat, and a platform room read as Example Chat."""

    def setUp(self):
        RelayEffectTests.setUp(self)

    propose = RelayEffectTests.propose

    def test_every_seconds_alone_is_a_plain_repeat_starting_one_interval_from_now(self):
        import json
        from .schedule_tools import ScheduleToolExecutor
        calls = []
        executor = ScheduleToolExecutor(lambda grant, action, **values: calls.append(values) or {'id': 'x'})
        executor.execute({}, {}, {'name': 'schedule.propose', 'arguments': {
            'prompt': 'Run the date command and give its output.', 'every_seconds': 300, 'room': 'TEST'}})
        self.assertEqual(calls[0]['spec'], {'prompt': 'Run the date command and give its output.',
                                            'every': 300, 'room': 'TEST'})
        # A whole number sent as a string is seconds (iteration 779).
        executor.execute({}, {}, {'name': 'schedule.propose', 'arguments': {'prompt': 'p', 'every_seconds': '300'}})
        self.assertEqual(calls[-1]['spec'], {'prompt': 'p', 'every': 300})
        executor.execute({}, {}, {'name': 'schedule.propose', 'arguments': {'prompt': 'p', 'every_seconds': 300.0}})
        self.assertEqual(calls[-1]['spec'], {'prompt': 'p', 'every': 300})
        refused = json.loads(executor.execute({}, {}, {'name': 'schedule.propose', 'arguments': {'prompt': 'x'}}))
        self.assertIn('every_seconds alone for a plain repeat', refused['refused'])
        # A fraction, a negative number or a word is refused for what it is.
        for value in (300.5, -300, 0, '-300', '5 minutes', True):
            with self.subTest(every_seconds=value):
                refused = json.loads(executor.execute({}, {}, {'name': 'schedule.propose', 'arguments': {
                    'prompt': 'x', 'every_seconds': value}}))
                self.assertIn('every_seconds as a positive whole number of seconds', refused['refused'])
        self.assertEqual(len(calls), 3)
        # The store takes it: the first run one interval from now, every five minutes.
        schedule = self.propose({**calls[0]['spec']})
        self.assertEqual((schedule['every_seconds'], schedule['room']['name']), (300.0, 'TEST'))
        self.assertEqual(schedule['due'], rfc3339(NOW + 300))
