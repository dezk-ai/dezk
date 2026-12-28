"""Unit tests for window_messages orphan prevention and synthetic user cuts."""
from django.test import SimpleTestCase

from workspaces.model_ledger import window_messages


class WindowMessagesTests(SimpleTestCase):
    @staticmethod
    def _assert_no_orphan_tools(test_case, kept):
        seen = set()
        for message in kept:
            if message.get('role') == 'tool':
                test_case.assertIn(message.get('tool_call_id'), seen)
            for call in message.get('tool_calls') or ():
                seen.add(call['id'])

    def test_trailing_orphan_backs_up_to_include_owning_assistant_calls(self):
        question = {'role': 'user', 'content': 'real task'}
        a1 = {'role': 'assistant', 'tool_calls': [{'id': 'c1', 'type': 'function', 'function': {'name': 't'}}]}
        a2 = {'role': 'assistant', 'tool_calls': [{'id': 'c2', 'type': 'function', 'function': {'name': 't'}}]}
        t1 = {'role': 'tool', 'tool_call_id': 'c1', 'name': 't', 'content': 'r1'}
        t2 = {'role': 'tool', 'tool_call_id': 'c2', 'name': 't', 'content': 'r2'}
        messages = [question, a1, a2, t1, t2]

        kept, omitted = window_messages(messages, limit=2)
        self.assertEqual(kept, [question, a1, a2, t1, t2])
        self.assertEqual(omitted, 0)
        self._assert_no_orphan_tools(self, kept)

    def test_trailing_orphan_without_owner_is_dropped(self):
        question = {'role': 'user', 'content': 'real task'}
        orphan = {'role': 'tool', 'tool_call_id': 'missing', 'name': 't', 'content': 'r1'}
        kept, omitted = window_messages([question, orphan], limit=1)
        self.assertEqual(kept, [question])
        self.assertEqual(omitted, 1)
        self._assert_no_orphan_tools(self, kept)

    def test_does_not_cut_on_synthetic_in_turn_user_messages(self):
        real_q = {'role': 'user', 'content': 'member prompt'}
        synthetic_cases = [
            {'role': 'user', 'content': '<platform_runtime>\nModel round 2 of 8.\n</platform_runtime>'},
            {'role': 'user', 'content': (
                'The member sent this steering note while you were working. '
                'Adjust your current work:\n<member_steering>\nkeep going\n</member_steering>')},
            {'role': 'user', 'content': (
                'The main agent sent this steering note while you were working. '
                'Adjust your current work:\n<main_agent_steering>\nfocus\n</main_agent_steering>')},
            {'role': 'user', 'content': 'preload note', 'preload': True},
            {'role': 'user', 'content': (
                '[Host: continue the same request of this turn from the results above. '
                'This is not a new request from the member.]\n\nContinue.')},
        ]
        for synthetic in synthetic_cases:
            with self.subTest(synthetic=synthetic):
                messages = [
                    real_q,
                    {'role': 'assistant', 'tool_calls': [{'id': 'c1', 'type': 'function', 'function': {'name': 't'}}]},
                    {'role': 'tool', 'tool_call_id': 'c1', 'name': 't', 'content': 'ok'},
                    synthetic,
                    {'role': 'assistant', 'tool_calls': [{'id': 'c2', 'type': 'function', 'function': {'name': 't'}}]},
                    {'role': 'tool', 'tool_call_id': 'c2', 'name': 't', 'content': 'done'},
                ]
                kept, omitted = window_messages(messages, limit=3)
                self.assertEqual(kept[0], real_q)
                self.assertEqual(omitted, len(messages) - len(kept))
                self._assert_no_orphan_tools(self, kept)
