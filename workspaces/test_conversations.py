"""Content repository application checks with fake authority and fake custody.

These do not qualify a secret-store boundary, guest, provider, or web session.
"""
import os
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
import unittest
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings

from .conversations import (
    AGENT_GUEST_CONTENT_LIMIT, AGENT_TOOL_VALUE_LIMIT, ANSWER_LIMIT, AgentMessageBusy, AgentMessageLimit,
    ConversationStore,
)
from .firecracker import ProviderDenied
from testing.round_limit_correction_test_cases import CorrectionStoreCases
from testing.edition_test_support import as_open_edition
from testing.service_schema_test_support import ContentServiceFixture
from control_plane import dezk_env


NATIVE = (settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'
          and bool(dezk_env.get('DEZK_TEST_POSTGRESQL_CA')))
# Conversations are only in the content database.
current = unittest.skipUnless(NATIVE, 'Requires isolated verified-TLS PostgreSQL.')


def seed_content(store, *args):
    with store.transaction():
        store.write(*args)


def conversation_case(case):
    """ConversationTests' fixture on the content database of `case`, a ContentServiceFixture test."""
    fixture = ConversationTests()
    fixture.current_conversations, fixture.content_rows = case.current_conversations, case.content_rows
    fixture.addCleanup = case.addCleanup
    ConversationTests.setUp(fixture)
    return fixture


@current
class ConversationTests(ContentServiceFixture, CorrectionStoreCases, unittest.TestCase):
    def at_rest(self):
        """Every stored content value as bytes, to show that no clear text is at rest."""
        from .content_service_schema_generated import COLUMNS
        values = []
        for table in COLUMNS:
            for row in self.content_rows(f'SELECT * FROM {table}'):
                values.extend(value if isinstance(value, bytes) else str(value).encode() for value in row)
        return b'\0'.join(values)

    def traced(self, store, read):
        """The SQL text of each statement that `read` sends through the store's records."""
        statements, checked = [], store.records._records
        original = checked._execute
        def record(statement, *args, **kwargs):
            statements.append(str(statement))
            return original(statement, *args, **kwargs)
        with patch.object(checked, '_execute', record):
            return read(), statements

    def turn_usage_records(self, old, current):
        """docs/editions.md decision 2g: the open per-turn usage record of two turns, read by run with one statement
        and written with one, for the owner only. Returns the two runs."""
        runs = [str(uuid4()), str(uuid4())]
        rates = {'input': 2_000_000, 'output': 8_000_000, 'cache_read': 500_000, 'cache_write': 2_500_000}
        priced = {'event': str(uuid4()), 'model': 'model-a', 'usage': {'input_tokens': 1000, 'output_tokens': 100},
                  'cache': {'read': 600, 'write': 100}, 'rates': rates}
        _, written = self.traced(self.store, lambda: self.store.record_turn_usage(
            self.subject, self.conversation, old, runs[0], priced))
        # Two statements: the conversation write lock of ADR 0276, which commits before the flush, and the insert.
        self.assertEqual([text.split()[0] for text in written], ['SELECT', 'INSERT'])
        self.assertIn("set_config('synchronous_commit','off',true)", written[0])
        self.store.record_turn_usage(self.subject, self.conversation, old, runs[0], priced)  # A repeat keeps one row.
        self.store.record_turn_usage(self.subject, self.conversation, old, runs[0], {
            'event': str(uuid4()), 'model': 'model-b', 'usage': {'input_tokens': 4000, 'output_tokens': 50}})
        self.store.record_turn_usage(self.subject, self.conversation, current, runs[1], {
            'event': str(uuid4()), 'model': 'model-b', 'usage': {'input_tokens': 7, 'output_tokens': 2}})
        for refused in ({**priced, 'prompt': 'text'}, {**priced, 'cache': {'read': 1000, 'write': 1}},
                        {**priced, 'rates': {'input': -1}}, {**priced, 'event': 'not-a-uuid'}):
            with self.assertRaises(ProviderDenied):
                self.store.record_turn_usage(self.subject, self.conversation, old, runs[0], refused)
        usage, read = self.traced(self.store, lambda: self.store.run_usage(self.subject, [*runs, str(uuid4())]))
        self.assertEqual(len(read), 1)
        # 300 uncached input at $2, 100 output at $8, 600 cache reads at $0.50 and 100 cache writes at $2.50 per M.
        self.assertEqual(usage[runs[0]], {
            'rounds': 2, 'input_tokens': 5000, 'output_tokens': 150, 'largest_input_tokens': 4000,
            'cache_read_tokens': 600, 'cache_write_tokens': 100, 'estimated_micro_usd': 1950, 'unpriced': True,
            'models': [{'model': name, 'label': name, 'revision': None, 'effort': None} for name in ('model-a', 'model-b')]})
        self.assertNotIn('estimated_micro_usd', usage[runs[1]])
        self.assertEqual(self.store.run_usage(str(uuid4()), runs), {})  # Another member's runs name nothing.
        return runs

    def test_activity_window_reports_when_it_omits_older_records(self):
        at = 1_800_000_000
        self.content_rows('''INSERT INTO tenant_activity
            (recorded_at,subject,operation,outcome,conversation,message,tenant)
            SELECT ?+i,?,'turn.started','recorded',?,gen_random_uuid()::text,? FROM generate_series(0,5000) i''',
            (at, self.subject, self.conversation, self.tenant))
        page = self.store.activity_window(at)
        self.assertEqual((page['limit'], page['truncated'], len(page['rows'])), (5000, True, 5000))
        self.assertEqual([row[4] for row in page['rows']], list(range(at + 1, at + 5001)))
        exact = self.store.activity_window(at + 1)
        self.assertEqual((exact['truncated'], len(exact['rows'])), (False, 5000))
        empty = self.store.activity_window(at + 5001)
        self.assertEqual((empty['truncated'], empty['rows']), (False, []))

    def test_a_read_outside_an_operation_sends_no_transaction(self):
        conversation = self.store.create(self.subject)
        self.store.submit(self.subject, conversation, str(uuid4()), 'Synthetic question')
        # ADR 0255 amendment of 2026-11-12 (decision E): one read outside an operation sends no BEGIN and no
        # COMMIT; a read of several statements keeps its transaction; read_one takes one SELECT text only.
        import psycopg
        opened, real = [], psycopg.Connection.transaction
        with patch.object(psycopg.Connection, 'transaction',
                          lambda connection, *args, **kwargs: opened.append(1) or real(connection, *args, **kwargs)):
            self.assertTrue(self.store.owned(self.subject, conversation))
            self.assertFalse(self.store.owned(self.other, conversation))
            self.assertEqual(opened, [])
            self.store.history(self.subject, conversation)
            self.assertTrue(opened)
        for refused in ('UPDATE content_service.content SET kind=kind', 'SELECT 1; SELECT 2'):
            with self.subTest(refused=refused), self.assertRaises(ProviderDenied):
                self.store.records._records.read_one(refused)

    def test_a_scheduled_turn_carries_its_routine_name_as_text(self):
        """The page labels the woken turn with the routine's name at the wake."""
        name = '<script>alert(1)</script>'
        for origin, routine in ((None, 'Inbox'), ('room', 'Inbox'), ('schedule', 'a\nb'), ('schedule', 'x' * 61)):
            with self.subTest(origin=origin, routine=routine), self.assertRaises(ProviderDenied):
                self.store.submit(self.subject, self.conversation, str(uuid4()), 'hello', origin=origin,
                                  routine=routine)
        named = self.store.submit(self.subject, self.conversation, str(uuid4()), 'Check the queue',
                                  origin='schedule', routine=name)
        plain = self.store.submit(self.subject, self.conversation, str(uuid4()), 'Check the build',
                                  origin='schedule')
        turns = {turn['message']: turn for turn in self.store.history(self.subject, self.conversation)}
        self.assertEqual((turns[named]['origin'], turns[named]['routine']), ('schedule', name))
        self.assertEqual(turns[plain]['origin'], 'schedule')
        self.assertNotIn('routine', turns[plain])

    def test_only_schedule_turns_store_preload_hints_and_history_authority_is_checked(self):
        with self.assertRaises(ProviderDenied):
            self.store.submit(self.subject, self.conversation, str(uuid4()), 'hello', preload_tools=['connector.mail'])
        message = self.store.submit(self.subject, self.conversation, str(uuid4()), 'hello',
                                    origin='schedule', preload_tools=['connector.mail'])
        self.assertEqual(self.store.preload_tools(self.subject, self.conversation, message), ['connector.mail'])
        self.assertNotIn('preload_tools', self.store.history(self.subject, self.conversation)[0])
        self.allowed = False
        with self.assertRaises(ProviderDenied):
            self.store.preload_tools(self.subject, self.conversation, message)

    def setUp(self):
        self.tenant, self.subject, self.other = (str(uuid4()) for _ in range(3))
        self.keys = {self.subject: os.urandom(32), self.other: os.urandom(32)}
        self.allowed = True
        self.sealed = False
        self.resolutions = []
        self.store = self.open()
        self.conversation = self.store.create(self.subject)

    def resolve(self, tenant, subject):
        self.resolutions.append((tenant, subject))
        if self.sealed:
            raise ProviderDenied('Test KMS sealed.')
        return self.keys[subject]

    def authorize(self, *args):
        return self.allowed

    def open(self, tenant=None):
        return self.current_conversations(tenant or self.tenant, authorize=self.authorize, resolve_key=self.resolve)

    def submit(self, text='synthetic private question', request=None):
        return self.store.submit(self.subject, self.conversation, request or str(uuid4()), text)

    def completed_tool_turn(self, number):
        message = self.submit(f'Remember reference {number}.')
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        call_id = str(uuid4())
        records = [
            {'type': 'tool_call', 'id': call_id, 'name': 'terminal.run',
             'arguments': {'command': 'pwd'}},
            {'type': 'tool_result', 'tool_call_id': call_id, 'name': 'terminal.run',
             'content': 'synthetic tool output ' * 200},
        ]
        for sequence, record in enumerate(records):
            self.store.append_agent_record(self.subject, self.conversation, message,
                                           sequence, sequence + 1, 'host-observed', record)
        self.store.append(self.subject, self.conversation, message, 0, f'Reference {number} is remembered.')
        self.store.finish(self.subject, self.conversation, message, 'completed')
        return message

    def test_expired_completed_turn_removes_tool_record_and_keeps_cursor_monotonic(self):
        old = self.completed_tool_turn(1)
        current = self.completed_tool_turn(2)
        cutoff = time.time() - 30 * 86_400
        self.content_rows("""UPDATE tenant_activity SET recorded_at=?
            WHERE subject=? AND conversation=? AND message=? AND operation='turn.finished'""",
            (cutoff - 1, self.subject, self.conversation, old))
        self.assertEqual([row[2] for row in self.store.expired_terminal_turns(cutoff)], [old])
        # The pack moves a turn finished over 24 hours ago into one record, with no key.
        from types import SimpleNamespace
        from .conversation_packing import PackSweep
        def keyless(tenant, *, authorize, resolve_key):
            self.assertIsNone(resolve_key(tenant, self.subject))
            return self.open()
        service = SimpleNamespace(open_conversation=keyless,
                                  content_tenants=lambda *, after, limit: [self.tenant] if after < self.tenant else [])
        before = self.store.history_turn(self.subject, self.conversation, old)
        self.assertEqual(PackSweep(service).pass_once(), 1)
        from contextlib import ExitStack
        from .conversation_packing import start_sweep
        running, passes = SimpleNamespace(requested=False), Event()
        # The first pass comes soon after start, not an hour later: an install can restart more often than that.
        with ExitStack() as closing, patch('workspaces.conversation_packing.FIRST_PASS_SECONDS', 0.01), \
                patch.object(PackSweep, 'pass_once', side_effect=lambda: passes.set()):
            self.assertIsNone(start_sweep(SimpleNamespace(role='host', content_factory=object()), closing, running))
            sweep = start_sweep(SimpleNamespace(role='content', content_factory=object()), closing, running)
            self.assertTrue(sweep.thread.is_alive())
            self.assertTrue(passes.wait(5))
        self.assertFalse(sweep.thread.is_alive())
        key, self.store.resolve_key = self.store.resolve_key, None
        packing = time.time() - 86_400
        self.assertEqual(self.store.pack_finished_turns(packing, deadline=time.monotonic() + 30), 0)
        self.store.resolve_key = key
        directory, frame, pieces = self.content_rows('SELECT directory, frame, pieces FROM packed_turns WHERE message=?',
                                                     (old,)).fetchone()
        rows = self.content_rows('SELECT id, kind, sequence, nonce, ciphertext FROM content WHERE message=? ORDER BY id',
                                 (old,)).fetchall()
        # The directory rows are [id, kind, sequence, nonce hex, offset, length] over the frame.
        self.assertEqual([(i, k, q, bytes(n), bytes(c)) for i, k, q, n, c in rows],
                         [(i, k, q, bytes.fromhex(n), bytes(frame)[o:o + size])
                          for i, k, q, n, o, size in json.loads(directory)])
        self.assertEqual(pieces, len(rows))
        self.assertIsNone(self.content_rows('SELECT 1 FROM packed_turns WHERE message=?', (current,)).fetchone())
        # The former rows leave only 24 hours after the pack; readers then use the packed record alone.
        self.assertEqual(self.store.remove_packed_rows(packing, deadline=time.monotonic() + 30), 0)
        self.content_rows('UPDATE packed_turns SET packed_at=? WHERE message=?', (packing - 1, old))
        self.assertEqual(self.store.remove_packed_rows(packing, deadline=time.monotonic() + 30), 1)
        self.assertEqual(self.store.remove_packed_rows(packing, deadline=time.monotonic() + 30), 0)
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM content WHERE message=?', (old,)).fetchone()[0], 0)
        self.assertEqual(self.store.history_turn(self.subject, self.conversation, old), before)
        self.assertEqual([turn['message'] for turn in self.store.history(self.subject, self.conversation)], [old, current])
        # The two reads that list a conversation's turns use the turn table alone. Through the
        # packed-content view the join to content cost the square of the conversation's turns.
        from .conversation_records import ConversationOperation
        for operation in (ConversationOperation.BEGIN_AGENT_TURN_SELECT_3, ConversationOperation.HISTORY_MESSAGES):
            self.assertNotIn('packed_turns', operation.value)
        runs = self.turn_usage_records(old, current)
        self.store.expire_terminal_turn(self.subject, self.conversation, old, cutoff)
        # docs/editions.md decision 2g: the turn's usage record leaves with the turn; the other turn keeps its own.
        self.assertEqual(self.store.run_usage(self.subject, runs), {runs[1]: {
            'rounds': 1, 'input_tokens': 7, 'output_tokens': 2, 'largest_input_tokens': 7,
            'models': [{'model': 'model-b', 'label': 'model-b', 'revision': None, 'effort': None}]}})
        self.assertIsNone(self.content_rows('SELECT 1 FROM packed_turns WHERE message=?', (old,)).fetchone())
        self.assertEqual([turn['message'] for turn in self.store.history(self.subject, self.conversation)], [current])
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM content WHERE message=?', (old,)).fetchone()[0], 0)
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM tenant_activity WHERE message=?', (old,)).fetchone()[0], 0)
        self.assertGreater(self.content_rows('SELECT COUNT(*) FROM tenant_activity WHERE message=?', (current,)).fetchone()[0], 0)
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM requests WHERE message=?', (old,)).fetchone()[0], 0)
        self.assertEqual(self.content_rows('SELECT cursor FROM conversation_turns WHERE message=?',
                                               (current,)).fetchone()[0], 2)
        reopened = self.open()
        try:
            self.assertEqual([turn['message'] for turn in reopened.history(self.subject, self.conversation)], [current])
            following = reopened.submit(self.subject, self.conversation, str(uuid4()), 'After expiry')
            self.assertEqual(self.content_rows('SELECT cursor FROM conversation_turns WHERE message=?',
                                                 (following,)).fetchone()[0], 3)
        finally:
            reopened.close()

    def test_retention_refuses_a_recent_or_unfinished_turn(self):
        recent = self.completed_tool_turn(1)
        unfinished = self.submit('Still in progress')
        cutoff = time.time() - 30 * 86_400
        self.assertEqual(self.store.expired_terminal_turns(cutoff), [])
        for message in (recent, unfinished):
            with self.subTest(message=message), self.assertRaises(ProviderDenied):
                self.store.expire_terminal_turn(self.subject, self.conversation, message, cutoff)
        self.assertEqual(len(self.store.history(self.subject, self.conversation)), 2)

    def test_old_unfinished_turn_removes_partial_content_and_keeps_cursor(self):
        old = self.submit('Unfinished old question')
        self.store.begin_agent_turn(self.subject, self.conversation, old)
        self.store.append(self.subject, self.conversation, old, 0, 'Partial answer')
        recent = self.submit('Recent question')
        cutoff = time.time() - 30 * 86_400
        self.content_rows("""UPDATE tenant_activity SET recorded_at=?
            WHERE message=? AND operation='turn.submitted'""", (cutoff - 1, old))
        self.assertEqual([row[2] for row in self.store.expired_unfinished_turns_page(cutoff)], [old])
        with self.assertRaises(ProviderDenied):
            self.store.expire_unfinished_turn(self.subject, self.conversation, recent, cutoff)
        self.store.expire_unfinished_turn(self.subject, self.conversation, old, cutoff)
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM content WHERE message=?', (old,)).fetchone()[0], 0)
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM tenant_activity WHERE message=?', (old,)).fetchone()[0], 0)
        self.assertGreater(self.content_rows('SELECT COUNT(*) FROM tenant_activity WHERE message=?', (recent,)).fetchone()[0], 0)
        self.assertEqual([turn['message'] for turn in self.store.history(self.subject, self.conversation)], [recent])
        self.assertEqual(self.content_rows('SELECT cursor FROM conversation_turns WHERE message=?',
                                               (recent,)).fetchone()[0], 2)

    def test_unfinished_expiry_rechecks_terminal_inside_transaction(self):
        old = self.submit('Old question')
        cutoff = time.time() - 30 * 86_400
        self.content_rows("""UPDATE tenant_activity SET recorded_at=?
            WHERE message=? AND operation='turn.submitted'""", (cutoff - 1, old))
        self.assertEqual([row[2] for row in self.store.expired_unfinished_turns_page(cutoff)], [old])
        self.store.finish(self.subject, self.conversation, old, 'failed')
        with self.assertRaises(ProviderDenied):
            self.store.expire_unfinished_turn(self.subject, self.conversation, old, cutoff)
        self.assertEqual([row[2] for row in self.store.expired_terminal_turns_page(cutoff)], [])
        self.assertEqual(self.store.history_turn(self.subject, self.conversation, old)['message'], old)

    def test_expiry_preserves_the_cursor_after_every_turn_is_removed(self):
        message = self.completed_tool_turn(1)
        self.store.record_feedback(self.subject, self.conversation, message, 'useful', 'Helpful')
        cutoff = time.time() - 30 * 86_400
        self.content_rows("""UPDATE tenant_activity SET recorded_at=?
            WHERE message=? AND operation='turn.finished'""", (cutoff - 1, message))
        self.store.expire_terminal_turn(self.subject, self.conversation, message, cutoff)
        self.assertEqual(self.content_rows('SELECT COUNT(*) FROM answer_feedback').fetchone()[0], 0)
        reopened = self.open()
        try:
            self.assertEqual(reopened.history(self.subject, self.conversation), [])
            following = reopened.submit(self.subject, self.conversation, str(uuid4()), 'New context')
            self.assertEqual(self.content_rows('SELECT cursor FROM conversation_turns WHERE message=?',
                                                 (following,)).fetchone()[0], 2)
        finally:
            reopened.close()

    def test_the_owner_lists_only_current_contexts_including_an_empty_reset(self):
        self.submit('  First question\nwith a second line  ')
        bot = str(uuid4())
        second = self.store.create(self.subject, bot)
        self.store.submit(self.subject, second, str(uuid4()), 'x' * 200)
        reset = self.store.create(self.subject)
        foreign = self.store.create(self.other)
        self.store.submit(self.other, foreign, str(uuid4()), 'Private to the other member')
        listed = self.store.conversation_list(self.subject)
        self.assertEqual([item['conversation'] for item in listed], [reset, second])
        self.assertIsNone(listed[0]['bot'])
        self.assertEqual(listed[1]['bot'], bot)
        self.assertEqual(listed[0]['title'], '')
        self.assertEqual(listed[0]['turns'], 0)
        self.assertIsNone(listed[0]['updated'])
        self.assertEqual(len(listed[1]['title']), 80)
        self.assertTrue(listed[1]['title'].endswith('…'))
        self.assertEqual(listed[1]['turns'], 1)
        self.assertIsInstance(listed[1]['updated'], int)
        self.assertEqual(set(listed[0]), {'conversation', 'bot', 'turns', 'updated', 'title', 'renamed'})
        self.assertNotIn(foreign, [item['conversation'] for item in listed])
        # One key resolution per list, for the owner only.
        before = len(self.resolutions)
        self.store.conversation_list(self.subject)
        self.assertEqual(self.resolutions[before:], [(self.tenant, self.subject)])
        # A refused read lists nothing rather than an untitled row.
        self.allowed = False
        with self.assertRaises(ProviderDenied):
            self.store.conversation_list(self.subject)
        self.allowed = True
        for limit in (0, 51, '5'):
            with self.subTest(limit=limit), self.assertRaises(ProviderDenied):
                self.store.conversation_list(self.subject, limit=limit)
        # Owner, 2026-11-03: the context New chat replaced is the owner's past conversation, and
        # reopening it makes it current again. Empty contexts, room records, the current context,
        # another bot's and another member's conversations are not listed or reopened.
        default = str(uuid4())
        room = self.store.create(self.subject, active=False)
        self.store.submit(self.subject, room, str(uuid4()), 'Asked in a room', origin='room')
        with self.assertRaisesRegex(ProviderDenied, 'Invalid turn origin'):
            self.store.submit(self.subject, room, str(uuid4()), 'From a guest', origin='agent-effect')
        # ADR 0260 section 3: a delivered turn has the host's label, and only a delivered turn has one.
        for origin, agent in (('agent-message', None), ('agent-reply', None), (None, 'Mail'), ('room', 'Mail')):
            with self.subTest(origin=origin), self.assertRaisesRegex(ProviderDenied, 'Invalid turn origin'):
                self.store.submit(self.subject, room, str(uuid4()), 'Text', origin, agent=agent)
        # Amendment 2026-11-12: only a reply turn has a hop count, from 1 to 3.
        for origin, hop in (('agent-message', 1), ('agent-reply', 0), ('agent-reply', 4), ('agent-reply', True)):
            with self.subTest(origin=origin, hop=hop), self.assertRaisesRegex(ProviderDenied, 'Invalid turn origin'):
                self.store.submit(self.subject, room, str(uuid4()), 'Text', origin, agent='Mail', hop=hop)
        # ADR 0260 section 5: the limits hold in the store, and a repeated call stores nothing new.
        turn, sender, version, target = (str(uuid4()) for _ in range(4))
        send = lambda text='Hello', message=turn, delivery=None, **values: self.store.agent_message_send(
            self.subject, room, message, delivery or str(uuid4()), sender, version, target, text,
            workspace=str(uuid4()), run=str(uuid4()), session_digest='a' * 64, permission_revision=1,
            sender_name='Web', target_name='Mail', **values)
        repeated = str(uuid4())
        send(delivery=repeated, now=1000.0)
        send(delivery=repeated, now=1000.0)
        # A second message to the same agent in one turn is refused.
        with self.assertRaises(AgentMessageLimit):
            send(now=1000.0)
        for _ in range(3):
            target = str(uuid4())
            send(now=1000.0)
        target = str(uuid4())  # A fifth agent: the per-turn limit of 4 refuses it.
        for refused in (lambda: send(now=1000.0), lambda: send('x' * 16001, str(uuid4()), now=1000.0),
                        lambda: send('', str(uuid4()), now=1000.0)):
            with self.assertRaises(AgentMessageLimit):
                refused()
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting agent message'):
            send(message=str(uuid4()), delivery=repeated, now=1000.0)
        send('x' * 16000, str(uuid4()), now=1000.0)
        for _ in range(3):
            send(message=str(uuid4()), now=1000.0)
        with self.assertRaises(AgentMessageBusy):  # The owner's queue holds 8 turns.
            send(message=str(uuid4()), now=1000.0)
        with patch.object(ConversationStore, 'AGENT_MESSAGES_PENDING', 64):
            for _ in range(42):
                send(message=str(uuid4()), now=1000.0)
            with self.assertRaises(AgentMessageLimit):
                send(message=str(uuid4()), now=1000.0)
            send(message=str(uuid4()), now=1000.0 + 86401)  # The day has moved on.
        past = self.store.past_conversations(self.subject, default, default_bot=default)
        self.assertEqual([item['conversation'] for item in past['conversations']], [self.conversation])
        self.assertEqual(past['conversations'][0]['title'], 'First question with a second line')
        self.assertEqual(set(past['conversations'][0]), {'conversation', 'turns', 'updated', 'title', 'renamed'})
        self.assertIsNone(past['next_before'])
        self.assertEqual(self.store.past_conversations(self.subject, bot, default_bot=default)['conversations'], [])
        for refused in (room, foreign, str(uuid4())):
            with self.subTest(refused=refused), self.assertRaises(ProviderDenied):
                self.store.reopen(self.subject, refused, default_bot=default)
        self.assertEqual(self.store.reopen(self.subject, self.conversation, default_bot=default), self.conversation)
        current = {item['bot'] or default: item['conversation'] for item in self.store.conversation_list(self.subject, default_bot=default)}
        self.assertEqual(current, {default: self.conversation, bot: second})
        # The empty context it replaced is not a past conversation; the other bot's is unchanged.
        self.assertEqual(self.store.past_conversations(self.subject, default, default_bot=default)['conversations'], [])
        # A refused read lists nothing rather than an untitled row.
        self.allowed = False
        with self.assertRaises(ProviderDenied):
            self.store.past_conversations(self.subject, default, default_bot=default)

    def test_the_owner_renames_a_conversation_and_an_empty_title_restores_the_default(self):
        """ADR 0202 amendment of 2026-10-21: an encrypted title that only the owner sets."""
        self.submit('  First question\nabout the budget  ')
        listed, = self.store.conversation_list(self.subject)
        self.assertEqual((listed['title'], listed['renamed']), ('First question about the budget', False))
        self.assertEqual(set(listed), {'conversation', 'bot', 'turns', 'updated', 'title', 'renamed'})
        title = 'Budget review ' + 'é' * 106
        self.assertEqual(self.store.rename(self.subject, self.conversation, '  ' + title + '\t'),
                         {'title': title, 'renamed': True})
        listed, = self.store.conversation_list(self.subject)
        self.assertEqual((listed['title'], listed['renamed']), (title, True))
        # The title is content: it is stored under the owner's key, never in clear.
        self.assertNotIn(b'Budget review', self.at_rest())
        # ADR 0243 section 5: a note is the member's, under the same key, and imports once.
        bot = str(uuid4())
        self.assertIsNone(self.store.note_read(self.subject, 'profile'))
        # ADR 0243 section 6: the host's copies pass the table's own check (live run, 2026-11-06).
        for scope, place in self.store.CONTEXT_NOTES.values():
            self.store.note_write(self.subject, scope, 'copy', place)
            self.assertEqual(self.store.note_read(self.subject, scope, place), 'copy')
        self.store.note_write(self.subject, 'profile', 'written on the host', now=1.0)
        # Decision D: with the process's set, a member whose notes are on the host is not read again;
        # notes_delete ends that state. A member with no import is read each time.
        self.store.notes_known = set()
        self.assertFalse(self.store.notes_imported(self.subject))
        self.assertEqual(len(self.traced(self.store, lambda: self.store.notes_imported(self.subject))[1]), 1)
        self.assertTrue(self.store.note_import(self.subject, [('profile', '', 'old file'), ('shared', '', 'shared note'),
                                                              ('bot', bot, 'own note')], now=self.store.NOTE_IMPORT_FLOOR))
        self.assertTrue(self.store.notes_imported(self.subject))
        self.assertEqual(self.traced(self.store, lambda: self.store.notes_imported(self.subject)), (True, []))
        self.assertFalse(self.store.note_import(self.subject, [('shared', '', 'second import')],
                                                now=self.store.NOTE_IMPORT_FLOOR))
        self.assertEqual([self.store.note_read(self.subject, 'profile'), self.store.note_read(self.subject, 'shared'),
                          self.store.note_read(self.subject, 'bot', bot)],
                         ['written on the host', 'shared note', 'own note'])
        # dezk-ai/dezk#363: the host dates each new or changed entry beside the note. An entry from before the first
        # dated write stays undated, and the note text does not change.
        later, entries = self.store.NOTE_IMPORT_FLOOR + 86400, ['own note', 'new fact', 'changed fact']
        self.store.note_write(self.subject, 'bot', '\n§\n'.join(entries[:2]), bot, now=later,
                              conversation=self.conversation)
        self.store.note_write(self.subject, 'bot', '\n§\n'.join(entries), bot, now=later + 60,
                              conversation=str(uuid4()))
        text, dates = self.store.note_read(self.subject, 'bot', bot, dated=True)
        self.assertEqual((text, dates[:2]), ('\n§\n'.join(entries), [None, [int(later), self.conversation]]))
        self.assertEqual((self.store.note_read(self.subject, 'bot', bot), dates[2][0]), (text, int(later) + 60))
        self.assertNotIn(b'new fact', self.at_rest())
        for scope, values in (('shared', {'dated': True}), ('shared', {})):
            with self.subTest(dated_scope=scope), self.assertRaises(ProviderDenied):
                if values:
                    self.store.note_read(self.subject, scope, **values)
                else:
                    self.store.note_write(self.subject, scope, 'x', conversation=self.conversation)
        for scope, wrong in (('bot', ''), ('shared', bot), ('other', '')):
            with self.subTest(scope=scope), self.assertRaises(ProviderDenied):
                self.store.note_read(self.subject, scope, wrong)
        with self.assertRaises(ProviderDenied):
            self.store.note_write(self.subject, 'shared', 'x' * (16 * 1024 + 1))
        self.store.notes_delete(self.subject)
        self.assertIsNone(self.store.note_read(self.subject, 'bot', bot))
        self.assertIsNone(self.store.note_read(self.subject, 'bot', self.store._note_dates_bot('bot', bot)))
        self.assertFalse(self.store.notes_imported(self.subject))
        # A second rename replaces the title; an empty one restores the first-message title.
        self.store.rename(self.subject, self.conversation, 'Q3 plan')
        self.assertEqual(self.store.conversation_list(self.subject)[0]['title'], 'Q3 plan')
        self.assertEqual(self.store.rename(self.subject, self.conversation, '   '),
                         {'title': 'First question about the budget', 'renamed': False})
        self.assertEqual(self.content_rows("SELECT COUNT(*) FROM content WHERE kind='title'").fetchone()[0], 0)
        # Limits: at most 120 characters after trimming, printable text on one line.
        for invalid in ('x' * 121, 'Line one\nline two', 'Tab\there', 'Bell\x07', 'Mark\u200b', 'Private\ue000',
                        'Line\u2028separator', None, 7, 'x' * 5000):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                self.store.rename(self.subject, self.conversation, invalid)
        self.assertEqual(self.store.rename(self.subject, self.conversation, 'x' * 120)['title'], 'x' * 120)
        # Another member, a missing conversation, and a refused authorization change nothing.
        for subject, conversation in ((self.other, self.conversation), (self.subject, str(uuid4()))):
            with self.subTest(subject=subject, conversation=conversation), self.assertRaises(ProviderDenied):
                self.store.rename(subject, conversation, 'Taken over')
        self.allowed = False
        with self.assertRaises(ProviderDenied):
            self.store.rename(self.subject, self.conversation, 'Refused')
        self.allowed = True
        self.assertEqual(self.store.conversation_list(self.subject)[0]['title'], 'x' * 120)
        # Another company's store does not hold the conversation.
        foreign = self.open(str(uuid4()))
        with self.assertRaises(ProviderDenied):
            foreign.rename(self.subject, self.conversation, 'Elsewhere')

    def answered(self, conversation, question, answer, subject=None):
        """A finished turn whose answer streams in two chunks."""
        subject = subject or self.subject
        message = self.store.submit(subject, conversation, str(uuid4()), question)
        half = len(answer) // 2
        self.store.append(subject, conversation, message, 0, answer[:half])
        self.store.append(subject, conversation, message, 1, answer[half:])
        self.store.finish(subject, conversation, message, 'completed')
        return message

    def test_subject_conversations_leaves_out_excluded_conversations_before_the_limit(self):
        """ADR 0209: the history search leaves closed assistant conversations out in SQL,
        so they do not use up the window; the cursor still pages the rest."""
        older = self.store.create(self.subject, str(uuid4()))
        self.answered(older, 'Older open question', 'Answer.')
        closed = []
        for _ in range(3):
            conversation = self.store.create(self.subject, str(uuid4()))
            self.answered(conversation, 'Closed question', 'Held answer.')
            closed.append(conversation)
        newest = [row['conversation'] for row in self.store.subject_conversations(self.subject, limit=1)]
        self.assertEqual(newest, [closed[-1]])
        found = [row['conversation'] for row in self.store.subject_conversations(self.subject, limit=1, exclude=closed)]
        self.assertEqual(found, [older])
        everything = {row['conversation'] for row in self.store.subject_conversations(self.subject, exclude=closed)}
        self.assertFalse(everything & set(closed))
        self.assertIn(older, everything)
        page = [row['conversation'] for row in self.store.subject_conversations(
            self.subject, before=closed[-1], exclude=closed[:-1])]
        self.assertNotIn(closed[0], page)
        self.assertIn(older, page)
        with self.assertRaises(ProviderDenied):
            self.store.subject_conversations(self.subject, exclude=['not-an-identifier'])

    def test_the_owner_searches_their_own_conversations_newest_turn_first(self):
        """ADR 0204: the member's and the bot's text and a chosen title, folded for case,
        one result for each turn, with a bounded snippet; the key is resolved once."""
        first = self.answered(self.conversation, 'Plan the Lisbon offsite', 'The LISBON venue holds forty people.')
        second = self.answered(self.conversation, 'What about catering?', 'Catering in lisbon starts at noon.')
        other = self.store.create(self.subject, str(uuid4()))
        long_text = 'word ' * 300 + 'Lisbon harbour' + ' tail' * 300
        third = self.answered(other, long_text, 'Noted.')
        self.store.rename(self.subject, other, 'Lisbon notes')
        self.resolutions.clear()
        page = self.store.search(self.subject, [other, self.conversation], '  lisbon  ')
        self.assertEqual(len(self.resolutions), 1)
        self.assertIsNone(page['cursor'])
        found = [(item['conversation'], item['message'], item['part']) for item in page['results']]
        self.assertEqual(found, [(other, None, 'title'), (other, third, 'you'), (self.conversation, second, 'bot'),
                                 (self.conversation, first, 'you')])
        for item in page['results']:
            start, length = item['match']
            self.assertEqual(item['snippet'][start:start + length].casefold(), 'lisbon')
            self.assertLessEqual(len(item['snippet']), 242)
            self.assertIsInstance(item['at'], int)
        self.assertEqual({item['title'] for item in page['results']}, {'Lisbon notes', 'Plan the Lisbon offsite'})
        self.assertEqual([item['renamed'] for item in page['results']], [True, True, False, False])
        self.assertTrue(page['results'][1]['snippet'].startswith('…') and page['results'][1]['snippet'].endswith('…'))
        # A character that folds to two (ß to ss) still marks the text as written.
        self.answered(self.conversation, 'Die Straße ist lang', 'Ja.')
        item, = self.store.search(self.subject, [self.conversation], 'STRASSE')['results']
        start, length = item['match']
        self.assertEqual(item['snippet'][start:start + length], 'Straße')
        self.assertEqual(self.store.search(self.subject, [self.conversation], 'zebra crossing'),
                         {'results': [], 'cursor': None})
        # Amendment of 2026-12-28: all the words of the search are in one text, in any order and without their accents;
        # the order stays newest first, and each match in the snippet has its place in the text as written.
        near = self.answered(self.conversation, 'Umowa z Łódź: 🎉 ' + 'x ' * 200, 'The rénewal of the CONTRACT with Ácme is due.')
        far = self.answered(self.conversation, 'Contract notes', 'Acme. ' + 'word ' * 100 + 'A renewal for Acme: 🎉 contract.')
        self.answered(self.conversation, 'Contract renewal', 'Without the third word.')
        page = self.store.search(self.subject, [self.conversation], 'acme contract renewal')
        self.assertEqual([item['message'] for item in page['results']], [far, near])
        for item, marked in zip(page['results'], (['renewal', 'Acme', 'contract'], ['rénewal', 'CONTRACT', 'Ácme']), strict=True):
            self.assertEqual([item['snippet'][start:start + length] for start, length in item['matches']], marked)
            self.assertEqual(item['match'], item['matches'][0])
        # Text in double quotes is found as written together, and a word of one or two letters only narrows.
        for query, expected in (('"contract with acme"', [near]), ('“renewal for” acme', [far]), ('"acme contract"', []),
                                ('renewal of acme', [near]), ('lodz umowa', [near]), ('acme renewal zz', [])):
            with self.subTest(query=query):
                page = self.store.search(self.subject, [self.conversation], query)
                self.assertEqual([item['message'] for item in page['results']], expected)

    def test_search_reads_only_the_owners_named_conversations_and_writes_nothing(self):
        """ADR 0204: another member's conversation is not found, and the search writes no
        clear text, no index, and no row; the phrase stays only in ciphertext at rest."""
        self.answered(self.conversation, 'Quarterly zephyr budget', 'Zephyr approved.')
        theirs = self.store.create(self.other)
        self.answered(theirs, 'Private zephyr salary', 'Noted.', subject=self.other)
        for conversations in ([theirs], [self.conversation, theirs], [str(uuid4())]):
            with self.subTest(conversations=conversations), self.assertRaises(ProviderDenied):
                self.store.search(self.subject, conversations, 'zephyr')
        page = self.store.search(self.subject, [self.conversation], 'zephyr')
        self.assertEqual({item['conversation'] for item in page['results']}, {self.conversation})
        self.assertNotIn('salary', json.dumps(page))
        stored = self.at_rest()
        _, statements = self.traced(self.store, lambda: self.store.search(self.subject, [self.conversation], 'zephyr'))
        self.assertEqual(self.at_rest(), stored)
        self.assertEqual([sql for sql in statements if not sql.lstrip().upper().startswith(('SELECT', 'WITH'))], [])
        self.assertNotIn(b'zephyr', stored.lower())
        # Refused authorization and an unavailable key refuse the search.
        self.allowed = False
        with self.assertRaises(ProviderDenied):
            self.store.search(self.subject, [self.conversation], 'zephyr')
        self.allowed, self.sealed = True, True
        with self.assertRaises(ProviderDenied):
            self.store.search(self.subject, [self.conversation], 'zephyr')

    def test_search_limits_cursor_and_budget(self):
        """ADR 0204: 2 to 200 printable characters; a closed cursor; each page continues
        exactly where the last one stopped, after a full page or a spent turn budget."""
        for invalid in ('', ' a ', 'x' * 201, 'Bell\x07', 'Mark​', None, 7, 'x' * 5000):
            with self.subTest(query=invalid), self.assertRaises(ProviderDenied):
                self.store.search(self.subject, [self.conversation], invalid)
        self.assertEqual(self.store.search(self.subject, [self.conversation], 'x' * 200)['results'], [])
        self.assertEqual(self.store.search(self.subject, [self.conversation], 'two\nlines')['results'], [])
        for cursor in ('', 'x', self.conversation, f'{self.conversation}:-1', f'{self.conversation}:01',
                       f'{self.conversation}:{2 ** 31 + 1}', f'{self.conversation.upper()}:1', 5):
            with self.subTest(cursor=cursor), self.assertRaises(ProviderDenied):
                self.store.search(self.subject, [self.conversation], 'plan', cursor=cursor)
        with self.assertRaisesRegex(ProviderDenied, 'not found'):
            self.store.search(self.subject, [self.conversation], 'plan', cursor=f'{uuid4()}:3')
        with self.assertRaises(ProviderDenied):
            self.store.search(self.subject, [self.conversation, self.conversation], 'plan')
        other = self.store.create(self.subject, str(uuid4()))
        expected = []
        for conversation in (other, self.conversation):
            for number in range(5):
                expected.append(self.answered(conversation, f'Plan item {number}', 'Done.'))
        expected = expected[4::-1] + expected[:4:-1]
        for limit, budget in ((2, 100), (100, 3), (1, 1)):
            with self.subTest(limit=limit, budget=budget):
                seen, cursor, pages = [], None, 0
                while True:
                    page = self.store.search(self.subject, [other, self.conversation], 'PLAN', cursor=cursor,
                                             limit=limit, turn_budget=budget)
                    self.assertLessEqual(len(page['results']), limit)
                    seen += [item['message'] for item in page['results']]
                    pages += 1
                    cursor = page['cursor']
                    if cursor is None:
                        break
                self.assertEqual(seen, expected)
                self.assertLessEqual(pages, 12)
        # Text that is escaped in JSON fills the 64 KiB answer sooner: the page stops early, with a cursor.
        wide = self.store.create(self.subject, str(uuid4()))
        for _ in range(20):
            self.answered(wide, '\U0001f600' * 150 + ' plan ' + '\U0001f600' * 150, 'Done.')
        page = self.store.search(self.subject, [wide], 'plan')
        self.assertIsNotNone(page['cursor'])
        self.assertLess(len(page['results']), 20)
        worst = [dict(item, title='\U0001f600' * 120, bot_name='\U0001f600' * 80, bot=str(uuid4())) for item in page['results']]
        self.assertLess(len(json.dumps({'results': worst, 'cursor': page['cursor']})), 65536)
        # A time budget stops the scan too, with a cursor to continue.
        ticks = iter(range(100))
        page = self.store.search(self.subject, [other, self.conversation], 'plan', seconds=2,
                                 clock=lambda: next(ticks))
        self.assertIsNotNone(page['cursor'])
        self.assertLess(len(page['results']), 10)

    def test_search_never_finds_an_expired_turn(self):
        """ADR 0204: retention removes the turn, so a search cannot find it."""
        old = self.answered(self.conversation, 'Expired walrus note', 'Walrus kept.')
        current = self.answered(self.conversation, 'Current walrus note', 'Walrus kept.')
        cutoff = time.time() - 30 * 86_400
        self.content_rows("""UPDATE tenant_activity SET recorded_at=?
            WHERE subject=? AND conversation=? AND message=? AND operation='turn.finished'""",
            (cutoff - 1, self.subject, self.conversation, old))
        self.store.expire_terminal_turn(self.subject, self.conversation, old, cutoff)
        page = self.store.search(self.subject, [self.conversation], 'walrus')
        self.assertEqual([item['message'] for item in page['results']], [current])

    def test_a_chosen_title_and_a_kept_plan_expire_with_the_turns_of_their_conversation(self):
        old = self.completed_tool_turn(1)
        self.store.rename(self.subject, self.conversation, 'Reference notes')
        # dezk-ai/dezk#363: each finish writes the turn's work log entry from the tally that the finish carries (none here).
        work_rows = lambda: len(self.content_rows(
            "SELECT 1 FROM content WHERE subject=? AND conversation=? AND message=? AND kind='work'",
            (self.subject, self.conversation, old)).rows)
        entry = self.store.history(self.subject, self.conversation, include_work=True)[-1]['work']
        self.assertEqual({key: entry[key] for key in ('origin', 'outcome', 'tools', 'files', 'answer')},
                         {'origin': None, 'outcome': 'completed', 'tools': [], 'files': [],
                          'answer': 'Reference 1 is remembered.'})
        self.assertNotIn('work', self.store.history(self.subject, self.conversation)[-1])
        self.assertEqual(work_rows(), 1)
        # dezk-ai/dezk#363: a turn keeps its open plan for the next turn of its conversation and agent, for seven days.
        from .kept_plan import KEPT_SECONDS
        bot, other_bot = str(uuid4()), str(uuid4())
        plan = [{'id': 'a', 'content': 'Read the report', 'status': 'completed'},
                {'id': 'b', 'content': 'Send the summary', 'status': 'pending'}]
        self.assertEqual(self.store.store_plan(self.subject, self.conversation, old, bot, plan, now=1000.), {'kept': True})
        other = str(uuid4())  # A conversation with no kept plan and no turn.
        self.assertEqual([self.store.plan(self.subject, self.conversation, bot, now=1000. + KEPT_SECONDS - 1),
                          self.store.plan(self.subject, self.conversation, bot, now=1000. + KEPT_SECONDS),
                          self.store.plan(self.subject, self.conversation, other_bot, now=1001.),
                          self.store.plan(self.subject, other, bot, now=1001.)], [plan, None, None, None])
        for refused in ([dict(plan[1], id=str(index)) for index in range(17)], [dict(plan[1], content='x' * 257)]):
            with self.assertRaisesRegex(ProviderDenied, 'Invalid plan'):
                self.store.store_plan(self.subject, self.conversation, old, bot, refused)
        with self.assertRaisesRegex(ProviderDenied, 'Plan turn not found'):
            self.store.store_plan(self.subject, other, old, bot, plan)
        # A plan with no open item, or none, only removes the kept plan.
        for done in ([dict(plan[1], status='completed')], []):
            self.store.store_plan(self.subject, self.conversation, old, bot, plan)
            self.assertEqual(self.store.store_plan(self.subject, self.conversation, old, bot, done), {'kept': False})
            self.assertIsNone(self.store.plan(self.subject, self.conversation, bot))
        self.store.store_plan(self.subject, self.conversation, old, bot, plan)
        cutoff = time.time() - 30 * 86_400
        self.content_rows("""UPDATE tenant_activity SET recorded_at=?
            WHERE subject=? AND conversation=? AND message=? AND operation='turn.finished'""",
            (cutoff - 1, self.subject, self.conversation, old))
        self.store.expire_terminal_turn(self.subject, self.conversation, old, cutoff)
        listed, = self.store.conversation_list(self.subject)
        self.assertEqual((listed['title'], listed['renamed']), ('', False))
        self.assertIsNone(self.store.plan(self.subject, self.conversation, bot))
        self.assertEqual(work_rows(), 0)
        # A tally outside its bounds refuses the finish, and nothing of the finish is written.
        refused = self.submit('A turn with a bad tally.')
        self.store.append(self.subject, self.conversation, refused, 0, 'Done.')
        for tally in ({'tools': [['write_file', 0]], 'more_tools': 0, 'files': [], 'more_files': 0}, {}, ['x'],
                      {'tools': [['write_file', 1], ['write_file', 2]], 'more_tools': 0, 'files': [], 'more_files': 0},
                      {'tools': [], 'more_tools': 0, 'files': [], 'more_files': 0, 'origin': 'room'},
                      {'tools': [], 'more_tools': 2, 'files': [], 'more_files': 0},
                      {'tools': [], 'more_tools': 0, 'files': ['a.md'], 'more_files': 1}):
            with self.assertRaisesRegex(ProviderDenied, 'Invalid work entry'):
                self.store.finish(self.subject, self.conversation, refused, 'completed', work=tally)
        self.assertFalse(self.store.terminal_exists(self.subject, self.conversation, refused))

    def test_reset_does_not_make_old_activity_current_and_refuses_foreign_cursor(self):
        ids = []
        for number in range(52):
            conversation = self.store.create(self.subject)
            self.store.submit(self.subject, conversation, str(uuid4()), f'Question {number}')
            ids.append(conversation)
        first = self.store.conversation_list(self.subject)
        self.assertEqual([row['conversation'] for row in first], [ids[-1]])
        self.store.submit(self.subject, ids[0], str(uuid4()), 'New activity in the retired context')
        self.assertEqual([row['conversation'] for row in self.store.conversation_list(self.subject)], [ids[-1]])
        self.assertEqual(self.store.conversation_list(self.subject, before=ids[-1]), [])
        self.assertFalse(self.store.active(self.subject, ids[0]))
        self.assertTrue(self.store.active(self.subject, ids[-1]))
        default_bot, other_bot = str(uuid4()), str(uuid4())
        named = self.store.create(self.subject, other_bot)
        self.store.submit(self.subject, named, str(uuid4()), 'Other bot')
        filtered = self.store.conversation_list(self.subject, bot=default_bot, default_bot=default_bot)
        self.assertEqual(filtered[0]['conversation'], ids[-1])
        self.assertNotIn(named, [row['conversation'] for row in filtered])
        self.assertEqual([row['conversation'] for row in self.store.conversation_list(
            self.subject, bot=other_bot, default_bot=default_bot)], [named])
        self.assertEqual(self.store.conversation_list(self.subject, bot=other_bot, default_bot=default_bot,
                                                     before=ids[-1]), [])
        foreign = self.store.create(self.other)
        self.store.submit(self.other, foreign, str(uuid4()), 'Private')
        with self.assertRaises(ProviderDenied):
            self.store.conversation_list(self.subject, before=foreign)

    def test_simultaneous_first_open_uses_one_context_for_the_bot(self):
        bot = str(uuid4())
        ready = Barrier(2)

        def open_bot():
            store = self.open()
            try:
                ready.wait()
                return store.create(self.subject, bot, if_absent=True)
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            opened = list(pool.map(lambda _: open_bot(), range(2)))
        self.assertEqual(opened[0], opened[1])
        self.assertEqual([row[1] for row in self.store.active_rows(self.subject) if row[0] == bot], opened[:1])

    def test_history_interfaces_share_recorded_times_without_future_cursor_times(self):
        message = self.completed_tool_turn(1)
        full = self.store.history(self.subject, self.conversation)[0]
        one = self.store.history_turn(self.subject, self.conversation, message)
        page = self.store.history_page(self.subject, self.conversation, before=None, limit=2)['turns'][0]
        for field in ('started_at', 'finished_at'):
            self.assertIsInstance(full[field], float)
            self.assertEqual(full[field], one[field])
            self.assertEqual(full[field], page[field])
        cursor = self.store.history(self.subject, self.conversation, cursor=one['cursor'])[0]
        self.assertNotIn('started_at', cursor)
        self.assertNotIn('finished_at', cursor)
        current = self.submit('not started')
        pending = self.store.history_turn(self.subject, self.conversation, current)
        self.assertIsNone(pending['started_at'])
        self.assertIsNone(pending['finished_at'])

    def test_history_pages_keep_positions_across_new_turns_and_reopen(self):
        self.assertEqual(self.store.history_page(self.subject, self.conversation, before=None, limit=2),
                         {'turns': [], 'next_before': None})
        messages = [self.completed_tool_turn(n) for n in range(5)]
        page = self.store.history_page(self.subject, self.conversation, before=None, limit=2)
        self.assertEqual([t['message'] for t in page['turns']], messages[-2:])
        self.assertEqual([t['cursor'] for t in page['turns']], [4, 5])
        self.assertEqual(page['next_before'], 4)
        for full, paged in zip(
            self.store.history(self.subject, self.conversation, include_requests=True)[-2:], page['turns'], strict=True
        ):
            # A page adds its position and, from the activity log, when the turn started and finished.
            self.assertEqual(full, {k: v for k, v in paged.items() if k != 'cursor'})
            self.assertTrue(paged['started_at'] is None or paged['started_at'] <= (paged['finished_at'] or paged['started_at']))
            self.assertTrue(paged['finished_at'] is None or isinstance(paged['finished_at'], float))
        current = self.submit('new incomplete turn')
        self.store.close()
        self.store = self.open()
        with patch.object(self.store, '_history_turn', wraps=self.store._history_turn) as reads:
            older = self.store.history_page(self.subject, self.conversation, before=page['next_before'], limit=2)
            self.assertEqual(reads.call_count, 2)
        self.assertEqual([t['message'] for t in older['turns']], messages[1:3])
        self.assertEqual(older['next_before'], 2)
        self.assertEqual(older, self.store.history_page(self.subject, self.conversation, before=4, limit=2))
        oldest = self.store.history_page(self.subject, self.conversation, before=2, limit=2)
        self.assertEqual([t['message'] for t in oldest['turns']], messages[:1])
        self.assertIsNone(oldest['next_before'])
        self.assertEqual(self.store.history_page(self.subject, self.conversation, before=1, limit=2),
                         {'turns': [], 'next_before': None})
        newest = self.store.history_page(self.subject, self.conversation, before=None, limit=1)
        self.assertEqual(newest['turns'][0]['message'], current)
        self.assertEqual(newest['turns'][0]['outcome'], 'incomplete')

    def test_large_conversation_is_fully_reachable_through_byte_bounded_pages(self):
        from .conversation_service import bounded_history_page, bounded_history_response
        from .service_rpc import RPC_RESPONSE_LIMIT, canonical
        messages = []
        for number in range(24):
            message = self.submit(f'Question {number}')
            self.store.append(self.subject, self.conversation, message, 0, 'answer ' * 1000)
            self.store.finish(self.subject, self.conversation, message, 'completed')
            messages.append(message)
        with self.assertRaisesRegex(ProviderDenied, 'transport limit'):
            bounded_history_response(self.store.history(self.subject, self.conversation))
        before, collected = None, []
        while True:
            page = bounded_history_page(self.store.history_page(self.subject, self.conversation, before=before, limit=50))
            self.assertLessEqual(len((canonical({'ok': True, 'result': page}) + '\n').encode()), RPC_RESPONSE_LIMIT)
            self.assertTrue(all(t['chunks'] == ['answer ' * 1000] for t in page['turns']))
            collected = [t['message'] for t in page['turns']] + collected
            if page['next_before'] is None:
                break
            self.assertTrue(before is None or page['next_before'] < before)
            before = page['next_before']
        self.assertEqual(collected, messages)

    def test_history_page_denies_invalid_windows_foreign_objects_and_lost_authority(self):
        self.completed_tool_turn(1)
        for before, limit in ((True, 1), (0, 1), (-1, 1), (2**53, 1), ('1', 1),
                              (None, True), (None, 0), (None, 51), (None, 1.5), (2, 1)):
            with self.subTest(before=before, limit=limit), self.assertRaises(ProviderDenied):
                self.store.history_page(self.subject, self.conversation, before=before, limit=limit)
        for subject, conversation in ((self.other, self.conversation), (self.subject, str(uuid4()))):
            with self.assertRaises(ProviderDenied):
                self.store.history_page(subject, conversation, before=None, limit=1)
        original = self.store._history_turn
        def revoke(*args, **kwargs):
            turn = original(*args, **kwargs)
            self.allowed = False
            return turn
        with patch.object(self.store, '_history_turn', side_effect=revoke), self.assertRaises(ProviderDenied):
            self.store.history_page(self.subject, self.conversation, before=None, limit=1)
        before = len(self.resolutions)
        with self.assertRaises(ProviderDenied):
            self.store.history_page(self.subject, self.conversation, before=None, limit=1)
        self.assertEqual(len(self.resolutions), before)

    def test_long_model_history_preserves_text_without_reading_ui_tool_details(self):
        for number in range(22):
            self.completed_tool_turn(number)
        current = self.submit('Compare reference 0 with reference 21.')
        with patch.object(self.store, 'read', wraps=self.store.read) as reads:
            cursor = self.store.begin_agent_turn(self.subject, self.conversation, current)
        # Earlier answers are counted for the terminal check, not decrypted.
        self.assertFalse([call for call in reads.call_args_list if call.args[4] == 'answer'])
        future = self.submit('A future queued question must not enter this context.')
        full = self.store.history(self.subject, self.conversation, cursor=cursor)
        with patch.object(self.store, 'read', wraps=self.store.read) as reads:
            projected = self.store.history(self.subject, self.conversation,
                                           cursor=cursor, include_details=False)
        self.assertEqual(projected, [{key: row[key] for key in ('message', 'text', 'chunks', 'outcome')}
                                     for row in full])
        self.assertEqual(len(projected), 23)
        self.assertEqual(projected[0]['text'], 'Remember reference 0.')
        self.assertEqual(projected[-2]['chunks'], ['Reference 21 is remembered.'])
        self.assertNotIn(future, [row['message'] for row in projected])
        self.assertTrue(all(call.args[4] != 'agent-record' for call in reads.call_args_list))
        self.assertEqual(len(full[0]['actions']), 2)
        self.assertEqual(self.store.history(self.subject, self.conversation, cursor=cursor), full)
        self.store.close()
        self.store = self.open()
        self.assertEqual(self.store.history(self.subject, self.conversation,
                                            cursor=cursor, include_details=False), projected)

    def test_an_earlier_turn_with_missing_or_extra_chunks_blocks_the_next(self):
        message = self.submit()
        for sequence, text in enumerate(('one', ' two')):
            self.store.append(self.subject, self.conversation, message, sequence, text)
        self.store.finish(self.subject, self.conversation, message, 'completed')
        next_message = self.submit('Next question')
        self.content_rows('''DELETE FROM content WHERE subject=? AND conversation=?
            AND message=? AND kind='answer' AND sequence=1''', (self.subject, self.conversation, message))
        with self.assertRaisesRegex(ProviderDenied, 'Incomplete terminal content'):
            self.store.begin_agent_turn(self.subject, self.conversation, next_message)
        self.content_rows('''UPDATE content SET sequence=2 WHERE subject=? AND conversation=?
            AND message=? AND kind='answer' AND sequence=0''', (self.subject, self.conversation, message))
        with self.assertRaisesRegex(ProviderDenied, 'Incomplete content sequence'):
            self.store.begin_agent_turn(self.subject, self.conversation, next_message)

    def test_restart_idempotency_and_durable_prefix(self):
        request = str(uuid4())
        message = self.submit(request=request)
        self.store.append(self.subject, self.conversation, message, 0, 'first')
        self.store.close()
        self.store = self.open()
        self.assertEqual(self.submit(request=request), message)
        self.assertEqual(self.store.history(self.subject, self.conversation)[0]['chunks'], ['first'])
        self.store.append(self.subject, self.conversation, message, 0, 'first')
        self.store.append(self.subject, self.conversation, message, 1, ' second')
        self.store.finish(self.subject, self.conversation, message, 'completed')
        self.assertEqual([{k: v for k, v in turn.items() if k not in ('started_at', 'finished_at')}
                          for turn in self.store.history(self.subject, self.conversation)], [
            {'message': message, 'text': 'synthetic private question',
             'chunks': ['first', ' second'], 'outcome': 'completed', 'alignment': None, 'actions': [], 'provenance': [], 'sources': [], 'citations': None}])
        data = self.at_rest()
        self.assertNotIn(b'synthetic private question', data)
        self.assertNotIn(b' second', data)

    def test_correction_mark_survives_restart_without_terminal_rewrite(self):
        message = self.correction_turn(corrected=False)
        self.store.close()
        self.store = self.open()
        self.assertIs(self.store.history_turn(self.subject, self.conversation, message)['corrected'], False)
        self.assertEqual(self.store.observe_delivery(self.subject, self.conversation, message,
            outcome='round_limit', corrected=False), {'found': True, 'result': True})
        with self.assertRaises(ProviderDenied):
            self.store.finish(self.subject, self.conversation, message, 'round_limit')

    def test_round_limit_survives_restart_and_allows_a_new_turn(self):
        message = self.submit()
        self.store.append(self.subject, self.conversation, message, 0, 'Partial findings')
        self.store.finish(self.subject, self.conversation, message, 'round_limit')
        self.store.close()
        self.store = self.open()
        turn = self.store.history(self.subject, self.conversation)[0]
        self.assertEqual(turn['outcome'], 'round_limit')
        self.assertEqual(turn['chunks'], ['Partial findings'])
        self.store.finish(self.subject, self.conversation, message, 'round_limit')
        with self.assertRaises(ProviderDenied):
            self.store.finish(self.subject, self.conversation, message, 'completed')
        next_message = self.submit('A narrower question')
        self.assertNotEqual(next_message, message)
        cursor = self.store.begin_agent_turn(self.subject, self.conversation, next_message)
        self.assertEqual(self.store.agent_turn(self.subject, self.conversation, next_message),
                         {'version': 1, 'base_cursor': cursor})

    def test_completed_answer_feedback_is_encrypted_replaceable_and_aggregate_only(self):
        message = self.submit()
        self.store.append(self.subject, self.conversation, message, 0, 'answer')
        self.store.finish(self.subject, self.conversation, message, 'completed')
        first = self.store.record_feedback(
            self.subject, self.conversation, message, 'useful', 'Saved me time.', clock=lambda: 10)
        self.assertEqual(first, {'rating': 'useful', 'comment': 'Saved me time.'})
        self.assertEqual(self.store.record_feedback(
            self.subject, self.conversation, message, 'useful', 'Saved me time.', clock=lambda: 11), first)
        self.assertEqual(self.store.history(self.subject, self.conversation, include_feedback=True)[0]['feedback'],
                         first)
        replaced = self.store.record_feedback(
            self.subject, self.conversation, message, 'missing-source', 'Needs a citation.', clock=lambda: 12)
        self.assertEqual(self.store.history(self.subject, self.conversation, include_feedback=True)[0]['feedback'],
                         replaced)
        other_conversation = self.store.create(self.other)
        other_message = self.store.submit(
            self.other, other_conversation, str(uuid4()), 'Second private question')
        self.store.append(self.other, other_conversation, other_message, 0, 'Second answer')
        self.store.finish(self.other, other_conversation, other_message, 'completed')
        self.store.record_feedback(
            self.other, other_conversation, other_message, 'incorrect', '', clock=lambda: 13)
        self.assertEqual(self.store.feedback_summary(), {
            'responses': 2, 'participants': 2,
            'ratings': {'incorrect': 1, 'missing-source': 1, 'useful': 0},
        })
        raw = self.at_rest()
        self.assertNotIn(b'Saved me time.', raw)
        self.assertNotIn(b'Needs a citation.', raw)

    def test_feedback_stays_out_of_every_read_but_the_owners_own(self):
        """ADR 0061, owner decision 2026-10-23: a read for anyone other than the
        author (audit, assistant, export, relay) leaves feedback out; the
        owner's page reads still show it, and leaving it out adds no statement."""
        message = self.submit()
        self.store.append(self.subject, self.conversation, message, 0, 'answer')
        self.store.finish(self.subject, self.conversation, message, 'completed')
        given = self.store.record_feedback(self.subject, self.conversation, message, 'incorrect', 'Wrong total.')

        def traced(read):
            return self.traced(self.store, read)

        def feedback_reads(statements):
            return [sql for sql in statements if 'answer_feedback' in sql or "kind='feedback'" in sql]

        reads = {
            'history': lambda **flag: self.store.history(self.subject, self.conversation, **flag)[0],
            'history_page': lambda **flag: self.store.history_page(
                self.subject, self.conversation, before=None, limit=5, **flag)['turns'][0],
        }
        for name, read in reads.items():
            with self.subTest(read=name):
                owner, owner_statements = traced(lambda *, _read=read: _read(include_feedback=True))
                other, other_statements = traced(read)
                self.assertEqual(owner['feedback'], given)
                self.assertNotIn('feedback', other)
                self.assertNotIn('Wrong total.', repr(other))
                self.assertEqual({key: value for key, value in owner.items() if key != 'feedback'}, other)
                self.assertTrue(feedback_reads(owner_statements))
                self.assertEqual(feedback_reads(other_statements), [])
                self.assertLess(len(other_statements), len(owner_statements))
        # A single-turn read (the audit turn, a room share, a relay) has no feedback option.
        turn, statements = traced(lambda: self.store.history_turn(self.subject, self.conversation, message))
        self.assertNotIn('feedback', turn)
        self.assertEqual(feedback_reads(statements), [])
        # The reader's own access decides as well: an access that does not
        # admit 'feedback' (a tenant audit login) gets none even when asked.
        admitted = self.authorize

        def history_only(tenant, subject, operation, conversation, message=None):
            if operation != 'history':
                raise ProviderDenied('Tenant audit read denied.')
            return admitted(tenant, subject, operation, conversation, message)

        self.store.authorize = history_only
        for name, read in reads.items():
            with self.subTest(read=name, access='history only'):
                turn, statements = traced(lambda *, _read=read: _read(include_feedback=True))
                self.assertNotIn('feedback', turn)
                self.assertEqual(feedback_reads(statements), [])

    def test_feedback_denies_incomplete_foreign_missing_and_invalid_records(self):
        message = self.submit()
        with self.assertRaises(ProviderDenied):
            self.store.record_feedback(self.subject, self.conversation, message, 'useful', '')
        self.store.append(self.subject, self.conversation, message, 0, 'answer')
        self.store.finish(self.subject, self.conversation, message, 'completed')
        for rating, comment in (('other', ''), ('useful', 'x' * 2049)):
            with self.assertRaises(ProviderDenied):
                self.store.record_feedback(self.subject, self.conversation, message, rating, comment)
        for subject, conversation, candidate in (
                (self.other, self.conversation, message),
                (self.subject, str(uuid4()), message),
                (self.subject, self.conversation, str(uuid4()))):
            with self.assertRaises(ProviderDenied):
                self.store.record_feedback(subject, conversation, candidate, 'incorrect', '')
        canceled = self.submit(request=str(uuid4()))
        self.store.append(self.subject, self.conversation, canceled, 0, 'partial')
        self.store.finish(self.subject, self.conversation, canceled, 'canceled')
        empty = self.submit(request=str(uuid4()))
        self.store.finish(self.subject, self.conversation, empty, 'completed')
        for candidate in (canceled, empty):
            with self.assertRaises(ProviderDenied):
                self.store.record_feedback(self.subject, self.conversation, candidate, 'useful', '')
        self.assertEqual(self.store.feedback_summary()['responses'], 0)

    def test_conflicting_retries_and_independent_connections(self):
        request = str(uuid4())
        message = self.submit(request=request)
        peer = self.open()
        try:
            self.assertEqual(peer.submit(self.subject, self.conversation, request,
                                         'synthetic private question'), message)
            with self.assertRaises(ProviderDenied):
                peer.submit(self.subject, self.conversation, request, 'changed')
            another = peer.create(self.subject)
            with self.assertRaises(ProviderDenied):
                peer.submit(self.subject, another, request, 'synthetic private question')
        finally:
            peer.close()
        self.assertEqual(len(self.store.history(self.subject, self.conversation)), 1)

    def test_simultaneous_retries_commit_one_turn(self):
        request = str(uuid4())
        ready = Barrier(2)

        def submit():
            peer = self.open()
            try:
                ready.wait(timeout=5)
                return peer.submit(self.subject, self.conversation, request, 'same request')
            finally:
                peer.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: submit(), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(len(self.store.history(self.subject, self.conversation)), 1)

    def test_authority_expiring_during_read_does_not_return_content(self):
        self.submit()
        for include_details in (True, False):
            checks = iter((True, False))
            self.store.authorize = lambda *args, _checks=checks: next(_checks)
            with self.subTest(include_details=include_details), self.assertRaises(ProviderDenied):
                self.store.history(self.subject, self.conversation, include_details=include_details)

    def test_foreign_subject_denied_at_every_content_operation(self):
        message = self.submit()
        for operation in (
            lambda: self.store.history(self.other, self.conversation),
            lambda: self.store.history(self.other, self.conversation, include_details=False),
            lambda: self.store.submit(self.other, self.conversation, str(uuid4()), 'foreign'),
            lambda: self.store.append(self.other, self.conversation, message, 0, 'foreign'),
            lambda: self.store.finish(self.other, self.conversation, message, 'completed'),
        ):
            with self.subTest(operation=operation), self.assertRaises(ProviderDenied):
                operation()
        tenant = str(uuid4())
        foreign = self.open(tenant)
        with self.assertRaises(ProviderDenied):
            foreign.history(self.subject, self.conversation)
        self.assertEqual(len(self.content_rows('SELECT tenant FROM conversation_namespaces WHERE tenant=?', (tenant,)).fetchall()), 1)

    def test_missing_authority_and_sealed_custody_fail_before_content(self):
        self.allowed = False
        count = len(self.resolutions)
        with self.assertRaises(ProviderDenied):
            self.store.history(self.subject, self.conversation)
        self.assertEqual(len(self.resolutions), count)
        self.allowed = True
        self.sealed = True
        with self.assertRaises(ProviderDenied):
            self.submit()
        with self.assertRaises(ProviderDenied):
            self.store.history(self.subject, self.conversation)
        self.sealed = False
        self.assertEqual(self.store.history(self.subject, self.conversation), [])
        # Decision A: with the process's key checks, a key that opened the conversation once is not
        # proved again by a decrypting read; a different key is, and fails before any write under it.
        from .conversations import KeyChecks
        self.store.key_checks = KeyChecks()
        message = self.submit()
        with patch.object(type(self.store), 'read', autospec=True, side_effect=type(self.store).read) as reads:
            second = self.submit()
            # The start of an agent turn authorizes 'append' once, with its key resolve.
            authorized, authorize = [], self.store.authorize
            self.store.authorize = lambda *args: authorized.append(args[2]) or authorize(*args)
            self.store.begin_agent_turn(self.subject, self.conversation, message)
            self.store.authorize = authorize
        self.assertEqual(authorized, ['append'])
        self.assertEqual([call.args[4:6] for call in reads.call_args_list if call.args[5] in ('conversation', 'user')], [])
        self.keys[self.subject] = os.urandom(32)
        for operation in (self.submit, lambda: self.store.begin_agent_turn(self.subject, self.conversation, second)):
            with self.assertRaises(ProviderDenied):
                operation()

    def test_chunk_order_cancellation_and_size_limits(self):
        message = self.submit()
        with self.assertRaises(ProviderDenied):
            self.store.append(self.subject, self.conversation, message, 1, 'gap')
        self.store.append(self.subject, self.conversation, message, 0, 'x' * ANSWER_LIMIT)
        with self.assertRaises(ProviderDenied):
            self.store.append(self.subject, self.conversation, message, 1, 'overflow')
        self.store.finish(self.subject, self.conversation, message, 'canceled')
        self.store.finish(self.subject, self.conversation, message, 'canceled')
        with self.assertRaises(ProviderDenied):
            self.store.finish(self.subject, self.conversation, message, 'completed')
        with self.assertRaises(ProviderDenied):
            self.store.append(self.subject, self.conversation, message, 1, 'late')
        self.assertEqual(self.store.history(self.subject, self.conversation)[0]['outcome'], 'canceled')
        # An append reads its user message, chunk sizes and terminal check in one statement, with no
        # separate content read, and a replay reads only its own chunk. The size bound
        # from the ciphertext sizes is above the exact UTF-8 bytes; near the limit the exact bytes decide.
        accented = self.submit('accented answer')
        reads = []
        original = self.store.read
        def counted(*args):
            reads.append(args[4])
            return original(*args)
        with patch.object(self.store, 'read', counted):
            for sequence in range(3):
                self.store.append(self.subject, self.conversation, accented, sequence, 'é' * 1000)
            self.assertEqual(reads, [])
            self.assertEqual(self.store.append(self.subject, self.conversation, accented, 1, 'é' * 1000), 1)
            self.assertEqual(reads, ['answer'])
        # 66,000 bytes stored, whose JSON escapes make a bound of 198,000: the exact bytes decide.
        self.store.append(self.subject, self.conversation, accented, 3, 'é' * 30000)
        with self.assertRaises(ProviderDenied):
            self.store.append(self.subject, self.conversation, accented, 4, 'x' * (ANSWER_LIMIT - 66000 + 1))
        self.store.append(self.subject, self.conversation, accented, 4, 'x' * (ANSWER_LIMIT - 66000))
        for invalid in ('', '\ud800', 'é' * 8193):
            with self.subTest(invalid_length=len(invalid)), self.assertRaises(ProviderDenied):
                self.submit(invalid)

    def test_ciphertext_cannot_move_between_messages_or_conversations(self):
        first = self.submit('first private question')
        second = self.submit('second private question')
        self.content_rows('''UPDATE content SET (nonce, ciphertext) =
            (SELECT nonce, ciphertext FROM content WHERE message=? AND kind='user')
            WHERE message=? AND kind='user' ''', (first, second))
        with self.assertRaises(ProviderDenied):
            self.store.history(self.subject, self.conversation)
        # An append authenticates its user message from the row of its one combined read.
        with self.assertRaisesRegex(ProviderDenied, 'authentication'):
            self.store.append(self.subject, self.conversation, second, 0, 'moved')

    def test_incomplete_chunk_and_terminal_tampering_fail_closed(self):
        message = self.submit()
        self.store.append(self.subject, self.conversation, message, 0, 'one')
        self.store.append(self.subject, self.conversation, message, 1, 'two')
        self.store.finish(self.subject, self.conversation, message, 'completed')
        self.content_rows("DELETE FROM content WHERE message=? AND kind='answer' AND sequence=1", (message,))
        with self.assertRaises(ProviderDenied):
            self.store.history(self.subject, self.conversation)

    def test_agent_turn_fixes_base_cursor_before_later_content(self):
        prior = self.submit('prior question')
        message = self.submit('admitted question')
        with self.assertRaisesRegex(ProviderDenied, 'Earlier conversation turn is incomplete'):
            self.store.begin_agent_turn(self.subject, self.conversation, message)
        self.store.append(self.subject, self.conversation, prior, 0, 'prior answer')
        self.store.finish(self.subject, self.conversation, prior, 'completed')
        cursor = self.store.begin_agent_turn(self.subject, self.conversation, message)
        self.assertEqual(self.store.begin_agent_turn(self.subject, self.conversation, message), cursor)
        self.store.append(self.subject, self.conversation, message, 0, 'later answer')
        self.store.finish(self.subject, self.conversation, message, 'completed')
        future = self.submit('future queued question')
        self.assertNotEqual(future, message)
        self.store.close()
        self.store = self.open()
        self.assertEqual(self.store.agent_turn(self.subject, self.conversation, message),
                         {'version': 1, 'base_cursor': cursor})
        self.assertEqual(self.store.history(self.subject, self.conversation, cursor=cursor), [
            {'message': prior, 'text': 'prior question', 'chunks': ['prior answer'], 'outcome': 'completed', 'alignment': None, 'actions': [], 'provenance': [], 'sources': [], 'citations': None},
            {'message': message, 'text': 'admitted question', 'chunks': [], 'outcome': 'incomplete', 'alignment': None, 'actions': [], 'provenance': [], 'sources': [], 'citations': None}])
        self.assertEqual(len(self.store.history(self.subject, self.conversation)), 3)

    def test_canceled_prior_turn_allows_new_agent_context_without_losing_partial_history(self):
        prior = self.submit('interrupted question')
        self.store.append(self.subject, self.conversation, prior, 0, 'partial answer')
        message = self.submit('new question')
        with self.assertRaisesRegex(ProviderDenied, 'Earlier conversation turn is incomplete'):
            self.store.begin_agent_turn(self.subject, self.conversation, message)
        self.store.finish(self.subject, self.conversation, prior, 'canceled')
        self.store.close()
        self.store = self.open()
        cursor = self.store.begin_agent_turn(self.subject, self.conversation, message)
        self.assertEqual(self.store.history(self.subject, self.conversation, cursor=cursor), [
            {'message': prior, 'text': 'interrupted question',
             'chunks': ['partial answer'], 'outcome': 'canceled', 'alignment': None, 'actions': [], 'provenance': [], 'sources': [], 'citations': None},
            {'message': message, 'text': 'new question', 'chunks': [], 'outcome': 'incomplete', 'alignment': None, 'actions': [], 'provenance': [], 'sources': [], 'citations': None}])

    def test_a_host_preload_call_is_marked_and_named_in_the_owner_summary(self):
        """ADR 0024 amendment 2026-10-07: only a host-observed call may carry preload: true."""
        call = {'type': 'tool_call', 'id': str(uuid4()), 'name': 'workspace_notes',
                'arguments': {'action': 'inspect'}, 'preload': True}
        wrapper = ConversationStore.agent_record(1, 'host-observed', call)
        self.assertTrue(ConversationStore.action_summary(wrapper)['preload'])
        plain = {key: value for key, value in call.items() if key != 'preload'}
        self.assertNotIn('preload', ConversationStore.action_summary(
            ConversationStore.agent_record(1, 'host-observed', plain)))
        # A routine result names its routine uncut, only when it posts to a room.
        schedule = str(uuid4())
        for content, routine in ((json.dumps({'success': True, 'job_id': schedule, 'prompt': 'x' * 1100,
                                              'room': {'name': 'TEST'}}), schedule),
                                 (json.dumps({'success': True, 'job_id': schedule}), None),
                                 ('not json', None)):
            summary = ConversationStore.action_summary(ConversationStore.agent_record(1, 'host-observed', {
                'type': 'tool_result', 'tool_call_id': str(uuid4()), 'name': 'cronjob_manage', 'content': content}))
            self.assertEqual(summary.get('routine'), routine)
        # A tool kind gives the uncut view of a step that its chat card shows (``action_views``): the
        # fields that it adds to the summary. A step of another tool, a view of None, or a view that would replace a
        # field of the summary adds none.
        command = 'x' * 1100
        views = {'example.run': lambda record: ({'view': {'command': command}} if record['type'] == 'tool_call' else
                                                {'text': 'replaced'})}
        with patch('workspaces.extensions.part', lambda kind, field, environment=None: (
                views if (kind, field) == ('tools', 'action_views') else None)):
            for name, kind, card in (('example.run', 'tool_call', {'command': command}),
                                     ('example.run', 'tool_result', None), ('example.other', 'tool_call', None)):
                record = ({'type': kind, 'id': str(uuid4()), 'name': name, 'arguments': {'command': command}}
                          if kind == 'tool_call' else
                          {'type': kind, 'tool_call_id': str(uuid4()), 'name': name, 'content': 'not json'})
                summary = ConversationStore.action_summary(ConversationStore.agent_record(1, 'host-observed', record))
                self.assertEqual((summary.get('view'), summary['text'] == 'replaced'), (card, False))
        for bad in ({**call, 'preload': False}, {**call, 'preload': 1}):
            with self.assertRaises(ProviderDenied):
                ConversationStore.agent_record(1, 'host-observed', bad)
        with self.assertRaises(ProviderDenied):
            ConversationStore.agent_record(1, 'guest-declared', call)

    def test_agent_records_are_encrypted_ordered_and_exactly_replayable(self):
        message = self.submit()
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        call_id = str(uuid4())
        guest = {'type': 'message', 'role': 'user', 'content': 'guest local context'}
        call = {'type': 'tool_call', 'id': call_id, 'name': 'terminal.run',
                'arguments': {'command': 'pwd'}}
        result = {'type': 'tool_result', 'tool_call_id': call_id,
                  'name': 'terminal.run', 'content': '/workspace'}
        self.assertEqual(self.store.append_agent_record(
            self.subject, self.conversation, message, 0, 1, 'guest-declared', guest), 0)
        self.assertEqual(self.store.append_agent_record(
            self.subject, self.conversation, message, 1, 1, 'host-observed', call), 1)
        self.assertEqual(self.store.append_agent_record(
            self.subject, self.conversation, message, 2, 2, 'guest-declared', result), 2)
        self.store.close()
        self.store = self.open()
        self.assertEqual(self.store.append_agent_record(
            self.subject, self.conversation, message, 2, 2, 'guest-declared', result), 2)
        records = self.store.agent_records(self.subject, self.conversation, message)
        self.assertEqual([item['record'] for item in records], [guest, call, result])
        self.assertEqual([item['round'] for item in records], [1, 1, 2])
        self.assertEqual({item['origin'] for item in records}, {'guest-declared', 'host-observed'})
        self.assertEqual({item['provenance'] for item in records}, {'unknown-access'})
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(self.subject, self.conversation, message, 2, 2,
                'guest-declared', {**result, 'content': 'changed'})
        raw = self.at_rest()
        for private in ('guest local context', '"command":"pwd"', '/workspace'):
            self.assertNotIn(private.encode(), raw)

    def test_verification_diagnostic_rejects_unknown_or_unbounded_fields(self):
        from .conversations import verification_checked
        for value in ({'code': 'unknown', 'checks': []},
                      {'code': 'unread-citations', 'checks': ['gmail:message/private']},
                      {'code': 'unread-browser-links', 'checks': ['gmail:message/private']},
                      {'code': 'unread-citations', 'checks': [], 'text': 'private'}):
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                verification_checked(value)

    def test_sources_are_host_records_and_citations_must_name_one(self):
        message = self.submit()
        dispatch = str(uuid4())
        source = {'citation': 'drive:file/f1@version/7', 'provider': 'example', 'operation': 'drive.read',
                  'dispatch': dispatch, 'read_at': 1789000000.0}
        self.assertEqual(self.store.record_source(self.subject, self.conversation, message, 1, source), 1)
        self.assertEqual(self.store.record_source(self.subject, self.conversation, message, 1, dict(source)), 1)
        with self.assertRaises(ProviderDenied):
            self.store.record_source(self.subject, self.conversation, message, 1, {**source, 'citation': 'x:y'})
        for invalid in ({**source, 'citation': ''}, {**source, 'citation': 'has space'}, {**source, 'extra': 1},
                        {**source, 'dispatch': 'nope'}, {**source, 'read_at': -1}, {**source, 'provider': ''}):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                self.store.record_source(self.subject, self.conversation, message, 2, invalid)
        # Only a web search source has a title and a snippet, each bounded plain text.
        web = {**source, 'citation': 'https://a.example.com/x', 'provider': 'web-search', 'operation': 'web.search',
               'title': 'Page <3 & more', 'snippet': 'What the page says.'}
        for invalid in ({**source, 'title': 'T'}, {**web, 'title': ''}, {**web, 'title': 'é' * 129},
                        {**web, 'snippet': 'x' * 513}, {**web, 'title': '<b>bold</b>'}, {**web, 'title': None},
                        {**web, 'snippet': 'a\nb'}, {**web, 'snippet': 'a\u202eb'}, {**web, 'summary': 'x'}):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                self.store.record_source(self.subject, self.conversation, message, 3, invalid)
        with self.assertRaises(ProviderDenied):
            self.store.record_source(self.subject, self.conversation, message, 0, source)
        with self.assertRaises(ProviderDenied):
            self.store.record_source(self.other, self.conversation, message, 1, source)
        self.store.record_source(self.subject, self.conversation, message, 2,
                                 {**source, 'citation': 'gmail:message/m1@history/9', 'operation': 'mail.read'})
        with self.assertRaisesRegex(ProviderDenied, 'did not read'):
            self.store.claim_citations(self.subject, self.conversation, message, ['drive:file/f1@version/8'])
        with self.assertRaises(ProviderDenied):
            self.store.claim_citations(self.subject, self.conversation, message, ['bad citation'])
        claimed = self.store.claim_citations(self.subject, self.conversation, message,
                                             ['gmail:message/m1@history/9', 'gmail:message/m1@history/9'])
        self.assertEqual(claimed, ['gmail:message/m1@history/9'])
        self.assertEqual(self.store.claim_citations(self.subject, self.conversation, message,
                                                    ['gmail:message/m1@history/9']), claimed)
        with self.assertRaises(ProviderDenied):
            self.store.claim_citations(self.subject, self.conversation, message, ['drive:file/f1@version/7'])
        turn = self.store.history(self.subject, self.conversation)[0]
        self.assertEqual(turn['sources'], ['drive:file/f1@version/7', 'gmail:message/m1@history/9'])
        self.assertEqual(turn['citations'], ['gmail:message/m1@history/9'])
        self.assertNotIn('source_details', turn)  # no title or snippet: the turn shape is as before
        self.store.record_source(self.subject, self.conversation, message, 3, {**web, 'title': 'é' * 128})
        self.store.record_source(self.subject, self.conversation, message, 4,
                                 {key: value for key, value in web.items() if key != 'title'} | {'citation': 'https://b.example.com/'})
        turn = self.store.history(self.subject, self.conversation)[0]
        self.assertEqual(turn['sources'][2:], ['https://a.example.com/x', 'https://b.example.com/'])
        self.assertEqual(turn['source_details'], [None, None, {'title': 'é' * 128, 'snippet': 'What the page says.'},
                                                  {'snippet': 'What the page says.'}])
        self.store.append(self.subject, self.conversation, message, 0, 'answer')
        self.store.finish(self.subject, self.conversation, message, 'completed')
        with self.assertRaises(ProviderDenied):
            self.store.record_source(self.subject, self.conversation, message, 3, source)
        self.assertEqual(self.store.record_source(self.subject, self.conversation, message, 1, source), 1)
        second = self.submit('second question')
        self.assertEqual(self.store.history(self.subject, self.conversation)[1]['sources'], [])
        self.assertIsNone(self.store.history(self.subject, self.conversation)[1]['citations'])
        with self.assertRaisesRegex(ProviderDenied, 'did not read'):
            self.store.claim_citations(self.subject, self.conversation, second, ['drive:file/f1@version/7'])

    def test_alignment_record_is_exact_visible_and_never_authority(self):
        message = self.submit()
        result = {'checker_version': 1, 'statement_version': 3, 'request_digest': 'a' * 64,
                  'decision': 'concern', 'mode': 'advisory',
                  'reason': 'Weak evidence; suggest review.'}
        self.assertEqual(self.store.record_alignment(
            self.subject, self.conversation, message, 1, result), 1)
        self.assertEqual(self.store.record_alignment(
            self.subject, self.conversation, message, 1, dict(result)), 1)
        with self.assertRaises(ProviderDenied):
            self.store.record_alignment(self.subject, self.conversation, message, 1,
                                        {**result, 'decision': 'pass'})
        for invalid in ({**result, 'decision': 'block'}, {**result, 'reason': ''},
                        {**result, 'extra': 1}, {**result, 'request_digest': 'z' * 64},
                        {**result, 'mode': 'human'}, {**result, 'statement_version': 0}):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                self.store.record_alignment(self.subject, self.conversation, message, 2, invalid)
        with self.assertRaises(ProviderDenied):
            self.store.record_alignment(self.subject, self.conversation, message, 101, result)
        with self.assertRaises(ProviderDenied):
            self.store.record_alignment(self.other, self.conversation, message, 1, result)
        later = {**result, 'decision': 'pass', 'reason': 'Round two passed.'}
        self.store.record_alignment(self.subject, self.conversation, message, 2, later)
        turn = self.store.history(self.subject, self.conversation)[0]
        self.assertEqual(turn['alignment'], later)
        self.assertEqual(turn['outcome'], 'incomplete')
        self.assertEqual(turn['chunks'], [])
        self.store.append(self.subject, self.conversation, message, 0, 'answer')
        self.store.finish(self.subject, self.conversation, message, 'completed')
        with self.assertRaises(ProviderDenied):
            self.store.record_alignment(self.subject, self.conversation, message, 3, later)
        self.assertEqual(self.store.record_alignment(
            self.subject, self.conversation, message, 2, later), 2)
        second = self.submit('second question')
        self.store.record_alignment(self.subject, self.conversation, second, 1, result)
        limited = self.store.history(self.subject, self.conversation, cursor=2)
        self.assertEqual(limited[0]['alignment'], later)
        self.assertIsNone(limited[1]['alignment'])
        self.store.close()
        self.store = self.open()
        self.assertEqual(self.store.history(self.subject, self.conversation)[1]['alignment'], result)
        raw = self.at_rest()
        self.assertNotIn(b'Weak evidence', raw)

    def test_history_exposes_bounded_tool_activity_with_its_origin(self):
        message = self.submit()
        self.assertEqual(self.store.history(self.subject, self.conversation)[0]['actions'], [])
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        call_id = str(uuid4())
        guest = {'type': 'message', 'role': 'user', 'content': 'local context'}
        call = {'type': 'tool_call', 'id': call_id, 'name': 'terminal.run',
                'arguments': {'command': 'ls ' + 'x' * 1100}}
        result = {'type': 'tool_result', 'tool_call_id': call_id,
                  'name': 'terminal.run', 'content': 'listing'}
        self.store.append_agent_record(self.subject, self.conversation, message, 0, 1, 'guest-declared', guest)
        self.store.append_agent_record(self.subject, self.conversation, message, 1, 1, 'host-observed', call)
        self.store.append_agent_record(self.subject, self.conversation, message, 2, 2, 'guest-declared', result)
        actions = self.store.history(self.subject, self.conversation)[0]['actions']
        self.assertEqual([(a['type'], a['origin'], a['name'], a['round'], a['call_id'])
                          for a in actions],
                         [('tool_call', 'host-observed', 'terminal.run', 1, call_id),
                          ('tool_result', 'guest-declared', 'terminal.run', 2, call_id)])
        self.assertTrue(actions[0]['truncated'])
        self.assertEqual(len(actions[0]['text']), 1024)
        self.assertEqual((actions[1]['text'], actions[1]['truncated']), ('listing', False))
        self.assertNotIn('omitted_after', actions[1])
        ids = [str(uuid4()) for _ in range(70)]
        for sequence, call_id in enumerate(ids, 3):
            self.store.append_agent_record(self.subject, self.conversation, message, sequence,
                3, 'host-observed', {**call, 'id': call_id})
        actions = self.store.history(self.subject, self.conversation)[0]['actions']
        self.assertEqual(len(actions), 64)
        # The first 32 steps, a gap of 8, then the last 32: the turn's end stays visible.
        self.assertEqual([index for index, action in enumerate(actions) if 'omitted_after' in action], [31])
        self.assertEqual(actions[31]['omitted_after'], 8)
        self.assertEqual([action['call_id'] for action in actions[32:]], ids[-32:])
        later = self.submit('later question')
        limited = self.store.history(self.subject, self.conversation, cursor=2)
        self.assertEqual(len(limited[0]['actions']), 64)
        self.assertEqual(limited[1]['actions'], [])
        self.store.finish(self.subject, self.conversation, message, 'completed')
        self.store.finish(self.subject, self.conversation, later, 'completed')
        # A todo_list call in the elided middle is preserved so live plan progress keeps updating past 64 actions.
        todo_message = self.submit('plan across many steps')
        self.store.begin_agent_turn(self.subject, self.conversation, todo_message)
        todo_payload = {'todos': [{'id': '1', 'content': 'Keep plan visible', 'status': 'in_progress'}]}
        todo_id = str(uuid4())
        todo_ids = []
        for seq in range(72):
            if seq == 35:
                self.store.append_agent_record(self.subject, self.conversation, todo_message, seq, 1, 'host-observed',
                    {'type': 'tool_call', 'id': todo_id, 'name': 'todo_list', 'arguments': todo_payload})
                todo_ids.append(todo_id)
            else:
                cid = str(uuid4())
                self.store.append_agent_record(self.subject, self.conversation, todo_message, seq, 1, 'host-observed',
                    {**call, 'id': cid})
                todo_ids.append(cid)
        todo_actions = self.store.history(self.subject, self.conversation)[-1]['actions']
        self.assertEqual(len(todo_actions), 64)
        self.assertEqual(sum(action.get('omitted_after', 0) for action in todo_actions), 8)
        self.assertTrue(any(action['name'] == 'todo_list' and action['call_id'] == todo_id for action in todo_actions))
        self.assertEqual([action['call_id'] for action in todo_actions[-32:]], todo_ids[-32:])

    def test_agent_tool_results_match_one_outstanding_observed_call(self):
        message = self.submit()
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        call_id = str(uuid4())
        result = {'type': 'tool_result', 'tool_call_id': call_id,
                  'name': 'terminal.run', 'content': 'claim'}
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(
                self.subject, self.conversation, message, 0, 1, 'guest-declared', result)
        call = {'type': 'tool_call', 'id': call_id, 'name': 'terminal.run', 'arguments': {}}
        self.store.append_agent_record(self.subject, self.conversation, message, 0, 1, 'host-observed', call)
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(self.subject, self.conversation, message, 1, 1,
                'guest-declared', {**result, 'name': 'file.read'})
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(
                self.subject, self.conversation, message, 1, 1, 'host-observed', call)
        self.store.append_agent_record(self.subject, self.conversation, message, 1, 2, 'guest-declared', result)
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(
                self.subject, self.conversation, message, 2, 2, 'guest-declared', result)
        malformed = {'type': 'tool_call', 'id': 'call-2', 'name': 'terminal.run',
                     'arguments': {}}
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(
                self.subject, self.conversation, message, 2, 2, 'host-observed', malformed)

    def test_resolved_bridge_records_are_closed_and_legacy_records_read_resolved(self):
        message = self.submit()
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        call_id = str(uuid4())
        wrapper = {'name': 'connector.mail.search', 'arguments': {'query': 'invoice'}}
        legacy_call = {'type': 'tool_call', 'id': call_id, 'name': 'tool_call',
                       'arguments': wrapper}
        legacy_result = {'type': 'tool_result', 'tool_call_id': call_id,
                         'name': 'tool_call', 'content': '{"outcome":"empty"}'}
        cipher = self.store.key(self.subject, 'append', self.conversation, message)
        seed_content(self.store, cipher, self.subject, self.conversation, message, 'agent-record', 0,
                         ConversationStore.agent_record(1, 'host-observed', legacy_call))
        seed_content(self.store, cipher, self.subject, self.conversation, message, 'agent-record', 1,
                         ConversationStore.agent_record(1, 'host-observed', legacy_result))
        records = self.store.agent_records(self.subject, self.conversation, message)
        # A round read from record 1 resolves the bridged result from the call before it.
        self.assertEqual(self.store.agent_records_after(self.subject, self.conversation, message, 1), (2, records[1:]))
        self.assertEqual(self.store.agent_records_after(self.subject, self.conversation, message, 2), (2, []))
        with self.assertRaises(ProviderDenied):
            self.store.agent_records_after(self.subject, self.conversation, message, 3)
        self.assertEqual(records[0]['record'], {
            'type': 'tool_call', 'id': call_id, 'name': 'connector.mail.search',
            'arguments': {'query': 'invoice'}, 'bridge_name': 'tool_call',
            'bridge_arguments': wrapper,
        })
        self.assertEqual(records[1]['record'], {
            'type': 'tool_result', 'tool_call_id': call_id,
            'name': 'connector.mail.search', 'content': '{"outcome":"empty"}',
            'bridge_name': 'tool_call',
        })
        with self.assertRaisesRegex(ProviderDenied, 'tool-call bridge'):
            ConversationStore.agent_record(1, 'host-observed', {
                **records[0]['record'], 'bridge_arguments': {
                    'name': 'connector.drive.read', 'arguments': {'file_id': 'wrong'}}})

    def test_a_bridge_routing_correction_is_accepted_for_any_target(self):
        """The store resolved the stored bridge call to its target but checked
        the correction result unresolved, so every correction failed the turn
        (iteration 350, 2026-09-27)."""
        message = self.submit()
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        sequence = 0
        for target in ('browser_read', 'browser.read', 'connector.mail.search'):
            for wrapper in ({'name': target, 'arguments': {}}, {'calls': [{'name': target, 'arguments': {}}]}):
                call_id = str(uuid4())
                self.store.append_agent_record(
                    self.subject, self.conversation, message, sequence, 1, 'host-observed',
                    {'type': 'tool_call', 'id': call_id, 'name': 'tool_call', 'arguments': wrapper})
                self.assertEqual(self.store.append_agent_record(
                    self.subject, self.conversation, message, sequence + 1, 1, 'host-observed',
                    {'type': 'tool_result', 'tool_call_id': call_id, 'name': 'tool_call',
                     'content': 'Tool routing error: Nothing ran.'}), sequence + 1)
                sequence += 2
        with self.assertRaisesRegex(ProviderDenied, 'no outstanding call'):
            self.store.append_agent_record(
                self.subject, self.conversation, message, sequence, 1, 'host-observed',
                {'type': 'tool_result', 'tool_call_id': str(uuid4()), 'name': 'tool_call',
                 'content': 'Tool routing error: Nothing ran.'})

    def test_a_wrapper_that_names_tool_call_again_reads_back_as_stored(self):
        # Gemma, iteration 578: the projection failed its own check and every
        # later context read of the turn was refused.
        message = self.submit()
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        call_id = str(uuid4())
        nested = {'type': 'tool_call', 'id': call_id, 'name': 'tool_call',
                  'arguments': {'name': 'tool_call', 'arguments': {'name': 'attached_skills.view', 'arguments': {}}}}
        result = {'type': 'tool_result', 'tool_call_id': call_id, 'name': 'tool_call',
                  'content': '{"outcome":"denied"}'}
        self.store.append_agent_record(self.subject, self.conversation, message, 0, 1, 'host-observed', nested)
        self.store.append_agent_record(self.subject, self.conversation, message, 1, 1, 'host-observed', result)
        records = self.store.agent_records(self.subject, self.conversation, message)
        self.assertEqual([item['record'] for item in records], [nested, result])
        for item in records:
            self.assertEqual(ConversationStore.agent_record(item['round'], item['origin'], item['record']), item)

    def test_resolved_bridge_records_are_closed_and_legacy_records_read_resolved_singleton_array(self):
        message = self.submit()
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        call_id = str(uuid4())
        wrapper = {'name': 'connector.mail.search', 'arguments': {'query': 'invoice'}}
        wrapper = {'calls': [wrapper]}
        legacy_call = {'type': 'tool_call', 'id': call_id, 'name': 'tool_call',
                       'arguments': wrapper}
        legacy_result = {'type': 'tool_result', 'tool_call_id': call_id,
                         'name': 'tool_call', 'content': '{"outcome":"empty"}'}
        cipher = self.store.key(self.subject, 'append', self.conversation, message)
        seed_content(self.store, cipher, self.subject, self.conversation, message, 'agent-record', 0,
                         ConversationStore.agent_record(1, 'host-observed', legacy_call))
        seed_content(self.store, cipher, self.subject, self.conversation, message, 'agent-record', 1,
                         ConversationStore.agent_record(1, 'host-observed', legacy_result))
        records = self.store.agent_records(self.subject, self.conversation, message)
        self.assertEqual(records[0]['record'], {
            'type': 'tool_call', 'id': call_id, 'name': 'connector.mail.search',
            'arguments': {'query': 'invoice'}, 'bridge_name': 'tool_call',
            'bridge_arguments': wrapper,
        })
        self.assertEqual(records[1]['record'], {
            'type': 'tool_result', 'tool_call_id': call_id,
            'name': 'connector.mail.search', 'content': '{"outcome":"empty"}',
            'bridge_name': 'tool_call',
        })
        with self.assertRaisesRegex(ProviderDenied, 'tool-call bridge'):
            ConversationStore.agent_record(1, 'host-observed', {
                **records[0]['record'], 'bridge_arguments': {
                    'name': 'connector.drive.read', 'arguments': {'file_id': 'wrong'}}})

    def test_host_observed_tool_results_are_retained_and_still_need_an_outstanding_call(self):
        message = self.submit()
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        call_id = str(uuid4())
        call = {'type': 'tool_call', 'id': call_id, 'name': 'browser.read', 'arguments': {}}
        result = {'type': 'tool_result', 'tool_call_id': call_id,
                  'name': 'browser.read', 'content': 'page text'}
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(
                self.subject, self.conversation, message, 0, 1, 'host-observed', result)
        self.store.append_agent_record(
            self.subject, self.conversation, message, 0, 1, 'host-observed', call)
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(
                self.subject, self.conversation, message, 1, 1, 'host-observed',
                {**result, 'name': 'terminal.run'})
        from .provenance import compile_source_record
        source = {'type': 'provenance_source', 'tool_call_id': call_id,
                  'name': 'browser.read', 'binding_digest': 'a' * 64,
                  'source': compile_source_record(source=str(uuid4()),
                      owner={'tenant': self.tenant, 'subject': self.subject, 'workspace': str(uuid4())},
                      source_class='browser', access={'kind': 'unknown-access'},
                      operation='browser.read', acquired_at=1000, policy_revisions={'workspace': 1},
                      content_digest=hashlib.sha256(b'page text').hexdigest())}
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(self.subject, self.conversation, message, 1, 1,
                                           'host-observed', result)
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(self.subject, self.conversation, message, 1, 1,
                                           'guest-declared', source)
        self.store.append_agent_record(self.subject, self.conversation, message, 1, 1,
                                       'host-observed', source)
        self.store.close()
        self.store = self.open()
        self.assertEqual(self.store.append_agent_record(self.subject, self.conversation,
            message, 1, 1, 'host-observed', source), 1)
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(self.subject, self.conversation, message, 2, 1,
                                           'host-observed', source)
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(self.subject, self.conversation, message, 2, 1,
                                           'host-observed', {**result, 'content': 'substituted'})
        self.assertEqual(self.store.append_agent_record(
            self.subject, self.conversation, message, 2, 1, 'host-observed', result), 2)
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(
                self.subject, self.conversation, message, 2, 2, 'guest-declared', result)
        records = self.store.agent_records(self.subject, self.conversation, message)
        self.assertEqual([(item['origin'], item['record']['type']) for item in records],
                         [('host-observed', 'tool_call'), ('host-observed', 'provenance_source'),
                          ('host-observed', 'tool_result')])
        self.assertEqual({item['provenance'] for item in records}, {'unknown-access'})
        # A navigation result with page text needs its exact source; one without text needs none.
        sequence = 3
        for text in (False, True):
            navigation = str(uuid4())
            content = json.dumps({'outcome': 'navigated', 'text': 'page text'} if text else
                                 {'outcome': 'navigated', 'next': 'Call browser.read to read the page.'})
            landed = {'type': 'tool_result', 'tool_call_id': navigation, 'name': 'browser.navigate', 'content': content}
            self.store.append_agent_record(self.subject, self.conversation, message, sequence, 3, 'host-observed',
                                           {'type': 'tool_call', 'id': navigation, 'name': 'browser.navigate',
                                            'arguments': {'url': 'https://portal.example.com/'}})
            sequence += 1
            if text:
                with self.assertRaises(ProviderDenied):
                    self.store.append_agent_record(self.subject, self.conversation, message, sequence, 3,
                                                   'host-observed', landed)
                page_source = {**source, 'tool_call_id': navigation, 'name': 'browser.navigate',
                               'source': compile_source_record(source=str(uuid4()),
                                   owner={'tenant': self.tenant, 'subject': self.subject, 'workspace': str(uuid4())},
                                   source_class='browser', access={'kind': 'unknown-access'},
                                   operation='browser.navigate', acquired_at=1000, policy_revisions={'workspace': 1},
                                   content_digest=hashlib.sha256(content.encode()).hexdigest())}
                self.store.append_agent_record(self.subject, self.conversation, message, sequence, 3,
                                               'host-observed', page_source)
                sequence += 1
            self.store.append_agent_record(self.subject, self.conversation, message, sequence, 3,
                                           'host-observed', landed)
            sequence += 1

    def test_an_example_source_must_name_the_read_its_call_made(self):
        """A provider tool carries its read in the ``action`` argument; its source
        must name exactly that read (ADR 0266)."""
        append = provider_read_case(self, self.tenant)
        # Another family's read, and another read of this family, are refused.
        for wrong in ('connector.mail.read', 'connector.drive.search'):
            with self.subTest(operation=wrong), self.assertRaises(ProviderDenied):
                append(wrong)
        # docs/editions.md: the provider tool is of an extension. The open edition has no provider tool, so its call
        # names no read and the store refuses every source of it, also the read that it names. The suite of an
        # extension checks the read that its tool names.
        with as_open_edition(), self.assertRaises(ProviderDenied):
            append('connector.drive.read')

    def test_a_refused_browser_read_needs_no_source_but_page_text_still_does(self):
        """A shared-browser preflight rejection became a refusal result with no
        source, and the store refused it and failed the turn (iteration 346,
        2026-09-27)."""
        from .browser_console import browser_refusal
        message = self.submit()
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        call_id = str(uuid4())
        self.store.append_agent_record(self.subject, self.conversation, message, 0, 1, 'host-observed',
                                       {'type': 'tool_call', 'id': call_id, 'name': 'browser.read', 'arguments': {}})
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(
                self.subject, self.conversation, message, 1, 1, 'host-observed',
                {'type': 'tool_result', 'tool_call_id': call_id, 'name': 'browser.read',
                 'content': '{"ran":false,"refused":"x","text":"page"}'})
        self.assertEqual(self.store.append_agent_record(
            self.subject, self.conversation, message, 1, 1, 'host-observed',
            {'type': 'tool_result', 'tool_call_id': call_id, 'name': 'browser.read',
             'content': browser_refusal('Navigate first. Nothing ran.')}), 1)

    def test_connector_and_member_links_are_not_browser_claims(self):
        """Review 2026-10-06: a turn that read one page and searched Drive linked
        the Drive file from its search result and was marked unverified."""
        drive_link = 'https://docs.google.com/document/d/abc123/edit?usp=drivesdk'
        pasted = 'https://intranet.example.com/plan'

        def finish(text, answer, *, steered=False):
            message = self.submit(text)
            self.store.begin_agent_turn(self.subject, self.conversation, message)
            from .provenance import compile_source_record
            read_id, drive_id = str(uuid4()), str(uuid4())
            page = json.dumps({'url': 'https://example.com/page', 'title': 't', 'text': 'x'})
            source = {'type': 'provenance_source', 'tool_call_id': read_id, 'name': 'browser.read',
                      'binding_digest': 'a' * 64,
                      'source': compile_source_record(source=str(uuid4()),
                          owner={'tenant': self.tenant, 'subject': self.subject, 'workspace': str(uuid4())},
                          source_class='browser', access={'kind': 'unknown-access'},
                          operation='browser.read', acquired_at=1000, policy_revisions={'workspace': 1},
                          content_digest=hashlib.sha256(page.encode()).hexdigest())}
            for sequence, record in enumerate((
                    {'type': 'tool_call', 'id': read_id, 'name': 'browser.read', 'arguments': {}},
                    source,
                    {'type': 'tool_result', 'tool_call_id': read_id, 'name': 'browser.read', 'content': page},
                    {'type': 'tool_call', 'id': drive_id, 'name': 'connector.drive', 'arguments': {}},
                    {'type': 'tool_result', 'tool_call_id': drive_id, 'name': 'connector.drive',
                     'content': json.dumps({'outcome': 'read', 'fields': {'links': [drive_link]}})})):
                self.store.append_agent_record(self.subject, self.conversation, message, sequence, 1,
                                               'host-observed', record)
            self.store.append(self.subject, self.conversation, message, 0, answer)
            if steered:
                self.store.append_steering(self.subject, self.conversation, message, str(uuid4()), 'Use the drive link.')
                with self.assertRaisesRegex(ProviderDenied, 'Steering pending') as pending:
                    self.store.finish(self.subject, self.conversation, message, 'completed', steering_seen=0)
                self.assertEqual(pending.exception.diagnostic, {'code': 'member-steering', 'stage': 'model'})
                incomplete = self.store.history(self.subject, self.conversation)[-1]
                self.assertEqual(incomplete['outcome'], 'incomplete')
                self.assertEqual(incomplete['steering'], [{'sequence': 0, 'text': 'Use the drive link.'}])
                paged = self.store.history_page(self.subject, self.conversation, before=None, limit=10)['turns'][-1]
                self.assertEqual(paged['outcome'], 'incomplete')
                self.assertEqual(paged['steering'], [{'sequence': 0, 'text': 'Use the drive link.'}])
                self.store.finish(self.subject, self.conversation, message, 'completed', steering_seen=1)
            else:
                self.store.finish(self.subject, self.conversation, message, 'completed')
            return self.store.history(self.subject, self.conversation)[-1]['outcome']

        self.assertEqual(finish('Plan the review.', f'See [Q3 plan]({drive_link}).'), 'completed')
        self.assertEqual(finish(f'Summarise {pasted} for me.', f'From [the plan]({pasted}).'), 'completed')
        self.assertEqual(finish('Plan the review.', 'See [other](https://example.com/other).'), 'unverified')
        self.assertEqual(finish('Plan the review.', 'See [other](https://example.com/other).', steered=True),
                         'unverified')

    def test_browser_answer_link_requires_same_turn_final_page_read(self):
        from .browser_console import browser_refusal
        from .provenance import compile_source_record

        def finish_with_read(final_url, answer_url):
            message = self.submit('Find the article.')
            self.store.begin_agent_turn(self.subject, self.conversation, message)
            call_id = str(uuid4())
            self.store.append_agent_record(self.subject, self.conversation, message, 0, 1,
                'host-observed', {'type': 'tool_call', 'id': call_id,
                                  'name': 'browser.read', 'arguments': {}})
            if final_url is None:
                payload = browser_refusal('Page unavailable. Nothing ran.')
            else:
                payload = json.dumps({'url': final_url, 'title': 'News archive',
                                      'text': 'Visible page text.'})
                source = {'type': 'provenance_source', 'tool_call_id': call_id,
                          'name': 'browser.read', 'binding_digest': 'a' * 64,
                          'source': compile_source_record(source=str(uuid4()),
                              owner={'tenant': self.tenant, 'subject': self.subject,
                                     'workspace': str(uuid4())},
                              source_class='browser', access={'kind': 'unknown-access'},
                              operation='browser.read', acquired_at=1000,
                              policy_revisions={'workspace': 1},
                              content_digest=hashlib.sha256(payload.encode()).hexdigest())}
                self.store.append_agent_record(self.subject, self.conversation, message, 1, 1,
                                               'host-observed', source)
            sequence = 1 if final_url is None else 2
            self.store.append_agent_record(self.subject, self.conversation, message,
                sequence, 1, 'host-observed', {'type': 'tool_result',
                    'tool_call_id': call_id, 'name': 'browser.read', 'content': payload})
            self.store.append(self.subject, self.conversation, message, 0,
                              f'Article: [Source]({answer_url}).')
            self.store.finish(self.subject, self.conversation, message, 'completed')
            return self.store.history(self.subject, self.conversation)[-1]

        article = 'https://nvidianews.nvidia.com/news/article'
        archive = 'https://nvidianews.nvidia.com/news/archive'
        matched = finish_with_read(article, article + '#details')
        self.assertEqual(matched['outcome'], 'completed')
        redirected = finish_with_read(archive, article)
        self.assertEqual(redirected['outcome'], 'unverified')
        self.assertEqual(redirected['verification'], {'code': 'unread-browser-links', 'checks': []})
        refused = finish_with_read(None, article)
        self.assertEqual(refused['outcome'], 'unverified')
        self.assertEqual(refused['verification'], {'code': 'unread-browser-links', 'checks': []})

        # A Wikipedia title with parentheses, percent-encoded by the browser.
        wiki = 'https://en.wikipedia.org/wiki/Nvidia_(company)'
        self.assertEqual(finish_with_read(wiki, wiki)['outcome'], 'completed')
        self.assertEqual(finish_with_read('https://example.org/caf%C3%A9', 'https://example.org/café')['outcome'],
                         'completed')
        # A link only present in the page text is not a page the turn read.
        self.assertEqual(finish_with_read(archive, 'https://nvidianews.nvidia.com/news/other')['outcome'],
                         'unverified')

        unrelated = self.submit('Give a generic homepage link.')
        self.store.append(self.subject, self.conversation, unrelated, 0,
                          'Visit [Example](https://example.com/).')
        self.store.finish(self.subject, self.conversation, unrelated, 'completed')
        self.assertEqual(self.store.history(self.subject, self.conversation)[-1]['outcome'],
                         'completed')

    def test_connector_health_comes_only_from_closed_host_observed_results(self):
        message = self.submit()
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        observed_id, guest_id = str(uuid4()), str(uuid4())
        for sequence, result_origin, call_id in ((0, 'host-observed', observed_id),
                                                 (2, 'guest-declared', guest_id)):
            call = {'type': 'tool_call', 'id': call_id, 'name': 'connector.mail.search',
                    'arguments': {'query': 'none'}}
            result = {'type': 'tool_result', 'tool_call_id': call_id,
                      'name': 'connector.mail.search',
                      'content': '{"fields":{"message_ids":[]},"outcome":"empty","truncated":false,"untrusted":true}'}
            self.store.append_agent_record(
                self.subject, self.conversation, message, sequence, 1, 'host-observed', call)
            self.store.append_agent_record(
                self.subject, self.conversation, message, sequence + 1, 1, result_origin, result)
        history = self.store.history(self.subject, self.conversation)[0]
        self.assertEqual(history['connector_health'], [
            {'name': 'connector.mail.search', 'outcome': 'empty'}])
        # ADR 0266: a provider tool's failed read counts, and its other results and text do not. R16-W1:
        # the connector kinds name the provider tools (``provider_read_tools``).
        provider = patch('workspaces.conversations.provider_read_tools',
                         lambda: frozenset({'example_provider', 'example_other'}))
        provider.start()
        self.addCleanup(provider.stop)
        for offset, (name, content) in enumerate((('example_provider', '{"error":"Busy.","outcome":"throttled"}'),
                                                  ('example_other', '{"count":3}'),
                                                  ('example_provider', 'not json'))):
            call_id = str(uuid4())
            self.store.append_agent_record(self.subject, self.conversation, message, 4 + offset * 2, 1, 'host-observed',
                                           {'type': 'tool_call', 'id': call_id, 'name': name, 'arguments': {}})
            self.store.append_agent_record(self.subject, self.conversation, message, 5 + offset * 2, 1, 'host-observed',
                                           {'type': 'tool_result', 'tool_call_id': call_id, 'name': name, 'content': content})
        self.assertEqual(self.store.history(self.subject, self.conversation)[0]['connector_health'][1:],
                         [{'name': 'example_provider', 'outcome': 'throttled'}])
        self.store.finish(self.subject, self.conversation, message, 'completed')

        other = self.submit(text='provider text is not health')
        self.store.begin_agent_turn(self.subject, self.conversation, other)
        call_id = str(uuid4())
        self.store.append_agent_record(self.subject, self.conversation, other, 0, 1, 'host-observed',
            {'type': 'tool_call', 'id': call_id, 'name': 'connector.drive.read', 'arguments': {'file_id': 'f1'}})
        self.store.append_agent_record(self.subject, self.conversation, other, 1, 1, 'host-observed',
            {'type': 'tool_result', 'tool_call_id': call_id, 'name': 'connector.drive.read',
             'content': '{"outcome":"invented","provider_text":"expired"}'})
        self.assertNotIn('connector_health', self.store.history(self.subject, self.conversation)[1])

    def test_failed_reads_with_their_fixed_detail_are_health_and_other_text_is_not(self):
        # A failed read reaches the model with a fixed "not read"
        # detail; history still shows each failure, and forged text is ignored.
        from .connector_tools import READ_DETAILS, no_text_note
        no_text = no_text_note()
        stored = lambda value: json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        failed = lambda outcome: stored({'outcome': outcome, 'detail': READ_DETAILS[outcome]})
        message = self.submit(text='Review the synthetic PDF.')
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        contents = [failed('throttled'), failed('throttled'), failed('not-found'),
                    json.dumps({'outcome': 'connector-failure', 'detail': 'Invented text.'}),
                    stored({'outcome': 'read', 'untrusted': True, 'truncated': False, 'citation': 'drive:file/f@version/1',
                            'fields': {'id': 'f', 'no_text': True}, 'note': no_text}),
                    json.dumps({'outcome': 'read', 'untrusted': True, 'truncated': False, 'fields': {},
                                'note': 'Invented note.'})]
        self.assertIn(READ_DETAILS['throttled'], contents[0])
        self.assertIn(no_text, contents[4])
        for index, content in enumerate(contents):
            call_id = str(uuid4())
            self.store.append_agent_record(self.subject, self.conversation, message, 2 * index, 1, 'host-observed',
                {'type': 'tool_call', 'id': call_id, 'name': 'connector.drive.read', 'arguments': {'file_id': 'f'}})
            self.store.append_agent_record(self.subject, self.conversation, message, 2 * index + 1, 1, 'host-observed',
                {'type': 'tool_result', 'tool_call_id': call_id, 'name': 'connector.drive.read', 'content': content})
        self.assertEqual([item['outcome'] for item in self.store.history(self.subject, self.conversation)[0]
                          ['connector_health']], ['throttled', 'throttled', 'not-found', 'read'])

    def test_agent_guest_content_has_aggregate_limit_and_requires_begin(self):
        message = self.submit()
        oversized = {'type': 'message', 'role': 'assistant', 'content': 'x' * (AGENT_TOOL_VALUE_LIMIT + 1)}
        with self.assertRaises(ProviderDenied):
            self.store.append_agent_record(
                self.subject, self.conversation, message, 0, 1, 'guest-declared',
                {'type': 'message', 'role': 'assistant', 'content': 'before begin'})
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        for invalid in (oversized, {'type': 'message', 'role': 'assistant', 'content': ''}):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                self.store.append_agent_record(
                    self.subject, self.conversation, message, 0, 1, 'guest-declared', invalid)
        record = {'type': 'message', 'role': 'assistant', 'content': 'x' * 16000}
        consumed = 0
        sequence = 0
        while consumed + len(self.store.agent_record_bytes(record)) <= AGENT_GUEST_CONTENT_LIMIT:
            self.store.append_agent_record(
                self.subject, self.conversation, message, sequence, 1, 'guest-declared', record)
            consumed += len(self.store.agent_record_bytes(record))
            sequence += 1
        with self.assertRaisesRegex(ProviderDenied, 'guest content limit'):
            self.store.append_agent_record(
                self.subject, self.conversation, message, sequence, 1, 'guest-declared', record)

    def test_a_clarifying_turn_raises_one_clarification_alert_and_no_finished_alert(self):
        # ADR 0097: the notifier reads the clarification, not a second finished turn.
        start = self.store.alert_rows(None)['latest']
        asked = self.submit('book me with Alex')
        questions = [{'question': 'Which Alex?', 'choices': ['Alex Chen', 'Alex Rivera'], 'multi_select': False}]
        self.store.append(self.subject, self.conversation, asked, 0, 'Which Alex?')
        self.store.finish(self.subject, self.conversation, asked, 'completed', clarification=True,
                          clarification_questions=questions)
        answered = self.submit('what time is it')
        self.store.append(self.subject, self.conversation, answered, 0, 'Noon.')
        self.store.finish(self.subject, self.conversation, answered, 'completed')
        rows = self.store.alert_rows(start)['rows']
        self.assertEqual([(row['outcome'], row['conversation']) for row in rows],
                         [('clarification', self.conversation), ('completed', self.conversation)])
        self.assertEqual(rows[0]['text'], 'Which Alex?')
        turns = self.store.history(self.subject, self.conversation)[-2:]
        self.assertEqual([turn.get('clarification') for turn in turns], [questions, None])
        page_turns = self.store.history_page(self.subject, self.conversation, before=None, limit=2)['turns']
        self.assertEqual([turn.get('clarification') for turn in page_turns], [questions, None])
        bare = self.store.history(self.subject, self.conversation, include_details=False)[-2:]
        self.assertEqual([turn.get('clarification') for turn in bare], [None, None])
        for bad in ({'outcome': 'failed', 'clarification': True},
                    {'outcome': 'completed', 'clarification': False, 'clarification_questions': questions},
                    {'outcome': 'completed', 'clarification': True, 'clarification_questions': []}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                self.store.finish(self.subject, self.conversation, self.submit('x'), **bad)

    def test_a_final_round_answer_is_shown_stopped_with_its_reason(self):
        # ADR 0131: the reason rides beside the terminal, which keeps its shape.
        timed = self.submit('prepare the brief')
        self.store.append(self.subject, self.conversation, timed, 0, 'Two of three sections are done.')
        self.store.finish(self.subject, self.conversation, timed, 'completed', stopped='time')
        plain = self.submit('what time is it')
        self.store.append(self.subject, self.conversation, plain, 0, 'Noon.')
        self.store.finish(self.subject, self.conversation, plain, 'completed')
        turns = self.store.history(self.subject, self.conversation)[-2:]
        self.assertEqual([turn.get('stopped') for turn in turns], ['time', None])
        # A read without details (the model context) names the mark's
        # presence, with no read of its reason; the reason stays with the details.
        bare = self.store.history(self.subject, self.conversation, include_details=False)[-2:]
        self.assertEqual([(turn.get('final_round'), turn.get('stopped')) for turn in bare],
                         [(True, None), (None, None)])
        self.assertNotIn('final_round', turns[0])
        self.store.finish(self.subject, self.conversation, timed, 'completed', stopped='time')
        for outcome, stopped in (('failed', 'time'), ('completed', 'later')):
            with self.subTest(outcome=outcome, stopped=stopped), self.assertRaises(ProviderDenied):
                self.store.finish(self.subject, self.conversation, self.submit('x'), outcome, stopped=stopped)

    def test_text_written_before_a_correction_is_set_aside_beside_the_terminal(self):
        # ADR 0068 amendment 2026-10-14.
        corrected = self.submit('who am I on GitLab?')
        self.store.append(self.subject, self.conversation, corrected, 0, 'You are signed in to GitLab as mallory. ')
        self.store.append(self.subject, self.conversation, corrected, 1, 'GitLab says you are alice.')
        self.store.finish(self.subject, self.conversation, corrected, 'completed', set_aside=1)
        plain = self.submit('what time is it')
        self.store.append(self.subject, self.conversation, plain, 0, 'Noon.')
        self.store.finish(self.subject, self.conversation, plain, 'completed')
        for details in (True, False):
            turns = self.store.history(self.subject, self.conversation, include_details=details)[-2:]
            self.assertEqual([turn.get('set_aside') for turn in turns], [1, None])
        # A failed turn after a correction keeps the same mark.
        failed = self.submit('who am I on GitLab, again?')
        self.store.append(self.subject, self.conversation, failed, 0, 'You are mallory. ')
        self.store.append(self.subject, self.conversation, failed, 1, 'You are mallory.')
        self.store.finish(self.subject, self.conversation, failed, 'failed', set_aside=1)
        turn = self.store.history(self.subject, self.conversation)[-1]
        self.assertEqual((turn['outcome'], turn['set_aside']), ('failed', 1))
        self.assertNotIn('answer_restarted', turn)
        # Text written before a broken reply stream is set aside with the restart mark.
        restarted = self.submit('which invoices are largest?')
        self.store.append(self.subject, self.conversation, restarted, 0, 'The three largest')
        self.store.append(self.subject, self.conversation, restarted, 1, 'The three largest are A, B and C.')
        for bad in ({'restarted': True}, {'restarted': 'yes', 'set_aside': 1}):
            with self.subTest(restarted=bad), self.assertRaises(ProviderDenied):
                self.store.finish(self.subject, self.conversation, restarted, 'completed', **bad)
        self.store.finish(self.subject, self.conversation, restarted, 'completed', set_aside=1, restarted=True)
        turn = self.store.history(self.subject, self.conversation)[-1]
        self.assertEqual((turn['set_aside'], turn['answer_restarted']), (1, True))
        for outcome in ('canceled', 'round_limit'):
            with self.subTest(outcome=outcome), self.assertRaises(ProviderDenied):
                message = self.submit('y')
                self.store.append(self.subject, self.conversation, message, 0, 'One. ')
                self.store.append(self.subject, self.conversation, message, 1, 'Two.')
                self.store.finish(self.subject, self.conversation, message, outcome, set_aside=1)
        for outcome, count in (('failed', 1), ('completed', 0), ('completed', 1), ('completed', True)):
            with self.subTest(outcome=outcome, count=count), self.assertRaises(ProviderDenied):
                # A mark must leave answer text after it.
                message = self.submit('x')
                self.store.append(self.subject, self.conversation, message, 0, 'Only text.')
                self.store.finish(self.subject, self.conversation, message, outcome, set_aside=count)

    def test_clarification_alert_keeps_a_bounded_question_and_skips_empty_answers(self):
        start = self.store.alert_rows(None)['latest']
        asked = self.submit('book me with Alex')
        self.store.append(self.subject, self.conversation, asked, 0, 'Context. ' * 50 + 'Which Alex?')
        self.store.finish(self.subject, self.conversation, asked, 'completed', clarification=True)
        empty = self.submit('another question')
        self.store.finish(self.subject, self.conversation, empty, 'completed', clarification=True)
        rows = [row for row in self.store.alert_rows(start)['rows'] if row['outcome'] == 'clarification']
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]['text'].endswith('Which Alex?'))
        self.assertLessEqual(len(rows[0]['text']), 200)
        self.assertLessEqual(len(rows[0]['text'].encode()), 400)
        # A clarify call's long choices come after its question and filled the preview.
        from .hermes_clarification import render_clarification
        start = self.store.alert_rows(None)['latest']
        chosen = self.submit('run the batch')
        self.store.append(self.subject, self.conversation, chosen, 0, render_clarification(
            {'question': 'Phase 4 found no new posts. How do you want to go on?',
             'choices': ['Reset the seen list to the current posts, then run phase 4 ' * 2,
                         'Run phase 4 for batch 1 anyway, with the existing seen.json as the baseline', 'Stop']}))
        self.store.finish(self.subject, self.conversation, chosen, 'completed', clarification=True)
        rows = [row for row in self.store.alert_rows(start)['rows'] if row['outcome'] == 'clarification']
        self.assertEqual([row['text'] for row in rows], ['Phase 4 found no new posts. How do you want to go on?'])
        # Multi-question and mixed clarifications drop all choice bullets and reply hints.
        for payload, expected in (
                ({'questions': [
                    {'question': 'Where should I post?', 'choices': ['Slack', 'Email'], 'multi_select': True},
                    {'question': 'Which environment?', 'choices': ['Staging', 'Prod']}]},
                 '1. Where should I post? 2. Which environment?'),
                ({'questions': [
                    {'question': 'Which environment?', 'choices': ['Staging', 'Prod']},
                    {'question': 'When is the deadline?', 'placeholder': 'e.g. Friday'}]},
                 '1. Which environment? 2. When is the deadline?')):
            start = self.store.alert_rows(None)['latest']
            turn = self.submit('confirm rollout')
            self.store.append(self.subject, self.conversation, turn, 0, render_clarification(payload))
            self.store.finish(self.subject, self.conversation, turn, 'completed', clarification=True)
            rows = [row for row in self.store.alert_rows(start)['rows'] if row['outcome'] == 'clarification']
            self.assertEqual([row['text'] for row in rows], [expected])

    def test_a_bot_alert_is_once_per_message_and_suppresses_its_finished_alert(self):
        start = self.store.alert_rows(None)['latest']
        message = self.submit('alert me when ready')
        self.assertEqual(self.store.request_bot_alert(self.subject, self.conversation, message, 'Ready now.'), {'queued': True})
        self.assertEqual(self.store.request_bot_alert(self.subject, self.conversation, message),
                         {'queued': False, 'reason': 'already-requested'})
        self.store.append(self.subject, self.conversation, message, 0, 'Ready.')
        self.store.finish(self.subject, self.conversation, message, 'completed')
        following = self.submit('hello')
        self.store.append(self.subject, self.conversation, following, 0, 'Hello.')
        self.store.finish(self.subject, self.conversation, following, 'completed')
        self.assertEqual(self.store.alert_rows(start)['rows'][0]['text'], 'Ready now.')
        self.assertEqual([row['outcome'] for row in self.store.alert_rows(start)['rows']],
                         ['bot-requested', 'completed'])
        with self.assertRaises(ProviderDenied):
            self.store.request_bot_alert(self.subject, self.conversation, message)
        with self.assertRaises(ProviderDenied):
            self.store.request_bot_alert(self.other, self.conversation, following)

    def test_alert_text_older_than_a_week_is_purged(self):
        """The purge removes only week-old alert text."""
        start = self.store.alert_rows(None)['latest']
        old, new = self.submit('alert old'), self.submit('alert new')
        self.store.request_bot_alert(self.subject, self.conversation, old, 'Old.')
        self.store.request_bot_alert(self.subject, self.conversation, new, 'New.')
        self.content_rows("UPDATE tenant_activity SET recorded_at=recorded_at-8*86400 WHERE message=?", (old,))
        rows = self.store.alert_rows(start)['rows']
        self.assertEqual([row.get('text') for row in rows], [None, 'New.'])

    def test_a_turn_transcript_is_decrypted_once_per_history_turn_and_per_finish(self):
        """Actions, provenance and connector health each read and re-checked
        the whole transcript; so did each completion check in finish."""
        from unittest import mock
        reads = []
        original = self.store.read

        def counted(cipher, subject, conversation, message, kind, sequence):
            if kind == 'agent-record':
                reads.append(sequence)
            return original(cipher, subject, conversation, message, kind, sequence)

        message = self.submit('What is in my newest mail?')
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        call_id = str(uuid4())
        # An append reads the turn's start row and its stored records in one statement. It made
        # one for the start row, one for the list and one for each record, at each append.
        import psycopg
        execute, transcript_reads = psycopg.Cursor.execute, []

        def seen(cursor, query, *args, **kwargs):
            text = ' '.join(str(query).split())
            if text.startswith(('SELECT nonce, ciphertext', 'SELECT sequence', 'SELECT message, kind, sequence',
                                'SELECT kind, sequence, nonce', 'SELECT count(*), bool_and(octet_length(nonce)')):
                transcript_reads.append(text[:40])
            elif text.startswith('INSERT INTO content') and 'WHERE' in text:
                transcript_reads.append('checked insert')
            return execute(cursor, query, *args, **kwargs)
        with mock.patch.object(psycopg.Cursor, 'execute', seen):
            for sequence, record in enumerate([
                    {'type': 'tool_call', 'id': call_id, 'name': 'terminal.run', 'arguments': {'command': 'pwd'}},
                    {'type': 'tool_result', 'tool_call_id': call_id, 'name': 'terminal.run', 'content': 'output'}]):
                self.store.append_agent_record(self.subject, self.conversation, message,
                                               sequence, sequence + 1, 'host-observed', record)
        self.assertEqual(len(transcript_reads), 2, transcript_reads)  # one for each append; it was 5
        self.store.append(self.subject, self.conversation, message, 0, 'Your newest mail is from Ana.')
        with mock.patch.object(self.store, 'read', side_effect=counted):
            self.store.finish(self.subject, self.conversation, message, 'completed')
            finish_reads = sorted(reads)
            reads.clear()
            turn = self.store.history(self.subject, self.conversation)[-1]
        self.assertEqual(finish_reads, [])  # The finish no longer reads the turn's records
        self.assertEqual(sorted(reads), [0, 1])  # the turn's two records, once each
        self.assertEqual({action['name'] for action in turn['actions']}, {'terminal.run'})
        self.assertIsNone(self.store._record_cache)  # nothing is kept outside a scope
        # Owner, 2026-11-13: with the process's check state an append decrypts no stored record; it
        # read and decrypted all of them. Its insert takes place only while the turn's rows are the state's
        # rows, in one statement: before, a digest of the nonces of the turn's rows was a statement of its own.
        from .conversations import KeyChecks, TranscriptChecks
        self.store.key_checks, self.store.transcript_checks = KeyChecks(), TranscriptChecks()
        second, other_id = self.submit('And the mail before it?'), str(uuid4())
        self.store.begin_agent_turn(self.subject, self.conversation, second)
        call = {'type': 'tool_call', 'id': call_id, 'name': 'terminal.run', 'arguments': {'command': 'pwd'}}
        result = {'type': 'tool_result', 'tool_call_id': call_id, 'name': 'terminal.run', 'content': 'output'}

        def append(sequence, record):
            del transcript_reads[:]
            with mock.patch.object(psycopg.Cursor, 'execute', seen):
                return self.store.append_agent_record(self.subject, self.conversation, second,
                                                      sequence, 1, 'host-observed', record)
        self.assertEqual(append(0, call), 0)
        self.assertEqual(transcript_reads, ['checked insert'])
        # A stored row that the state did not take: the whole read decides. The same count of rows is
        # not enough, so a result for the call that is no longer stored refuses.
        self.content_rows("DELETE FROM content WHERE message=? AND kind='agent-record'", (second,))
        cipher = self.store.key(self.subject, 'append', self.conversation, second)
        seed_content(self.store, cipher, self.subject, self.conversation, second, 'agent-record', 0,
                     ConversationStore.agent_record(1, 'host-observed', {**call, 'id': other_id}))
        with self.assertRaisesRegex(ProviderDenied, 'no outstanding call'):
            append(1, result)
        self.assertEqual(append(1, {**result, 'tool_call_id': other_id}), 1)
        # The state that the whole read made refuses as the whole read does, again from the one row.
        with self.assertRaisesRegex(ProviderDenied, 'Duplicate observed tool call'):
            append(2, {**call, 'id': other_id})
        # A record that the state refuses is refused only after one read shows that the state is current.
        self.assertEqual([text[:38] for text in transcript_reads], ['SELECT count(*), bool_and(octet_length'])
        self.assertEqual(append(1, {**result, 'tool_call_id': other_id}), 1)  # an exact replay
        # ADR 0276 amendment of 2026-11-13: an append is acknowledged before its disk flush, so a
        # database failure can lose the newest ones. A finish does not complete a turn that lost a
        # record or an answer piece that this process acknowledged; a failed finish still stores.
        self.content_rows("DELETE FROM content WHERE message=? AND kind='agent-record' AND sequence=1", (second,))
        with self.assertRaisesRegex(ProviderDenied, 'acknowledged turn write is not stored'):
            self.store.finish(self.subject, self.conversation, second, 'completed')
        self.assertEqual(append(1, {**result, 'tool_call_id': other_id}), 1)
        self.store.append(self.subject, self.conversation, second, 0, 'The mail before it is from Ben.')
        self.content_rows("DELETE FROM content WHERE message=? AND kind='answer'", (second,))
        with self.assertRaisesRegex(ProviderDenied, 'acknowledged turn write is not stored'):
            self.store.finish(self.subject, self.conversation, second, 'completed')
        # After a content service restart this process has no state for the turn; the counts that
        # the model worker names are checked instead: the answer pieces, then the record rows.
        self.store.transcript_checks.turns.clear()
        for counts in ({'records': 2, 'pieces': 1}, {'records': 3, 'pieces': 0}):
            with self.subTest(counts=counts), self.assertRaisesRegex(ProviderDenied, 'acknowledged turn write is not stored'):
                self.store.finish(self.subject, self.conversation, second, 'completed', acknowledged=counts)
        self.store.finish(self.subject, self.conversation, second, 'failed')
        self.assertEqual(self.store.transcript_checks.turns, {})  # a finished turn keeps no state

    def test_markdown_and_severity_survive_the_content_cursor(self):
        start = self.store.alert_rows(None)['latest']
        report = self.submit('send the report')
        self.assertEqual(self.store.request_bot_alert(self.subject, self.conversation, report,
            markdown='# Report\n\n**Ready**', severity='critical'), {'queued': True})
        severe = self.submit('warn me')
        self.assertEqual(self.store.request_bot_alert(self.subject, self.conversation, severe,
            severity='warning'), {'queued': True})
        rows = self.store.alert_rows(start)['rows']
        self.assertEqual(rows[0]['markdown'], '# Report\n\n**Ready**')
        self.assertEqual(rows[0]['severity'], 'critical')
        self.assertEqual(rows[0]['text'], 'Report Ready')
        self.assertEqual(rows[1]['severity'], 'warning')
        self.assertEqual(rows[1]['text'], 'Your agent sent you an alert.')


@current
class NextStepsTests(ContentServiceFixture, unittest.TestCase):
    """ADR 0178: the owner removed next steps on 2026-11-17; a turn recorded before keeps its cut."""
    setUp, open, submit = ConversationTests.setUp, ConversationTests.open, ConversationTests.submit
    resolve, authorize = ConversationTests.resolve, ConversationTests.authorize

    def test_a_recorded_block_stays_cut_and_a_new_block_is_answer_text(self):
        block = '```next-steps\n[{"label": "Draft", "prompt": "Draft it."}, {"label": "Add", "prompt": "Add it."}]\n```'
        old, new = (self.submit('Plan my week.') for _ in range(2))
        for message in (old, new):
            self.store.begin_agent_turn(self.subject, self.conversation, message)
            self.store.append(self.subject, self.conversation, message, 0, 'Monday is free.\n\n' + block)
            self.store.finish(self.subject, self.conversation, message, 'completed')
        with self.store.transaction():
            cipher = self.store.key(self.subject, 'finish', self.conversation, old)
            self.store.write(cipher, self.subject, self.conversation, old, 'next_steps', 0,
                             {'at': len('Monday is free.\n\n'), 'steps': []})
        turn = self.store.history_turn(self.subject, self.conversation, old)
        context = self.store.history(self.subject, self.conversation, include_details=False)
        page = self.store.history_page(self.subject, self.conversation, before=None, limit=5)['turns']
        self.assertEqual((turn['chunks'], context[0]['chunks'], page[0]['chunks']), (['Monday is free.'],) * 3)
        self.assertNotIn('next_steps', json.dumps([turn, page]))
        self.assertEqual(''.join(page[1]['chunks']), 'Monday is free.\n\n' + block)


def provider_read_case(test, tenant, name='example_provider'):
    """A turn of ``test`` (its ``store``, ``subject``, ``conversation`` and ``submit``) with one call of the provider
    tool ``name`` that names the read ``drive_read`` in its ``action`` argument. Returns ``append(operation)``, which
    appends a source of that call that names ``operation`` and gives the store's answer. The suite of an extension
    names its own provider tool."""
    from .provenance import compile_source_record
    message = test.submit()
    test.store.begin_agent_turn(test.subject, test.conversation, message)
    call_id = str(uuid4())
    call = {'type': 'tool_call', 'id': call_id, 'name': name,
            'arguments': {'action': 'drive_read', 'id': 'f1'}}
    test.store.append_agent_record(test.subject, test.conversation, message, 0, 1, 'host-observed', call)

    def append(operation):
        source = {'type': 'provenance_source', 'tool_call_id': call_id,
                  'name': name, 'binding_digest': 'a' * 64,
                  'source': compile_source_record(
                      source=str(uuid4()),
                      owner={'tenant': tenant, 'subject': test.subject, 'workspace': str(uuid4())},
                      source_class='connector-read',
                      access={'kind': 'subject-private', 'subject': test.subject},
                      operation=operation, acquired_at=1000, policy_revisions={'workspace': 1},
                      content_digest=hashlib.sha256(b'file text').hexdigest())}
        return test.store.append_agent_record(test.subject, test.conversation, message, 1, 1, 'host-observed', source)
    return append
