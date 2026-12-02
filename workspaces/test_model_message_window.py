"""The remote transport's message bound and the broker's window under it."""
from unittest import TestCase

import json

from .model_broker import MESSAGE_WINDOW, dropped_turn_steps, window_messages


def turn(index, tool=False):
    user = {'role': 'user', 'content': f'question {index}'}
    if not tool:
        return [user, {'role': 'assistant', 'content': f'answer {index}'}]
    return [user, {'role': 'assistant', 'tool_calls': [{'id': f'c{index}', 'type': 'function',
                   'function': {'name': 'terminal', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': f'c{index}', 'name': 'terminal', 'content': 'ok'},
            {'role': 'assistant', 'content': f'answer {index}'}]


class MessageWindowTests(TestCase):


    def test_a_stepped_window_keeps_its_start_while_the_turn_grows(self):
        """Iteration 634: a window that slid every round changed a prompt-cached
        prefix every round. In steps, the dropped count changes rarely."""
        messages = sum((turn(i, tool=True) for i in range(80)), [])
        step = MESSAGE_WINDOW // 2
        lengths = range(MESSAGE_WINDOW + 1, MESSAGE_WINDOW + 41)
        stepped = [window_messages(messages[:n], step=step) for n in lengths]
        plain = [window_messages(messages[:n]) for n in lengths]
        for kept, _ in stepped:
            self.assertLessEqual(len(kept), MESSAGE_WINDOW)
            self.assertEqual(kept[0]['role'], 'user')
        self.assertLessEqual(len({omitted for _, omitted in stepped}), 2)
        self.assertGreater(len({omitted for _, omitted in plain}), len({omitted for _, omitted in stepped}))

    def test_one_turn_longer_than_the_window_keeps_its_question_and_whole_steps(self):
        """A single tool-heavy turn past the window: no tool result is kept
        without its call, and the window still opens on the turn's question
."""
        history = sum((turn(i) for i in range(3)), [])
        question = {'role': 'user', 'content': 'the long task'}
        # The broker stores each call of a round as its own message; a live round of three calls
        # failed in a live run when the window began at the round's second call.
        def rounds(separate):
            steps = []
            for round_index in range(80):
                calls = [{'id': f'r{round_index}c{n}', 'type': 'function',
                          'function': {'name': 'terminal', 'arguments': '{}'}} for n in range(3)]
                steps.extend([{'role': 'assistant', 'tool_calls': [call]} for call in calls] if separate
                             else [{'role': 'assistant', 'tool_calls': calls}])
                steps.extend({'role': 'tool', 'tool_call_id': call['id'], 'name': 'terminal', 'content': 'ok'}
                             for call in calls)
            return steps
        for separate, extra in ((separate, extra) for separate in (False, True) for extra in range(8)):
            steps = rounds(separate)
            messages = history + [question] + steps[:len(steps) - extra]
            if messages[-1].get('role') != 'tool':
                continue
            with self.subTest(separate=separate, cut=extra):
                kept, omitted = window_messages(messages)
                self.assertLessEqual(len(kept), MESSAGE_WINDOW)
                self.assertEqual(kept[0], question)
                self.assertNotEqual(kept[1]['role'], 'tool')
                self.assertEqual(kept[-1], messages[-1])
                self.assertEqual(omitted, len(messages) - len(kept))
                calls = {c['id'] for m in kept if m.get('tool_calls') for c in m['tool_calls']}
                for message in kept:
                    if message.get('role') == 'tool':
                        self.assertIn(message['tool_call_id'], calls)
        # The dropped steps of the turn are listed with their argument and outcome, so the model knows that
        # they ran (Haiku 5.5 said no search had run after ten had succeeded in a live run).
        steps = []
        for number in range(140):
            call = {'id': f's{number}', 'type': 'function', 'function': {
                'name': 'web_search', 'arguments': json.dumps({'query': f'Firm {number} news November 2026'})}}
            result = {'success': False, 'error': 'This turn already made 16 web searches.'} if number % 7 == 6 \
                else {'success': True, 'data': {'web': []}}
            steps += [{'role': 'assistant', 'tool_calls': [call]},
                      {'role': 'tool', 'tool_call_id': call['id'], 'name': 'web_search', 'content': json.dumps(result)}]
        messages = history + [question] + steps
        kept, omitted = window_messages(messages)
        ids = {id(message) for message in kept}
        dropped = [message for message in steps if id(message) not in ids]
        self.assertEqual(len(dropped), omitted - len(history))
        text = dropped_turn_steps(dropped)
        self.assertIn(f'{len(dropped) // 2} earlier steps of this turn are not shown', text)
        self.assertIn('- web_search: query Firm 0 news November 2026 (succeeded)', text)
        self.assertIn('- web_search: query Firm 6 news November 2026 (failed)', text)
        self.assertIn('do not report that it did not run', text)
        self.assertEqual(text, dropped_turn_steps(dropped))
        self.assertEqual(dropped_turn_steps([]), '')
