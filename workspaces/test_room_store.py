"""ADR 0133 slice 1b: the room store's membership, audience, and posts."""
from contextlib import contextmanager
import hashlib
import os
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from psycopg import sql

from .firecracker import ProviderDenied
from .room_records_postgresql import PostgreSQLRoomRecords
from .room_store import HISTORY_LIMIT, POST_LIMIT, RoomStore
from .runtime_postgresql_schema import forget_verified_schemas
from testing.edition_test_support import as_open_edition
from testing.service_schema_test_support import ContentServiceFixture
from control_plane import dezk_env


NATIVE = (settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'
          and bool(dezk_env.get('DEZK_TEST_POSTGRESQL_CA')))
# Rooms are only in the content database.
current = skipUnless(NATIVE, 'Requires isolated verified-TLS PostgreSQL.')


@current
class RoomStoreTests(ContentServiceFixture, TestCase):
    def other_store(self):
        return RoomStore.from_records(PostgreSQLRoomRecords(self.content_records()))

    def test_independent_posts_get_distinct_contiguous_sequences(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        self.store.sync(self.tenant, [self.record([self.sales])])
        other = self.other_store()
        self.addCleanup(other.close)
        barrier = Barrier(2)
        def post(store):
            barrier.wait(timeout=5)
            return store.post(self.tenant, self.sales, self.room, str(uuid4()), 'Concurrent post', now=10)
        with ThreadPoolExecutor(max_workers=2) as pool:
            posts = list(pool.map(post, (self.store, other)))
        self.assertEqual(sorted(post['sequence'] for post in posts), [0, 1])
        self.assertEqual(len({post['id'] for post in posts}), 2)

    def test_conflicting_tenant_publication_keeps_both_original_room_sets(self):
        self.store.sync(self.tenant, [self.record([self.sales])])
        other_room = str(uuid4())
        self.store.sync(self.other_tenant, [self.record([self.sales], id=other_room)])
        with self.assertRaises(ProviderDenied):
            self.store.sync(self.other_tenant, [self.record([self.sales])])
        self.assertEqual([room['id'] for room in self.store.visible(self.tenant, self.sales)], [self.room])
        self.assertEqual([room['id'] for room in self.store.visible(self.other_tenant, self.sales)], [other_room])

    def setUp(self):
        self.store = self.current_rooms()
        self.tenant, self.other_tenant = str(uuid4()), str(uuid4())
        self.sales, self.finance, self.auditor = str(uuid4()), str(uuid4()), str(uuid4())
        self.room = str(uuid4())

    def record(self, members, bots=(), **changes):
        names = {self.sales: 'Sales', self.finance: 'Finance', self.auditor: 'Auditor'}
        value = {'id': self.room, 'name': 'Deals', 'visibility': 'company', 'instructions': '',
                 'instructions_version': 0, 'members': [{'subject': s, 'name': names[s]} for s in members],
                 'bots': list(bots)}
        value.update(changes)
        return value

    def test_only_a_current_member_sees_a_room_and_only_in_their_own_company(self):
        self.store.sync(self.tenant, [self.record([self.sales, self.finance])])
        self.assertEqual([room['name'] for room in self.store.visible(self.tenant, self.sales)], ['Deals'])
        self.assertEqual(self.store.visible(self.tenant, self.auditor), [])
        self.assertEqual(self.store.visible(self.other_tenant, self.sales), [])
        for tenant, subject in ((self.tenant, self.auditor), (self.other_tenant, self.sales)):
            with self.subTest(subject=subject), self.assertRaisesRegex(ProviderDenied, 'not found'):
                self.store.history(tenant, subject, self.room)
            with self.subTest(post=subject), self.assertRaisesRegex(ProviderDenied, 'not found'):
                self.store.post(tenant, subject, self.room, str(uuid4()), 'hello')
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.history(self.tenant, self.sales, str(uuid4()))

    def test_history_follows_membership_and_each_post_keeps_its_audience(self):
        self.store.sync(self.tenant, [self.record([self.sales])])
        first = self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'Before Finance joined', now=1.0)
        self.assertEqual((first['sequence'], first['author_kind'], first['author_name']), (0, 'member', 'Sales'))
        self.store.sync(self.tenant, [self.record([self.sales, self.finance])])
        second = self.store.post(self.tenant, self.finance, self.room, str(uuid4()), 'Hello from Finance', now=2.0)
        self.assertEqual(second['sequence'], 1)
        self.assertEqual([post['text'] for post in self.store.history(self.tenant, self.sales, self.room)['posts']],
                         ['Before Finance joined', 'Hello from Finance'])
        # A new member does not see the earlier post whose audience did not include them.
        self.assertEqual([post['text'] for post in self.store.history(self.tenant, self.finance, self.room)['posts']],
                         ['Hello from Finance'])
        # A member who leaves loses the room; the posts keep their audience.
        self.store.sync(self.tenant, [self.record([self.sales])])
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.history(self.tenant, self.finance, self.room)
        self.assertEqual(len(self.store.history(self.tenant, self.sales, self.room)['posts']), 2)
        # A room the control plane no longer lists is gone for everyone.
        self.store.sync(self.tenant, [])
        self.assertEqual(self.store.visible(self.tenant, self.sales), [])
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.history(self.tenant, self.sales, self.room)

    def test_a_post_is_bounded_and_idempotent_on_its_request(self):
        self.store.sync(self.tenant, [self.record([self.sales])])
        request = str(uuid4())
        first = self.store.post(self.tenant, self.sales, self.room, request, 'Once')
        self.assertEqual(self.store.post(self.tenant, self.sales, self.room, request, 'Once'), first)
        with self.assertRaisesRegex(ProviderDenied, 'conflicts'):
            self.store.post(self.tenant, self.sales, self.room, request, 'Twice')
        for text in ('', 'x' * (POST_LIMIT + 1), 7, None):
            with self.subTest(text=text), self.assertRaises(ProviderDenied):
                self.store.post(self.tenant, self.sales, self.room, str(uuid4()), text)
        with self.assertRaises(ProviderDenied):
            self.store.post(self.tenant, self.sales, self.room, 'not-a-request', 'text')
        self.assertEqual(len(self.store.history(self.tenant, self.sales, self.room)['posts']), 1)
        for _ in range(HISTORY_LIMIT + 5):
            self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'more')
        self.assertEqual(len(self.store.history(self.tenant, self.sales, self.room)['posts']), HISTORY_LIMIT)
        self.assertEqual(len(self.store.history(self.tenant, self.sales, self.room, limit=3)['posts']), 3)
        with self.assertRaises(ProviderDenied):
            self.store.history(self.tenant, self.sales, self.room, limit=0)

    def test_the_publication_is_a_closed_shape(self):
        bot = {'id': str(uuid4()), 'owner': self.finance, 'bot': str(uuid4()), 'owner_name': 'Finance',
               'profile': [], 'profile_version': 0}
        self.store.sync(self.tenant, [self.record([self.sales, self.finance], bots=[bot])])
        room = self.store.visible(self.tenant, self.sales)[0]
        self.assertEqual(room['bots'], [bot])
        self.assertEqual([m['name'] for m in room['members']], ['Sales', 'Finance'])
        bad = [self.record([self.sales], visibility='public'), self.record([self.sales], instructions_version=-1),
               self.record([self.sales], extra=1), {**self.record([self.sales]), 'members': [{'subject': 'x', 'name': 'y'}]},
               self.record([self.sales], bots=[{'id': str(uuid4())}]), self.record([self.sales], name='n' * 65), 'room']
        for item in bad:
            with self.subTest(item=str(item)[:40]), self.assertRaises(ProviderDenied):
                self.store.sync(self.tenant, [item])
        with self.assertRaises(ProviderDenied):
            self.store.sync(self.tenant, [self.record([self.sales]), self.record([self.sales])])
        with self.assertRaises(ProviderDenied):
            self.store.sync('tenant', [])
        # A refused publication leaves the previous copy in place.
        self.assertEqual(len(self.store.visible(self.tenant, self.sales)), 1)


@current
class RoomTurnStoreTests(ContentServiceFixture, TestCase):
    record = RoomStoreTests.record
    """The room turn records: mention, binding, wake, answer, and bounds."""

    def setUp(self):
        RoomStoreTests.setUp(self)
        self.room_bot = {'id': str(uuid4()), 'owner': self.finance, 'bot': str(uuid4()), 'owner_name': 'Finance',
                         'profile': [], 'profile_version': 0}
        self.store.sync(self.tenant, [self.record([self.sales, self.finance], bots=[self.room_bot],
                                                  instructions='Answer in one line.', instructions_version=2)])

    def ask(self, text='What is the invoice status?', **changes):
        return self.store.post(self.tenant, self.sales, self.room, str(uuid4()), text, now=10.0,
                               ask=self.room_bot['id'], bot_name='Ledger', **changes)

    def test_a_turn_past_its_authority_window_ends_and_the_room_is_told(self):
        # Two turns stood "running" from 9 to 13 October 2026 after their
        # authority ended; the publisher retried them every cycle.
        from .room_store import TURN_EXPIRY_SECONDS
        post = self.ask()
        turn = post['turn']
        self.store.bind(turn, 'a' * 64, str(uuid4()))
        self.store.woken(turn, str(uuid4()), str(uuid4()))
        self.assertEqual([t['id'] for t in self.store.standing(now=10.0 + TURN_EXPIRY_SECONDS - 1)], [turn])
        later = 10.0 + TURN_EXPIRY_SECONDS + 1
        # Expired now, it stands only for the wind-down grace, then not at all.
        self.assertEqual([t['id'] for t in self.store.standing(now=later)], [turn])
        self.assertEqual(self.store.turn(turn)['state'], 'failed')
        self.assertEqual(self.content_rows('SELECT reason FROM turns WHERE id=?', (turn,)).fetchone()[0], 'expired')
        self.assertEqual(self.store.standing(now=later + 400), [])
        history = self.store.history(self.tenant, self.sales, self.room)
        self.assertEqual(history['pending'], [])
        self.assertIn('couldn\u2019t answer this', history['posts'][-1]['text'])

    def test_a_mention_starts_one_turn_the_publisher_binds_and_a_host_wakes(self):
        self.store.post(self.tenant, self.finance, self.room, str(uuid4()), 'Earlier context', now=1.0)
        post = self.ask()
        turn = self.store.turn(post['turn'])
        self.assertEqual((turn['state'], turn['owner'], turn['bot'], turn['bot_name'], turn['asker'],
                          turn['instructions_version']),
                         ('requested', self.finance, self.room_bot['bot'], 'Ledger', self.sales, 2))
        self.assertEqual([t['bot_name'] for t in self.store.history(self.tenant, self.sales, self.room)['pending']], ['Ledger'])
        self.assertEqual([t['id'] for t in self.store.standing(now=11.0)], [turn['id']])
        self.assertEqual(self.store.due(), [])
        workspace = str(uuid4())
        self.store.bind(turn['id'], 'a' * 64, workspace)
        self.assertEqual([t['id'] for t in self.store.due()], [turn['id']])
        with self.assertRaisesRegex(ProviderDenied, 'conflicts'):
            self.store.bind(turn['id'], 'b' * 64, str(uuid4()))
        self.store.bind(turn['id'], 'b' * 64, workspace)  # a re-enrolment keeps the workspace
        prompt = self.store.prompt(self.store.turn(turn['id']))
        self.assertIn('room "Deals" on behalf of Finance, as their agent "Ledger"', prompt)
        self.assertIn('Room instructions (version 2): Answer in one line.', prompt)
        self.assertIn('[Finance]: Earlier context\n[Sales (asking you)]: What is the invoice status?', prompt)
        self.assertIn('no other files and no other sources', prompt)
        self.assertIn('call schedule.propose', prompt)
        self.assertIn('Sales asked you there', prompt)
        self.assertNotIn('is your owner', prompt)
        own = self.store.prompt({**self.store.turn(turn['id']), 'asker': self.store.turn(turn['id'])['owner']})
        self.assertIn('Finance asked you there and is your owner.', own)
        self.assertIn('the card is theirs to approve', own)
        self.assertIn('do not refuse because the asker is not your owner', prompt)
        self.assertIn('You have no terminal', prompt)
        # The host's room.wake writes the turn into a new conversation of the owner. It asks
        # again every 5 seconds, and each refused attempt left a conversation.
        from types import SimpleNamespace
        from .conversation_service import ConversationService
        owner = {'subject': self.finance, 'tenant': self.tenant, 'workspace': workspace}
        allowed = SimpleNamespace(authorize=lambda *args: True, resolve_key=lambda *args: b'k' * 32)
        service = SimpleNamespace(
            rooms=self.store, turn_observer=None, bots=None, wall=lambda: 12.0,
            access=lambda digest: ({'payload': {'owner': owner, 'permission_revision': 1}}, allowed),
            open_conversation=lambda tenant, **_: self.current_conversations(tenant),
            changed=lambda *args: None, room_changed=lambda *args, **kwargs: None,
            consumer=SimpleNamespace(check=lambda content: None))
        wake = {'action': 'room.wake', 'turn': turn['id'], 'request': str(uuid4())}
        conversations = lambda: self.content_rows('SELECT count(*) FROM conversation_bots WHERE subject=?',
                                                  (self.finance,)).fetchone()[0]
        for step, refusal in (('prompt', 'Room not found.'), ('woken', 'Busy.')):
            with self.subTest(step=step), patch.object(self.store, step, side_effect=ProviderDenied(refusal)):
                with self.assertRaisesRegex(ProviderDenied, refusal):
                    ConversationService.room_turns(service, 'room.wake', wake)
        woken = ConversationService.room_turns(service, 'room.wake', wake)
        conversation, message = woken['conversation'], woken['message']
        self.assertEqual(conversations(), 1)
        self.assertEqual(self.store.turn_for(conversation, message)['state'], 'running')
        # ADR 0148 test 11: the host charges the turn to the member who asked, not the bot's owner.
        # Note: room.payer is the former name of room.turn, with its former answer, for one release.
        asker = lambda c, m, action='room.turn': ConversationService.room_turns(
            SimpleNamespace(rooms=self.store), action, {'action': action, 'conversation': c, 'message': m})
        self.assertEqual(asker(conversation, message), {'asker': self.sales, 'turn': post['turn']})
        self.assertEqual(asker(conversation, str(uuid4())), {'asker': None, 'turn': None})  # an ordinary turn
        self.assertEqual(asker(conversation, message, 'room.payer'), {'payer': self.sales, 'turn': post['turn']})
        self.assertEqual(self.store.due(), [])
        with self.assertRaisesRegex(ProviderDenied, 'not due'):
            self.store.woken(turn['id'], conversation, message)
        # A restarted controller deletes a finished turn's workspace; a running turn's stays.
        finished = lambda: ConversationService.room_turns(service, 'room.finished', {'action': 'room.finished'})
        self.assertEqual(finished(), [])
        answer = self.store.answered(turn['id'], 'Paid on the 3rd.', now=20.0)
        self.assertEqual(finished(), [{'turn': turn['id'], 'owner': owner}])
        self.assertEqual(self.store.finished_workspaces(now=20.0 + 24 * 3600 + 1), [])
        self.assertEqual((answer['author_kind'], answer['author_name'], answer['text']), ('bot', 'Ledger', 'Paid on the 3rd.'))
        history = self.store.history(self.tenant, self.sales, self.room)
        self.assertEqual([p['text'] for p in history['posts']][-2:], ['What is the invoice status?', 'Paid on the 3rd.'])
        self.assertEqual(history['pending'], [])
        self.assertEqual([t['id'] for t in self.store.standing(now=21.0)], [turn['id']])  # the wind-down grace
        self.assertEqual(self.store.standing(now=21.0 + 400), [])
        with self.assertRaisesRegex(ProviderDenied, 'not running'):
            self.store.answered(turn['id'], 'Again')
        # Asking again with the same request is the same post and turn.
        again = self.store.post(self.tenant, self.sales, self.room, post['id'] and self.content_rows(
            'SELECT request FROM posts WHERE id=?', (post['id'],)).fetchone()[0], 'What is the invoice status?',
            ask=self.room_bot['id'], bot_name='Ledger')
        self.assertEqual(again['turn'], turn['id'])
        # An earlier post shows whom it asked, so a turn does not do another agent's request.
        clerk = {**self.room_bot, 'id': str(uuid4()), 'bot': str(uuid4()), 'owner': self.sales, 'owner_name': 'Sales'}
        self.store.sync(self.tenant, [self.record([self.sales, self.finance], bots=[self.room_bot, clerk],
                                                  instructions='Answer in one line.', instructions_version=2)])
        self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'Set up the watcher', now=30.0,
                        ask=clerk['id'], bot_name='Clerk')
        later = self.store.prompt(self.store.turn(self.ask('And the next invoice?')['turn']))
        self.assertIn('[Sales (asked you earlier)]: What is the invoice status?\n[Ledger (agent)]: Paid on the 3rd.\n'
                      '[Sales (asked another agent)]: Set up the watcher\n[Sales (asking you)]: And the next invoice?',
                      later)
        self.assertIn('Do only what the post marked (asking you) asks.', later)

    def test_an_answer_from_the_owners_sources_waits_for_their_review_of_text_and_audience(self):
        sourced = {**self.room_bot, 'profile': ['drive', 'mail'], 'profile_version': 1}
        self.store.sync(self.tenant, [self.record([self.sales, self.finance], bots=[sourced],
                                                  instructions='', instructions_version=0)])
        post = self.ask()
        turn = self.store.turn(post['turn'])
        self.assertEqual((turn['profile'], turn['profile_version']), (['drive', 'mail'], 1))
        prompt = self.store.prompt(turn)
        self.assertIn("connected services: drive, mail", prompt)
        self.assertIn('reviews your exact answer', prompt)
        self.store.bind(turn['id'], 'a' * 64, str(uuid4()))
        self.store.woken(turn['id'], str(uuid4()), str(uuid4()))
        waiting = self.store.await_consent(turn['id'], 'Acme owes 12,000 (from Drive: invoices.xlsx).', now=20.0, read=['drive'])
        self.assertEqual(sorted(waiting['audience']), sorted([self.sales, self.finance]))
        # The asker sees that the answer awaits review; only the owner sees its text.
        asker = self.store.history(self.tenant, self.sales, self.room)['pending'][0]
        self.assertEqual(asker['state'], 'consent')
        self.assertNotIn('answer', asker)
        owner = self.store.history(self.tenant, self.finance, self.room)['pending'][0]
        self.assertEqual((owner['answer'], sorted(owner['audience'])), ('Acme owes 12,000 (from Drive: invoices.xlsx).', ['Finance', 'Sales']))
        self.assertEqual(owner['read'], ['drive'])
        self.assertEqual(len(self.store.history(self.tenant, self.sales, self.room)['posts']), 1)
        # Only the owner decides; a changed audience is refused for a fresh review.
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.consent(self.tenant, self.sales, turn['id'], 'approve')
        with self.assertRaises(ProviderDenied):
            self.store.consent(self.tenant, self.finance, turn['id'], 'later')
        # The service names the room whose membership it checked; the turn is not found in another room.
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.consent(self.tenant, self.finance, turn['id'], 'approve', room='another-room')
        self.store.sync(self.tenant, [self.record([self.sales, self.finance, self.auditor], bots=[sourced])])
        changed = self.store.consent(self.tenant, self.finance, turn['id'], 'approve', now=30.0, room=self.room)
        self.assertEqual((changed['posted'], changed['audience_changed'], sorted(changed['audience'])),
                         (False, True, ['Auditor', 'Finance', 'Sales']))
        self.assertEqual(self.store.turn(turn['id'])['state'], 'consent')
        approved = self.store.consent(self.tenant, self.finance, turn['id'], 'approve', now=31.0)
        self.assertEqual((approved['posted'], approved['post']['author_kind'], approved['post']['text']),
                         (True, 'bot', 'Acme owes 12,000 (from Drive: invoices.xlsx).'))
        self.assertEqual(self.store.turn(turn['id'])['state'], 'answered')
        # The new member is in the audience the owner approved.
        self.assertEqual([p['text'] for p in self.store.history(self.tenant, self.auditor, self.room)['posts']],
                         ['Acme owes 12,000 (from Drive: invoices.xlsx).'])
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.consent(self.tenant, self.finance, turn['id'], 'approve')
        # Declining tells the room only that the bot did not answer.
        second = self.ask('And last quarter?')
        self.store.bind(second['turn'], 'b' * 64, str(uuid4()))
        self.store.woken(second['turn'], str(uuid4()), str(uuid4()))
        self.store.await_consent(second['turn'], 'Secret numbers', now=40.0)
        self.assertEqual(self.store.consent(self.tenant, self.finance, second['turn'], 'decline', now=41.0),
                         {'posted': False, 'declined': True})
        last = self.store.history(self.tenant, self.sales, self.room)['posts'][-1]
        self.assertEqual((last['author_kind'], last['text']), ('notice', 'Ledger couldn\u2019t answer this. Ask again, or ask another agent.'))
        # The notice names the question it is for, so the thread shows it there.
        self.assertEqual(last['reply_to'], second['id'])
        self.assertNotIn('Secret numbers', str(self.store.history(self.tenant, self.sales, self.room)))

    def test_a_turn_that_ends_without_an_answer_tells_the_room_only_that(self):
        post = self.ask()
        self.store.bind(post['turn'], 'a' * 64, str(uuid4()))
        self.store.woken(post['turn'], str(uuid4()), str(uuid4()))
        self.assertEqual(self.store.turn_by_message(self.store.turn(post['turn'])['message'])['id'], post['turn'])
        self.store.failed(post['turn'], 'round_limit', now=30.0)
        last = self.store.history(self.tenant, self.finance, self.room)['posts'][-1]
        self.assertEqual((last['author_kind'], last['text'], last['reply_to']), ('notice', 'Ledger couldn\u2019t answer this. Ask again, or ask another agent.', post['id']))
        # A member's own post names nothing it replies to.
        self.assertNotIn('reply_to', self.store.history(self.tenant, self.finance, self.room)['posts'][0])
        self.assertEqual(self.store.turn(post['turn'])['state'], 'failed')

    def test_only_an_accepted_bot_of_the_room_can_be_asked_and_the_day_is_bounded(self):
        with self.assertRaisesRegex(ProviderDenied, 'agent not found'):
            self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'Hi', ask=str(uuid4()))
        with self.assertRaises(ProviderDenied):
            self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'Hi', ask='not-an-id')
        from .room_store import TURNS_PER_ROOM_PER_DAY
        for _ in range(TURNS_PER_ROOM_PER_DAY):
            self.ask()
        with self.assertRaisesRegex(ProviderDenied, 'limit'):
            self.ask()
        self.assertEqual(len(self.store.history(self.tenant, self.sales, self.room)['pending']), TURNS_PER_ROOM_PER_DAY)
        # The bot leaving the room ends nothing already asked; the control plane ends the authority.
        self.store.sync(self.tenant, [self.record([self.sales, self.finance])])
        with self.assertRaisesRegex(ProviderDenied, 'agent not found'):
            self.store.bot_in(self.tenant, self.sales, self.room, self.room_bot['id'])


@current
class RoomMultiAskTests(ContentServiceFixture, TestCase):
    """ADR 0178: one post asks up to four bots, one turn each, all or nothing; an
    answer follows its question; a hand-off quotes only a posted answer."""
    record = RoomStoreTests.record

    def setUp(self):
        RoomStoreTests.setUp(self)
        def bot(owner, name):
            return {'id': str(uuid4()), 'owner': owner, 'bot': str(uuid4()), 'owner_name': name,
                    'profile': [], 'profile_version': 0}
        self.bots = [bot(self.finance, 'Finance'), bot(self.finance, 'Finance'), bot(self.auditor, 'Auditor'),
                     bot(self.sales, 'Sales'), bot(self.auditor, 'Auditor')]
        self.store.sync(self.tenant, [self.record([self.sales, self.finance, self.auditor], bots=self.bots)])

    def post(self, asks, request=None, text='Compare the indemnity caps.', **changes):
        return self.store.post(self.tenant, self.sales, self.room, request or str(uuid4()), text, now=10.0,
                               asks=[bot['id'] for bot in asks], bot_names={bot['id']: 'Bot' for bot in asks}, **changes)

    def turns(self, post):
        return [self.store.turn(identifier) for identifier in post['turns']]

    def test_one_post_starts_one_turn_per_asked_bot_up_to_four_and_the_asker_pays_each(self):
        post = self.post(self.bots[:4])
        self.assertEqual(len(post['turns']), 4)
        self.assertNotIn('turn', post)
        rows = self.turns(post)
        self.assertEqual([row['room_bot'] for row in rows], [bot['id'] for bot in self.bots[:4]])
        self.assertTrue(all(row['asker'] == self.sales and row['state'] == 'requested' for row in rows))
        with self.assertRaisesRegex(ProviderDenied, 'at most 4'):
            self.post(self.bots)
        with self.assertRaisesRegex(ProviderDenied, 'once'):
            self.post([self.bots[0], self.bots[0]])
        with self.assertRaisesRegex(ProviderDenied, 'not both'):
            self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'x', ask=self.bots[0]['id'],
                            asks=[self.bots[1]['id']])
        # A single ask still answers with its one turn.
        single = self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'x', ask=self.bots[0]['id'])
        self.assertEqual(single['turns'], [single['turn']])

    def test_a_replay_returns_every_turn_and_a_changed_set_of_bots_conflicts(self):
        request = str(uuid4())
        first = self.post(self.bots[:3], request=request)
        self.assertEqual(self.post(self.bots[:3], request=request)['turns'], first['turns'])
        with self.assertRaisesRegex(ProviderDenied, 'conflicts'):
            self.post(self.bots[:2], request=request)
        self.assertEqual(len(self.turns(first)), 3)


    def test_a_hand_off_quotes_only_a_posted_answer_that_reached_everyone_involved(self):
        post = self.post([self.bots[0]])
        self.content_rows("UPDATE turns SET state='running' WHERE id=?", (post['turns'][0],))
        answer = self.store.answered(post['turns'][0], 'Birch caps at one times fees.', now=20.0)
        handoff = self.post([self.bots[2]], text='Is that right?', quote=answer['id'])
        self.assertEqual(handoff['quoted'], answer['id'])
        turn = dict(self.content_rows('SELECT * FROM turns WHERE id=?', (handoff['turns'][0],)).fetchone())
        prompt = self.store.prompt(turn)
        self.assertIn('(agent; the answer this question asks about)]: Birch caps at one times fees.', prompt)
        # A member's post is not an answer.
        with self.assertRaisesRegex(ProviderDenied, 'cannot be quoted'):
            self.post([self.bots[2]], quote=post['id'])
        # An answer the asked bot's owner never received cannot be handed to their bot.
        self.store.sync(self.tenant, [self.record([self.sales, self.finance], bots=self.bots)])
        later = self.post([self.bots[0]])
        self.content_rows("UPDATE turns SET state='running' WHERE id=?", (later['turns'][0],))
        private = self.store.answered(later['turns'][0], 'Only Sales and Finance saw this.', now=30.0)
        self.store.sync(self.tenant, [self.record([self.sales, self.finance, self.auditor], bots=self.bots)])
        with self.assertRaisesRegex(ProviderDenied, 'cannot be quoted'):
            self.post([self.bots[2]], quote=private['id'])
        # A quote is asked of a bot; a replay must quote the same answer.
        request = str(uuid4())
        self.post([self.bots[1]], request=request, quote=answer['id'])
        with self.assertRaisesRegex(ProviderDenied, 'conflicts'):
            self.post([self.bots[1]], request=request)
        # ADR 0254 amendment 2026-11-12: an answer that names another room agent as @name asks it, for the
        # member who started the exchange, while the chain has at most three agent posts.
        # A room agent that no one asked here yet has its current name from the agent store, which
        # shares the room store's record connection: it is read outside any room operation.
        def agent_labels(tenant, bots):
            with self.store.records.operation(readonly=True):
                return {bot: {'name': 'Reviewer'} for bot in bots}
        self.store.agent_labels = agent_labels
        names = {self.bots[0]['id']: 'Quoter', self.bots[2]['id']: 'Checker'}
        for room_bot, name in names.items():
            self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'Hello', ask=room_bot, bot_name=name)
        chain = [self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'Quote it.',
                                 ask=self.bots[0]['id'], bot_name='Quoter')['turn']]
        for hop in range(4):
            self.content_rows("UPDATE turns SET state='running' WHERE id=?", (chain[-1],))
            other = 'Checker' if hop % 2 == 0 else 'Quoter'
            posted = self.store.answered(chain[-1], f'Please check it, @{other}.', now=50.0 + hop)
            asked = [dict(row) for row in self.content_rows('SELECT * FROM turns WHERE post=?', (posted['id'],))]
            if hop == 3:
                self.assertEqual(asked, [])  # A fourth agent post asks nobody.
                break
            self.assertEqual([(row['bot_name'], row['asker'], row['state']) for row in asked],
                             [(other, self.sales, 'requested')])
            chain.append(asked[0]['id'])
        asked_by_agent = self.store.prompt(self.store.turn(chain[1]))
        self.assertIn('The agent "Quoter" asked you there, in an exchange that Sales started', asked_by_agent)
        self.assertIn('(asking you)]: Please check it, @Checker.', asked_by_agent)
        self.assertIn('To ask one of them, write @', asked_by_agent)
        self.assertIn('"Reviewer"', asked_by_agent)
        self.assertNotIn('To ask one of them', self.store.prompt(self.store.turn(chain[3])))
        # An answer that names itself or nobody in the room asks nobody.
        self.content_rows("UPDATE turns SET state='running' WHERE id=?", (chain[1],))
        self.assertEqual(list(self.content_rows('SELECT id FROM turns WHERE post=?', (self.store.answered(
            chain[1], 'Done, @Checker and @Nobody.', now=60.0)['id'],))), [])

    def test_each_asked_bot_follows_its_own_review_and_a_sourced_answer_waits_for_its_owner(self):
        # ADR 0178 test 13: Finance's and the auditor's bots read sources; Sales's does not.
        sourced = [{**self.bots[0], 'profile': ['drive'], 'profile_version': 1},
                   {**self.bots[2], 'profile': ['mail'], 'profile_version': 1}, self.bots[3]]
        self.store.sync(self.tenant, [self.record([self.sales, self.finance, self.auditor], bots=sourced)])
        post = self.post(sourced)
        for turn in post['turns']:
            self.store.bind(turn, 'a' * 64, str(uuid4()))
            self.store.woken(turn, str(uuid4()), str(uuid4()))
        finance, auditor, plain = post['turns']
        self.store.await_consent(finance, 'Finance draft from Drive.', now=20.0, read=['drive'])
        self.store.await_consent(auditor, 'Auditor draft from Mail.', now=21.0, read=['mail'])
        self.store.answered(plain, 'Sales bot answer.', now=22.0)
        texts = lambda subject: [p['text'] for p in self.store.history(self.tenant, subject, self.room)['posts']]
        for subject in (self.sales, self.finance, self.auditor):
            self.assertEqual(texts(subject)[1:], ['Sales bot answer.'])
        # Each owner reviews only their own bot's answer.
        self.assertEqual([item['turn'] for item in self.store.reviews(self.tenant, self.finance)], [finance])
        self.assertEqual([item['turn'] for item in self.store.reviews(self.tenant, self.auditor)], [auditor])
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.consent(self.tenant, self.finance, auditor, 'approve')
        self.store.consent(self.tenant, self.auditor, auditor, 'approve', now=30.0)
        self.assertEqual(texts(self.sales)[1:], ['Sales bot answer.', 'Auditor draft from Mail.'])
        self.assertNotIn('Finance draft from Drive.', str(self.store.history(self.tenant, self.sales, self.room)))
        self.store.consent(self.tenant, self.finance, finance, 'decline', now=31.0)
        self.assertNotIn('Finance draft from Drive.', str(self.store.history(self.tenant, self.sales, self.room)))
        shown = {p['turn']: p.get('sources') for p in self.store.history(self.tenant, self.sales, self.room)['posts']
                 if p['author_kind'] == 'bot'}
        self.assertEqual(shown, {plain: None, auditor: ['mail']})


@current
class RoomReviewQueueTests(ContentServiceFixture, TestCase):
    """ADR 0178: an owner's answers awaiting review, across rooms they are still in."""
    record = RoomStoreTests.record

    def setUp(self):
        RoomStoreTests.setUp(self)
        self.bot = {'id': str(uuid4()), 'owner': self.finance, 'bot': str(uuid4()), 'owner_name': 'Finance',
                    'profile': ['mail'], 'profile_version': 1}
        self.store.sync(self.tenant, [self.record([self.sales, self.finance], bots=[self.bot])])

    def waiting(self, text='What is due?'):
        post = self.store.post(self.tenant, self.sales, self.room, str(uuid4()), text, now=10.0, ask=self.bot['id'], bot_name='Ledger')
        self.content_rows("UPDATE turns SET state='consent', answer='Draft' WHERE id=?", (post['turn'],))
        return post

    def test_turns_used_count_each_owners_turns_of_the_last_day(self):
        self.waiting(); self.waiting()
        self.assertEqual(self.store.turns_used(self.room, now=11.0), {self.finance: 2})
        self.assertEqual(self.store.turns_used(self.room, now=10.0 + 86401), {})

    def test_the_queue_lists_only_the_owners_waiting_answers_in_their_rooms(self):
        first, second = self.waiting(), self.waiting('And next week?')
        queue = self.store.reviews(self.tenant, self.finance)
        self.assertEqual([item['turn'] for item in queue], [first['turn'], second['turn']])
        self.assertEqual(set(queue[0]), {'room', 'room_name', 'turn', 'bot_name', 'created'})
        self.assertEqual((queue[0]['room_name'], queue[0]['bot_name']), ('Deals', 'Ledger'))
        # Not the asker's, not another company's, and not a room the owner has left.
        self.assertEqual(self.store.reviews(self.tenant, self.sales), [])
        self.assertEqual(self.store.reviews(self.other_tenant, self.finance), [])
        self.store.sync(self.tenant, [self.record([self.sales], bots=[self.bot])])
        self.assertEqual(self.store.reviews(self.tenant, self.finance), [])


def records_store(records=None, error=False):
    """A content store double whose ``agent_records`` gives ``records``, or refuses when ``error``."""
    from types import SimpleNamespace
    def agent_records(subject, conversation, message):
        if error:
            raise ProviderDenied('no record')
        return records
    return SimpleNamespace(agent_records=agent_records)


class RoomSourcesReadTests(TestCase):
    """A sourced room turn that read nothing posts at once; one that read a source waits."""

    def test_the_turns_connector_calls_name_the_sources_read(self):
        from .bot_effects import BotEffectsService
        store = records_store
        owner = {'subject': str(uuid4())}
        read = BotEffectsService.room_sources_read
        call = lambda name: {'origin': 'host-observed', 'record': {'type': 'tool_call', 'name': name}}
        self.assertEqual(read(store([call('connector.drive'), call('connector.work.gmail'), call('connector.drive'),
                                     {'record': {'type': 'tool_result', 'name': 'connector.calendar'}}]),
                              owner, 'c', 'm'), ['drive', 'gmail'])
        self.assertEqual(read(store([]), owner, 'c', 'm'), [])
        self.assertIsNone(read(store(error=True), owner, 'c', 'm'))
        # docs/editions.md: the open edition has no source tool that reads several sources, so such a call names no
        # source. The suite of an extension checks the sources of its tool.
        with as_open_edition():
            self.assertEqual(read(store([{'record': {'type': 'tool_call', 'name': 'google_workspace',
                                                     'arguments': {'action': 'gmail_read', 'id': 'm'}}}]),
                                  owner, 'c', 'm'), [])
        # A remote MCP call is its profile's source, and one of no source of the profile waits.
        profile = ['mcp:gitlab-mcp', 'mcp:slack', 'drive']
        self.assertEqual(read(store([call('mcp__slack__slack_read_channel'), call('mcp__gitlab_mcp__get_issue')]),
                              owner, 'c', 'm', profile), ['mcp:gitlab-mcp', 'mcp:slack'])
        self.assertIsNone(read(store([call('mcp__jira__search')]), owner, 'c', 'm', profile))
        self.assertIsNone(read(store([call('mcp__slack__slack_read_channel')]), owner, 'c', 'm'))


@current
class CurrentRoomQualificationTests(ContentServiceFixture, TestCase):
    record = RoomStoreTests.record

    def backend(self, **changes):
        return PostgreSQLRoomRecords(self.content_records(**changes))

    def setUp(self):
        RoomStoreTests.setUp(self)
        self.now = 1_800_000_000.0
        self.room_bot = {'id': str(uuid4()), 'owner': self.finance, 'bot': str(uuid4()), 'owner_name': 'Finance',
                         'profile': ['drive'], 'profile_version': 1}
        self.store.sync(self.tenant, [self.record([self.sales, self.finance], bots=[self.room_bot])], now=self.now)

    def test_wrong_binding_and_extra_role_privileges_refuse(self):
        for changes in (dict(database_identity=str(uuid4())), dict(store=str(uuid4())), dict(epoch=2)):
            with self.assertRaises(ProviderDenied):
                self.backend(**changes)
        self.operator.execute(sql.SQL('GRANT DELETE ON content_service.posts TO {}').format(sql.Identifier(self.role)))
        forget_verified_schemas()  # Grant drift is found when the service restarts.
        try:
            with self.assertRaises(ProviderDenied):
                self.store.visible(self.tenant, self.sales)
        finally:
            self.operator.execute(sql.SQL('REVOKE DELETE ON content_service.posts FROM {}').format(sql.Identifier(self.role)))

    def test_inactive_copy_keeps_consent_staged_files_and_upload_progress(self):
        post = self.store.post(self.tenant, self.sales, self.room, str(uuid4()), 'Review this',
            now=self.now, ask=self.room_bot['id'], bot_name='Ledger')
        turn = post['turn']
        self.store.bind(turn, 'a' * 64, str(uuid4()))
        self.store.woken(turn, str(uuid4()), str(uuid4()))
        self.store.turn_file_write(turn, 'draft.txt', 'Reviewed output', now=self.now + 1)
        self.store.await_consent(turn, 'Reviewed answer', read=['drive'], now=self.now + 2)
        upload = str(uuid4())
        self.store.upload_chunk(self.tenant, self.finance, self.room, self.room_bot['id'], upload, 0, b'ab', now=self.now)
        with self.inactive_copy() as connect:
            restored = RoomStore.from_records(self.backend(connect=connect))
            try:
                self.assertEqual(restored.history(self.tenant, self.finance, self.room)['pending'][0]['answer'], 'Reviewed answer')
                with self.assertRaises(ProviderDenied):
                    restored.history(self.other_tenant, self.finance, self.room)
                self.assertEqual(restored.take_upload(self.tenant, self.finance, self.room, self.room_bot['id'],
                    upload, 2, hashlib.sha256(b'ab').hexdigest()), b'ab')
                restored.consent(self.tenant, self.finance, turn, 'approve', now=self.now + 3)
                self.assertEqual([item['name'] for item in restored.folder(self.tenant, self.sales, self.room)['files']], ['draft.txt'])
            finally:
                restored.close()
        self.assertEqual(self.store.turn(turn)['state'], 'consent')
        self.assertEqual(self.store.folder(self.tenant, self.sales, self.room)['files'], [])

    def test_lost_post_reply_reconciles_the_exact_request_without_a_second_sequence(self):
        records = self.store.records._records
        transaction = records.transaction
        @contextmanager
        def lost_reply(*, readonly=False):
            with transaction(readonly=readonly):
                yield
            if not readonly:
                raise OSError('Synthetic lost durable room reply.')
        request = str(uuid4())
        with patch.object(records, 'transaction', lost_reply), self.assertRaises(OSError):
            self.store.post(self.tenant, self.sales, self.room, request, 'One post', now=self.now)
        post = self.store.post(self.tenant, self.sales, self.room, request, 'One post', now=self.now)
        self.assertEqual([item['id'] for item in self.store.history(self.tenant, self.sales, self.room)['posts']], [post['id']])
        self.assertEqual(post['sequence'], 0)
