"""Unit tests for oversized result_file spill parity in batched concurrent host reads."""
import json
from unittest import TestCase
from uuid import uuid4

from .model_broker_parts.tool_execution import ToolExecutionMixin
from testing.model_broker_v2_fixture import BatchTransport, ModelBrokerV2Fixture, completed, tool_event


class BatchedHostReadSpillTests(ModelBrokerV2Fixture):
    async def test_execute_prepared_tool_call_spills_oversized_result_when_whole_provided(self):
        big_payload = 'row,' + ('data-item-' * 4_500)  # > 32 KiB
        _obs, tools = self.host_tools(execute=lambda *_a: big_payload, name='connector.sample.read')
        tools['connector.sample.read']['execution'] = 'guest-called'
        tools['connector.sample.read']['concurrent_read'] = True
        tools['connector.sample.read']['programmatic_read'] = True
        decl = tools['connector.sample.read']['declaration']
        call_id = str(uuid4())
        transport = BatchTransport([
            completed(tool_event(call_id, 'connector.sample.read', {})),
        ])
        broker = self.broker(transport, host_tools=tools)
        req = self.request(tools=[decl])
        term = await broker.respond_v2('trusted', req, deliver=self.deliver)
        self.assertEqual(term['outcome'], 'tool_results_required')
        frame = {'operation': 'tool.call', 'schema': 1, 'request': req['request'], 'round': 1,
                 'call_id': call_id, 'name': 'connector.sample.read', 'arguments': {}}
        prepared = broker.prepare_tool_call('trusted', frame)

        # Without whole: retains refusal fallback.
        discarded = broker.execute_prepared_tool_call(prepared)
        self.assertNotIn('result_file', discarded)
        self.assertIn('larger than', discarded['content'])

        # With whole: spills via oversized_result_file() and returns preview + result_file.
        whole = {}
        spilled = broker.execute_prepared_tool_call(prepared, whole=whole)
        self.assertIn('result_file', whole)
        self.assertEqual(spilled['result_file'], whole['result_file'])
        self.assertEqual(whole['result_file']['data'], big_payload.encode('utf-8'))
        preview = json.loads(spilled['content'])
        self.assertTrue(preview['truncated'])
        self.assertTrue(preview['untrusted'])
        self.assertTrue(preview['preview'].startswith('row,data-item-'))
        # Committing forwards result_file to staged/finish_tool_call.
        event = broker.commit_prepared_tool_call('trusted', frame, prepared, spilled)
        self.assertEqual(event['type'], 'tool_result')
        self.assertTrue(json.loads(event['result']['content'])['truncated'])


class BatchedHostReadSpillUnitTests(TestCase):
    """Non-PostgreSQL unit checks for batched host-read result_file spill parity."""

    def test_execute_prepared_tool_call_spill_parity(self):
        class DummyExec(ToolExecutionMixin):
            pass

        ex = DummyExec()
        big_payload = 'row,' + ('data-item-' * 4_500)
        prepared = {
            'entry': {'execute': lambda *_a: big_payload},
            'effect_grant': {},
            'request': 'req-123',
            'round': 1,
            'call': {'id': 'call-abc', 'name': 'connector.sample.read'},
            'coerced_call': {'name': 'connector.sample.read', 'arguments': {}},
        }
        discarded = ex.execute_prepared_tool_call(prepared)
        self.assertNotIn('result_file', discarded)
        self.assertIn('larger than', discarded['content'])

        whole = {}
        spilled = ex.execute_prepared_tool_call(prepared, whole=whole)
        self.assertIn('result_file', whole)
        self.assertEqual(spilled['result_file'], whole['result_file'])
        self.assertEqual(whole['result_file']['data'], big_payload.encode('utf-8'))
        preview = json.loads(spilled['content'])
        self.assertTrue(preview['truncated'])
        self.assertTrue(preview['untrusted'])
        self.assertTrue(preview['preview'].startswith('row,data-item-'))
