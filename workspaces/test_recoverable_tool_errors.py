"""Unit and integration tests for recoverable clarify/host arg errors and malformed JSON parse echoes."""
import json
from unittest import TestCase
from uuid import uuid4

from guest.hermes.protocol import LOCAL_TOOL_DECLARATIONS
from testing.model_broker_v2_fixture import BatchTransport, ModelBrokerV2Fixture, completed, tool_event

from .connector_tools import ConnectorArgumentsDenied
from .errors import ProviderDenied
from .model_broker import (
    CLARIFY_ALONE_REFUSAL,
    MALFORMED_CALL_REFUSAL,
    MALFORMED_ECHO_BYTES,
    ModelBroker,
    malformed_call_refusal,
)
from .remote_llama import SSEDecoder


def _clarify_decl():
    return next(item for item in LOCAL_TOOL_DECLARATIONS if item['function']['name'] == 'clarify')


def _sse(*payloads):
    return b''.join(
        (b'data: [DONE]\n\n' if p == '[DONE]' else f'data: {json.dumps(p)}\n\n'.encode('utf-8'))
        for p in payloads
    )


def _chunk(delta=None, finish=None, usage=None):
    data = {'choices': [{'index': 0, 'delta': delta or {}, 'finish_reason': finish}]}
    if usage is not None:
        data['usage'] = usage
    return data


class MalformedCallEchoTests(TestCase):
    def test_malformed_call_refusal_echoes_error_and_utf8_safe_prefix(self):
        self.assertEqual(malformed_call_refusal(), MALFORMED_CALL_REFUSAL)
        bad_json = '{\n  "query": "abc"\n  "limit": 5\n}'
        msg = malformed_call_refusal(bad_json)
        self.assertTrue(msg.startswith(MALFORMED_CALL_REFUSAL))
        self.assertIn('line 3', msg)
        self.assertIn('column 3', msg)
        self.assertIn('"query": "abc"', msg)
        # Non-object JSON reports type mismatch.
        arr_msg = malformed_call_refusal('[1, 2, 3]')
        self.assertIn('expected a JSON object, got list', arr_msg)
        # Multibyte truncation stays valid UTF-8 and <= 2 KiB echo.
        huge = 'a' + 'é' * 1500
        truncated = malformed_call_refusal(huge)
        self.assertIn('[truncated at 2 KiB]', truncated)
        self.assertNotIn('\ufffd', truncated)
        echo_part = truncated.split('Raw arguments [truncated at 2 KiB]:\n', 1)[1]
        self.assertLessEqual(len(echo_part.encode('utf-8')), MALFORMED_ECHO_BYTES)

    def test_sse_decoder_attaches_raw_arguments_and_parse_error(self):
        decoder = SSEDecoder('scope', {'connector.mail.search'})
        events = decoder.feed(_sse(
            _chunk({'tool_calls': [{'index': 0, 'function': {
                'name': 'connector.mail.search', 'arguments': '{"q": bad}'}}]}),
            _chunk(finish='tool_calls'),
            _chunk(usage={'prompt_tokens': 1, 'completion_tokens': 1}),
            '[DONE]',
        ))
        decoder.finish()
        item = events[0]['item']
        self.assertTrue(item['malformed'])
        self.assertEqual(item['raw_arguments'], '{"q": bad}')
        self.assertIn('line 1, column 7', item['parse_error'])


class HostToolRecoveryAllowlistTests(TestCase):
    def _declaration(self, name):
        return {
            'type': 'function',
            'function': {
                'name': name,
                'description': f'Test tool {name}.',
                'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False},
            },
        }

    def test_recover_invalid_arguments_accepts_any_connector_programmatic_read(self):
        class CustomConnectorReader:
            def execute(self, grant, request, call):
                raise ConnectorArgumentsDenied('bad arg')

        reader = CustomConnectorReader()
        good = {'connector.custom.read': {
            'declaration': self._declaration('connector.custom.read'),
            'execute': reader.execute,
            'action_class': 'connector',
            'execution': 'guest-called',
            'programmatic_read': True,
            'recover_invalid_arguments': True,
        }}
        checked = ModelBroker._host_tools_checked(good)
        self.assertTrue(checked['connector.custom.read']['recover_invalid_arguments'])
        # Non-connector, in-round, or non-programmatic_read remain refused.
        for bad_override in (
            {'action_class': 'computer-use'},
            {'execution': 'in-round'},
            {'programmatic_read': False},
        ):
            with self.subTest(override=bad_override), self.assertRaisesRegex(ProviderDenied, 'Invalid host tool table'):
                ModelBroker._host_tools_checked({'connector.custom.read': {
                    **good['connector.custom.read'], **bad_override,
                }})


class ClarifyCoemissionIntegrationTests(ModelBrokerV2Fixture):
    async def test_clarify_coemitted_in_either_order_returns_routing_refusal(self):
        # read_file then clarify
        transport = BatchTransport([completed(
            tool_event(str(uuid4()), 'read_file', {'path': '/run/workspace/home/a'}, sequence=0),
            tool_event(str(uuid4()), 'clarify', {'questions': [{'question': 'Continue?'}]}, sequence=1),
        )])
        res = await self.broker(transport).respond_v2(
            None, self.request(tools=[_clarify_decl(), self.declaration('read_file')]), deliver=self.deliver)
        self.assertEqual(res['outcome'], 'tool_results_required')
        self.assertEqual(self.chunks, [])
        clarify_results = [item['record']['content'] for item in self.records
                           if item['record']['type'] == 'tool_result' and item['record']['name'] == 'clarify']
        self.assertEqual(clarify_results, [CLARIFY_ALONE_REFUSAL])

        # Two clarify calls together refuse both without rendering a card.
        self.setUp()
        transport2 = BatchTransport([completed(
            tool_event(str(uuid4()), 'clarify', {'questions': [{'question': 'One?'}]}, sequence=0),
            tool_event(str(uuid4()), 'clarify', {'questions': [{'question': 'Two?'}]}, sequence=1),
        )])
        res2 = await self.broker(transport2).respond_v2(
            None, self.request(tools=[_clarify_decl()]), deliver=self.deliver)
        self.assertEqual(res2['outcome'], 'tool_results_required')
        self.assertEqual(self.chunks, [])
        clarify_results2 = [item['record']['content'] for item in self.records
                            if item['record']['type'] == 'tool_result' and item['record']['name'] == 'clarify']
        self.assertEqual(clarify_results2, [CLARIFY_ALONE_REFUSAL, CLARIFY_ALONE_REFUSAL])
