"""Wire-budget application tests; no browser, guest or custody qualification."""
from copy import deepcopy
import os
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from .conversation_service import bounded_history_response, bounded_history_page
from .service_rpc import RPC_HISTORY_RESPONSE_LIMIT, RPC_RESPONSE_LIMIT, canonical, rpc, serve
from .firecracker import ProviderDenied


class HistoryActionBudgetTests(TestCase):
    def history(self, *, turns=1, text='x' * 1024, answer=''):
        return [{'message': str(uuid4()), 'request': str(uuid4()), 'text': 'Question',
                 'chunks': [answer] if answer else [], 'outcome': 'incomplete', 'alignment': None,
                 'actions': [{'round': 1, 'origin': 'host-observed', 'type': 'tool_call',
                    'name': 'terminal.run', 'call_id': str(uuid4()), 'text': text,
                    'truncated': True} for _ in range(64)]} for _ in range(turns)]

    def wire_size(self, value):
        return len((canonical({'ok': True, 'result': value}) + '\n').encode('utf-8'))

    def test_hostile_escaped_previews_fit_real_default_custody_rpc(self):
        for text in ('x' * 1024, '\U0001f600' * 1024, '\x00"\\\n' * 256):
            with self.subTest(text=text[:4]):
                history = self.history(text=text)
                original = deepcopy(history)
                self.assertGreater(self.wire_size(history), RPC_RESPONSE_LIMIT)
                result = bounded_history_response(history)
                self.assertLessEqual(self.wire_size(result), RPC_RESPONSE_LIMIT)
                self.assertEqual(history, original)
                self.assertEqual(len(result[0]['actions']) + result[0]['actions_omitted'], 64)
                with TemporaryDirectory() as directory:
                    path = directory + '/content.sock'
                    with serve(path, SimpleNamespace(handle=lambda request, uid, *, _result=result: _result)) as server:
                        thread = Thread(target=server.handle_request)
                        thread.start()
                        try:
                            self.assertEqual(rpc(path, {'action': 'history'}, expected_uid=os.geteuid()), result)
                        finally:
                            thread.join(3)
                            self.assertFalse(thread.is_alive())

    def test_large_history_preserves_answers_and_all_omission_counts(self):
        history = self.history(turns=20, text='\U0001f600' * 1024, answer='a' * 2000)
        history[0]['actions'][-1]['omitted_after'] = 8
        result = bounded_history_response(history)
        self.assertLessEqual(self.wire_size(result), RPC_RESPONSE_LIMIT)
        self.assertEqual(sum(len(turn['actions']) + turn.get('actions_omitted', 0)
                             for turn in result), 20 * 64 + 8)
        self.assertTrue(any(not turn['actions'] and turn['actions_omitted'] for turn in result))
        for before, after in zip(history, result, strict=True):
            for key in ('message', 'request', 'text', 'chunks', 'outcome', 'alignment'):
                self.assertEqual(before[key], after[key])

    def test_newest_turn_keeps_tool_evidence_when_old_previews_fill_budget(self):
        history = self.history(turns=3)
        latest = history[-1]
        latest['actions'] = latest['actions'][:2]
        latest['actions'][1].update(type='tool_result', origin='guest-declared',
                                   call_id=latest['actions'][0]['call_id'], text='verified')
        latest['actions'][0]['omitted_after'] = 3
        result = bounded_history_response(history, response_limit=6000)
        # A sent preview keeps the place of its gap, and the turn still counts the steps not sent.
        self.assertEqual(result[-1]['actions'], latest['actions'])
        self.assertEqual(result[-1]['actions_omitted'], 3)
        self.assertEqual([turn['message'] for turn in result],
                         [turn['message'] for turn in history])
        self.assertTrue(result[0]['actions_omitted'])
        self.assertLessEqual(self.wire_size(result), 6000)

    def test_already_oversize_answers_are_explicitly_rejected_not_truncated(self):
        history = self.history(answer='a' * RPC_RESPONSE_LIMIT)
        original = deepcopy(history)
        with self.assertRaisesRegex(ProviderDenied, 'history exceeds the transport limit'):
            bounded_history_response(history)
        self.assertEqual(history, original)

    def test_page_budget_removes_whole_oldest_turns_and_keeps_continuation(self):
        turns = self.history(turns=8, answer='\U0001f600' * 1200)
        for cursor, turn in enumerate(turns, 1):
            turn.update(cursor=cursor, actions=[])
        original = deepcopy(turns)
        page = bounded_history_page({'turns': turns, 'next_before': None}, response_limit=32000)
        self.assertLess(len(page['turns']), len(turns))
        self.assertGreater(len(page['turns']), 0)
        self.assertLessEqual(self.wire_size(page), 32000)
        self.assertEqual(page['next_before'], page['turns'][0]['cursor'])
        self.assertEqual(page['turns'], turns[-len(page['turns']):])
        self.assertEqual(turns, original)
        # A one-turn page shows an oversized answer cut for display, never an
        # empty page or a refusal (the product owner's conversation, 2026-09-21).
        page = bounded_history_page({'turns': turns[-1:], 'next_before': 8}, response_limit=1000)
        self.assertEqual(len(page['turns']), 1)
        self.assertLessEqual(self.wire_size(page), 1000)
        self.assertTrue(page['turns'][0]['display_cut'])
        self.assertTrue(page['turns'][0]['chunks'][0].endswith('[The rest of this answer is too large to show here.]'))
        self.assertEqual(page['turns'][0]['message'], turns[-1]['message'])
        self.assertEqual(page['next_before'], 8)
        self.assertEqual(turns, original)
        self.assertEqual(bounded_history_page({'turns': [], 'next_before': None}),
                         {'turns': [], 'next_before': None})
        # The unpaged read degrades the same way: turns without cursors.
        plain = [dict(turn, cursor=None) for turn in turns]
        for turn in plain: del turn['cursor']
        page = bounded_history_page({'turns': plain, 'next_before': None}, response_limit=32000)
        self.assertGreater(len(page['turns']), 0)
        self.assertLessEqual(self.wire_size(page), 32000)

    def test_page_response_fits_real_rpc_with_escaped_previews_and_metadata(self):
        turns = self.history(turns=3, text='\U0001f600' * 1024)
        for cursor, turn in enumerate(turns, 1):
            turn['cursor'] = cursor
        page = bounded_history_page({'turns': turns, 'next_before': 1})
        self.assertLessEqual(self.wire_size(page), RPC_RESPONSE_LIMIT)
        self.assertEqual(sum(len(t['actions']) + t.get('actions_omitted', 0) for t in page['turns']), 192)
        with TemporaryDirectory() as directory:
            path = directory + '/content.sock'
            with serve(path, SimpleNamespace(handle=lambda request, uid: page)) as server:
                thread = Thread(target=server.handle_request)
                thread.start()
                try:
                    self.assertEqual(rpc(path, {'action': 'history_page'}, expected_uid=os.geteuid()), page)
                finally:
                    thread.join(3)
                    self.assertFalse(thread.is_alive())

    def test_real_conversation_service_applies_budget_before_return(self):
        from testing.service_schema_test_support import content_database
        from .test_bot_effects import BotEffectsTests
        fixture = content_database(self, BotEffectsTests)
        fixture.setUp()
        # A conversation read carries a 100 KB answer whole.
        history = self.history(turns=3, answer='a' * 100_000)
        with patch('workspaces.conversation_service.ConversationStore.history', return_value=history):
            result = fixture.user('history', conversation=fixture.context['conversation'])
        self.assertLessEqual(self.wire_size(result), RPC_HISTORY_RESPONSE_LIMIT)
        self.assertEqual(result[-1]['chunks'], ['a' * 100_000])
        self.assertEqual(sum(len(turn['actions']) + turn.get('actions_omitted', 0)
                             for turn in result), 64 * len(result))
