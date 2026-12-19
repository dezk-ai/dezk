"""Current encrypted conversations on the content database: PostgreSQL-only behavior.

The store's behavior cases are in test_conversations, on the same database.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import re
import threading
import time
from unittest.mock import patch
from uuid import uuid4

import psycopg
from django.test import SimpleTestCase

from .content_records_postgresql import conversation_lock_key, tenant_lock_key
from .conversation_records import ConversationNamespaceMissing, ConversationOperation
from .firecracker import ProviderDenied
from testing.service_schema_test_support import ContentServiceFixture
from .conversation_records_current import NamespaceOperation
from .test_conversations import current


@current
class CurrentPostgreSQLConversationTests(ContentServiceFixture, SimpleTestCase):
    def setUp(self):
        self.prepare_case()

    def make_store(self, tenant, **kwargs):
        return self.current_conversations(tenant, **kwargs)

    def prepare_case(self):
        self.tenant, self.subject, self.foreign = (str(uuid4()) for _ in range(3))
        self.authorized = True
        self.resolutions = []
        def authorize(*args):
            self.assertFalse(self.store.records._active)
            return self.authorized
        def resolve(*args):
            self.assertFalse(self.store.records._active)
            self.resolutions.append(args)
            return b'k' * 32
        self.store = self.make_store(self.tenant, authorize=authorize, resolve_key=resolve)
        self.addCleanup(self.store.close)
        self.conversation = self.store.create(self.subject)

    def submit(self, *, request=None, text='Synthetic question'):
        return self.store.submit(self.subject, self.conversation, request or str(uuid4()), text)

    def finish(self, message):
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        self.store.append(self.subject, self.conversation, message, 0, 'Synthetic answer.')
        self.store.finish(self.subject, self.conversation, message, 'completed')

    def test_encrypted_turn_replay_history_and_paging_keep_checks_outside_transactions(self):
        request = str(uuid4())
        message = self.submit(request=request)
        self.assertEqual(self.submit(request=request), message)
        with self.assertRaises(ProviderDenied):
            self.submit(request=request, text='Changed request')
        self.finish(message)
        history = self.store.history(self.subject, self.conversation)
        self.assertEqual(history[0]['chunks'], ['Synthetic answer.'])
        self.assertEqual(self.store.history_page(self.subject, self.conversation, before=None, limit=1)['turns'][0]['cursor'], 1)
        self.assertEqual(self.store.history_turn(self.subject, self.conversation, message)['message'], message)
        self.assertEqual(len(self.store.history_page(self.subject, self.conversation, before=None, limit=5)['turns']), 1)
        # One page-wide read answers each per-turn read exactly as its own query does, and
        # sends no query for them; a message outside the read still goes to the database.
        from unittest.mock import patch
        from .conversation_records import ConversationOperation as Op
        from .conversation_records_current import _ROW_EXISTS, _ROW_SEQUENCES
        from .conversation_records_current import BoundNamespaceRecords
        records, first, second, outside = self.store.records, str(uuid4()), str(uuid4()), str(uuid4())
        rows = [(first, 'answer', 2), (first, 'answer', 0), (first, 'terminal', 0), (first, 'terminal', 1),
                (first, 'agent-turn', 0), (first, 'agent-record', 1), (first, 'agent-record', 0),
                (first, 'alignment', 3), (first, 'alignment', 1), (first, 'source', 0), (first, 'citations', 0),
                (first, 'plugins', 0), (first, 'shown', 4), (first, 'next_steps', 0), (first, 'stopped', 0),
                (first, 'set_aside', 1), (first, 'steer', 0), (second, 'answer', 0), (second, 'agent-turn', 1),
                (outside, 'answer', 0)]
        with self.store.transaction():
            for row_message, kind, sequence in rows:
                records.execute(Op.WRITE_INSERT, (self.conversation, self.subject, row_message, kind, sequence,
                                                  b'nonce', kind.encode()))
        reads = [(op, (self.subject, self.conversation, row_message))
                 for op in (*_ROW_EXISTS, *_ROW_SEQUENCES, Op.ALIGNMENT_SELECT, Op.HISTORY_TURN_READ_SELECT)
                 for row_message in (first, second, outside)]
        reads += [(Op.READ_SELECT, (self.conversation, self.subject, row_message, kind, sequence))
                  for row_message in (first, second, outside) for kind, sequence in
                  (('answer', 0), ('answer', 1), ('terminal', 1), ('alignment', 3), ('shown', 0))]
        with records.read_snapshot():
            expected = [sorted(map(tuple, records.execute(op, values))) for op, values in reads]
            queries = []
            original = BoundNamespaceRecords.execute
            with records.prefetched(self.subject, self.conversation, [first, second]), \
                    patch.object(BoundNamespaceRecords, 'execute',
                                 lambda this, op, *args: queries.append(op) or original(this, op, *args)):
                answered = [sorted(map(tuple, records.execute(op, values))) for op, values in reads]
        self.assertEqual(answered, expected)
        self.assertEqual(len(queries), sum(1 for op, values in reads if outside in values))
        # A new turn checks the ends of its earlier turns from one read, not from three queries for each turn.
        for _ in range(3):
            self.finish(self.submit())
        later, queries = self.submit(), []
        with patch.object(BoundNamespaceRecords, 'execute',
                          lambda this, op, *args: queries.append(op) or original(this, op, *args)):
            self.assertEqual(self.store.begin_agent_turn(self.subject, self.conversation, later), 5)
        self.assertEqual([op for op in queries if op in (Op.TERMINAL_EXISTS_SELECT, Op.CHUNK_COUNT_SELECT,
                                                         Op.HISTORY_CONTENT_SELECT)], [Op.HISTORY_CONTENT_SELECT])
        # A finish reads its user, answer, source, terminal, correction and citations rows in one read before
        # its first write, and reads none of them with a statement of its own.
        for sequence, text in enumerate(('First part. ', 'Second part. ', 'Third part.')):
            self.store.append(self.subject, self.conversation, later, sequence, text)
        queries.clear()
        with patch.object(BoundNamespaceRecords, 'execute',
                          lambda this, op, *args: queries.append(op) or original(this, op, *args)):
            self.store.finish(self.subject, self.conversation, later, 'completed')
        self.assertEqual([op for op in queries if op in (Op.READ_SELECT, Op.CHUNK_COUNT_SELECT, Op.TERMINAL_EXISTS_SELECT,
                                                         Op.SOURCES_SELECT, Op.MESSAGE_CONTENT_SELECT,
                                                         Op.OBSERVE_DELIVERY_SELECT, Op.CITATIONS_SELECT)],
                         [Op.MESSAGE_CONTENT_SELECT])
        turn = next(turn for turn in self.store.history(self.subject, self.conversation) if turn['message'] == later)
        self.assertEqual((turn['chunks'], turn['outcome']), (['First part. ', 'Second part. ', 'Third part.'], 'completed'))
        # Batched history_page feedback prefetch (FEEDBACK_PAGE_SELECT) avoids per-turn FEEDBACK_SELECT
        # queries, and packed turns unpack identically through HISTORY_CONTENT_SELECT.
        self.store.record_feedback(self.subject, self.conversation, later, 'useful', 'Helpful answer')
        self.assertGreaterEqual(
            self.store.pack_finished_turns(time.time() + 10, deadline=time.monotonic() + 5), 1)
        self.assertGreaterEqual(
            self.store.remove_packed_rows(time.time() + 10, deadline=time.monotonic() + 5), 1)
        queries.clear()
        with patch.object(BoundNamespaceRecords, 'execute',
                          lambda this, op, *args: queries.append(op) or original(this, op, *args)):
            paged = self.store.history_page(self.subject, self.conversation, before=None, limit=10,
                                            include_feedback=True)
        self.assertEqual([op for op in queries if op in (Op.FEEDBACK_PAGE_SELECT, Op.FEEDBACK_SELECT,
                                                         Op.HISTORY_CONTENT_SELECT)],
                         [Op.HISTORY_CONTENT_SELECT, Op.FEEDBACK_PAGE_SELECT])
        self.assertEqual([op for op in queries if op in (Op.TURN_TIMES, Op.TURN_TIMES_PAIR)],
                         [Op.TURN_TIMES_PAIR])
        packed_turn = next(item for item in paged['turns'] if item['message'] == later)
        self.assertEqual((packed_turn['chunks'], packed_turn['feedback']),
                         (['First part. ', 'Second part. ', 'Third part.'],
                          {'rating': 'useful', 'comment': 'Helpful answer'}))
        self.assertEqual(self.store.subject_conversations(self.subject)[0]['conversation'], self.conversation)
        # Batched conversation_list reads multiple active bot contexts in constant query count.
        bot_b = str(uuid4())
        conv_b = self.store.create(self.subject, bot=bot_b)
        self.store.submit(self.subject, conv_b, str(uuid4()), 'Second bot question')
        queries.clear()
        with patch.object(BoundNamespaceRecords, 'execute',
                          lambda this, op, *args: queries.append(op) or original(this, op, *args)):
            listed = self.store.conversation_list(self.subject)
        self.assertEqual({item['conversation'] for item in listed}, {self.conversation, conv_b})
        self.assertEqual([op for op in queries if op in (
            Op.CONVERSATION_LIST_SELECT, Op.LAST_ACTIVITY_SELECT, Op.FIRST_MESSAGE_TITLE_SELECT)], [])
        self.assertEqual([op for op in queries if op in (
            Op.CONVERSATION_LIST_HEADERS_SELECT, Op.CONVERSATION_LIST_META_SELECT,
            Op.CONVERSATION_LIST_ACTIVITY_SELECT, Op.CONVERSATION_LIST_FIRST_USERS_SELECT)],
            [Op.CONVERSATION_LIST_HEADERS_SELECT, Op.CONVERSATION_LIST_META_SELECT,
             Op.CONVERSATION_LIST_ACTIVITY_SELECT, Op.CONVERSATION_LIST_FIRST_USERS_SELECT])
        by_conv = {item['conversation']: item for item in listed}
        self.assertEqual(by_conv[conv_b]['title'], 'Second bot question')
        self.assertEqual(by_conv[self.conversation]['turns'], 5)
        self.authorized = False
        with self.assertRaises(ProviderDenied):
            self.store.history(self.subject, self.conversation)

    def test_foreign_namespace_cannot_read_same_subject_or_replay_same_request(self):
        request = str(uuid4())
        self.submit(request=request)
        other = self.make_store(self.foreign)
        self.addCleanup(other.close)
        self.assertFalse(other.owned(self.subject, self.conversation))
        self.assertEqual(other.subject_conversations(self.subject), [])
        with self.assertRaises(ProviderDenied):
            other.history(self.subject, self.conversation)
        own = other.create(self.subject)
        message = other.submit(self.subject, own, request, 'Foreign synthetic question')
        self.assertEqual(other.history(self.subject, own)[0]['message'], message)
        self.assertEqual(len(self.store.history(self.subject, self.conversation)), 1)
        # ADR 0276: while one tenant's write is open, another tenant writes at once; a writer of the same
        # tenant, and a writer with no tenant, wait for it until the 1 s lock timeout.
        same = self.make_store(self.tenant)
        self.addCleanup(same.close)
        held, release = threading.Event(), threading.Event()

        def hold():
            with self.store.records.operation():
                held.set()
                release.wait(10)
        holder = threading.Thread(target=hold)
        holder.start()
        try:
            self.assertTrue(held.wait(5))
            started = time.monotonic()
            other.create(self.subject)
            self.assertLess(time.monotonic() - started, .9)
            with self.assertRaises(ProviderDenied):
                same.create(self.subject)
            # ADR 0276 amendment of 2026-11-10: a row lock has no queue, so the store's advisory lock comes
            # first; while a writer with no tenant waits, a new tenant writer waits behind it.
            records = self.content_records()
            def sweep():
                with records.transaction():
                    records.lock_mutation()
            pool = ThreadPoolExecutor(max_workers=1)
            self.addCleanup(pool.shutdown)
            # Budget: the sweep has the 1 s lock_timeout of the records, so the main thread finds it and fails
            # its 50 ms request well inside that second. Only this key of this database counts.
            key = records.writer_key & 0xFFFFFFFFFFFFFFFF
            waiting, deadline = pool.submit(sweep), time.monotonic() + .9
            while not self.operator.execute(
                    "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND NOT granted AND database="
                    "(SELECT oid FROM pg_database WHERE datname=current_database()) AND classid=%s::oid "
                    "AND objid=%s::oid AND objsubid=1", (key >> 32, key & 0xFFFFFFFF)).fetchone()[0]:
                self.assertLess(time.monotonic(), deadline, 'The writer does not wait on the store advisory lock.')
                time.sleep(.01)
            with self.assertRaises(psycopg.errors.LockNotAvailable), self.operator.transaction():
                self.operator.execute("SET LOCAL lock_timeout='50ms'")
                self.operator.execute('SELECT pg_advisory_xact_lock_shared(%s)', (records.writer_key,))
            with self.assertRaises(ProviderDenied):
                waiting.result(timeout=5)
        finally:
            release.set()
            holder.join(10)
        # A tenant write takes the shared store lock and then its tenant lock in one statement, and
        # no row lock. While it waits for the store lock it does not hold its tenant lock.
        with patch.object(records, '_execute', wraps=records._execute) as statements, records.transaction():
            records.lock_mutation(self.tenant)
        self.assertEqual(len(statements.call_args_list), 1)
        def held(key, granted):
            key &= 0xFFFFFFFFFFFFFFFF
            return self.operator.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND granted=%s AND database="
                "(SELECT oid FROM pg_database WHERE datname=current_database()) AND classid=%s::oid "
                "AND objid=%s::oid AND objsubid=1", (granted, key >> 32, key & 0xFFFFFFFF)).fetchone()[0]
        writer = self.content_records()
        def tenant_write():
            with writer.transaction():
                writer.lock_mutation(self.tenant)
        with self.operator.transaction():
            self.operator.execute('SELECT pg_advisory_xact_lock(%s)', (records.writer_key,))
            # Budget: the writer has the 1 s lock_timeout of the records, so the main thread finds it,
            # checks the tenant key and commits well inside that second.
            waiting, deadline = pool.submit(tenant_write), time.monotonic() + .9
            while not held(records.writer_key, False):
                self.assertLess(time.monotonic(), deadline, 'The tenant write does not wait on the store lock.')
                time.sleep(.01)
            self.assertEqual(held(tenant_lock_key(self.tenant), True), 0)
        waiting.result(timeout=5)
        # ADR 0276 amendment of 2026-11-12: a write of one conversation shares the tenant lock and
        # holds the lock of its conversation, so another conversation's writer goes on and a writer of the
        # whole tenant waits. The second writer has the 1 s lock_timeout of the records.
        first, second = str(uuid4()), str(uuid4())
        other_writer = self.content_records()
        commit_wait = "SELECT pg_catalog.current_setting('synchronous_commit')"
        with writer.transaction():
            writer.lock_mutation(self.tenant, first)
            self.assertEqual(held(conversation_lock_key(self.tenant, first), True), 1)
            self.assertEqual(writer._execute(commit_wait).fetchone()[0], 'on')
            # ADR 0276 amendment of 2026-11-13 (owner): only a write of one conversation can commit
            # before the disk flush, and only for its own transaction.
            with other_writer.transaction():
                other_writer.lock_mutation(self.tenant, second, durable=False)
                self.assertEqual(other_writer._execute(commit_wait).fetchone()[0], 'off')
            with other_writer.transaction():
                self.assertEqual(other_writer._execute(commit_wait).fetchone()[0], 'on')
                with self.assertRaises(ValueError):
                    other_writer.lock_mutation(self.tenant, durable=False)
            with self.assertRaises(psycopg.errors.LockNotAvailable), self.operator.transaction():
                self.operator.execute("SET LOCAL lock_timeout='50ms'")
                self.operator.execute('SELECT pg_advisory_xact_lock(%s)', (tenant_lock_key(self.tenant),))
        # Kept records check their namespace at the first operation only. After an operator removes
        # it, the namespace foreign keys refuse a write, also to the notes (review of an internal merge request).
        removed = self.make_store(str(uuid4()))
        self.addCleanup(removed.close)
        removed.subject_conversations(self.subject)
        with patch.object(removed.records, '_check_namespace', wraps=removed.records._check_namespace) as checks:
            removed.subject_conversations(self.subject)
        self.assertEqual(checks.call_count, 0)
        # That depends on a foreign key to the namespace on each table that these records name, also for the
        # operations that an extension adds (none in the open edition).
        from .content_operation_records import extension_operations
        from .extensions import provided
        added = [operation for kind in extension_operations('conversation') for operation in kind]
        self.assertEqual(bool(added), provided('added_operations') is not None)
        named = set()
        for query in (operation.value for operation in (*ConversationOperation, *NamespaceOperation, *added)):
            named |= set(re.findall(r'\b(?:FROM|JOIN|INTO|UPDATE)\s+(?:content_service\.)?([a-z_]+)', query))
        tables = {row[0] for row in self.operator.execute(
            "SELECT relname FROM pg_class WHERE relnamespace='content_service'::regnamespace AND relkind='r'")}
        keyed = {row[0] for row in self.operator.execute(
            "SELECT conrelid::regclass::text FROM pg_constraint WHERE contype='f' "
            "AND confrelid='content_service.conversation_namespaces'::regclass")}
        named = (named & tables) - {'conversation_namespaces'}
        self.assertGreater(len(named), 15)
        self.assertEqual(named - {name.removeprefix('content_service.') for name in keyed}, set())
        # An operator removes the company's namespace (ADR 0283).
        self.operator.execute('DELETE FROM content_service.conversation_namespaces WHERE tenant=%s',
                              (removed.records.tenant,))
        for write in (lambda: removed.create(self.subject),
                      lambda: removed.note_write(self.subject, 'shared', 'written after the namespace was removed'),
                      lambda: removed.note_import(self.subject, [])):
            removed.records._namespace_checked = True  # Each write as the first after the removal.
            with self.assertRaises(ProviderDenied):
                write()
        # A refused write makes the records check again, so a read refuses too, as before an internal issue.
        with self.assertRaises(ConversationNamespaceMissing):
            removed.subject_conversations(self.subject)

    def test_active_context_reset_keeps_history_and_bot_binding(self):
        bot = str(uuid4())
        first = self.store.create(self.subject, bot, if_absent=True)
        self.assertEqual(self.store.create(self.subject, bot, if_absent=True), first)
        second = self.store.create(self.subject, bot)
        self.assertEqual(self.store.bot_of(self.subject, first), bot)
        self.assertEqual(self.store.bots_of([(self.subject, first), (self.subject, second)]),
            {(self.subject, first): bot, (self.subject, second): bot})
        self.assertFalse(self.store.active(self.subject, first))
        self.assertTrue(self.store.active(self.subject, second))

    def test_alert_text_and_feedback_keep_scope_and_exact_activity(self):
        message = self.submit()
        self.assertTrue(self.store.request_bot_alert(self.subject, self.conversation, message, text='Review this result.')['queued'])
        self.assertFalse(self.store.request_bot_alert(self.subject, self.conversation, message, text='Review this result.')['queued'])
        rows = self.store.alert_rows(0)['rows']
        self.assertEqual(rows[0]['text'], 'Review this result.')
        self.finish(message)
        self.store.record_feedback(self.subject, self.conversation, message, 'useful', 'Synthetic feedback')
        self.assertEqual(self.store.feedback_summary()['responses'], 1)

    def test_paused_alerts_keep_each_cause(self):
        message = self.submit()
        def alert(text, cause='limits', target=message):
            return self.store.record_paused_alert(self.subject, self.conversation, target, text, cause=cause)
        self.assertTrue(alert('Limits alert'))
        self.assertFalse(alert('Limits retry'))
        self.assertTrue(alert('Agent message alert', 'agent-message'))
        self.assertFalse(alert('Agent message retry', 'agent-message'))
        # A cause that the edition does not give is refused.
        for cause in ('unknown', 'not-a-cause'):
            with self.subTest(cause=cause), self.assertRaises(ProviderDenied):
                alert('Invalid cause', cause)


    def test_expiry_retains_cursor_and_position_and_cannot_reuse_floor(self):
        now = time.time() - 600
        with patch('workspaces.conversations.time.time', return_value=now):
            message = self.submit()
            self.finish(message)
        before = self.store.expired_terminal_turns_page(now + 1)
        self.assertEqual(before[0][2], message)
        self.store.expire_terminal_turn(self.subject, self.conversation, message, now + 1)
        self.assertEqual(self.store.expired_terminal_turns_page(now + 1), [])
        self.assertEqual(self.store.history(self.subject, self.conversation), [])
        next_message = self.submit()
        self.assertEqual(self.store.history_turn(self.subject, self.conversation, next_message)['cursor'], 2)

    def test_assistant_retention_scope_ignores_ordinary_and_recent_conversations(self):
        bot = str(uuid4())
        cutoff = time.time() - 500
        old = self.store.create(self.subject, bot)
        recent = self.store.create(self.subject, bot)
        unfinished = self.store.create(self.subject, bot)
        def submit_at(conversation, at, *, terminal):
            with patch('workspaces.conversations.time.time', return_value=at):
                message = self.store.submit(self.subject, conversation, str(uuid4()), 'Synthetic retention question')
                if terminal:
                    self.store.finish(self.subject, conversation, message, 'failed')
                return message
        wanted = submit_at(old, cutoff - 10, terminal=True)
        submit_at(recent, cutoff - 10, terminal=True)
        submit_at(recent, cutoff + 10, terminal=False)
        pending = submit_at(unfinished, cutoff - 10, terminal=False)
        submit_at(self.conversation, cutoff - 10, terminal=True)
        scope = frozenset({bot})
        finished = self.store.expired_terminal_turns_page(cutoff, assistant_bots=scope)
        outstanding = self.store.expired_unfinished_turns_page(cutoff, assistant_bots=scope)
        self.assertEqual([(row[1], row[2]) for row in finished], [(old, wanted)])
        self.assertEqual([(row[1], row[2]) for row in outstanding], [(unfinished, pending)])
        self.assertEqual(self.store.expired_terminal_turns_page(cutoff, assistant_bots=frozenset()), [])

    def test_lost_submit_reply_replays_one_message_and_one_cursor(self):
        checked = self.store.records._records
        transaction = checked.transaction
        @contextmanager
        def lost_reply(*, readonly=False):
            with transaction(readonly=readonly):
                yield
            if not readonly:
                raise OSError('Synthetic lost committed content reply.')
        request = str(uuid4())
        with patch.object(checked, 'transaction', lost_reply), self.assertRaises(OSError):
            self.submit(request=request)
        message = self.submit(request=request)
        rows = self.store.history(self.subject, self.conversation)
        self.assertEqual([row['message'] for row in rows], [message])
        self.assertEqual(self.store.history_turn(self.subject, self.conversation, message)['cursor'], 1)
        self.store.begin_agent_turn(self.subject, self.conversation, message)
        for sequence in range(8):
            self.store.append_agent_record(self.subject, self.conversation, message, sequence, 1,
                'guest-declared', {'type': 'message', 'role': 'user', 'content': 'Synthetic context'})
        with patch.object(checked, 'connect', wraps=checked.connect) as opened:
            records = self.store.agent_records(self.subject, self.conversation, message)
        self.assertEqual(len(records), 8)
        self.assertEqual(opened.call_count, 1,
                         'A transcript must use one checked connection, independent of its record count.')

    def test_inactive_copy_preserves_encrypted_prefix_feedback_outcomes_and_cursor_floor(self):
        # docs/editions.md: the open edition keeps no turn outcomes. The suite of an extension runs the same
        # checks with its turn outcome observer (``inactive_copy_checks``).
        self.inactive_copy_checks(None)

    def inactive_copy_checks(self, observe):
        """An inactive copy keeps the encrypted prefix, the feedback, the turn outcomes of ``observe`` (a turn outcome
        observer, or None for none) and the cursor floor, in a new conversation of a new store."""
        self.store.close()
        self.store = self.make_store(self.tenant, observe=observe)
        self.addCleanup(self.store.close)
        self.conversation = self.store.create(self.subject)
        first = self.submit()
        self.finish(first)
        self.store.record_feedback(self.subject, self.conversation, first, 'useful', 'Private test feedback')
        marked = self.submit(text='Synthetic round-limit question')
        self.store.append(self.subject, self.conversation, marked, 0, 'Private paused draft')
        self.store.finish(self.subject, self.conversation, marked, 'round_limit', corrected=False)
        partial = self.submit(text='Unfinished synthetic question')
        self.store.begin_agent_turn(self.subject, self.conversation, partial)
        self.store.append(self.subject, self.conversation, partial, 0, 'Unfinished synthetic answer')
        shown = self.store.record_shown_file(self.subject, self.conversation, partial, 'draft.txt', None, b'Synthetic draft')
        history = self.store.history(self.subject, self.conversation, include_feedback=True)
        outcomes = lambda store: None if store.turn_observer is None else store.turn_observer.pending()
        pending = outcomes(self.store)
        with self.inactive_copy() as connect:
            restored = self.current_conversations(self.tenant, observe=observe, connect=connect)
            try:
                self.assertEqual(restored.history(self.subject, self.conversation, include_feedback=True), history)
                self.assertEqual(outcomes(restored), pending)
                self.assertIs(restored.history_turn(self.subject, self.conversation, marked)['corrected'], False)
                self.assertEqual(restored.observe_delivery(self.subject, self.conversation, marked,
                    outcome='round_limit', corrected=False), {'found': True, 'result': True})
                self.assertEqual(restored.shown_open(self.subject, self.conversation, partial, shown['id'])[2]['name'], 'draft.txt')
                restored.finish(self.subject, self.conversation, partial, 'failed')
                next_message = restored.submit(self.subject, self.conversation, str(uuid4()), 'After recovery')
                self.assertEqual(restored.history_turn(self.subject, self.conversation, next_message)['cursor'], 4)
            finally:
                restored.close()
        self.assertEqual(self.store.history(self.subject, self.conversation, include_feedback=True), history)
        self.assertEqual(outcomes(self.store), pending)

    def test_operator_ciphertext_rebinding_is_detected_by_existing_aad(self):
        first, second = self.submit(), self.submit()
        row = self.content_rows("SELECT nonce,ciphertext FROM content WHERE tenant=? AND message=? AND kind='user'",
            (self.tenant, first)).fetchone()
        self.content_rows("UPDATE content SET nonce=?,ciphertext=? WHERE tenant=? AND message=? AND kind='user'",
            (*row, self.tenant, second))
        with self.assertRaisesRegex(ProviderDenied, 'authentication'):
            self.store.history_turn(self.subject, self.conversation, second)
