"""vLLM-compatible HTTP, tools and provider-isolated credential seams."""
import asyncio
import base64
import json
import time
from unittest import IsolatedAsyncioTestCase, TestCase
from uuid import uuid4
import aiohttp
from aiohttp import web

from .firecracker import ProviderDenied
from .model_broker import ModelNotAttempted
from .model_endpoint import probe, probe_target
from .model_key_registry import ModelKeyRegistry, current_checked
from .model_provider_key_runtime import ModelProviderKeyAuthority
from .model_selection_registry import resolved_credential
from .openai_model import OpenAIProfile, OpenAITransport
from .worker_assembly import configured_model_credential, worker_mode
from .test_remote_llama import sse, chunk

SECRET = 'synthetic-openai-test-key-123456'
KEY = {'handle': str(uuid4()), 'provider_workspace': 'test-server', 'key_id': 'test', 'key_version': 1}
ENDPOINT = {'revision': 1, 'label': 'test-vllm', 'kind': 'openai', 'base_url': 'http://127.0.0.1:8888',
            'model': 'synthetic-served-model', 'context_tokens': 65536, 'max_output_tokens': 1024, 'digest': None, 'key': KEY}
TOOL = {'type': 'function', 'function': {'name': 'test_number', 'description': 'Synthetic number.',
        'parameters': {'type': 'object', 'properties': {}, 'additionalProperties': False}}}


class OpenAIHTTPTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.seen = []
        self.connections = []
        self.status = 200
        self.models = {'data': [{'id': 'other'}, {'id': ENDPOINT['model'], 'metadata': {'new': True}}], 'extra': 1}
        self.body = sse(chunk({'content': 'OK', 'reasoning': 'metadata'}), chunk(finish='stop'),
                        chunk(usage={'prompt_tokens': 5, 'completion_tokens': 1, 'new': 7}))
        self.pause = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.redirect = False
        self.refused_field = None
        self.chat_error = None
        self.chat_status = 400
        self.cut = False
        async def models(request):
            self.seen.append((request.path, request.headers.get('Authorization'), None))
            self.connections.append(request.transport)
            if self.redirect:
                raise web.HTTPFound('/must-not-follow')
            return web.json_response(self.models, status=self.status)
        async def chat(request):
            body = await request.json()
            self.further = request.headers.get('X-Further')
            self.seen.append((request.path, request.headers.get('Authorization'), body))
            self.connections.append(request.transport)
            self.entered.set()
            if self.pause:
                await self.release.wait()
            if self.refused_field and self.refused_field in json.dumps(body.get('messages', ())):
                return web.json_response({'error': {'message': 'Extra inputs are not permitted'}}, status=400)
            if self.chat_error is not None:
                return web.json_response(self.chat_error, status=self.chat_status)
            if self.cut:
                response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
                await response.prepare(request)
                await response.write(self.body[:20])
                request.transport.abort()
                return response
            return web.Response(body=self.body, content_type='text/event-stream')
        app = web.Application()
        app.router.add_get('/v1/models', models)
        app.router.add_post('/v1/chat/completions', chat)
        app.router.add_post('/v1/responses', chat)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, '127.0.0.1', 0)
        await site.start()
        self.endpoint = {**ENDPOINT, 'base_url': 'http://127.0.0.1:' + str(site._server.sockets[0].getsockname()[1])}
        self.profile = OpenAIProfile(self.endpoint)
        self.transport = OpenAITransport(self.endpoint, self.profile)
        self.credential = {'api_key': SECRET, **{k: KEY[k] for k in ('provider_workspace', 'key_id', 'key_version')}}
        self.context = {'instructions': 'Be brief.', 'messages': [{'role': 'user', 'content': 'Hi'}], 'tools': []}

    async def asyncTearDown(self):
        self.release.set()
        await self.transport.stop_readers()
        await self.runner.cleanup()

    def turn(self, endpoint=None, profile=None):
        """The transport of a new turn, closed at the end of the test."""
        transport = OpenAITransport(endpoint or self.endpoint, profile or self.profile)
        self.addAsyncCleanup(transport.stop_readers)
        return transport

    async def events(self, transport=None, credential=None):
        payload, _, _ = self.profile.request(self.context)
        return [event async for event in (transport or self.transport).events(payload, credential or self.credential)]

    async def test_answer_only_request_reaches_the_provider_with_tool_history(self):
        call_id = str(uuid4())
        context = {**self.context, 'tools': [TOOL], 'messages': [
            {'role': 'user', 'content': 'Report the number.'},
            {'role': 'assistant', 'tool_calls': [{'id': call_id, 'type': 'function',
                'function': {'name': 'test_number', 'arguments': {}}}]},
            {'role': 'tool', 'tool_call_id': call_id, 'name': 'test_number', 'content': '42'}]}
        payload, _, _ = self.profile.request(context, allow_tools=False)
        events = [event async for event in self.transport.events(payload, self.credential)]
        self.assertEqual(events[-1]['type'], 'response.completed')
        wire = self.seen[-1][2]
        self.assertEqual(wire['tool_choice'], 'none')
        self.assertEqual(wire['tools'], [TOOL])
        self.assertEqual(wire['messages'][-1]['content'], '42')

    async def test_discovery_bearer_stream_and_keyless_flow_ignore_additive_metadata(self):
        target = probe_target(self.endpoint)
        result = await asyncio.to_thread(probe, target, credential=SECRET)
        self.assertEqual((result['outcome'], result.get('model_unverified')), ('reachable', None))
        events = await self.events()
        self.assertEqual([e['type'] for e in events], ['response.output_text.delta', 'response.completed'])
        self.assertEqual(self.seen[-1][2]['model'], ENDPOINT['model'])
        self.assertTrue(all(path in ('/v1/models', '/v1/chat/completions') and auth == 'Bearer ' + SECRET
                            for path, auth, _ in self.seen))
        self.assertNotIn(SECRET, json.dumps(events))
        self.assertNotIn(SECRET, json.dumps(self.transport.config))
        self.assertNotIn('Authorization', self.transport._headers())
        self.assertIsNone(self.further)
        # The further headers that an extension gives a turn go with each request, also of a child, beside the key.
        self.transport.request_headers = {'X-Further': 'one'}
        child = self.transport.for_child()
        self.addAsyncCleanup(child.stop_readers)
        for transport in (self.transport, child):
            self.further = None
            await self.events(transport)
            self.assertEqual((self.further, self.seen[-1][1]), ('one', 'Bearer ' + SECRET))
        self.transport.request_headers = {}
        self.assertNotIn('chat_template_kwargs', self.seen[-1][2])
        self.assertNotIn('tools', self.seen[-1][2])
        self.assertNotIn('tool_choice', self.seen[-1][2])
        endpoint = {**self.endpoint, 'key': None}
        profile = OpenAIProfile(endpoint)
        transport = self.turn(endpoint, profile)
        payload, _, _ = profile.request(self.context)
        self.assertTrue([e async for e in transport.events(payload, None)])
        self.assertIsNone(self.seen[-1][1])
        with self.assertRaises(ProviderDenied):
            await anext(transport.events(payload, self.credential))
        # Servers such as AWS Bedrock Runtime (/openai/v1) omit GET /models (404)
        # and validate auth on POST /chat/completions.
        self.status = 404
        self.chat_error, self.chat_status = {'error': {'message': 'messages required'}}, 400
        # It rejects the empty list whether or not it serves the model, so the model is reported unverified.
        answer = await asyncio.to_thread(probe, target, credential=SECRET)
        self.assertEqual((answer['outcome'], answer.get('model_unverified')), ('reachable', True))
        self.assertEqual(self.seen[-1], ('/v1/chat/completions', 'Bearer ' + SECRET, {'model': ENDPOINT['model'], 'messages': []}))
        self.chat_status = 401
        self.assertEqual((await asyncio.to_thread(probe, target, credential=SECRET))['outcome'], 'key-refused')
        self.chat_status = 404
        self.assertEqual((await asyncio.to_thread(probe, target, credential=SECRET))['outcome'], 'unreachable')
        self.chat_error, self.chat_status = None, 400
        self.assertEqual((await self.events(self.turn()))[-1]['type'], 'response.completed')
        # Large /models catalogs (e.g. OpenRouter ~900 KiB) exceed FRAME_LIMIT (64 KiB)
        # and are bounded by PROBE_LIMIT (2 MiB) to match probe().
        self.status = 200
        self.models = {'data': [{'id': ENDPOINT['model'], 'pad': 'x' * 80_000}]}
        self.assertEqual((await self.events(self.turn()))[-1]['type'], 'response.completed')
        self.models = {'data': [{'id': ENDPOINT['model'], 'pad': 'x' * (2 * 1024 * 1024)}]}
        with self.assertRaises(ProviderDenied):
            await self.events(self.turn())

    async def test_fragmented_tool_calls_feed_a_followup_round(self):
        self.context['tools'] = [TOOL]
        def thought(text, **more):
            return chunk({'reasoning': text, 'reasoning_details': [{'type': 'reasoning.text', 'index': 0, 'text': text, **more}]})
        self.body = sse(thought('Read '), thought('it.', signature='SIGNED'),
                        chunk({'reasoning_details': [{'type': 'reasoning.encrypted', 'index': 1, 'data': 'SEALED'}]}),
                        chunk({'tool_calls': [{'index': 0, 'id': 'call_x', 'type': 'function',
                         'function': {'name': 'test_number', 'arguments': '{'}}]}),
                        chunk({'tool_calls': [{'index': 0, 'function': {'arguments': '}'}}]}),
                        chunk(finish='tool_calls'), chunk(usage={'prompt_tokens': 7, 'completion_tokens': 2}))
        events = await self.events()
        call = next(e['item'] for e in events if e['type'] == 'response.output_item.done')
        self.assertEqual(call['arguments'], {})
        self.assertNotIn('Read ', json.dumps(events))
        self.context['messages'] += [{'role': 'assistant', 'tool_calls': [{'id': call['call_id'], 'type': 'function',
                                     'function': {'name': call['name'], 'arguments': {}}}]},
                                    {'role': 'tool', 'tool_call_id': call['call_id'], 'name': call['name'], 'content': '42'}]
        self.body = sse(chunk({'content': '42'}), chunk(finish='stop'), chunk(usage={'prompt_tokens': 10, 'completion_tokens': 1}))
        self.assertEqual((await self.events())[-1]['type'], 'response.completed')
        self.assertEqual(self.seen[-1][2]['messages'][-1]['tool_call_id'], call['call_id'])
        # The model gets its thinking back with the call that it led to, once, in the fullest field of this server.
        asked = self.seen[-1][2]['messages'][-2]
        self.assertEqual(asked['reasoning_details'], [
            {'type': 'reasoning.text', 'index': 0, 'text': 'Read it.', 'signature': 'SIGNED'},
            {'type': 'reasoning.encrypted', 'index': 1, 'data': 'SEALED'}])
        self.assertNotIn('reasoning', asked)
        self.assertNotIn('cache_control', json.dumps(self.seen[-1][2]))
        # A server that refuses the field gets the same request without it, and none for the rest of the turn. A price
        # for a cache write in the server's list puts cache marks on the instructions and the newest message, until then.
        self.refused_field, sent = 'reasoning_details', len(self.seen)
        self.models['data'][1]['pricing'] = {'input_cache_write': '0.00000178125'}
        turn = self.turn()
        for _ in range(2):
            self.assertEqual((await self.events(turn))[-1]['type'], 'response.completed')
        bodies = [body['messages'] for path, _, body in self.seen[sent:] if body]
        self.assertEqual(['reasoning_details' in messages[-2] for messages in bodies], [True, False, False])
        marked = [{'type': 'text', 'text': '42', 'cache_control': {'type': 'ephemeral'}}]
        self.assertEqual([messages[-1]['content'] for messages in bodies], [marked, '42', '42'])
        self.assertEqual([json.dumps(messages).count('cache_control') for messages in bodies], [2, 0, 0])
        # A server can refuse the marks alone. A refused request that had no marks is not sent again.
        self.refused_field, again = 'cache_control', len(self.seen)
        self.assertEqual((await self.events(self.turn()))[-1]['type'], 'response.completed')
        self.assertEqual([json.dumps(body).count('cache_control') for _, _, body in self.seen[again:] if body], [2, 0])
        turn._marks_cache, unmarked = True, [{'role': 'user', 'content': []}, {'role': 'user', 'content': 'x'}]
        turn._mark_cache(unmarked[:1])
        self.assertEqual((turn._without_extras({'messages': unmarked}), turn._marks_cache), (False, True))
        del self.models['data'][1]['pricing'], self.connections[-7:]
        del self.seen[sent:]
        # Non-openai-api endpoints (e.g. OpenRouter) also alias dotted tool names on the wire
        # and map returned calls back to the host's dotted names.
        dotted = {'type': 'function', 'function': {'name': 'connector.mail.search', 'description': 'Search mail.',
                  'parameters': {'type': 'object', 'properties': {'query': {'type': 'string'}},
                                 'required': ['query'], 'additionalProperties': False}}}
        self.context = {'instructions': 'Be brief.', 'messages': [{'role': 'user', 'content': 'Find mail.'}], 'tools': [dotted]}
        self.body = sse(chunk({'tool_calls': [{'index': 0, 'id': 'call_d', 'type': 'function',
                         'function': {'name': 'connector_mail_search', 'arguments': '{"query":'}}]}),
                        chunk({'tool_calls': [{'index': 0, 'function': {'arguments': '"y"}'}}]}),
                        chunk(finish='tool_calls'), chunk(usage={'prompt_tokens': 8, 'completion_tokens': 2}))
        events = await self.events()
        self.assertEqual(self.seen[-1][2]['tools'][0]['function']['name'], 'connector_mail_search')
        call = next(e['item'] for e in events if e['type'] == 'response.output_item.done')
        self.assertEqual((call['name'], call['arguments']), ('connector.mail.search', {'query': 'y'}))
        self.context['messages'] += [{'role': 'assistant', 'tool_calls': [{'id': call['call_id'], 'type': 'function',
                                     'function': {'name': call['name'], 'arguments': call['arguments']}}]},
                                    {'role': 'tool', 'tool_call_id': call['call_id'], 'name': call['name'], 'content': 'none'}]
        self.body = sse(chunk({'content': 'Done.'}), chunk(finish='stop'), chunk(usage={'prompt_tokens': 12, 'completion_tokens': 1}))
        self.assertEqual((await self.events())[-1]['type'], 'response.completed')
        self.assertEqual(self.seen[-1][2]['messages'][-2]['tool_calls'][0]['function']['name'], 'connector_mail_search')
        # The rounds of a turn share one connection, and only the first asks for the model list. Another turn has
        # its own connection, and the end of the turn closes it.
        self.assertEqual([path for path, _, _ in self.seen], ['/v1/models'] + ['/v1/chat/completions'] * 4)
        self.assertEqual(len(set(map(id, self.connections))), 1)
        other = self.turn()
        await self.events(other)
        self.assertIsNot(self.connections[-1], self.connections[0])
        connector = other._connector
        self.assertTrue(await other.settle())
        self.assertTrue(connector.closed)

    async def test_missing_model_auth_failure_redirect_and_incomplete_stream_fail(self):
        for status, models, outcome in [(401, {}, 'key-refused'), (403, {}, 'key-refused'),
                                         (200, {'data': [{'id': 'wrong'}]}, 'model-missing'),
                                         (200, {'data': 'invalid'}, 'model-missing')]:
            self.status, self.models = status, models
            self.assertEqual((await asyncio.to_thread(probe, probe_target(self.endpoint), credential=SECRET))['outcome'], outcome)
            with self.assertRaises(ModelNotAttempted):
                await self.events()
        self.status, self.models = 200, {'data': [{'id': ENDPOINT['model']}]}
        self.redirect = True
        with self.assertRaises(ModelNotAttempted):
            await self.events()
        self.assertFalse(any(path == '/must-not-follow' for path, _, _ in self.seen))
        self.redirect = False
        # A body cut in its chunked encoding names its error chain, how far it got and the model.
        self.cut = True
        with self.assertRaises(aiohttp.ClientPayloadError) as caught:
            await self.events()
        found = caught.exception.stream_break
        # The transport's first stream has no earlier one to be idle after.
        self.assertEqual({key: found[key] for key in ('error', 'reused', 'bytes', 'model', 'idle_seconds')},
                         {'error': 'ClientPayloadError<TransferEncodingError', 'reused': True, 'bytes': 20,
                          'model': self.profile.model, 'idle_seconds': None})
        self.assertGreaterEqual(found['stream_seconds'], 0)
        self.cut = False
        self.body = b'data: {"choices":[]}\n\n'
        with self.assertRaises(ProviderDenied):
            await self.events()


    async def test_four_workers_can_send_concurrently_without_a_host_gate(self):
        self.pause = True
        transports = [self.turn() for _ in range(4)]
        tasks = [asyncio.create_task(self.events(transport)) for transport in transports]
        try:
            async with asyncio.timeout(2):
                while len([row for row in self.seen if row[0] == '/v1/chat/completions']) < 4:
                    await asyncio.sleep(.005)
            self.release.set()
            results = await asyncio.gather(*tasks)
            self.assertTrue(all(events[-1]['type'] == 'response.completed' for events in results))
        finally:
            self.release.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        # Concurrent delegated children get independent OpenAITransport instances via _child_transport
        # so overlapping sibling rounds do not trip the single-active-stream guard.
        from .model_delegation import _child_transport
        child_a = _child_transport(self.transport)
        child_b = _child_transport(self.transport)
        self.assertIsNot(child_a, self.transport)
        self.assertIsNot(child_a, child_b)
        before_count = len([row for row in self.seen if row[0] == '/v1/chat/completions'])
        self.pause = True
        self.release.clear()
        task_a = asyncio.create_task(self.events(transport=child_a))
        task_b = asyncio.create_task(self.events(transport=child_b))
        try:
            async with asyncio.timeout(2):
                while len([row for row in self.seen if row[0] == '/v1/chat/completions']) < before_count + 2:
                    await asyncio.sleep(.005)
            self.release.set()
            res_a, res_b = await asyncio.gather(task_a, task_b)
            self.assertEqual((res_a[-1]['type'], res_b[-1]['type']), ('response.completed', 'response.completed'))
        finally:
            self.release.set()
            for task in (task_a, task_b):
                task.cancel()
            await asyncio.gather(task_a, task_b, return_exceptions=True)
        # A custom single-active-stream transport without for_child() is serialized by _child_transport.
        class SingleStreamTransport:
            def __init__(self):
                self._active = False
            async def events(self, payload, credential):
                if self._active:
                    raise ProviderDenied('A model round is already active on this transport.')
                self._active = True
                try:
                    await asyncio.sleep(0.02)
                    yield {'type': 'response.completed'}
                finally:
                    self._active = False
        raw = SingleStreamTransport()
        sa, sb = _child_transport(raw), _child_transport(raw)
        got = await asyncio.gather(self.events(transport=sa), self.events(transport=sb))
        self.assertEqual([item[-1]['type'] for item in got], ['response.completed', 'response.completed'])


class OpenAICredentialTests(TestCase):
    def test_worker_and_test_use_exact_provider_tenant_binding_and_retirement_stops_the_next_resolve(self):
        tenant, run, request = (str(uuid4()) for _ in range(3))
        binding = {'class': 'model-provider-key', 'owner': {'tenant': tenant}, 'provider': 'openai',
                   **{k: KEY[k] for k in ('provider_workspace', 'key_id', 'key_version')}}
        current = {'handle': KEY['handle'], 'binding': binding}
        seen = []
        registry = ModelKeyRegistry(lambda t, provider='anthropic': current if provider == 'openai' else None, allowed_uid=1)
        self.assertEqual(registry.handle({'action': 'current', 'tenant': tenant, 'provider': 'openai'}, 1), current)
        self.assertIsNone(registry.handle({'action': 'current', 'tenant': tenant}, 1))
        with self.assertRaises(ProviderDenied): current_checked(current, tenant, 'anthropic')
        with self.assertRaises(ProviderDenied): current_checked(current, str(uuid4()), 'openai')
        authority = ModelProviderKeyAuthority(lambda r: {'run': run, 'generation': 1, 'owner': {'tenant': tenant}},
            allowed_uid=1, tenant=tenant, registry=lambda t, provider='anthropic': current if provider == 'openai' else None)
        def resolve(path, value, **kwargs):
            seen.append(value)
            authority.handle({'operation': 'resolve', **{k: v for k, v in value.items() if k not in ('action', 'handle')}}, 1)
            return base64.b64encode(SECRET.encode()).decode()
        config = {'model_protocol_version': 2, 'model_transport': 'endpoint', 'model_endpoint': ENDPOINT,
                  'binding': {'owner': {'tenant': tenant}}, 'model_credential': {'socket': '/custody', 'uid': 1,
                    'api_key_handle': 'custody://' + KEY['handle'], **{k: KEY[k] for k in ('provider_workspace', 'key_id', 'key_version')}}}
        resolver = configured_model_credential(config, worker_mode(config), resolve=resolve)
        clock = [100.0]
        resolver.clock = lambda: clock[0]
        grant = {'run': run, 'generation': 1, 'owner': {'tenant': tenant}}
        self.assertEqual(resolver(grant, {'request': request, 'round': 1})['api_key'], SECRET)
        self.assertEqual(seen[-1]['binding'], binding)
        self.assertEqual(resolved_credential(lambda value: resolve('/custody', value), tenant, KEY, 'openai'), SECRET)
        current = None
        # A running turn keeps its held key until HOLD_SECONDS pass; then the retired key stops.
        self.assertEqual(resolver(grant, {'request': str(uuid4()), 'round': 2})['api_key'], SECRET)
        clock[0] += resolver.HOLD_SECONDS
        with self.assertRaises(ProviderDenied): resolver(grant, {'request': str(uuid4()), 'round': 3})
        with self.assertRaises(ProviderDenied): resolved_credential(lambda value: resolve('/custody', value), tenant, KEY, 'openai')

        # Bedrock custody binding (`aws-bedrock`) + STS AssumeRole caching until Expiration - 300s.
        from .aws_sigv4 import (
            assume_role_async, assume_role_sync, parse_bedrock_credential, parse_bedrock_host, sign_request,
        )
        from .bedrock_model import BedrockCredentialResolver
        self.assertEqual(parse_bedrock_host('bedrock-runtime.us-east-1.amazonaws.com'),
                         ('us-east-1', 'bedrock.us-east-1.amazonaws.com'))
        self.assertEqual(parse_bedrock_host('bedrock-runtime-fips.us-gov-west-1.amazonaws.com'),
                         ('us-gov-west-1', 'bedrock-fips.us-gov-west-1.amazonaws.com'))
        self.assertEqual(parse_bedrock_host('bedrock-runtime.cn-north-1.amazonaws.com.cn'),
                         ('cn-north-1', 'bedrock.cn-north-1.amazonaws.com.cn'))
        for bad_host in ('example.com', 'bedrock.us-east-1.amazonaws.com', 'bedrock-runtime.BAD.amazonaws.com',
                         'bedrock-runtime.us-east-1.amazonaws.com:443', ''):
            with self.subTest(bad_host=bad_host), self.assertRaises(ValueError):
                parse_bedrock_host(bad_host)
        static_secret = json.dumps({
            'mode': 'access_key', 'access_key_id': 'TESTBEDROCKKEY000001',
            'secret_access_key': 'test-secret',
        }, separators=(',', ':'))
        parsed = parse_bedrock_credential(static_secret)
        self.assertEqual((parsed['mode'], parsed['access_key_id'], parsed['role_arn']),
                         ('access_key', 'TESTBEDROCKKEY000001', None))
        for bad_secret in ('not-json', '{"mode":"iam"}', '{"mode":"access_key","access_key_id":"short","secret_access_key":"x"}',
                           '{"mode":"access_key","access_key_id":"TESTBEDROCKKEY000001","secret_access_key":"supersecret","external_id":"ext1"}',
                           '{"mode":"access_key","access_key_id":"TESTBEDROCKKEY000001","secret_access_key":"supersecret","role_arn":"arn:aws:iam::123:role/bad"}'):
            with self.subTest(bad_secret=bad_secret):
                with self.assertRaises(ValueError) as caught:
                    parse_bedrock_credential(bad_secret)
                self.assertNotIn('supersecret', str(caught.exception))
        # Double-URI encoding for model IDs containing ':' and '/'.
        from datetime import datetime, timezone
        now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
        headers1 = sign_request(
            'POST', 'bedrock-runtime.us-east-1.amazonaws.com',
            '/model/anthropic.claude-sonnet-4-5-20250929-v1%3A0/converse-stream', '',
            {'content-type': 'application/json'}, b'{}',
            region='us-east-1', service='bedrock',
            access_key_id='TESTBEDROCKKEY000001', secret_access_key='test-secret', now=now,
        )
        headers2 = sign_request(
            'POST', 'bedrock-runtime.us-east-1.amazonaws.com',
            '/model/anthropic.claude-sonnet-4-5-20250929-v1:0/converse-stream', '',
            {'content-type': 'application/json'}, b'{}',
            region='us-east-1', service='bedrock',
            access_key_id='TESTBEDROCKKEY000001', secret_access_key='test-secret', now=now,
        )
        self.assertEqual(headers1['Authorization'], headers2['Authorization'])
        self.assertIn('Credential=TESTBEDROCKKEY000001/20261215/us-east-1/bedrock/aws4_request', headers1['Authorization'])

        sts_xml = (
            b'<AssumeRoleResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
            b'<AssumeRoleResult><Credentials>'
            b'<AccessKeyId>TEMPBEDROCKKEY000009</AccessKeyId>'
            b'<SecretAccessKey>temp-secret</SecretAccessKey>'
            b'<SessionToken>temp-token</SessionToken>'
            b'<Expiration>2026-12-15T13:00:00Z</Expiration>'
            b'</Credentials></AssumeRoleResult></AssumeRoleResponse>'
        )
        from types import SimpleNamespace
        from unittest.mock import patch

        class FakeHTTPS:
            def __init__(self, host, port, context=None, timeout=None):
                self.host = host

            def request(self, method, path, body=None, headers=None):
                self.body = body

            def getresponse(self):
                return SimpleNamespace(status=200, read=lambda n: sts_xml)

            def close(self):
                pass

        with patch('http.client.HTTPSConnection', FakeHTTPS):
            assumed = assume_role_sync(
                'TESTBEDROCKKEY000001', 'test-secret', region='us-east-1',
                role_arn='arn:aws:iam::123456789012:role/BedrockRole', external_id='ext-123',
            )
            self.assertEqual(assumed['access_key_id'], 'TEMPBEDROCKKEY000009')
        from .aws_sigv4 import _parse_assume_role_xml
        with self.assertRaises(ValueError):
            _parse_assume_role_xml(b'<!DOCTYPE foo><AssumeRoleResponse/>')

        role_secret = json.dumps({
            'mode': 'access_key', 'access_key_id': 'TESTBEDROCKKEY000001',
            'secret_access_key': 'test-secret', 'role_arn': 'arn:aws:iam::123456789012:role/BedrockRole',
            'external_id': 'ext-123',
        }, separators=(',', ':'))
        b_binding = {
            'class': 'model-provider-key', 'owner': {'tenant': tenant}, 'provider': 'aws-bedrock',
            **{k: KEY[k] for k in ('provider_workspace', 'key_id', 'key_version')},
        }
        b_current = {'handle': KEY['handle'], 'binding': b_binding}
        b_authority = ModelProviderKeyAuthority(
            lambda r: {'run': run, 'generation': 1, 'owner': {'tenant': tenant}},
            allowed_uid=1, tenant=tenant,
            registry=lambda t, provider='anthropic': b_current if provider == 'aws-bedrock' else None,
        )
        sts_calls = []
        now_box = [1000.0]

        def fake_assume(*args, **kwargs):
            sts_calls.append(kwargs)
            return {
                'access_key_id': f'TEMPBEDROCK{len(sts_calls):09d}',
                'secret_access_key': 'temp-sec',
                'session_token': 'temp-tok',
                'expiration': now_box[0] + 600.0,
            }

        def b_resolve(path, value, **kwargs):
            b_authority.handle({'operation': 'resolve', **{k: v for k, v in value.items() if k not in ('action', 'handle')}}, 1)
            return base64.b64encode(role_secret.encode()).decode()

        b_resolver = BedrockCredentialResolver(
            {
                'tenant': tenant, 'handle': KEY['handle'],
                'provider_workspace': KEY['provider_workspace'],
                'key_id': KEY['key_id'], 'key_version': KEY['key_version'],
            },
            lambda req: b_resolve('/custody', req),
            region='us-east-1', assume_role=fake_assume, wall=lambda: now_box[0],
        )
        b_resolver.clock = lambda: clock[0]
        first = b_resolver(grant, {'request': str(uuid4()), 'round': 1})
        second = b_resolver(grant, {'request': str(uuid4()), 'round': 2})
        self.assertEqual((first['access_key_id'], second['access_key_id'], len(sts_calls)),
                         ('TEMPBEDROCK000000001', 'TEMPBEDROCK000000001', 1))
        now_box[0] += 305.0  # past Expiration - 300s
        clock[0] += b_resolver.HOLD_SECONDS
        third = b_resolver(grant, {'request': str(uuid4()), 'round': 3})
        self.assertEqual((third['access_key_id'], len(sts_calls)), ('TEMPBEDROCK000000002', 2))

        class FakeAiohttpResp:
            status = 200

            def __init__(self, body):
                self._body = body

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            @property
            def content(self):
                body = self._body

                class C:
                    async def iter_chunked(self, n):
                        yield body
                return C()

        class FakeAiohttpSession:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def post(self, *a, **kw):
                return FakeAiohttpResp(sts_xml)

        with patch('aiohttp.ClientSession', FakeAiohttpSession):
            async_assumed = asyncio.run(assume_role_async(
                'TESTBEDROCKKEY000001', 'test-secret', region='us-east-1',
                role_arn='arn:aws:iam::123456789012:role/BedrockRole',
            ))
            self.assertEqual(async_assumed['session_token'], 'temp-token')


class OpenAIAPIKeyProviderTests(TestCase):
    """ADR 0076 amendment 2026-09-26: an endpoint at exactly the OpenAI API
    origin sends the `openai-api` key; every other `openai` endpoint the
    OpenAI-compatible `openai` key. Neither key satisfies the other."""

    API_ENDPOINT = {**ENDPOINT, 'base_url': 'https://api.openai.com', 'model': 'gpt-synthetic-1'}

    def world(self, tenant, currents):
        """A key authority whose registry answers `currents[provider]`, and a custody
        fake that resolves only a binding the authority admits."""
        run = str(uuid4())
        seen = []
        authority = ModelProviderKeyAuthority(
            lambda r: {'run': run, 'generation': 1, 'owner': {'tenant': tenant}}, allowed_uid=1, tenant=tenant,
            registry=lambda t, provider='anthropic': currents.get(provider))

        def resolve(path, value, **kwargs):
            seen.append(value)
            authority.handle({'operation': 'resolve', **{k: v for k, v in value.items() if k not in ('action', 'handle')}}, 1)
            return base64.b64encode(SECRET.encode()).decode()
        return run, seen, resolve

    def binding(self, tenant, provider):
        return {'class': 'model-provider-key', 'owner': {'tenant': tenant}, 'provider': provider,
                **{k: KEY[k] for k in ('provider_workspace', 'key_id', 'key_version')}}

    def worker(self, endpoint, tenant, resolve):
        config = {'model_protocol_version': 2, 'model_transport': 'endpoint', 'model_endpoint': endpoint,
                  'binding': {'owner': {'tenant': tenant}}, 'model_credential': {'socket': '/custody', 'uid': 1,
                    'api_key_handle': 'custody://' + KEY['handle'], **{k: KEY[k] for k in ('provider_workspace', 'key_id', 'key_version')}}}
        return configured_model_credential(config, worker_mode(config), resolve=resolve)


    def test_an_openai_api_worker_binds_and_resolves_only_the_openai_api_key(self):
        tenant, request = str(uuid4()), str(uuid4())
        currents = {'openai-api': {'handle': KEY['handle'], 'binding': self.binding(tenant, 'openai-api')}}
        run, seen, resolve = self.world(tenant, currents)
        resolver = self.worker(self.API_ENDPOINT, tenant, resolve)
        grant = {'run': run, 'generation': 1, 'owner': {'tenant': tenant}}
        self.assertEqual(resolver(grant, {'request': request, 'round': 1})['api_key'], SECRET)
        self.assertEqual(seen[-1]['binding'], self.binding(tenant, 'openai-api'))
        # The same handle current only as the OpenAI-compatible key is refused at the next
        # resolve (a turn keeps its key for at most HOLD_SECONDS).
        currents.clear()
        currents['openai'] = {'handle': KEY['handle'], 'binding': self.binding(tenant, 'openai')}
        resolver.clock = lambda: time.monotonic() + resolver.HOLD_SECONDS
        with self.assertRaises(ProviderDenied):
            resolver(grant, {'request': str(uuid4()), 'round': 2})
        # Retirement of the OpenAI API key is immediate and never falls back.
        currents.clear()
        with self.assertRaises(ProviderDenied):
            resolver(grant, {'request': request, 'round': 3})


    def test_the_registry_test_resolves_the_openai_api_key_for_an_openai_api_endpoint(self):
        from .model_endpoint import probe_target
        from .model_selection_registry import ModelSelectionRegistry
        tenant = str(uuid4())
        currents = {'openai-api': {'handle': KEY['handle'], 'binding': self.binding(tenant, 'openai-api')}}
        _, seen, resolve = self.world(tenant, currents)
        probes = []

        def fake_probe(target, credential=None):
            probes.append((target['base_url'], credential))
            return {'outcome': 'reachable', 'server_version': '', 'model_digest': '', 'model_path': ''}
        registry = ModelSelectionRegistry(
            lambda t, s: None, allowed_uid=1, tester_uid=2, probe=fake_probe,
            credential=lambda t, key, provider='anthropic': resolved_credential(
                lambda value: resolve('/custody', {**value, 'reason': 'model.test'}), t, key, provider))
        test = {'action': 'test', 'tenant': tenant}
        answer = registry.handle({**test, 'endpoint': probe_target(self.API_ENDPOINT)}, 2)
        self.assertEqual(answer['outcome'], 'reachable')
        self.assertEqual(probes[-1], ('https://api.openai.com', SECRET))
        self.assertEqual(seen[-1]['binding']['provider'], 'openai-api')
        # A vLLM endpoint with the same reference asks for the `openai` key,
        # which is not current: the OpenAI API key never satisfies it.
        answer = registry.handle({**test, 'endpoint': probe_target(ENDPOINT)}, 2)
        self.assertEqual(answer['outcome'], 'key-refused')
        self.assertEqual(seen[-1]['binding']['provider'], 'openai')
        self.assertEqual(len(probes), 1)

    def test_key_registry_admits_the_openai_api_provider_by_its_own_name_only(self):
        tenant = str(uuid4())
        current = {'handle': KEY['handle'], 'binding': self.binding(tenant, 'openai-api')}
        registry = ModelKeyRegistry(lambda t, provider='anthropic': current if provider == 'openai-api' else None,
                                    allowed_uid=1)
        self.assertEqual(registry.handle({'action': 'current', 'tenant': tenant, 'provider': 'openai-api'}, 1), current)
        self.assertIsNone(registry.handle({'action': 'current', 'tenant': tenant, 'provider': 'openai'}, 1))
        with self.assertRaises(ProviderDenied):
            current_checked(current, tenant, 'openai')
        with self.assertRaises(ProviderDenied):
            registry.handle({'action': 'current', 'tenant': tenant, 'provider': 'openai-compatible'}, 1)


class OpenAIAPIDialectTests(OpenAIHTTPTests):
    """ADR 0111 openai-api dialect: the host payload is unchanged; the wire is the OpenAI API's."""

    DOTTED = {'type': 'function', 'function': {'name': 'connector.mail.search', 'description': 'Search mail.',
              'parameters': {'type': 'object', 'properties': {'query': {'type': 'string'}},
                             'required': ['query'], 'additionalProperties': False}}}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        from unittest.mock import patch
        from .model_family import MEMBERS
        from .openai_model import OPENAI_API_BASE
        local = self.endpoint['base_url']
        self.endpoint = {**ENDPOINT, 'base_url': OPENAI_API_BASE, 'model': 'gpt-synthetic-1'}
        self.models = {'data': [{'id': 'gpt-synthetic-1'}]}
        # A measured Chat Completions family; an unlisted model takes the Responses API.
        with patch.dict(MEMBERS['openai-api'], {'gpt-synthetic-1': 'gpt'}):
            self.profile = OpenAIProfile(self.endpoint)
        self.transport = self.turn()
        self.transport.config['base_url'] = local  # the fake stands in for the provider

    async def test_wire_aliases_tools_maps_calls_back_and_sends_the_completion_bound(self):
        self.assertEqual((self.profile.version, self.profile.responses), ('endpoint-r1-openai-api-v1+gpt-r1', False))
        self.context['tools'] = [self.DOTTED]
        self.body = sse(chunk({'tool_calls': [{'index': 0, 'id': 'call_x', 'type': 'function',
                         'function': {'name': 'connector_mail_search', 'arguments': '{"query":"x"}'}}]}),
                        chunk({'refusal': None}), chunk(finish='tool_calls'),
                        chunk(usage={'prompt_tokens': 7, 'completion_tokens': 2}))
        events = await self.events()
        wire = self.seen[-1][2]
        self.assertEqual([tool['function']['name'] for tool in wire['tools']], ['connector_mail_search'])
        self.assertEqual((wire.get('max_completion_tokens'), 'max_tokens' in wire), (1024, False))
        call = next(e['item'] for e in events if e['type'] == 'response.output_item.done')
        self.assertEqual((call['name'], call['arguments']), ('connector.mail.search', {'query': 'x'}))
        self.context['messages'] += [
            {'role': 'assistant', 'tool_calls': [{'id': call['call_id'], 'type': 'function',
             'function': {'name': call['name'], 'arguments': call['arguments']}}]},
            {'role': 'tool', 'tool_call_id': call['call_id'], 'name': call['name'], 'content': 'none'}]
        self.body = sse(chunk({'content': 'No mail.'}), chunk(finish='stop'),
                        chunk(usage={'prompt_tokens': 9, 'completion_tokens': 3}))
        self.assertEqual((await self.events())[-1]['type'], 'response.completed')
        history = self.seen[-1][2]['messages'][-2]['tool_calls'][0]['function']['name']
        self.assertEqual(history, 'connector_mail_search')
        payload, _, _ = self.profile.request(self.context)
        self.assertEqual(payload['tools'][0]['function']['name'], 'connector.mail.search')
        # A model no family lists, such as gpt-6.9-unlisted, sends the same payload to /v1/responses,
        # and its stream gives the same closed events.
        local = self.transport.config['base_url']
        self.profile = OpenAIProfile(self.endpoint)
        self.transport = self.turn()
        self.transport.config['base_url'] = local
        self.assertEqual((self.profile.version, self.profile.responses), ('endpoint-r1-openai-api-v1', True))

        def frames(*values):
            return b''.join(f"event: {value['type']}\ndata: {json.dumps(value)}\n\n".encode() for value in values)
        self.context['messages'] = [{'role': 'user', 'content': 'Find mail.'}]
        self.body = frames(
            {'type': 'response.created', 'response': {'id': 'resp_1', 'output': []}},
            {'type': 'response.output_item.done', 'item': {'type': 'reasoning', 'id': 'rs_1',
                                                           'encrypted_content': 'SEALED', 'summary': []}},
            {'type': 'response.output_text.delta', 'delta': 'Searching.'},
            {'type': 'response.output_item.done', 'item': {'type': 'message', 'content': []}},
            {'type': 'response.output_item.done', 'item': {'type': 'function_call', 'id': 'fc_1', 'call_id': 'call_1',
                                                           'name': 'connector_mail_search', 'arguments': '{"query":"y"}'}},
            {'type': 'response.completed', 'response': {'usage': {
                'input_tokens': 11, 'output_tokens': 4, 'input_tokens_details': {'cached_tokens': 3}}}})
        events = await self.events()
        path, _, wire = self.seen[-1]
        self.assertEqual((path, wire['instructions'], wire['store'], wire['max_output_tokens'], wire['tools'][0]['name']),
                         ('/v1/responses', 'Be brief.', False, 1024, 'connector_mail_search'))
        self.assertEqual(wire['input'], [{'type': 'message', 'role': 'user',
                                          'content': [{'type': 'input_text', 'text': 'Find mail.'}]}])
        call = next(e['item'] for e in events if e['type'] == 'response.output_item.done')
        self.assertEqual((call['name'], call['arguments']), ('connector.mail.search', {'query': 'y'}))
        self.assertEqual(events[-1]['response'], {'usage': {'input_tokens': 11, 'output_tokens': 4},
                                                  'cache': {'read': 3, 'write': 0}})
        self.assertNotIn('SEALED', json.dumps(events))
        # The next round replays the sealed reasoning before the response it came from, without item ids.
        self.context['messages'] += [
            {'role': 'assistant', 'content': 'Searching.'},
            {'role': 'assistant', 'tool_calls': [{'id': call['call_id'], 'type': 'function',
             'function': {'name': call['name'], 'arguments': call['arguments']}}]},
            {'role': 'tool', 'tool_call_id': call['call_id'], 'name': call['name'], 'content': 'none'}]
        self.body = frames({'type': 'response.output_text.delta', 'delta': 'No mail.'},
                           {'type': 'response.completed', 'response': {
                               'usage': {'input_tokens': 20, 'output_tokens': 2,
                                         'input_tokens_details': {'cached_tokens': 3, 'cache_write_tokens': 2}}}})
        replay_events = await self.events()
        self.assertEqual(replay_events[-1]['type'], 'response.completed')
        self.assertEqual(replay_events[-1]['response'].get('cache'), {'read': 3, 'write': 2})
        replay = self.seen[-1][2]['input']
        self.assertEqual([item['type'] for item in replay],
                         ['message', 'reasoning', 'message', 'function_call', 'function_call_output'])
        self.assertEqual(replay[1], {'type': 'reasoning', 'encrypted_content': 'SEALED', 'summary': []})
        self.assertEqual((replay[3]['call_id'], replay[4]['call_id']), (call['call_id'], call['call_id']))
        # The rounds of one member name one prompt cache by a digest; without a member none is named.
        self.assertNotIn('prompt_cache_key', self.seen[-1][2])
        named = []
        for scope in (('tenant', 'member'), ('tenant', 'member'), ('other', 'member'), ('tenant', 'other')):
            self.transport.cache_scope = scope
            await self.events()
            named.append(self.seen[-1][2]['prompt_cache_key'])
        self.assertEqual((named[0], len(set(named))), (named[1], 3))
        self.assertRegex(named[0], '^[0-9a-f]{32}$')
        # Native x_search on a Grok endpoint routes via /v1/responses with max_output_tokens, injects
        # {"type": "x_search"} even on a plain-chat round, and decodes server tool items only when opted in.
        xai_ep = {**ENDPOINT, 'base_url': 'https://api.x.ai', 'model': 'grok-4.7', 'x_search': True}
        xai_prof = OpenAIProfile(xai_ep)
        self.assertTrue((xai_prof.responses and xai_prof.x_search and '+x-search' in xai_prof.version))
        plain_payload, _, _ = xai_prof.request({'instructions': 'Be brief.', 'tools': [],
                                                'messages': [{'role': 'user', 'content': 'What is trending on X?'}]})
        xai_transport = OpenAITransport(xai_ep, xai_prof)
        xai_transport.cache_scope = ('tenant', 'member')
        xai_wire = xai_transport._wire(plain_payload)
        self.assertNotIn('prompt_cache_key', xai_wire)  # Another server can refuse a field that it does not know.
        self.assertEqual((xai_transport._path(plain_payload), xai_wire['tools'], xai_wire['tool_choice'],
                          xai_wire['max_output_tokens']),
                         ('/v1/responses', [{'type': 'x_search'}], 'auto', 1024))
        dec = xai_transport._decoder('scope-xsearch', plain_payload)
        self.assertTrue(dec.allow_server_tools)
        dec_events = dec.feed(frames(
            {'type': 'response.output_item.done', 'item': {'type': 'x_search_call', 'id': 'xs_1', 'status': 'completed'}},
            {'type': 'response.output_item.done', 'item': {'type': 'web_search_call', 'id': 'ws_1', 'status': 'completed'}},
            {'type': 'response.output_text.delta', 'delta': 'Trending now.'},
            {'type': 'response.completed', 'response': {'usage': {'input_tokens': 10, 'output_tokens': 5}}},
        ))
        self.assertEqual((dec.server_tool_calls, dec_events[-1]['type']), (2, 'response.completed'))
        # Tool-free calls (tool_choice='none') do not inject x_search or admit server tool items.
        no_tool_payload, _, _ = xai_prof.request({'instructions': 'Check ending.', 'tools': [],
                                                  'messages': [{'role': 'user', 'content': 'Done?'}]}, allow_tools=False)
        no_tool_wire = xai_transport._wire(no_tool_payload)
        self.assertFalse(('tools' in no_tool_wire or 'tool_choice' in no_tool_wire))
        self.assertFalse(xai_transport._decoder('scope-notool', no_tool_payload).allow_server_tools)
        from .openai_model import ResponsesDecoder
        for bad_item in ({'type': 'x_search_call', 'id': 'xs_2'}, {'type': 'custom_tool_call', 'id': 'ct_1'}):
            with self.assertRaises(ProviderDenied):
                ResponsesDecoder('scope-strict', {'connector.mail.search'},
                                 allow_server_tools=(bad_item['type'] == 'custom_tool_call')).feed(
                    frames({'type': 'response.output_item.done', 'item': bad_item}))


    async def test_refusal_and_content_filter_are_named_denials_without_provider_text(self):
        for body, message in ((sse(chunk({'refusal': 'PRIVATE-REFUSAL'}), chunk(finish='stop'),
                                   chunk(usage={'prompt_tokens': 1, 'completion_tokens': 1})),
                               'refused'),
                              (sse(chunk({'content': 'partial'}), chunk(finish='content_filter'),
                                   chunk(usage={'prompt_tokens': 1, 'completion_tokens': 1})),
                               'filtered')):
            with self.subTest(message=message):
                self.body = body
                with self.assertRaises(ProviderDenied) as caught:
                    await self.events()
                self.assertIn(message, str(caught.exception))
                self.assertNotIn('PRIVATE-REFUSAL', str(caught.exception))

    async def test_answer_only_request_reaches_the_provider_with_tool_history(self):
        await super().test_answer_only_request_reaches_the_provider_with_tool_history()
        self.assertIn('max_completion_tokens', self.seen[-1][2])

    # These inherited scenarios belong to the vLLM fixture above. Non-callable
    # overrides exclude them from discovery without running empty HTTP fixtures.
    test_discovery_bearer_stream_and_keyless_flow_ignore_additive_metadata = None
    test_missing_model_auth_failure_redirect_and_incomplete_stream_fail = None
    test_fragmented_tool_calls_feed_a_followup_round = None
    test_four_workers_can_send_concurrently_without_a_host_gate = None


class OpenAIAPIPresentationTests(TestCase):
    def test_the_vllm_wire_is_unchanged_and_sampling_is_refused_on_the_openai_api(self):
        from unittest.mock import patch
        from .model_family import FAMILIES, MEMBERS, Presentation
        from .openai_model import OPENAI_API_BASE
        self.assertEqual(OpenAIProfile(ENDPOINT).version, 'endpoint-r1-openai-v1')
        api = {**ENDPOINT, 'base_url': OPENAI_API_BASE, 'model': 'gpt-synthetic-1'}
        with patch.dict(MEMBERS['openai-api'], {'gpt-synthetic-1': 'gpt-synthetic'}), patch.dict(
                FAMILIES, {('openai-api', 'gpt-synthetic'): Presentation('gpt-synthetic', 1, temperature=0.2)}):
            with self.assertRaises(ProviderDenied):
                OpenAIProfile(api)
        with patch.dict(MEMBERS['openai-api'], {'gpt-synthetic-1': 'gpt-synthetic'}), patch.dict(
                FAMILIES, {('openai-api', 'gpt-synthetic'): Presentation('gpt-synthetic', 1, direct_host_tools=True)}):
            self.assertEqual(OpenAIProfile(api).version, 'endpoint-r1-openai-api-v1+gpt-synthetic-r1')
        # GPT-6.1 and GPT-6.2 take the Responses API from their family, with medium reasoning effort,
        # hybrid direct preloading of up to 5 host tools (ADR 0119), and the platform round limit.
        for model in ('gpt-6.1-sol', 'gpt-6.2-sol', 'gpt-6.2-astra'):
            prof = OpenAIProfile({**api, 'model': model})
            self.assertEqual((prof.responses, prof.presentation.round_limit, prof.presentation.reasoning_effort,
                              prof.presentation.host_preload_count, prof.version),
                             (True, 100, 'medium', 5, 'endpoint-r1-openai-api-v1+gpt-responses-r4'))
        # The GPT-6 Luna family uses the Responses API too, with no reasoning; GPT-5.5 stays on Chat Completions.
        for model in ('gpt-6-luna', 'gpt-6-sol', 'gpt-5.6-luna'):
            prof = OpenAIProfile({**api, 'model': model})
            self.assertEqual((prof.responses, prof.presentation.reasoning_effort), (True, 'none'))
        self.assertFalse(OpenAIProfile({**api, 'model': 'gpt-5.5'}).responses)
        self.assertTrue(OpenAIProfile({**api, 'model': 'gpt-6-astra'}).responses)
        unlisted = OpenAIProfile({**api, 'model': 'gpt-6.9-unlisted'})
        self.assertEqual((unlisted.responses, unlisted.version), (True, 'endpoint-r1-openai-api-v1'))
        # ADR 0289: a model that reads images gets the member's images as image_url parts, and on the
        # Responses API as input_image parts. The size check counts an image as IMAGE_TOKENS, not its base64.
        import base64
        from .remote_llama import IMAGE_TOKENS
        from .model_protocol import encode_context, image_count
        url = 'data:image/png;base64,' + base64.b64encode(b'\x89PNG\r\n\x1a\n' + b'0' * 300000).decode()
        asked = {'instructions': 'Host.', 'tools': [], 'messages': [{'role': 'user', 'content': 'What is this?', 'images': [
            {'media_type': 'image/png', 'data': url.split(',', 1)[1]}]}]}
        with self.assertRaises(ProviderDenied):
            OpenAIProfile(ENDPOINT).request(asked)  # a model that does not read images refuses them
        vision = OpenAIProfile({**ENDPOINT, 'images': True})
        payload, bound, _ = vision.request(asked)
        self.assertEqual(payload['messages'][1]['content'], [{'type': 'image_url', 'image_url': {'url': url}},
                                                             {'type': 'text', 'text': 'What is this?'}])
        self.assertEqual((bound < IMAGE_TOKENS + 1000, vision.version.endswith('+images')), (True, True))
        # Large OpenAI image data URLs digest cleanly in encode_context for audit without hitting MAX_STRING_BYTES.
        self.assertEqual(image_count(payload), 1)
        chat_digest = encode_context(payload)
        other_url = 'data:image/png;base64,' + base64.b64encode(b'\x89PNG\r\n\x1a\n' + b'1' * 300000).decode()
        other_payload, _, _ = vision.request({**asked, 'messages': [{'role': 'user', 'content': 'What is this?', 'images': [
            {'media_type': 'image/png', 'data': other_url.split(',', 1)[1]}]}]})
        self.assertNotEqual(chat_digest, encode_context(other_payload))
        sol = {**api, 'model': 'gpt-6.1-sol', 'images': True}
        payload, _, _ = OpenAIProfile(sol).request(asked)
        responses_wire = OpenAITransport(sol, OpenAIProfile(sol))._wire(payload)
        self.assertEqual(responses_wire['input'][0]['content'],
                         [{'type': 'input_image', 'image_url': url}, {'type': 'input_text', 'text': 'What is this?'}])
        self.assertEqual(image_count(responses_wire), 1)
        responses_encoded = encode_context(responses_wire)
        self.assertIn(b'data:image/png;sha256:', responses_encoded)
        self.assertNotIn(url.encode(), responses_encoded)
        # A tool result's images follow every result of its round, in a user message that names the call.
        first, second = str(uuid4()), str(uuid4())
        looked = {'instructions': 'Host.', 'tools': [TOOL], 'messages': [
            {'role': 'user', 'content': 'Check the page.'},
            {'role': 'assistant', 'tool_calls': [
                {'id': call, 'type': 'function', 'function': {'name': 'test_number', 'arguments': {}}}
                for call in (first, second)]},
            {'role': 'tool', 'tool_call_id': first, 'name': 'test_number', 'content': 'Shown.',
             'images': asked['messages'][0]['images']},
            {'role': 'tool', 'tool_call_id': second, 'name': 'test_number', 'content': '7'}]}
        with self.assertRaises(ProviderDenied):
            OpenAIProfile(ENDPOINT).request(looked)
        self.assertEqual((OpenAIProfile(ENDPOINT).accepts_tool_images, vision.accepts_tool_images), (False, True))
        payload, bound, _ = vision.request(looked)
        self.assertEqual([message['role'] for message in payload['messages']], ['system', 'user', 'assistant',
                                                                                'tool', 'tool', 'user'])
        self.assertEqual(payload['messages'][-1]['content'], [{'type': 'image_url', 'image_url': {'url': url}}, {
            'type': 'text', 'text': f'[Host: the images of the test_number result for call {first}.]'}])
        self.assertLess(bound, IMAGE_TOKENS + 1000)
        # OpenAI-compatible endpoints (such as OpenRouter) alias dotted tool names on the wire
        # including in final answer-only rounds whose `tools` list is hidden but `tool_calls` remain in history.
        openrouter = {**ENDPOINT, 'base_url': 'https://openrouter.ai/api/v1'}
        dotted = {'type': 'function', 'function': {'name': 'connector.mail.search', 'description': 'Search mail.',
                  'parameters': {'type': 'object', 'properties': {'query': {'type': 'string'}},
                                 'required': ['query'], 'additionalProperties': False}}}
        or_profile = OpenAIProfile(openrouter)
        or_transport = OpenAITransport(openrouter, or_profile)
        or_payload, _, _ = or_profile.request({'instructions': 'Host.', 'tools': [dotted], 'messages': [
            {'role': 'user', 'content': 'Search.'},
            {'role': 'assistant', 'tool_calls': [{'id': first, 'type': 'function',
             'function': {'name': 'connector.mail.search', 'arguments': {'query': 'x'}}}]},
            {'role': 'tool', 'tool_call_id': first, 'name': 'connector.mail.search', 'content': 'ok'}]})
        self.assertEqual(or_payload['tools'][0]['function']['name'], 'connector.mail.search')
        or_wire = or_transport._wire(or_payload)
        self.assertEqual(or_wire['tools'][0]['function']['name'], 'connector_mail_search')
        self.assertEqual(or_wire['messages'][-2]['tool_calls'][0]['function']['name'], 'connector_mail_search')
        # Kimi continues with a tool call only after IDs of its own form; another model keeps the host's IDs.
        kimi = {**openrouter, 'model': 'moonshotai/kimi-k2.5'}
        kimi_profile = OpenAIProfile(kimi)
        steps = []
        for call in (first, second):
            steps += [{'role': 'assistant', 'tool_calls': [{'id': call, 'type': 'function', 'function': {
                'name': 'connector.mail.search', 'arguments': {'query': 'x'}}}]},
                {'role': 'tool', 'tool_call_id': call, 'name': 'connector.mail.search', 'content': 'ok'}]
        kimi_payload, _, _ = kimi_profile.request({'instructions': 'Host.', 'tools': [dotted], 'messages': [
            {'role': 'user', 'content': 'Search.'}, *steps]})

        def ids(messages):
            return [message.get('tool_call_id') or message['tool_calls'][0]['id'] for message in messages[-4:]]

        self.assertEqual(ids(OpenAITransport(kimi, kimi_profile)._wire(kimi_payload)['messages']),
                         [f'functions.connector_mail_search:{number}' for number in (0, 0, 1, 1)])
        self.assertEqual(ids(kimi_payload['messages']), [first, first, second, second])
        self.assertEqual(or_wire['messages'][-1]['tool_call_id'], first)
        hidden = {**or_payload, 'tools': [], 'tool_choice': 'none'}
        hidden_wire = or_transport._wire(hidden)
        self.assertNotIn('tools', hidden_wire)
        self.assertEqual(hidden_wire['messages'][-2]['tool_calls'][0]['function']['name'], 'connector_mail_search')
        self.assertIsNone(or_transport._decoder('scope-hidden', hidden).declared_tools)


class OpenAIAPIServerSettingTests(TestCase):
    def test_openai_api_sends_reasoning_effort_on_the_provider_wire(self):
        from unittest.mock import patch
        from .model_family import FAMILIES, MEMBERS, Presentation
        from .openai_model import OPENAI_API_BASE
        api = {**ENDPOINT, 'base_url': OPENAI_API_BASE, 'model': 'gpt-synthetic-1'}
        with patch.dict(MEMBERS['openai-api'], {'gpt-synthetic-1': 'gpt-synthetic'}), patch.dict(
                FAMILIES, {('openai-api', 'gpt-synthetic'): Presentation('gpt-synthetic', 1, reasoning_effort='none', chat_completions=True)}):
            profile = OpenAIProfile(api)
        payload, _, _ = profile.request({'instructions': 'Host instructions.',
                                         'messages': [{'role': 'user', 'content': 'hello'}], 'tools': []})
        wire = OpenAITransport(api, profile)._wire(payload)
        self.assertEqual(wire['reasoning_effort'], 'none')
        self.assertNotIn('chat_template_kwargs', wire)
        # An administrator's effort replaces the family's, only inside the family's declared levels.
        from .model_family import ADMIN_EFFORTS
        with patch.dict(MEMBERS['openai-api'], {'gpt-synthetic-1': 'gpt-synthetic'}), patch.dict(
                FAMILIES, {('openai-api', 'gpt-synthetic'): Presentation('gpt-synthetic', 1, reasoning_effort='none', chat_completions=True)}), \
                patch.dict(ADMIN_EFFORTS, {('openai-api', 'gpt-synthetic'): ('none', 'high')}):
            high = OpenAIProfile({**api, 'effort': 'high'})
            with self.assertRaises(ProviderDenied):
                OpenAIProfile({**api, 'effort': 'low'})
        payload, _, _ = high.request({'instructions': 'Host instructions.',
                                      'messages': [{'role': 'user', 'content': 'hello'}], 'tools': []})
        self.assertEqual(OpenAITransport(api, high)._wire(payload)['reasoning_effort'], 'high')
        self.assertTrue(high.version.endswith('+effort-high'))
        # ADR 0289 section 9: a self-hosted model with no family takes the administrator's level, at the top
        # level for Ollama and vLLM and in the template fields for llama-server; it has no xhigh.
        local = OpenAIProfile({**ENDPOINT, 'effort': 'none'})
        payload, _, _ = local.request({'instructions': 'Host instructions.',
                                       'messages': [{'role': 'user', 'content': 'hello'}], 'tools': []})
        wire = OpenAITransport(ENDPOINT, local)._wire(payload)
        self.assertEqual((wire['reasoning_effort'], wire['chat_template_kwargs']), ('none', {'reasoning_effort': 'none'}))
        self.assertNotIn('reasoning_effort', OpenAITransport(ENDPOINT, OpenAIProfile(ENDPOINT))._wire(payload | {
            'chat_template_kwargs': {}}))
        with self.assertRaises(ProviderDenied):
            OpenAIProfile({**ENDPOINT, 'effort': 'xhigh'})
        # Responses API reasoning models refuse `none` directly and truncate via `lean_template` to `low`.
        for model in ('gpt-6.2-sol', 'gpt-6-astra'):
            with self.assertRaises(ProviderDenied):
                OpenAIProfile({**api, 'model': model, 'effort': 'none'})
        sol_low = OpenAIProfile({**api, 'model': 'gpt-6.2-sol', 'effort': 'low'})
        sol_payload, _, _ = sol_low.request({'instructions': 'Host instructions.',
                                             'messages': [{'role': 'user', 'content': 'hello'}], 'tools': []})
        sol_wire = OpenAITransport({**api, 'model': 'gpt-6.2-sol', 'effort': 'low'}, sol_low)._wire(sol_payload)
        self.assertEqual((sol_wire['reasoning'], sol_wire['include'], sol_low.lean_template()),
                         ({'effort': 'low'}, ['reasoning.encrypted_content'], {'reasoning_effort': 'low'}))
        # When a Responses API family ever sets reasoning_effort `none`, encrypted reasoning is not requested.
        with patch.dict(MEMBERS['openai-api'], {'gpt-synthetic-1': 'gpt-synthetic'}), patch.dict(
                FAMILIES, {('openai-api', 'gpt-synthetic'): Presentation('gpt-synthetic', 1, reasoning_effort='none')}):
            resp_none = OpenAIProfile(api)
            resp_payload, _, _ = resp_none.request({'instructions': 'Host instructions.',
                                                    'messages': [{'role': 'user', 'content': 'hello'}], 'tools': []})
            resp_wire = OpenAITransport(api, resp_none)._wire(resp_payload)
        self.assertEqual(resp_wire['reasoning'], {'effort': 'none'})
        self.assertNotIn('include', resp_wire)

        # AWS EventStream binary framing, BedrockProfileV2, BedrockStreamDecoder, and BedrockTransport.
        import struct
        import zlib
        from unittest.mock import patch
        from .aws_eventstream import EventStreamDecoder, EventStreamError
        from .bedrock_model import BedrockProfileV2, BedrockStreamDecoder, BedrockTransport
        from .denials import NoEffectDiagnosticDenied
        from .remote_llama import ModelStreamSelectionDenied

        def encode_frame(hdrs, payload):
            hbuf = bytearray()
            for k, v in hdrs:
                kb = k.encode('utf-8')
                hbuf.append(len(kb))
                hbuf.extend(kb)
                if isinstance(v, tuple):
                    htype, raw_val = v
                    hbuf.append(htype)
                    hbuf.extend(raw_val)
                else:
                    vb = v.encode('utf-8')
                    hbuf.append(7)
                    hbuf.extend(struct.pack('!H', len(vb)))
                    hbuf.extend(vb)
            total_len = 12 + len(hbuf) + len(payload) + 4
            prelude = struct.pack('!II', total_len, len(hbuf))
            prelude_crc = zlib.crc32(prelude) & 0xFFFFFFFF
            body = prelude + struct.pack('!I', prelude_crc) + bytes(hbuf) + payload
            msg_crc = zlib.crc32(body) & 0xFFFFFFFF
            return body + struct.pack('!I', msg_crc)

        sample_uuid = bytes(range(16))
        all_types_frame = encode_frame([
            ('b1', (0, b'')), ('b0', (1, b'')),
            ('i8', (2, struct.pack('!b', -5))), ('i16', (3, struct.pack('!h', -300))),
            ('i32', (4, struct.pack('!i', 123456))), ('i64', (5, struct.pack('!q', -9876543210))),
            ('by', (6, struct.pack('!H', 3) + b'abc')),
            ('st', (7, struct.pack('!H', 2) + b'hi')),
            ('ts', (8, struct.pack('!q', 1700000000000))),
            ('uu', (9, sample_uuid)),
        ], b'{"ok":true}')
        es = EventStreamDecoder()
        frames = []
        for idx in range(0, len(all_types_frame), 5):
            frames.extend(es.feed(all_types_frame[idx:idx + 5]))
        es.finish()
        self.assertEqual(len(frames), 1)
        self.assertEqual((frames[0][0]['b1'], frames[0][0]['b0'], frames[0][0]['i8'],
                          frames[0][0]['i16'], frames[0][0]['i32'], frames[0][0]['i64'],
                          frames[0][0]['by'], frames[0][0]['st'], frames[0][0]['ts']),
                         (True, False, -5, -300, 123456, -9876543210, b'abc', 'hi', 1700000000000))
        self.assertEqual(frames[0][1], b'{"ok":true}')
        # CRC32 mismatch and EOF truncation fail closed.
        bad_prelude = bytearray(all_types_frame)
        bad_prelude[8] ^= 1
        with self.assertRaises(EventStreamError):
            EventStreamDecoder().feed(bytes(bad_prelude))
        bad_msg = bytearray(all_types_frame)
        bad_msg[-1] ^= 1
        with self.assertRaises(EventStreamError):
            EventStreamDecoder().feed(bytes(bad_msg))
        trunc = EventStreamDecoder()
        trunc.feed(all_types_frame[:10])
        with self.assertRaises(EventStreamError):
            trunc.finish()

        bedrock_ep = {
            'revision': 3, 'label': 'Bedrock', 'kind': 'bedrock',
            'base_url': 'https://bedrock-runtime.us-east-1.amazonaws.com',
            'model': 'anthropic.claude-sonnet-4-5-20250929-v1:0',
            'context_tokens': 200000, 'max_output_tokens': 4096, 'digest': None, 'key': KEY,
            'prompt_cache': True, 'images': True,
        }
        profile = BedrockProfileV2(bedrock_ep, preserves_thinking=True)
        self.assertTrue(profile.enable_prompt_cache())
        c1, c2 = str(uuid4()), str(uuid4())
        dotted_tool = {'type': 'function', 'function': {
            'name': 'connector.mail.search', 'description': 'Search mail.',
            'parameters': {'type': 'object', 'properties': {'q': {'type': 'string'}},
                           'required': ['q'], 'additionalProperties': False},
        }}
        img_b64 = base64.b64encode(b'\x89PNG\r\n\x1a\n' + b'0' * 16).decode()
        ctx = {
            'instructions': 'Host prompt.',
            'tools': [dotted_tool],
            'messages': [
                {'role': 'user', 'content': 'First user.', 'images': [{'media_type': 'image/png', 'data': img_b64}]},
                {'role': 'user', 'content': 'Second user.'},
                {'role': 'assistant', 'content': 'Checking.'},
                {'role': 'assistant', 'tool_calls': [
                    {'id': c1, 'type': 'function', 'function': {'name': 'connector.mail.search', 'arguments': {'q': 'a'}}},
                    {'id': c2, 'type': 'function', 'function': {'name': 'connector.mail.search', 'arguments': {'q': 'b'}}},
                ]},
                {'role': 'tool', 'tool_call_id': c1, 'name': 'connector.mail.search', 'content': 'r1',
                 'images': [{'media_type': 'image/png', 'data': img_b64}]},
                {'role': 'tool', 'tool_call_id': c2, 'name': 'connector.mail.search', 'content': 'r2'},
                {'role': 'user', 'content': '<platform_runtime>round 2</platform_runtime>'},
            ],
        }
        payload, bound, total_res = profile.request(ctx, allow_tools=False)
        self.assertLessEqual(total_res, profile.context_tokens)
        self.assertEqual(payload['inferenceConfig'], {'maxTokens': 4096})
        self.assertEqual(payload['system'], [{'text': 'Host prompt.'}, {'cachePoint': {'type': 'default'}}])
        # Strict user/assistant alternation & toolConfig preserved when history contains tool blocks.
        self.assertEqual([m['role'] for m in payload['messages']], ['user', 'assistant', 'user'])
        self.assertIn('toolConfig', payload)
        self.assertIs(payload.get('allow_tools'), False)
        self.assertEqual(payload['toolConfig']['tools'][0]['toolSpec']['name'], 'connector_mail_search')
        self.assertEqual(payload['messages'][0]['content'][0], {'image': {'format': 'png', 'source': {'bytes': img_b64}}})
        # Amazon Nova refuses a cache point after a tool result; it takes one after a text.
        nova = BedrockProfileV2({**bedrock_ep, 'model': 'us.amazon.nova-2-lite-v1:0'})
        self.assertTrue(nova.enable_prompt_cache())
        for model_profile, pointed in ((profile, {'text', 'toolResult'}), (nova, {'text'})):
            sent = model_profile.request(ctx)[0]
            before = [content[i - 1] for content in (sent['system'], *(m['content'] for m in sent['messages']))
                      for i, block in enumerate(content) if 'cachePoint' in block]
            self.assertEqual({next(iter(block)) for block in before}, pointed)
        # Even when tools=[] and history has closed tool blocks, fallback toolConfig is retained
        # and marked allow_tools=False so history-only tools cannot be called as live tools.
        closed_hist_payload, _, _ = profile.request({
            'instructions': 'Host.', 'tools': [],
            'messages': [
                {'role': 'user', 'content': 'Hi'},
                {'role': 'assistant', 'tool_calls': [
                    {'id': c1, 'type': 'function', 'function': {'name': 'closed_tool', 'arguments': {'x': 1}}}]},
                {'role': 'tool', 'tool_call_id': c1, 'name': 'closed_tool', 'content': 'ok'},
            ],
        }, allow_tools=True, closed_tools=('closed_tool', 'tool_unavailable'))
        self.assertEqual(closed_hist_payload['toolConfig']['tools'][0]['toolSpec']['name'], 'closed_tool')
        self.assertIs(closed_hist_payload.get('allow_tools'), False)
        # Whitespace-only user/tool text never emits blank {'text': '   '} blocks that Bedrock rejects.
        blank_payload, _, _ = profile.request({
            'instructions': 'Host.', 'tools': [dotted_tool],
            'messages': [
                {'role': 'user', 'content': '   '},
                {'role': 'assistant', 'tool_calls': [
                    {'id': c1, 'type': 'function', 'function': {'name': 'connector.mail.search', 'arguments': {'q': 'a'}}}]},
                {'role': 'tool', 'tool_call_id': c1, 'name': 'connector.mail.search', 'content': ' \n '},
            ],
        })
        self.assertEqual(blank_payload['messages'][0]['content'][0], {'text': '(empty)'})
        self.assertEqual(blank_payload['messages'][2]['content'][0]['toolResult']['content'], [{'text': '(empty)'}])
        # When allow_tools=False and no tool history, toolConfig is omitted.
        no_tools_payload, _, _ = profile.request({'instructions': 'Host.', 'tools': [dotted_tool],
                                                  'messages': [{'role': 'user', 'content': 'Hi'}]}, allow_tools=False)
        self.assertNotIn('toolConfig', no_tools_payload)
        # Images refused when endpoint lacks images=True.
        no_img_profile = BedrockProfileV2({k: v for k, v in bedrock_ep.items() if k != 'images'})
        with self.assertRaises(ProviderDenied):
            no_img_profile.request({'instructions': 'Host.', 'tools': [],
                                    'messages': [{'role': 'user', 'content': 'Hi',
                                                  'images': [{'media_type': 'image/png', 'data': img_b64}]}]})

        # BedrockStreamDecoder: thinking + tool call + cache usage accounting + replay + exception frame.
        def ev(event_type, obj):
            return encode_frame([(':message-type', 'event'), (':event-type', event_type),
                                 (':content-type', 'application/json')], json.dumps(obj).encode())

        dec = BedrockStreamDecoder('scope1', {'connector_mail_search': 'connector.mail.search'},
                                   model=profile.model, cache=True, thinking=True)
        stream_bytes = (
            ev('messageStart', {'role': 'assistant'})
            + ev('contentBlockDelta', {'contentBlockIndex': 0, 'delta': {'reasoningContent': {'text': 'thinking ', 'signature': 'sig123'}}})
            + ev('contentBlockStop', {'contentBlockIndex': 0})
            + ev('contentBlockDelta', {'contentBlockIndex': 1, 'delta': {'text': 'Running tool.'}})
            + ev('contentBlockStop', {'contentBlockIndex': 1})
            + ev('contentBlockStart', {'contentBlockIndex': 2, 'start': {'toolUse': {'toolUseId': 'tu-1', 'name': 'connector_mail_search'}}})
            + ev('contentBlockDelta', {'contentBlockIndex': 2, 'delta': {'toolUse': {'input': '{"q":"hello"}' }}})
            + ev('contentBlockStop', {'contentBlockIndex': 2})
            + ev('messageStop', {'stopReason': 'tool_use'})
            + ev('metadata', {'usage': {'inputTokens': 100, 'outputTokens': 25,
                                        'cacheReadInputTokens': 400, 'cacheWriteInputTokens': 50}})
        )
        events = dec.feed(stream_bytes)
        dec.finish()
        self.assertEqual([e['type'] for e in events],
                         ['response.output_text.delta', 'response.output_item.done', 'response.completed'])
        self.assertEqual(events[-1]['response']['usage'], {'input_tokens': 550, 'output_tokens': 25})
        self.assertEqual(events[-1]['response']['cache'], {'read': 400, 'write': 50})
        from .model_ledger import round_cache
        self.assertEqual(round_cache(events[-1]['response']['cache'], events[-1]['response']['usage']),
                         {'read': 400, 'write': 50})
        # Replay stored thinking blocks into next round's assistant message.
        profile.remember_tool_response(dec.provider_blocks, dec.call_mappings)
        replayed_call_id = next(iter(dec.call_mappings))
        replay_ctx = {
            'instructions': 'Host prompt.',
            'tools': [dotted_tool],
            'messages': [
                {'role': 'user', 'content': 'Go.'},
                {'role': 'assistant', 'content': 'Running tool.'},
                {'role': 'assistant', 'tool_calls': [
                    {'id': replayed_call_id, 'type': 'function',
                     'function': {'name': 'connector.mail.search', 'arguments': {'q': 'hello'}}}]},
                {'role': 'tool', 'tool_call_id': replayed_call_id, 'name': 'connector.mail.search', 'content': 'done'},
            ],
        }
        r_payload, _, _ = profile.request(replay_ctx)
        self.assertIn('reasoningContent', r_payload['messages'][1]['content'][0])
        # Oversized tool call on non-thinking decoder emits oversized marker instead of raising.
        non_thinking = BedrockStreamDecoder('scope2', {'t': 't'}, model=profile.model, thinking=False)
        oversized_stream = (
            ev('messageStart', {'role': 'assistant'})
            + ev('contentBlockStart', {'contentBlockIndex': 0, 'start': {'toolUse': {'toolUseId': 'tu-big', 'name': 't'}}})
            + ev('contentBlockDelta', {'contentBlockIndex': 0, 'delta': {'toolUse': {'input': 'x' * 70000}}})
            + ev('contentBlockStop', {'contentBlockIndex': 0})
            + ev('messageStop', {'stopReason': 'tool_use'})
            + ev('metadata', {'usage': {'inputTokens': 10, 'outputTokens': 5}})
        )
        ov_events = non_thinking.feed(oversized_stream)
        self.assertTrue(ov_events[0]['item']['oversized'])
        # Exception frame fails closed.
        exc_frame = encode_frame([(':message-type', 'exception'), (':exception-type', 'internalServerException')],
                                 b'{"message":"bad"}')
        with self.assertRaises(ProviderDenied):
            BedrockStreamDecoder('s3', {}, model=profile.model).feed(exc_frame)
        # Pre-start throttlingException frame becomes a retryable rate-limit denial; post-start stays non-retryable.
        throttle_frame = encode_frame([(':message-type', 'exception'), (':exception-type', 'throttlingException')],
                                      b'{"message":"slow down"}')
        with self.assertRaises(NoEffectDiagnosticDenied) as stream_throttle:
            BedrockStreamDecoder('s4', {}, model=profile.model).feed(throttle_frame)
        self.assertEqual(stream_throttle.exception.diagnostic['code'], 'provider-rate-limit')
        self.assertTrue(getattr(stream_throttle.exception, 'retryable_provider_refusal', False))
        started_dec = BedrockStreamDecoder('s5', {}, model=profile.model)
        started_dec.feed(ev('messageStart', {'role': 'assistant'}))
        with self.assertRaises(ProviderDenied) as late_throttle:
            started_dec.feed(throttle_frame)
        self.assertFalse(getattr(late_throttle.exception, 'retryable_provider_refusal', False))

        # BedrockTransport HTTP 200, 403/429 (NoEffectDiagnosticDenied), 503 (ModelStreamSelectionDenied), settle().
        transport = BedrockTransport(bedrock_ep, profile, sock_read_timeout=5)
        cred = {
            'access_key_id': 'TESTBEDROCKKEY000001', 'secret_access_key': 'test-secret',
            'session_token': None, 'provider_workspace': KEY['provider_workspace'],
            'key_id': KEY['key_id'], 'key_version': KEY['key_version'],
        }

        async def run_transport_case(status, content_type, chunks, hdrs=None, req_payload=no_tools_payload):
            class FakeResp:
                def __init__(self):
                    self.status = status
                    self.content_type = content_type
                    self.headers = hdrs or {}

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *a):
                    return False

                @property
                def content(self):
                    class C:
                        async def iter_chunked(self, n):
                            for c in chunks:
                                yield c
                    return C()

            class FakeSess:
                def __init__(self, *a, **kw):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *a):
                    return False

                def post(self, *a, **kw):
                    return FakeResp()

            with patch('aiohttp.ClientSession', FakeSess):
                out = [event async for event in transport.events(req_payload, dict(cred))]
                self.assertTrue(await transport.settle(timeout=5))
                return out

        ok_stream = (
            ev('messageStart', {'role': 'assistant'})
            + ev('contentBlockDelta', {'contentBlockIndex': 0, 'delta': {'text': 'Hello Bedrock'}})
            + ev('contentBlockStop', {'contentBlockIndex': 0})
            + ev('messageStop', {'stopReason': 'end_turn'})
            + ev('metadata', {'usage': {'inputTokens': 20, 'outputTokens': 5}})
        )
        ok_events = asyncio.run(run_transport_case(200, 'application/vnd.amazon.eventstream', [ok_stream]))
        self.assertEqual([e['type'] for e in ok_events], ['response.output_text.delta', 'response.completed'])
        # On an allow_tools=False round with toolConfig retained for history, a toolUse is not accepted as declared.
        disallowed_tool_stream = (
            ev('messageStart', {'role': 'assistant'})
            + ev('contentBlockStart', {'contentBlockIndex': 0, 'start': {'toolUse': {'toolUseId': 'tu-x', 'name': 'connector_mail_search'}}})
            + ev('contentBlockDelta', {'contentBlockIndex': 0, 'delta': {'toolUse': {'input': '{"q":"x"}'}}})
            + ev('contentBlockStop', {'contentBlockIndex': 0})
            + ev('messageStop', {'stopReason': 'tool_use'})
            + ev('metadata', {'usage': {'inputTokens': 10, 'outputTokens': 5}})
        )
        with self.assertRaises(ProviderDenied):
            asyncio.run(run_transport_case(200, 'application/vnd.amazon.eventstream', [disallowed_tool_stream],
                                           req_payload=payload))
        disallowed_mapped = asyncio.run(run_transport_case(
            200, 'application/vnd.amazon.eventstream', [disallowed_tool_stream], req_payload=closed_hist_payload))
        self.assertEqual(disallowed_mapped[0]['item']['name'], 'tool_unavailable')
        with self.assertRaises(NoEffectDiagnosticDenied) as auth_err:
            asyncio.run(run_transport_case(403, 'application/json', [b'{"message":"denied"}'],
                                           {'x-amzn-errortype': 'AccessDeniedException'}))
        self.assertEqual(auth_err.exception.diagnostic['code'], 'provider-authentication')
        with self.assertRaises(NoEffectDiagnosticDenied) as rate_err:
            asyncio.run(run_transport_case(429, 'application/json', [b'{"message":"slow down"}'],
                                           {'x-amzn-errortype': 'ThrottlingException', 'Retry-After': '4'}))
        self.assertEqual(rate_err.exception.diagnostic['code'], 'provider-rate-limit')
        self.assertTrue(getattr(rate_err.exception, 'retryable_provider_refusal', False))
        self.assertEqual(getattr(rate_err.exception, 'retry_after', None), 4.0)
        with self.assertRaises(NoEffectDiagnosticDenied) as quota_err:
            asyncio.run(run_transport_case(429, 'application/json', [b'{"message":"quota exceeded"}'],
                                           {'x-amzn-errortype': 'ServiceQuotaExceededException'}))
        self.assertEqual(quota_err.exception.diagnostic['code'], 'provider-rate-limit')
        self.assertFalse(getattr(quota_err.exception, 'retryable_provider_refusal', False))
        with self.assertRaises(ModelStreamSelectionDenied) as srv_err:
            asyncio.run(run_transport_case(503, 'application/json', [b'{"message":"unavailable"}'],
                                           {'Retry-After': '3'}))
        self.assertEqual((srv_err.exception.status, srv_err.exception.retry_after), (503, 3.0))
        # Bedrock HTTP 408 and pre-start transient EventStream exceptions are retryable; post-start stays fatal.
        from .model_ledger import retryable_provider_refusal
        with self.assertRaises(ModelStreamSelectionDenied) as timeout_err:
            asyncio.run(run_transport_case(408, 'application/json', [b'{"message":"timeout"}'], {'Retry-After': '1'}))
        self.assertEqual((timeout_err.exception.status, timeout_err.exception.retry_after,
                          retryable_provider_refusal(timeout_err.exception)), (408, 1.0, True))
        for exc_type, expected_status in (('serviceUnavailableException', 503), ('modelStreamErrorException', 503),
                                          ('internalServerException', 500)):
            fr = encode_frame([(':message-type', 'exception'), (':exception-type', exc_type)], b'{"message":"t"}')
            with self.subTest(bedrock_exc=exc_type), self.assertRaises(ModelStreamSelectionDenied) as caught:
                BedrockStreamDecoder('s-tr', {}, model=profile.model).feed(fr)
            self.assertEqual((caught.exception.status, retryable_provider_refusal(caught.exception)),
                             (expected_status, True))
        late_dec = BedrockStreamDecoder('s-late', {}, model=profile.model)
        late_dec.feed(ev('messageStart', {'role': 'assistant'}))
        with self.assertRaises(ProviderDenied) as late_exc:
            late_dec.feed(encode_frame([(':message-type', 'exception'), (':exception-type', 'serviceUnavailableException')], b'{}'))
        self.assertFalse(retryable_provider_refusal(late_exc.exception))
        # Bedrock keeps full toolConfig on allow_tools=False with history, and transport still denies toolUse.
        cid_br = str(uuid4())
        br_ctx = {
            'instructions': 'Host prompt.', 'tools': [TOOL],
            'messages': [
                {'role': 'user', 'content': 'Search'},
                {'role': 'assistant', 'tool_calls': [{'id': cid_br, 'type': 'function', 'function': {'name': 'test_number', 'arguments': {}}}]},
                {'role': 'tool', 'tool_call_id': cid_br, 'name': 'test_number', 'content': 'ok'},
                {'role': 'user', 'content': 'Summarize'},
            ],
        }
        br_profile = BedrockProfileV2(bedrock_ep)
        br_profile.enable_prompt_cache()
        br_working, _, _ = br_profile.request(br_ctx, allow_tools=True)
        br_final, _, _ = br_profile.request(br_ctx, allow_tools=False)
        self.assertEqual((br_final['toolConfig']['tools'], br_final['allow_tools']),
                         (br_working['toolConfig']['tools'], False))
        with self.assertRaises(ProviderDenied):
            asyncio.run(run_transport_case(200, 'application/vnd.amazon.eventstream', [disallowed_tool_stream], req_payload=br_final))
