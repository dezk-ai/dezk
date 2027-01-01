"""The pinned remote llama-server transport: closed profile, SSE decoding, preflight pins."""
import json
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch
from uuid import uuid4

from .firecracker import ProviderDenied
from .model_protocol import MAX_RUN_SECONDS
from .remote_llama import (RemoteLlamaProfileV2, RemoteLlamaTransport, SSEDecoder,
                           _validate_transport_payload, remote_llama_configuration)

TOOL = {'type': 'function', 'function': {'name': 'connector.mail.search', 'parameters': {
    'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query'],
    'additionalProperties': False}}}
CONFIG = {'base_url': 'http://llama.test:8090', 'api_key': 'k' * 54,
          'model_path': '/models/Qwen3.8-Flash-Next-UD-IQ4_XS-00001-of-00003.gguf',
          'build': 'b10798-d6b1d279f', 'context_tokens': 262144, 'ca': '/etc/ssl/certs/ca-certificates.crt'}


def sse(*frames):
    return ''.join(f'data: {json.dumps(frame)}\n\n' for frame in frames).encode() + b'data: [DONE]\n\n'


def chunk(delta=None, finish=None, usage=None):
    value = {'id': 'x', 'object': 'chat.completion.chunk', 'model': 'm',
             'choices': [] if delta is None and finish is None else [{'index': 0, 'delta': delta or {}, 'finish_reason': finish}]}
    if usage is not None:
        value['usage'] = usage
    return value


class RemoteProfileTests(TestCase):

    def test_a_result_answered_between_a_rounds_calls_follows_all_of_them(self):
        """Iteration 514: a guest call, a host call answered in the round, then a
        guest call made two assistant messages around the host result, and the
        provider refused the request (HTTP 400, messages)."""
        first, host, last = (str(uuid4()) for _ in range(3))

        def call(call_id):
            return {'role': 'assistant', 'tool_calls': [{'id': call_id, 'type': 'function', 'function': {
                'name': 'connector.mail.search', 'arguments': {'query': call_id}}}]}

        def result(call_id):
            return {'role': 'tool', 'tool_call_id': call_id, 'name': 'connector.mail.search', 'content': call_id}
        context = {'instructions': 'Answer briefly.', 'messages': [
            {'role': 'user', 'content': 'q'}, call(first), call(host), result(host), call(last),
            result(first), result(last)], 'tools': [TOOL]}
        payload, _bound, _reserve = RemoteLlamaProfileV2().request(context)
        shape = [(m['role'], [c['id'] for c in m.get('tool_calls') or []] or m.get('tool_call_id'))
                 for m in payload['messages'][1:]]
        self.assertEqual(shape, [('user', None), ('assistant', [first, host, last]),
                                 ('tool', host), ('tool', first), ('tool', last)])
        # A new round after every result still opens its own assistant message.
        context['messages'] += [call(str(uuid4())), result(context['messages'][-1]['tool_call_id'])]
        context['messages'][-1] = result(context['messages'][-2]['tool_calls'][0]['id'])
        payload, _bound, _reserve = RemoteLlamaProfileV2().request(context)
        self.assertEqual([m['role'] for m in payload['messages'][-2:]], ['assistant', 'tool'])
        self.assertEqual(len([m for m in payload['messages'] if m.get('tool_calls')]), 2)


    def test_open_transcripts_and_undeclared_calls_are_refused(self):
        call_id = str(uuid4())
        base = {'instructions': 'x', 'tools': [TOOL]}
        for messages in (
            [{'role': 'user', 'content': 'q'}, {'role': 'assistant', 'tool_calls': [{'id': call_id, 'type': 'function',
                'function': {'name': 'connector.mail.search', 'arguments': {}}}]}],
            [{'role': 'user', 'content': 'q'}, {'role': 'assistant', 'tool_calls': [{'id': call_id, 'type': 'function',
                'function': {'name': 'other.tool', 'arguments': {}}}]},
             {'role': 'tool', 'tool_call_id': call_id, 'name': 'other.tool', 'content': '{}'}],
            [{'role': 'user', 'content': 'q'}, {'role': 'assistant', 'content': 'a'}],
        ):
            with self.subTest(messages=messages[-1]['role']), self.assertRaises(ProviderDenied):
                RemoteLlamaProfileV2().request({**base, 'messages': messages})

    def test_configuration_is_closed_and_pinned(self):
        self.assertEqual(remote_llama_configuration(CONFIG), CONFIG)
        for change in ({'context_tokens': 65536}, {'base_url': 'http://x/'}, {'api_key': ''}, {'extra': 1}):
            with self.subTest(change=list(change)), self.assertRaises(ProviderDenied):
                remote_llama_configuration({**CONFIG, **change})


class SSEDecoderTests(TestCase):
    def test_text_fragmented_tool_calls_and_usage_become_closed_events(self):
        decoder = SSEDecoder('scope', {'connector.mail.search'}, text_batch_seconds=0)
        raw = sse(
            chunk({'role': 'assistant', 'content': 'Let me '}), chunk({'content': 'look.'}),
            chunk({'tool_calls': [{'index': 0, 'id': 'call_abc', 'type': 'function',
                                   'function': {'name': 'connector.mail.search', 'arguments': '{"que'}}]}),
            chunk({'tool_calls': [{'index': 0, 'function': {'arguments': 'ry":"all"}'}}]}),
            chunk(finish='tool_calls'),
            chunk(usage={'prompt_tokens': 15, 'completion_tokens': 9, 'total_tokens': 24}),
        )
        events = decoder.feed(raw[:37]) + decoder.feed(raw[37:])
        decoder.finish()
        kinds = [event['type'] for event in events]
        self.assertEqual(kinds, ['response.output_text.delta', 'response.output_text.delta',
                                 'response.output_item.done', 'response.completed'])
        self.assertEqual([event['sequence_number'] for event in events], [0, 1, 2, 3])
        call = events[2]['item']
        self.assertEqual((call['name'], call['arguments']), ('connector.mail.search', {'query': 'all'}))
        self.assertNotIn('call_abc', json.dumps(call))
        self.assertEqual(events[3]['response']['usage'], {'input_tokens': 15, 'output_tokens': 9})
        again = SSEDecoder('scope', {'connector.mail.search'}, text_batch_seconds=0)
        self.assertEqual(again.feed(raw)[2]['item']['call_id'], call['call_id'])
        # A server that sends no [DONE], such as bedrock-mantle: the same events once the stream closes.
        unmarked = SSEDecoder('scope', {'connector.mail.search'}, text_batch_seconds=0)
        self.assertEqual(unmarked.feed(raw.removesuffix(b'data: [DONE]\n\n')) + unmarked.finish(), events)
        self.assertEqual(unmarked.finish(), [])
        # With the batch window, text arriving faster than the window is one delta
        # released before the call, and the transcript's content is unchanged.
        batched = SSEDecoder('scope', {'connector.mail.search'})
        events = batched.feed(raw)
        self.assertEqual([e['type'] for e in events], ['response.output_text.delta', 'response.output_item.done', 'response.completed'])
        self.assertEqual(events[0]['delta'], 'Let me look.')
        # DeepSeek V3.2 on Amazon Bedrock ends the text before each call with the tag of its own tool syntax.
        call = chunk({'tool_calls': [{'index': 0, 'function': {'name': 'connector.mail.search', 'arguments': '{}'}}]})
        for seconds in (0, 60):
            for calls, text in (([call], 'If a < b, look.'), ([], 'If a < b, look.\n\n<\uff5cDSML\uff5cfunction_calls')):
                with self.subTest(seconds=seconds, calls=len(calls)):
                    marked = SSEDecoder('scope', {'connector.mail.search'}, text_batch_seconds=seconds).feed(sse(
                        *(chunk({'content': part}) for part in ('If a <', ' b, look.', '\n\n<\uff5cDSML', '\uff5cfunction_calls')),
                        *calls, chunk(finish='stop'), chunk(usage={'prompt_tokens': 15, 'completion_tokens': 9})))
                    self.assertEqual(''.join(e.get('delta', '') for e in marked), text)
        for details, expected in (
            ({'cached_tokens': 3}, {'read': 3, 'write': 0}),
            ({'cached_tokens': 3, 'cache_write_tokens': 4}, {'read': 3, 'write': 4}),
            ({'cached_tokens': 0, 'cache_write_tokens': 5}, {'read': 0, 'write': 5}),
            ({'cached_tokens': 10, 'cache_write_tokens': 5}, {'read': 10, 'write': 5}),
            ({'cached_tokens': 10, 'cache_write_tokens': 6}, None),
            ({'cached_tokens': 3, 'cache_write_tokens': None}, None),
            ({'cached_tokens': 3, 'cache_write_tokens': -1}, None),
            ({'cached_tokens': 3, 'cache_write_tokens': True}, None),
        ):
            with self.subTest(details=details):
                cache_events = SSEDecoder('scope', set()).feed(sse(
                    chunk({'content': 'ok'}), chunk(finish='stop'),
                    chunk(usage={'prompt_tokens': 15, 'completion_tokens': 1, 'prompt_tokens_details': details}),
                ))
                self.assertEqual(cache_events[-1]['response'].get('cache'), expected)


    def test_undeclared_names_and_missing_usage_are_refused(self):
        cases = {
            'undeclared': sse(chunk({'tool_calls': [{'index': 0, 'function': {'name': 'other', 'arguments': '{}'}}]}),
                              chunk(finish='tool_calls'), chunk(usage={'prompt_tokens': 1, 'completion_tokens': 1})),
            'no usage': sse(chunk({'content': 'hi'}), chunk(finish='stop')),
            'error': b'data: {"error": {"message": "nope"}}\n\n',
            'no terminal': sse(chunk({'content': 'hi'})),
        }
        # Without [DONE], a stream cut off before its finish reason, its usage or the end of a frame is not complete.
        whole = sse(chunk({'content': 'hi'}), chunk(finish='stop'), chunk(usage={'prompt_tokens': 1, 'completion_tokens': 1}))
        frames = whole.split(b'\n\n')
        cases.update({f'cut after {count}': b'\n\n'.join(frames[:count]) + b'\n\n' for count in (1, 2)},
                     **{'cut in a frame': b'\n\n'.join(frames[:2]) + b'\n\n' + frames[2][:20]})
        for name, raw in cases.items():
            with self.subTest(name=name), self.assertRaises(ProviderDenied):
                decoder = SSEDecoder('scope', {'connector.mail.search'})
                decoder.feed(raw)
                decoder.finish()

    def test_an_undeclared_call_is_the_tool_call_that_carries_it_when_offered(self):
        declared = {'connector.mail.search', 'tool_call'}
        usage = chunk(usage={'prompt_tokens': 1, 'completion_tokens': 1})
        decoder = SSEDecoder('scope', declared, text_batch_seconds=0)
        events = decoder.feed(sse(
            chunk({'tool_calls': [{'index': 0, 'function': {'name': 'connector.gitlab',
                                                            'arguments': '{"operation": "list"}'}}]}),
            chunk(finish='tool_calls'), usage))
        decoder.finish()
        call = events[0]['item']
        self.assertEqual((call['name'], call['arguments']),
                         ('tool_call', {'name': 'connector.gitlab', 'arguments': {'operation': 'list'}}))
        # A declared name is unchanged, and a call cut off at the output limit
        # runs nothing under either name.
        cut = SSEDecoder('scope', declared).feed(sse(
            chunk({'tool_calls': [{'index': 0, 'function': {'name': 'connector.gitlab', 'arguments': '{'}}]}),
            chunk(finish='length'), usage))
        self.assertEqual((cut[0]['item']['name'], cut[0]['item']['arguments'], cut[0]['item']['truncated']),
                         ('tool_call', {}, True))
        with self.assertRaises(ProviderDenied):
            SSEDecoder('scope', declared).feed(sse(
                chunk({'tool_calls': [{'index': 0, 'function': {'name': 'bad name!', 'arguments': '{}'}}]}),
                chunk(finish='tool_calls'), usage))
        # Arguments that are not one JSON object run nothing (iteration 577).
        for arguments in ('[]', '{'):
            with self.subTest(arguments=arguments):
                item = SSEDecoder('scope', declared).feed(sse(
                    chunk({'tool_calls': [{'index': 0, 'function': {'name': 'connector.gitlab', 'arguments': arguments}}]}),
                    chunk(finish='tool_calls'), usage))[0]['item']
                self.assertEqual((item['name'], item['arguments'], item['malformed']), ('tool_call', {}, True))


    def test_a_call_over_the_argument_bound_is_marked_oversized_and_its_text_dropped(self):
        from workspaces.model_protocol import MAX_ARGUMENT_BYTES
        decoder = SSEDecoder('scope', {'connector.mail.search'})
        half = 'x' * (MAX_ARGUMENT_BYTES // 2 + 1)
        events = decoder.feed(sse(
            chunk({'tool_calls': [{'index': 0, 'function': {'name': 'connector.mail.search', 'arguments': '{"q": "' + half}}]}),
            chunk({'tool_calls': [{'index': 0, 'function': {'arguments': half}}]}),
            chunk({'tool_calls': [{'index': 0, 'function': {'arguments': half + '"}'}}]}),
            chunk({'tool_calls': [{'index': 1, 'function': {'name': 'connector.mail.search', 'arguments': '{"q": "a"}'}}]}),
            chunk(finish='tool_calls'), chunk(usage={'prompt_tokens': 3, 'completion_tokens': 9000})))
        decoder.finish()
        calls = [event['item'] for event in events if event['type'] == 'response.output_item.done']
        self.assertEqual((calls[0]['arguments'], calls[0]['oversized']), ({}, True))
        self.assertNotIn('truncated', calls[0])
        self.assertEqual(calls[1]['arguments'], {'q': 'a'})
        self.assertNotIn('oversized', calls[1])
        self.assertEqual(decoder.calls[0]['arguments'], '')
        self.assertEqual(events[-1]['type'], 'response.completed')

        with self.subTest('malformed_call_refusal_echoes_error_and_json_types'):
            from workspaces.model_broker import MALFORMED_CALL_REFUSAL, MALFORMED_ECHO_BYTES, malformed_call_refusal
            self.assertEqual(malformed_call_refusal(), MALFORMED_CALL_REFUSAL)
            msg = malformed_call_refusal('{\n  "query": "abc"\n  "limit": 5\n}')
            self.assertTrue(msg.startswith(MALFORMED_CALL_REFUSAL))
            for needle in ('line 3', 'column 3', '"query": "abc"'):
                self.assertIn(needle, msg)
            for raw, name in (('[1,2]', 'array'), ('null', 'null'), ('"s"', 'string'), ('42', 'number'), ('true', 'boolean')):
                self.assertIn(f'expected a JSON object, got {name}', malformed_call_refusal(raw))
            truncated = malformed_call_refusal('a' + 'é' * 1500)
            self.assertIn('[truncated at 2 KiB]', truncated)
            self.assertNotIn('\ufffd', truncated)
            self.assertLessEqual(len(truncated.split('Raw arguments [truncated at 2 KiB]:\n', 1)[1].encode('utf-8')), MALFORMED_ECHO_BYTES)

        with self.subTest('sse_decoder_to_malformed_call_refusal_preserves_truncation_and_json_type'):
            from workspaces.model_broker import MALFORMED_ECHO_BYTES, malformed_call_refusal

            def decode_args(raw):
                dec = SSEDecoder('scope', {'connector.mail.search'})
                ev = dec.feed(sse(
                    chunk({'tool_calls': [{'index': 0, 'function': {'name': 'connector.mail.search', 'arguments': raw}}]}),
                    chunk(finish='tool_calls'), chunk(usage={'prompt_tokens': 1, 'completion_tokens': 1})))
                dec.finish()
                return ev[0]['item']

            item = decode_args('{"q": bad}')
            self.assertTrue(item['malformed'])
            self.assertEqual(item['raw_arguments'], '{"q": bad}')
            self.assertIn('line 1, column 7', item['parse_error'])
            self.assertFalse(item.get('raw_arguments_truncated', False))
            item_long = decode_args('{"q": "' + 'é' * 1500)
            self.assertTrue(item_long['raw_arguments_truncated'])
            self.assertLessEqual(len(item_long['raw_arguments'].encode('utf-8')), MALFORMED_ECHO_BYTES)
            refusal_long = malformed_call_refusal(
                item_long.get('raw_arguments'), item_long.get('parse_error'),
                truncated=item_long.get('raw_arguments_truncated', False))
            self.assertIn('[truncated at 2 KiB]', refusal_long)
            self.assertNotIn('\ufffd', refusal_long)
            self.assertEqual(decode_args('null')['parse_error'], 'expected a JSON object, got null')

        with self.subTest('recover_invalid_arguments_keeps_explicit_executor_allowlist'):
            from workspaces.attached_skill_tools import AttachedSkillToolExecutor
            from workspaces.chat_attachments import AttachmentToolExecutor
            from workspaces.model_broker import ModelBroker
            entry = {
                'declaration': {'type': 'function', 'function': {
                    'name': 'connector.custom.read', 'description': 'Test.',
                    'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False}}},
                'action_class': 'connector', 'execution': 'guest-called',
                'programmatic_read': True, 'recover_invalid_arguments': True}
            with self.assertRaisesRegex(ProviderDenied, 'Invalid host tool table'):
                ModelBroker._host_tools_checked({'connector.custom.read': {**entry, 'execute': lambda *_: None}})
            for cls in (AttachedSkillToolExecutor, AttachmentToolExecutor):
                checked = ModelBroker._host_tools_checked({'connector.custom.read': {**entry, 'execute': object.__new__(cls).execute}})
                self.assertTrue(checked['connector.custom.read']['recover_invalid_arguments'])


    def test_calls_past_the_per_response_bound_are_dropped_unrun(self):
        """Iteration 522: a ninth parallel call ended the turn."""
        from workspaces.model_protocol import MAX_TOOL_CALLS
        decoder = SSEDecoder('scope', {'connector.mail.search'})
        fragments = [chunk({'tool_calls': [{'index': i, 'function': {
            'name': 'connector.mail.search', 'arguments': '{"q": "%d"}' % i}}]}) for i in range(MAX_TOOL_CALLS + 3)]
        events = decoder.feed(sse(*fragments, chunk(finish='tool_calls'),
                                  chunk(usage={'prompt_tokens': 3, 'completion_tokens': 90})))
        decoder.finish()
        calls = [event['item'] for event in events if event['type'] == 'response.output_item.done']
        self.assertEqual([call['arguments'] for call in calls], [{'q': str(i)} for i in range(MAX_TOOL_CALLS)])
        self.assertEqual(events[-1]['type'], 'response.completed')

    def test_length_without_calls_is_incomplete_not_refused(self):
        decoder = SSEDecoder('scope', set())
        events = decoder.feed(sse(chunk({'content': 'long'}), chunk(finish='length'),
                                  chunk(usage={'prompt_tokens': 3, 'completion_tokens': 1024})))
        decoder.finish()
        self.assertEqual(events[-1]['type'], 'response.incomplete')
        self.assertEqual(events[-1]['response']['incomplete_details'], {'reason': 'max_output_tokens'})


class RemoteTransportTests(IsolatedAsyncioTestCase):
    def session_for(self, body, *, props=None, models=None, status=200, headers=None):
        config = CONFIG
        props = props if props is not None else {'build_info': config['build'], 'model_path': config['model_path'],
                                                 'default_generation_settings': {'n_ctx': 262144}}
        models = models if models is not None else {'data': [{'id': config['model_path']}]}
        seen = []

        class Response:
            def __init__(self, payload, content_type='application/json', code=200, hdrs=None):
                self.payload, self.content_type, self.status, self.headers = payload, content_type, code, hdrs or {}
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            content_length = None
            async def read(self, count=-1):
                return self.payload
            async def iter_chunked(self, count):
                for start in range(0, len(self.payload), 40):
                    yield self.payload[start:start + 40]
            @property
            def content(self):
                return self

        class Session:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            def get(self, url, **kwargs):
                seen.append(('GET', url, kwargs.get('headers', {}).get('Authorization', '')[:9]))
                return Response(json.dumps(props if url.endswith('/props') else models).encode())
            def post(self, url, **kwargs):
                seen.append(('POST', url, kwargs['json']['model'], kwargs.get('headers', {}).get('Authorization', '')[:9]))
                return Response(body, 'text/event-stream', status, headers)
        return Session(), seen

    async def test_events_pin_the_server_send_the_key_only_in_headers_and_decode(self):
        payload, _, _ = RemoteLlamaProfileV2().request({'instructions': 'x', 'messages': [{'role': 'user', 'content': 'hi'}], 'tools': []})
        body = sse(chunk({'content': 'ok'}), chunk(finish='stop'), chunk(usage={'prompt_tokens': 5, 'completion_tokens': 1}))
        session, seen = self.session_for(body)
        transport = RemoteLlamaTransport(CONFIG)
        with patch('workspaces.remote_llama.aiohttp.ClientSession', return_value=session) as opened:
            events = [event async for event in transport.events(payload, None)]
            self.assertTrue(await transport.settle(timeout=5))
        self.assertGreater(opened.call_args.kwargs['timeout'].total, MAX_RUN_SECONDS)
        self.assertEqual([e['type'] for e in events], ['response.output_text.delta', 'response.completed'])
        self.assertEqual(seen[0][:2], ('GET', CONFIG['base_url'] + '/props'))
        self.assertEqual(seen[2], ('POST', CONFIG['base_url'] + '/v1/chat/completions', CONFIG['model_path'], 'Bearer kk'))
        self.assertNotIn(CONFIG['api_key'], json.dumps(events))
        with self.assertRaises(ProviderDenied):
            await anext(transport.events(payload, 'a credential'))
        with self.assertRaises(ProviderDenied):
            await anext(transport.events({**payload, 'temperature': 0}, None))
        # The pin names its exact file; an alias never stands in for it.
        session, _ = self.session_for(body, props={'build_info': CONFIG['build'], 'model_path': '/x.gguf',
                                                   'model_alias': CONFIG['model_path'],
                                                   'default_generation_settings': {'n_ctx': 262144}})
        with patch('workspaces.remote_llama.aiohttp.ClientSession', return_value=session):
            with self.assertRaises(ProviderDenied):
                await anext(RemoteLlamaTransport(CONFIG).events(payload, None))
        # HTTP 429 preserves closed category and bounded Retry-After without header text.
        from .remote_llama import ModelStreamSelectionDenied
        session, _ = self.session_for(
            b'{"error":{"code":"rate_limit_exceeded","message":"PRIVATE"}}',
            status=429, headers={'Retry-After': '6'},
        )
        refused_transport = RemoteLlamaTransport(CONFIG)
        with patch('workspaces.remote_llama.aiohttp.ClientSession', return_value=session):
            with self.assertRaises(ModelStreamSelectionDenied) as caught:
                await anext(refused_transport.events(payload, None))
            self.assertTrue(await refused_transport.settle(timeout=5))
        self.assertEqual((caught.exception.status, caught.exception.category, caught.exception.retry_after),
                         (429, 'rate-limit', 6.0))


class ErrorDiagnosticTests(TestCase):
    def test_error_bodies_become_closed_categories_and_our_own_field_names(self):
        from .remote_llama import error_diagnostic
        body = lambda **error: json.dumps({'error': {'message': 'PRIVATE provider text', **error}}).encode()
        self.assertEqual(error_diagnostic(body(type='invalid_request_error', code='unsupported_parameter',
                                               param='max_tokens')),
                         ('unsupported-parameter', 'max_tokens'))
        self.assertEqual(error_diagnostic(body(type='invalid_request_error', code=None, param='messages[3].role')),
                         ('invalid-request-other', 'messages'))
        self.assertEqual(error_diagnostic(body(type='invalid_request_error', code='x', param='attacker_field')),
                         ('invalid-request-other', None))
        self.assertEqual(error_diagnostic(body(type='invalid_request_error', code='unsupported_value',
                                               param='reasoning.effort')),
                         ('unsupported-value', 'reasoning'))
        self.assertEqual(error_diagnostic(body(type='invalid_request_error', code='unsupported_value',
                                               param='include[0]')),
                         ('unsupported-value', 'include'))
        self.assertEqual(error_diagnostic(body(type='invalid_request_error', code='invalid_value',
                                               param='input[1].content')),
                         ('invalid-value', 'input'))
        self.assertEqual(error_diagnostic(body(type='invalid_request_error', code='unsupported_value',
                                               param='reasoning_effort')),
                         ('unsupported-value', 'reasoning_effort'))
        self.assertEqual(error_diagnostic(body(type='server_error', code='insufficient_quota')), ('billing', None))
        quota = error_diagnostic(body(type='insufficient_quota', code=None))
        self.assertEqual(quota, ('billing', None))
        self.assertEqual(error_diagnostic(body(type='tokens', code='other')), ('rate-limit', None))
        # OpenRouter numeric error.code values and HTTP status fallbacks for non-OpenAI bodies.
        self.assertEqual(error_diagnostic(body(code=401)), ('authentication', None))
        self.assertEqual(error_diagnostic(body(code=402)), quota)
        self.assertEqual(error_diagnostic(body(code=429)), ('rate-limit', None))
        self.assertEqual(error_diagnostic(b'not json', status=401), ('authentication', None))
        self.assertEqual(error_diagnostic(b'not json', status=402), quota)
        self.assertEqual(error_diagnostic(b'not json', status=429), ('rate-limit', None))
        self.assertEqual(error_diagnostic(body(type='other'), status=402), quota)
        self.assertEqual(error_diagnostic(body(type='other'), status=400), ('provider-error-other', None))
        self.assertEqual(error_diagnostic(b'not json', status=400), ('unclassified', None))
        self.assertEqual(error_diagnostic(b'not json'), ('unclassified', None))
        self.assertEqual(error_diagnostic(b'x' * 5000), ('unclassified', None))
        self.assertNotIn('PRIVATE', repr(error_diagnostic(body(type='other'))))
        # OpenRouter wraps upstream Anthropic and OpenAI errors in error.metadata.raw.
        wrapped = lambda raw: json.dumps({'error': {
            'message': 'Provider returned error', 'code': 400,
            'metadata': {'raw': raw, 'provider_name': 'Anthropic'}}}).encode()
        anthropic_raw = lambda msg: json.dumps({'type': 'error', 'error': {
            'type': 'invalid_request_error', 'message': msg}})
        self.assertEqual(error_diagnostic(wrapped(anthropic_raw('tools.5.name: PRIVATE invalid name')), status=400),
                         ('tools-field', None))
        self.assertEqual(error_diagnostic(wrapped(anthropic_raw('messages.0.content: PRIVATE invalid')), status=400),
                         ('messages-field', None))
        self.assertEqual(error_diagnostic(wrapped(anthropic_raw('prompt is too long: PRIVATE count')), status=400),
                         ('context-limit', None))
        openai_raw = json.dumps({'error': {'type': 'invalid_request_error', 'code': 'invalid_value',
                                           'param': 'messages[2].content', 'message': 'PRIVATE'}})
        self.assertEqual(error_diagnostic(wrapped(openai_raw), status=400), ('invalid-value', 'messages'))
        self.assertEqual(error_diagnostic(wrapped('not json PRIVATE'), status=400), ('provider-error-other', None))
        self.assertEqual(error_diagnostic(wrapped(anthropic_raw('x' * 5000)), status=400),
                         ('unclassified', None))
        self.assertNotIn('PRIVATE', repr(error_diagnostic(wrapped(anthropic_raw('tools.5.name: PRIVATE')), status=400)))


class FinalRoundThinkingTests(TestCase):

    def test_only_a_false_final_thinking_is_a_setting_and_only_for_vllm(self):
        from .model_family import Presentation
        with self.assertRaises(ProviderDenied):
            Presentation('x', 1, final_thinking=True)
        with self.assertRaises(ProviderDenied):
            Presentation('neutral', 0, final_thinking=False)
        with self.assertRaises(ProviderDenied):
            Presentation('x', 1, final_tools=True)
        self.assertEqual(Presentation('x', 1, final_thinking=False).server_settings(), {'final_thinking': False})


class StreamShapeTests(TestCase):
    def test_the_last_stream_names_its_fields_and_finish_reason_but_no_content(self):
        # Iteration 585: Qwen's final rounds ended with output tokens and no answer.
        transport = object.__new__(RemoteLlamaTransport)
        transport.text_batch_seconds = 0
        self.assertIsNone(transport.last_stream)
        decoder = transport._decoder('scope', {'tools': [TOOL]})
        decoder.feed(sse(chunk({'reasoning_content': 'private thought'}), chunk({'content': ''}),
                         chunk(finish='stop'), chunk(usage={'prompt_tokens': 1, 'completion_tokens': 211})))
        shape = transport.last_stream
        self.assertEqual(shape['fields'], {'reasoning_content': 1})
        self.assertEqual((shape['finish_reason'], shape['text_bytes'], shape['calls']), ('stop', 0, 0))
        self.assertNotIn('private thought', json.dumps(shape))

    def test_a_hidden_tools_final_round_passes_calls_to_the_broker(self):
        # Iteration 588: the server returned Qwen's call although no tools were
        # declared, and refusing it in the decoder ended the turn unconfirmed.
        transport = object.__new__(RemoteLlamaTransport)
        transport.text_batch_seconds = 0
        final = transport._decoder('scope', {'tools': [], 'tool_choice': 'none'})
        events = final.feed(sse(chunk({'tool_calls': [{'index': 0, 'function': {'name': 'connector.gmail',
                                                                             'arguments': '{"operation": "search"}'}}]}),
                                chunk(finish='tool_calls'), chunk(usage={'prompt_tokens': 1, 'completion_tokens': 9})))
        self.assertEqual(events[0]['item']['name'], 'connector.gmail')
        # A final answer round gets at most FINAL_ANSWER_TOKENS of output; a working round keeps the profile's
        # (live run: an 11.5 KB tool call written as text in a final round streamed for 71 s).
        from .remote_llama import FINAL_ANSWER_TOKENS
        profile = RemoteLlamaProfileV2(context_tokens=131072, max_output_tokens=16384)
        context = {'instructions': 'rules', 'messages': [{'role': 'user', 'content': 'hi'}], 'tools': [TOOL]}
        answer, bound, reserve = profile.request(dict(context), allow_tools=False)
        working_payload, _, working_reserve = profile.request(dict(context))
        self.assertEqual((answer['max_tokens'], reserve - bound), (FINAL_ANSWER_TOKENS, FINAL_ANSWER_TOKENS))
        self.assertEqual(working_payload['max_tokens'], 16384)
        for payload in (answer, working_payload):
            _validate_transport_payload(payload, profile)
        # 2026-11-22 (owner): a window that cannot hold the registered maximum gives the answer what it leaves; with
        # less than MIN_ANSWER_TOKENS left the round is refused (live run: a 32,768 window with a 31,973 maximum).
        from .denials import DiagnosticDenied
        from .remote_llama import MIN_ANSWER_TOKENS
        small = RemoteLlamaProfileV2(context_tokens=32768, max_output_tokens=31973)
        medium = {**context, 'messages': [{'role': 'user', 'content': 'x' * 20000}]}
        fitted, bound, reserve = small.request(medium)
        self.assertEqual((fitted['max_tokens'], reserve), (32768 - bound, 32768))
        _validate_transport_payload(fitted, small)
        for tokens in (MIN_ANSWER_TOKENS - 1, 31974):
            with self.assertRaises(ProviderDenied):
                _validate_transport_payload({**fitted, 'max_tokens': tokens}, small)
        half = 'x' * (3 * (32768 - MIN_ANSWER_TOKENS) // 2)
        full = {**context, 'messages': [{'role': 'user', 'content': half}, {'role': 'assistant', 'content': 'ok'},
                                        {'role': 'user', 'content': half}]}
        with self.assertRaises(DiagnosticDenied) as refused:
            small.request(full)
        self.assertEqual(refused.exception.context_bound['reserve'], 31973)
        # A round that the half-a-byte estimate refuses is sized with the scale that the provider's count of
        # an earlier round gave; a round that fits sends the same request with or without the scale.
        from .remote_llama import bound_scale
        self.assertEqual((bound_scale(14_000, 28_000), bound_scale(10_000, 28_000), bound_scale(27_000, 28_000)),
                         (0.6, 0.5, 1.0))
        tight = {**context, 'messages': [{'role': 'user', 'content': 'x' * 2 * (32768 - MIN_ANSWER_TOKENS // 2)}]}
        self.assertGreater(small.request(tight, estimate_only=True), 32768 - MIN_ANSWER_TOKENS)
        payload, bound, reserve = small.request(tight, measured=(14_000, 28_000))
        self.assertTrue(bound < 32768 - MIN_ANSWER_TOKENS and payload['max_tokens'] == 32768 - bound)
        _validate_transport_payload(payload, small)
        # Before any count, ASCII bytes count three to a token and other bytes two; text of other
        # scripts that the half-a-byte estimate refuses is still refused.
        first, ascii_bound, _ = small.request(tight)
        # A count that is near the half-a-byte estimate is not replaced by the lower rate for text before any count.
        with self.assertRaises(DiagnosticDenied):
            small.request(tight, measured=(27_000, 28_000))
        self.assertEqual((ascii_bound, first['max_tokens']), (len(json.dumps(
            {'messages': [{'role': 'system', 'content': 'rules'}, tight['messages'][0]], 'tools': [TOOL]},
            sort_keys=True, separators=(',', ':'))) // 3 + 64 * 4, 32768 - ascii_bound))
        with self.assertRaises(DiagnosticDenied):
            small.request({**context, 'messages': [{'role': 'user', 'content': 'é' * (32768 - MIN_ANSWER_TOKENS // 2)}]})
        self.assertEqual(small.request(medium, measured=(14_000, 28_000)), small.request(medium))
        for invalid in (0.6, (0, 5), (5,), (5.0, 5)):
            with self.assertRaises(ProviderDenied):
                small.request(medium, measured=invalid)
        # A family whose final round hides its tools stops that round at a call written as text.
        from .model_family import Presentation
        profile.presentation = Presentation('f', 1, final_tools=False)
        hidden, _, _ = profile.request(dict(context), allow_tools=False)
        self.assertEqual((hidden['tools'], hidden['stop']), ([], ['<tool_call>']))
        _validate_transport_payload(hidden, profile)
        self.assertNotIn('stop', profile.request(dict(context))[0])
        with self.assertRaises(ProviderDenied):
            _validate_transport_payload({**hidden, 'stop': ['x']}, profile)
        working = transport._decoder('scope', {'tools': [], 'tool_choice': 'auto'})
        with self.assertRaises(ProviderDenied):
            working.feed(sse(chunk({'tool_calls': [{'index': 0, 'function': {'name': 'connector.gmail',
                                                                          'arguments': '{}'}}]}),
                             chunk(finish='tool_calls'), chunk(usage={'prompt_tokens': 1, 'completion_tokens': 9})))
