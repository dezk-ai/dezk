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
        self.status = 200
        self.models = {'data': [{'id': 'other'}, {'id': ENDPOINT['model'], 'metadata': {'new': True}}], 'extra': 1}
        self.body = sse(chunk({'content': 'OK', 'reasoning': 'metadata'}), chunk(finish='stop'),
                        chunk(usage={'prompt_tokens': 5, 'completion_tokens': 1, 'new': 7}))
        self.pause = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.redirect = False
        self.chat_error = None
        self.chat_status = 400
        self.cut = False
        async def models(request):
            self.seen.append((request.path, request.headers.get('Authorization'), None))
            if self.redirect:
                raise web.HTTPFound('/must-not-follow')
            return web.json_response(self.models, status=self.status)
        async def chat(request):
            body = await request.json()
            self.seen.append((request.path, request.headers.get('Authorization'), body))
            self.entered.set()
            if self.pause:
                await self.release.wait()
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
        await self.runner.cleanup()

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
        self.assertNotIn('chat_template_kwargs', self.seen[-1][2])
        self.assertNotIn('tools', self.seen[-1][2])
        self.assertNotIn('tool_choice', self.seen[-1][2])
        endpoint = {**self.endpoint, 'key': None}
        profile = OpenAIProfile(endpoint)
        transport = OpenAITransport(endpoint, profile)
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
        self.assertEqual((await self.events())[-1]['type'], 'response.completed')
        # Large /models catalogs (e.g. OpenRouter ~900 KiB) exceed FRAME_LIMIT (64 KiB)
        # and are bounded by PROBE_LIMIT (2 MiB) to match probe().
        self.status = 200
        self.models = {'data': [{'id': ENDPOINT['model'], 'pad': 'x' * 80_000}]}
        self.assertEqual((await self.events())[-1]['type'], 'response.completed')
        self.models = {'data': [{'id': ENDPOINT['model'], 'pad': 'x' * (2 * 1024 * 1024)}]}
        with self.assertRaises(ProviderDenied):
            await self.events()

    async def test_fragmented_tool_calls_feed_a_followup_round(self):
        self.context['tools'] = [TOOL]
        self.body = sse(chunk({'tool_calls': [{'index': 0, 'id': 'call_x', 'type': 'function',
                         'function': {'name': 'test_number', 'arguments': '{'}}]}),
                        chunk({'tool_calls': [{'index': 0, 'function': {'arguments': '}'}}]}),
                        chunk(finish='tool_calls'), chunk(usage={'prompt_tokens': 7, 'completion_tokens': 2}))
        events = await self.events()
        call = next(e['item'] for e in events if e['type'] == 'response.output_item.done')
        self.assertEqual(call['arguments'], {})
        self.context['messages'] += [{'role': 'assistant', 'tool_calls': [{'id': call['call_id'], 'type': 'function',
                                     'function': {'name': call['name'], 'arguments': {}}}]},
                                    {'role': 'tool', 'tool_call_id': call['call_id'], 'name': call['name'], 'content': '42'}]
        self.body = sse(chunk({'content': '42'}), chunk(finish='stop'), chunk(usage={'prompt_tokens': 10, 'completion_tokens': 1}))
        self.assertEqual((await self.events())[-1]['type'], 'response.completed')
        self.assertEqual(self.seen[-1][2]['messages'][-1]['tool_call_id'], call['call_id'])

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
                         {'error': 'ClientPayloadError<TransferEncodingError', 'reused': False, 'bytes': 20,
                          'model': self.profile.model, 'idle_seconds': None})
        self.assertGreaterEqual(found['stream_seconds'], 0)
        self.cut = False
        self.body = b'data: {"choices":[]}\n\n'
        with self.assertRaises(ProviderDenied):
            await self.events()


    async def test_four_workers_can_send_concurrently_without_a_host_gate(self):
        self.pause = True
        transports = [OpenAITransport(self.endpoint, self.profile) for _ in range(4)]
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
        self.transport = OpenAITransport(self.endpoint, self.profile)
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
        self.transport = OpenAITransport(self.endpoint, self.profile)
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
                           {'type': 'response.completed', 'response': {'usage': {'input_tokens': 20, 'output_tokens': 2}}})
        self.assertEqual((await self.events())[-1]['type'], 'response.completed')
        replay = self.seen[-1][2]['input']
        self.assertEqual([item['type'] for item in replay],
                         ['message', 'reasoning', 'message', 'function_call', 'function_call_output'])
        self.assertEqual(replay[1], {'type': 'reasoning', 'encrypted_content': 'SEALED', 'summary': []})
        self.assertEqual((replay[3]['call_id'], replay[4]['call_id']), (call['call_id'], call['call_id']))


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
        self.assertFalse(OpenAIProfile({**api, 'model': 'gpt-6-sol'}).responses)
        self.assertTrue(OpenAIProfile({**api, 'model': 'gpt-6-astra'}).responses)
        unlisted = OpenAIProfile({**api, 'model': 'gpt-6.9-unlisted'})
        self.assertEqual((unlisted.responses, unlisted.version), (True, 'endpoint-r1-openai-api-v1'))
        # ADR 0289: a model that reads images gets the member's images as image_url parts, and on the
        # Responses API as input_image parts. The size check counts an image as IMAGE_TOKENS, not its base64.
        import base64
        from .remote_llama import IMAGE_TOKENS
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
        sol = {**api, 'model': 'gpt-6.1-sol', 'images': True}
        payload, _, _ = OpenAIProfile(sol).request(asked)
        self.assertEqual(OpenAITransport(sol, OpenAIProfile(sol))._wire(payload)['input'][0]['content'],
                         [{'type': 'input_image', 'image_url': url}, {'type': 'input_text', 'text': 'What is this?'}])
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
