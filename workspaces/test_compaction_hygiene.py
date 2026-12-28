"""Unit tests for compaction hygiene, surgical fitting, previous-summary cap, and summary cleaning."""
import asyncio
import json
from unittest import TestCase

from .conversation_compaction import (
    CLEAR_TARGET_PERCENT,
    CUT_TOOL_OUTPUT,
    KEPT_TOOL_RESULTS,
    MARKER,
    MIN_SUMMARY_CHARS,
    SUBSTANTIAL_SUMMARY_INPUT_CHARS,
    SUMMARY_INPUT_BYTES,
    clean_compaction_summary,
    cleared_tool_results,
    exceeds_threshold,
    fitted_tool_results,
    plan,
    previous_summary,
    prompt,
    request_tokens,
    summary_messages,
    turns_text,
)
from .firecracker import ProviderDenied
from .hermes_guidance import untrusted_wrapped
from .model_broker_parts.turns_and_compaction import TurnsAndCompactionMixin
from testing.model_broker_v2_fixture import BatchTransport, ModelBrokerV2Fixture, completed, text_event


class CompactionHygieneTests(TestCase):
    def test_kept_tool_results_and_clear_target_percent(self):
        self.assertEqual(CLEAR_TARGET_PERCENT, 60)
        for protected in ('workspace_notes', 'project_context', 'todo_list'):
            self.assertIn(protected, KEPT_TOOL_RESULTS)

        messages = [{'role': 'user', 'content': 'Task'}]
        for idx, name in enumerate(('workspace_notes', 'project_context', 'todo_list', 'terminal')):
            messages += [
                {'role': 'assistant', 'tool_calls': [{'id': f'c{idx}', 'type': 'function',
                                                      'function': {'name': name, 'arguments': '{}'}}]},
                {'role': 'tool', 'tool_call_id': f'c{idx}', 'name': name, 'content': f'{name}-' + 'x' * 5_000},
            ]
        # Force clearing by adding large older results.
        for idx in range(4, 14):
            messages += [
                {'role': 'assistant', 'tool_calls': [{'id': f'c{idx}', 'type': 'function',
                                                      'function': {'name': 'terminal', 'arguments': '{}'}}]},
                {'role': 'tool', 'tool_call_id': f'c{idx}', 'name': 'terminal', 'content': 't' * 15_000},
            ]
        cleared, count = cleared_tool_results('rules', messages, context_tokens=32_768, percent=75)
        self.assertGreater(count, 0)
        self.assertTrue(cleared[2]['content'].startswith('workspace_notes-'))
        self.assertTrue(cleared[4]['content'].startswith('project_context-'))
        self.assertTrue(cleared[6]['content'].startswith('todo_list-'))
        self.assertTrue(cleared[8]['content'].startswith('[Old tool output cleared'))

        fitted, fit_count = fitted_tool_results(messages, lambda m: len(json.dumps(m)) < 30_000)
        self.assertGreater(fit_count, 0)
        self.assertTrue(fitted[2]['content'].startswith('workspace_notes-'))
        self.assertTrue(fitted[4]['content'].startswith('project_context-'))
        self.assertTrue(fitted[6]['content'].startswith('todo_list-'))

    def test_fitted_tool_results_condenses_web_first_and_clears_incrementally(self):
        web = [{'title': f'Title {i}', 'url': f'https://example.com/{i}', 'description': 'Desc ' * 40}
               for i in range(10)]
        web_payload = untrusted_wrapped('web_search', json.dumps({'success': True, 'data': {'web': web}}) + ' ' * 6_000)
        messages = [
            {'role': 'user', 'content': 'Research'},
            {'role': 'assistant', 'tool_calls': [{'id': 'w1', 'type': 'function',
                                                  'function': {'name': 'web_search', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': 'w1', 'name': 'web_search', 'content': web_payload},
            {'role': 'assistant', 'tool_calls': [{'id': 'r1', 'type': 'function',
                                                  'function': {'name': 'read_file', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': 'r1', 'name': 'read_file', 'content': 'small-' + 'a' * 800},
            {'role': 'assistant', 'tool_calls': [{'id': 'r2', 'type': 'function',
                                                  'function': {'name': 'read_file', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': 'r2', 'name': 'read_file', 'content': 'huge-' + 'b' * 12_000},
            {'role': 'assistant', 'tool_calls': [{'id': 'r3', 'type': 'function',
                                                  'function': {'name': 'terminal', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': 'r3', 'name': 'terminal', 'content': 'last-' + 'z' * 1_000},
        ]
        # Pass 1: condensing web_search alone is enough -> read_file results stay intact.
        total_now = len(json.dumps(messages))
        fitted_web, count_web = fitted_tool_results(messages, lambda m: len(json.dumps(m)) <= total_now - 3_000)
        self.assertEqual(count_web, 1)
        self.assertIn('[Old web_search result condensed', fitted_web[2]['content'])
        self.assertEqual(fitted_web[4]['content'], messages[4]['content'])
        self.assertEqual(fitted_web[6]['content'], messages[6]['content'])

        # Pass 2: clearing web + largest non-kept result is enough -> smaller read_file stays intact.
        fitted_inc, count_inc = fitted_tool_results(messages, lambda m: len(json.dumps(m)) <= 8_000)
        self.assertEqual(count_inc, 2)
        self.assertIn('[Old web_search result condensed', fitted_inc[2]['content'])
        self.assertEqual(fitted_inc[4]['content'], messages[4]['content'])
        self.assertTrue(fitted_inc[6]['content'].startswith('[Old tool output cleared'))
        self.assertEqual(fitted_inc[8]['content'], messages[8]['content'])

    def test_fitted_tool_results_newest_keeps_head_and_tail(self):
        head_marker = 'HEADER_START_'
        tail_marker = '_TRACEBACK_END_VALUE_ERROR'
        big = head_marker + ('x' * 30_000) + tail_marker
        messages = [
            {'role': 'user', 'content': 'Run tests'},
            {'role': 'assistant', 'tool_calls': [{'id': 't1', 'type': 'function',
                                                  'function': {'name': 'mcp_gitlab_list_commits', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': 't1', 'name': 'mcp_gitlab_list_commits',
             'content': untrusted_wrapped('mcp_gitlab_list_commits', big)},
        ]
        fits = lambda m: request_tokens(m) <= 2_500
        fitted, count = fitted_tool_results(messages, fits)
        self.assertEqual(count, 1)
        self.assertTrue(fits(fitted))
        newest = fitted[-1]['content']
        self.assertIn(head_marker, newest)
        self.assertIn(tail_marker, newest)
        self.assertIn(CUT_TOOL_OUTPUT.split('{')[0], newest)
        self.assertTrue(newest.endswith('\n</untrusted_tool_result>'))
        self.assertEqual(fitted_tool_results(fitted, fits), (fitted, 0))

    def test_prompt_accounts_for_previous_summary_bytes_and_previous_summary_checks_marker(self):
        turns = []
        for i in range(40):
            turns += [{'role': 'user', 'content': f'U{i} ' + 'q' * 1_000},
                      {'role': 'assistant', 'content': f'A{i} ' + 'a' * 1_000}]
        prev = '## Goal\n' + ('p' * 20_000)
        rendered = prompt(prev, turns, context_tokens=32_768, percent=75)
        self.assertIn('[Earlier turns omitted', rendered)
        # Turns budget was 32_768 - len(prev) (~12.7 KiB), so total prompt stays well under 32K + overhead.
        self.assertLess(len(rendered.encode('utf-8')), 32_768 + 8_192)
        # Even if previous alone exceeds context_tokens, turns_text clamps limit to 0 safely.
        huge_prev = 'p' * 40_000
        rendered_huge = prompt(huge_prev, turns, context_tokens=32_768, percent=75)
        self.assertIn('[Earlier turns omitted', rendered_huge)
        self.assertEqual(turns_text(turns, -10), '[Earlier turns omitted: they were longer than one summary call takes.]')
        self.assertLess(len(prompt(prev, turns, context_tokens=200_000, percent=75).encode('utf-8')),
                        SUMMARY_INPUT_BYTES + 8_192)

        # previous_summary checks MARKER prefix safely.
        self.assertEqual(previous_summary(summary_messages('Saved summary.')), 'Saved summary.')
        self.assertEqual(previous_summary([{'role': 'user', 'content': MARKER + '\nLine'}]), 'Line')
        self.assertEqual(previous_summary([{'role': 'user', 'content': 'Not a summary'}]), '')
        self.assertEqual(previous_summary([]), '')
        self.assertEqual(previous_summary([{'role': 'user', 'content': 123}]), '')

    def test_clean_compaction_summary(self):
        raw = (
            '  <analysis>thinking about things\n<summary>inner noise</summary></analysis>\n'
            '<summary>\n## Goal\nShip it.\n'
            'Quoted tag: </summary> and <analysis> and <SUMMARY> and </ANALYSIS>\n'
            '</summary>\ntrailing'
        )
        cleaned = clean_compaction_summary(raw)
        self.assertTrue(cleaned.startswith('## Goal\nShip it.'))
        self.assertNotIn('<analysis>', cleaned)
        self.assertNotIn('</analysis>', cleaned)
        self.assertNotIn('<summary>', cleaned)
        self.assertNotIn('</summary>', cleaned)
        self.assertNotIn('<SUMMARY>', cleaned)
        self.assertNotIn('</ANALYSIS>', cleaned)
        self.assertIn('<\u200b/summary>', cleaned)
        self.assertIn('<\u200banalysis>', cleaned)
        self.assertIn('<\u200bSUMMARY>', cleaned)
        self.assertIn('<\u200b/ANALYSIS>', cleaned)
        self.assertEqual(clean_compaction_summary(''), '')
        self.assertEqual(clean_compaction_summary(None), '')

    def test_exceeds_threshold_and_plan_includes_tools(self):
        self.assertFalse(exceeds_threshold(0, 0, 75))
        self.assertFalse(exceeds_threshold(100, 1000, 0))
        self.assertFalse(exceeds_threshold(74_999, 100_000, 75))
        self.assertTrue(exceeds_threshold(75_000, 100_000, 75))
        self.assertFalse(exceeds_threshold(255_999, 1_000_000, 75))
        self.assertTrue(exceeds_threshold(256_000, 1_000_000, 75))

        msgs = []
        for i in range(16):
            msgs += [{'role': 'user', 'content': f'Q{i} ' + 'x' * 550},
                     {'role': 'assistant', 'content': f'A{i} ' + 'y' * 550}]
        msgs.append({'role': 'user', 'content': 'Latest?'})
        self.assertEqual(plan('rules', msgs, context_tokens=32_768, percent=20), 0)
        big_tools = [{'type': 'function', 'function': {'name': f't{i}', 'description': 'd' * 2_000}}
                     for i in range(15)]
        self.assertGreater(plan('rules', msgs, context_tokens=32_768, percent=20, tools=big_tools), 0)


class SummaryRetryBrokerTests(ModelBrokerV2Fixture):
    async def test_summary_retries_once_when_degenerate_on_substantial_input(self):
        long_summary = '## Goal\n' + ('Detailed preserved fact. ' * 30)
        self.assertGreaterEqual(len(long_summary), MIN_SUMMARY_CHARS)
        transport = BatchTransport([
            completed(text_event('<analysis>scratch</analysis><summary>Too short.</summary>')),
            completed(text_event(f'<analysis>retry</analysis><summary>{long_summary}</summary>')),
        ])
        broker = self.broker(transport)
        broker.turn('trusted')
        big_prompt = 'x' * (SUBSTANTIAL_SUMMARY_INPUT_CHARS + 500)
        result = await broker._summary('trusted', self.grant, big_prompt, canceled=None)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(result, long_summary.strip())
        self.assertNotIn('<analysis>', result)
        self.assertNotIn('<summary>', result)


class SummaryRetryUnitTests(TestCase):
    """Non-PostgreSQL unit checks for _summary retry and fallback."""

    def test_summary_retry_and_fallback(self):
        long_summary = '## Goal\n' + ('Detailed preserved fact. ' * 30)
        self.assertGreaterEqual(len(long_summary), MIN_SUMMARY_CHARS)

        class DummyBroker(TurnsAndCompactionMixin):
            def __init__(self, responses):
                self.responses = list(responses)
                self.calls = []

            def agent_review(self, grant, raw):
                return {'context': raw, 'alignment': {}, 'statement_version': 1}

            def check(self, channel, grant):
                return grant

            async def _single_call(self, channel, grant, name, reviewed, *, canceled):
                self.calls.append(name)
                item = self.responses.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item

        big_prompt = 'x' * (SUBSTANTIAL_SUMMARY_INPUT_CHARS + 10)
        b1 = DummyBroker([
            ('completed', ['<analysis>thinking</analysis><summary>Too short.</summary>']),
            ('completed', [f'<analysis>retry</analysis><summary>{long_summary}</summary>']),
        ])
        out = asyncio.run(b1._summary('ch', {'run': 'r'}, big_prompt, canceled=None))
        self.assertEqual(b1.calls, ['host-context-summary', 'host-context-summary-retry'])
        self.assertEqual(out, long_summary.strip())

        b2 = DummyBroker([('completed', ['Short valid.']), ProviderDenied('refused')])
        self.assertEqual(asyncio.run(b2._summary('ch', {'run': 'r'}, big_prompt, canceled=None)), 'Short valid.')

        b3 = DummyBroker([('completed', ['<analysis>only</analysis>']), ('completed', ['<analysis>still</analysis>'])])
        with self.assertRaises(ProviderDenied):
            asyncio.run(b3._summary('ch', {'run': 'r'}, 'short', canceled=None))
