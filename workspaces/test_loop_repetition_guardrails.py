"""Unit and integration tests for fruitless_rounds, repeated_work cleared exemptions, and shell true no-ops."""
import json
from unittest import TestCase
from uuid import uuid4

from testing.model_broker_v2_fixture import BatchTransport, ModelBrokerV2Fixture, completed, text_event, tool_event

from .hermes_guidance import untrusted_wrapped
from .model_broker import (
    READ_SEARCH_TOOLS,
    SHELL_NOOP_FINAL_NOTICE,
    fruitless_rounds,
    repeated_call_rounds,
    repeated_work_rounds,
    shell_noop_rounds,
    tool_result_failure,
)


def _wrap_call(round_number, call_id, name, arguments):
    return {'round': round_number, 'origin': 'host-observed', 'record': {
        'type': 'tool_call', 'id': call_id, 'name': name, 'arguments': arguments}}


def _wrap_result(round_number, call_id, name, content, origin='guest-declared'):
    return {'round': round_number, 'origin': origin, 'record': {
        'type': 'tool_result', 'tool_call_id': call_id, 'name': name, 'content': content}}


class FruitlessAndRepeatGuardrailTests(TestCase):
    def test_read_search_tools_skip_raw_text_failure_regexes_unless_explicit_failure(self):
        raw_log = 'stderr: Permission denied\nNo such file or directory\nConnection refused'
        for tool in sorted(READ_SEARCH_TOOLS):
            with self.subTest(tool=tool):
                self.assertIsNone(tool_result_failure(raw_log, name=tool))
                self.assertIsNone(tool_result_failure(json.dumps({'success': True, 'content': raw_log}), name=tool))
                self.assertEqual(
                    tool_result_failure(json.dumps({'success': False, 'error': 'Permission denied'}), name=tool),
                    'tool',
                )
                self.assertEqual(
                    tool_result_failure(json.dumps({'error': 'Connection refused'}), name=tool),
                    'network',
                )
                self.assertEqual(
                    tool_result_failure(json.dumps({'exit_code': 2, 'output': 'No such file or directory'}), name=tool),
                    'tool',
                )
        # Non-read/search tools still match raw-text errors.
        self.assertEqual(tool_result_failure(raw_log, name='terminal'), 'network')
        self.assertEqual(tool_result_failure('Permission denied', name='terminal'), 'tool')
        # fruitless_rounds passes tool name through.
        records = [_wrap_result(r, f'c{r}', 'read_file', raw_log) for r in range(1, 6)]
        self.assertEqual(fruitless_rounds(records), (0, None))
        failed_reads = [
            _wrap_result(r, f'c{r}', 'read_file', json.dumps({'success': False, 'error': 'Permission denied'}))
            for r in range(1, 5)
        ]
        self.assertEqual(fruitless_rounds(failed_reads), (4, 'tool'))

    def test_repeated_work_exempts_cleared_and_condensed_results(self):
        same_args = {'path': '/run/workspace/home/report.txt'}
        big_output = 'line of output\n' * 30
        # Cleared via explicit cleared_call_ids (as tracked on the broker).
        records = [
            _wrap_call(1, 'c1', 'read_file', same_args),
            _wrap_result(1, 'c1', 'read_file', big_output),
            _wrap_call(2, 'c2', 'read_file', {'path': '/run/workspace/home/other.txt'}),
            _wrap_result(2, 'c2', 'read_file', 'other'),
            _wrap_call(3, 'c3', 'read_file', same_args),
            _wrap_result(3, 'c3', 'read_file', big_output),
        ]
        self.assertEqual(repeated_work_rounds(records), 1)
        self.assertEqual(repeated_work_rounds(records, cleared_call_ids={'c1'}), 0)
        # Re-calling again while c3 is still visible IS counted as repeated work.
        records_again = records + [
            _wrap_call(4, 'c4', 'read_file', same_args),
            _wrap_result(4, 'c4', 'read_file', big_output),
        ]
        self.assertEqual(repeated_work_rounds(records_again, cleared_call_ids={'c1'}), 1)
        # Cleared placeholder directly inside transcript content is also exempt.
        cleared_placeholder = (
            '[Old tool output cleared to save context space: read_file, 500 characters. '
            'Call the tool again if you need it.]'
        )
        condensed_wrapped = untrusted_wrapped(
            'web_search',
            '[Old web_search result condensed to save context space; the full text is gone.]\n'
            '- title | https://example.com',
        )
        for placeholder in (cleared_placeholder, condensed_wrapped):
            with self.subTest(placeholder=placeholder[:30]):
                r = [
                    _wrap_call(1, 'p1', 'web_search', {'query': 'x'}),
                    _wrap_result(1, 'p1', 'web_search', placeholder),
                    _wrap_call(2, 'p2', 'web_search', {'query': 'x'}),
                    _wrap_result(2, 'p2', 'web_search', placeholder),
                ]
                self.assertEqual(repeated_work_rounds(r), 0)

    def test_canonical_signature_and_shell_true_noop_sentinel(self):
        # Nested dict key order + JSON-string args + parallel call order all match.
        records = [
            _wrap_call(1, 'a1', 'tool_a', {'outer': {'b': 2, 'a': 1}}),
            _wrap_call(1, 'b1', 'tool_b', json.dumps({'y': 9, 'x': 8})),
            _wrap_call(2, 'b2', 'tool_b', {'x': 8, 'y': 9}),
            _wrap_call(2, 'a2', 'tool_a', {'outer': {'a': 1, 'b': 2}}),
        ]
        self.assertEqual(repeated_call_rounds(records), 2)
        # Bare shell `true` variants collapse to one sentinel.
        noop_records = [
            _wrap_call(1, 't1', 'terminal', {'command': 'true'}),
            _wrap_call(2, 't2', 'terminal', {'command': '  TRUE  '}),
            _wrap_call(3, 't3', 'terminal.run', {'cmd': 'true'}),
            _wrap_call(4, 't4', 'terminal', json.dumps({'command': 'true\n'})),
        ]
        self.assertEqual(repeated_call_rounds(noop_records), 4)
        self.assertEqual(shell_noop_rounds(noop_records), 4)
        # Non-noop shell commands break the streak.
        mixed = noop_records + [_wrap_call(5, 't5', 'terminal', {'command': 'true && echo hi'})]
        self.assertEqual(shell_noop_rounds(mixed), 0)
        self.assertEqual(shell_noop_rounds([_wrap_call(1, 'e1', 'terminal', {'command': 'echo true'})]), 0)


class ShellNoopIntegrationTests(ModelBrokerV2Fixture):
    async def test_four_shell_true_noop_rounds_force_final_round(self):
        tools = [self.declaration('terminal')]
        call_ids = [str(uuid4()) for _ in range(4)]
        transport = BatchTransport([
            *(completed(tool_event(cid, 'terminal', {'command': cmd}))
              for cid, cmd in zip(call_ids, ('true', ' true ', 'TRUE', 'true'))),
            completed(text_event('Stopped after no-ops.')),
        ])
        broker = self.broker(transport)
        for round_number in range(1, 5):
            segment = [] if round_number == 1 else [{
                'role': 'tool', 'tool_call_id': call_ids[round_number - 2],
                'name': 'terminal', 'content': f'tick-{round_number}',  # distinct output so repeated_work misses it
            }]
            res = await broker.respond_v2('trusted', self.request(round_number, tools=tools, segment=segment))
            self.assertEqual(res['outcome'], 'tool_results_required')
        final = await broker.respond_v2('trusted', self.request(5, tools=tools, segment=[{
            'role': 'tool', 'tool_call_id': call_ids[3], 'name': 'terminal', 'content': 'tick-5',
        }]))
        self.assertEqual(final['outcome'], 'completed')
        self.assertFalse(transport.calls[4][0]['allow_tools'])
        self.assertIn(SHELL_NOOP_FINAL_NOTICE.format(count=4), transport.calls[4][0]['context']['messages'][-1]['content'])
        self.assertEqual(broker.repeat_stop, {'round': 5, 'rounds': 4, 'tool': 'terminal', 'reason': 'shell_noop'})
