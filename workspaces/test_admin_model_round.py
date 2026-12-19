"""ADR 0015 administrative round section: the administrative round service."""
import asyncio
import base64
from unittest import TestCase
from uuid import uuid4

from .admin_model_round import AdministrativeRoundService, collect
from .denials import DiagnosticDenied
from .firecracker import ProviderDenied

DJANGO = 5001
NOW = 1_800_000_000
# docs/editions.md owner decision of 2026-11-25: Community has no list price, so its grant carries the company's own price
# of the model, here the commercial list price of claude-sonnet-5. A commercial grant at the list price names none.
OWN_RATES = {'input': 2_000_000, 'output': 10_000_000, 'cache_read': 200_000, 'cache_write': 2_500_000}


class FakeProfile:
    model = 'claude-sonnet-5'

    def request(self, context):
        if set(context) != {'instructions', 'messages', 'tools'}:
            raise ProviderDenied('Invalid context.')
        return {'wire': context['messages'][-1]['content']}, 1000, 5096


class FakeTransport:
    def __init__(self, events=None, failure=None):
        self.events_seen = []
        self.credentials = []
        self.script = events if events is not None else [
            {'type': 'response.output_text.delta', 'delta': 'There are '},
            {'type': 'response.output_text.delta', 'delta': 'two.'},
            {'type': 'response.output_item.done', 'item': {
                'type': 'function_call', 'call_id': str(uuid4()), 'name': 'admin_list', 'arguments': {'kind': 'members'}}},
            {'type': 'response.output_item.done', 'item': {
                'type': 'function_call', 'call_id': str(uuid4()), 'name': 'admin_list', 'arguments': {}, 'truncated': True}},
            {'type': 'response.completed', 'response': {'usage': {'input_tokens': 900, 'output_tokens': 40}}},
        ]
        self.failure = failure
        self.settled = False

    async def settle(self):
        self.settled = True
        return True

    async def events(self, payload, credential):
        self.credentials.append(credential)
        for event in self.script:
            yield event
        if self.failure is not None:
            raise self.failure


class AdministrativeRoundServiceTests(TestCase):
    def edition(self):
        """Note: these tests run the open edition's round in either tree; a test that reruns them gives the
        edition of its own tree."""
        from testing.edition_test_support import as_open_edition
        return as_open_edition()

    def setUp(self):
        self.enterContext(self.edition())
        self.tenant, self.member = str(uuid4()), str(uuid4())
        self.handle = str(uuid4())
        self.binding = {'class': 'model-provider-key', 'owner': {'tenant': self.tenant}, 'provider': 'anthropic',
                        'provider_workspace': 'WS', 'key_id': 'k1', 'key_version': 3}
        self.custody_calls, self.audit_calls = [], []
        self.transport = FakeTransport()
        self.service = self.make()

    def round_limits(self):
        """Note: the cost limit fields of a grant. The open edition has no cost limit part, so its grant has none
        (docs/editions.md R5-W); a test that reruns these tests gives its own."""
        return {}

    def own_rates(self):
        """Note: the company's own price of the model that a grant carries. Community has no list price (owner
        decision of 2026-11-25), so its grant names one; a test that reruns these tests gives its own."""
        return OWN_RATES

    def check_spend_fields(self, reserve):
        """Note: an open reservation names no key source and no spend budget, and the open audit sink admits it; a test that reruns these tests checks its own."""
        from .edition import NullAudit
        self.assertFalse({'key_source', 'budget'} & set(reserve))
        NullAudit()(reserve)

    def make(self, transport=None, custody=None):
        transport = transport or self.transport

        def custody_call(request):
            self.custody_calls.append(request)
            return custody(request) if custody else base64.b64encode(b'sk-ant-admin-test').decode()

        def audit_call(request):
            self.audit_calls.append(request)
            return 'event-1' if request['action'] == 'admin-reserve' else True
        return AdministrativeRoundService(allowed_uid=DJANGO, custody=custody_call, audit=audit_call,
                                          clock=lambda: NOW, models=lambda selection: (FakeProfile(), transport,
                                                                                       'anthropic'))

    def request(self, **changes):
        grant = {'company': self.tenant, 'membership': self.member, 'role_revision': 2, 'selection_revision': 7,
                 'task': 'T' * 32, 'round': 1, 'reserve_micro_usd': 1_000_000, 'expires_at': NOW + 30,
                 **self.round_limits(), **({} if self.own_rates() is None else {'rates': self.own_rates()})}
        grant.update(changes.pop('grant', {}))
        # ADR 0200: the company model is a registered Anthropic endpoint; its own
        # key reference names the key, and the control plane names no other.
        endpoint = {'revision': 4, 'label': 'Sonnet', 'kind': 'anthropic', 'base_url': 'https://api.anthropic.com',
                    'model': 'claude-sonnet-5', 'context_tokens': 200000, 'max_output_tokens': 4096, 'digest': None,
                    'key': {'handle': self.handle, 'provider_workspace': 'WS', 'key_id': 'k1', 'key_version': 3}}
        value = {'action': 'round', 'grant': grant,
                 'selection': {'tenant': self.tenant, 'revision': 7, 'transport': 'endpoint',
                               'local_model': None, 'endpoint': endpoint},
                 'key': None,
                 'context': {'instructions': 'You help administrators.', 'messages': [{'role': 'user', 'content': 'Who?'}],
                             'tools': []}}
        value.update(changes)
        return value

    def test_one_round_reserves_resolves_and_records_its_outcome(self):
        answer = self.service.handle(self.request(), DJANGO)
        self.assertEqual(answer['text'], 'There are two.')
        self.assertEqual([call['name'] for call in answer['tool_calls']], ['admin_list'])
        self.assertEqual(answer['usage'], {'input_tokens': 900, 'output_tokens': 40})
        self.assertNotIn('sk-ant', repr(answer))
        reserve, finish = self.audit_calls
        self.assertEqual(reserve['metadata']['owner'], {'tenant': self.tenant, 'subject': self.member})
        self.check_spend_fields(reserve)
        # ADR 0148: the ledger costs the round at the company's own price that the grant carries.
        self.assertEqual(reserve['metadata'].get('rates'), self.own_rates())
        self.assertEqual((finish['outcome'], finish['event']), ('completed', 'event-1'))
        resolve, = self.custody_calls
        self.assertEqual((resolve['reason'], resolve['task'], resolve['round']), ('admin.respond', 'T' * 32, 1))
        self.assertEqual(self.transport.credentials[0]['api_key'], 'sk-ant-admin-test')
        self.assertTrue(self.transport.settled)
        # ADR 0310: optional cache statistics from the provider terminal event are forwarded cleanly.
        self.transport.script = [
            {'type': 'response.output_text.delta', 'delta': 'OK'},
            {'type': 'response.completed', 'response': {
                'usage': {'input_tokens': 500, 'output_tokens': 4},
                'cache': {'read': 420, 'write': 0},
            }},
        ]
        cached_answer = self.service.handle(self.request(), DJANGO)
        self.assertEqual(cached_answer.get('cache'), {'read': 420, 'write': 0})

    def test_only_the_control_plane_uid_is_admitted(self):
        for uid in (0, DJANGO + 1):
            with self.subTest(uid=uid), self.assertRaises(ProviderDenied):
                self.service.handle(self.request(), uid)
        self.assertEqual(self.audit_calls, [])
        # The service process holds only its custody group, never
        # the model gate owner's primary group, even when a config names it.
        from unittest.mock import MagicMock, patch
        from scripts.admin_model_round import run
        owner_gid, custody, service_uid = 1000, 300007, 510010
        config = {'socket': '/run/round.sock', 'group': custody, 'groups': [custody, owner_gid],
                  'caller_uid': DJANGO, 'custody': {'socket': '/run/custody.sock', 'uid': custody},
                  'audit': {'socket': '/run/audit.sock', 'uid': 0}}
        with patch('scripts.admin_model_round.os') as system, patch('scripts.admin_model_round.resource'), \
                patch('workspaces.service_rpc.serve', return_value=MagicMock()) as serve:
            run(config, service_uid, custody)
        system.setgroups.assert_called_once_with([custody])
        system.setgid.assert_called_once_with(custody)
        system.setuid.assert_called_once_with(service_uid)
        self.assertEqual(serve.call_args.args[2], custody)
        self.assertEqual(serve.call_args.args[1].allowed_uid, DJANGO)

    def test_a_stale_expired_or_open_grant_is_refused_before_any_effect(self):
        for changes in ({'grant': {'expires_at': NOW}}, {'grant': {'expires_at': NOW + 61}},
                        {'grant': {'selection_revision': 6}}, {'grant': {'task': 'short'}},
                        {'grant': {'round': 0}}, {'grant': {'reserve_micro_usd': -1}},
                        {'grant': {'caps': {'daily': 1}}}, {'grant': {'rates': {'input': 1}}}, {'extra': True},
                        {'selection': {**self.request()['selection'], 'tenant': str(uuid4())}},
                        # A removed built-in selection is no selection (ADR 0200).
                        {'selection': {'tenant': self.tenant, 'revision': 7, 'transport': 'anthropic-direct',
                                       'local_model': None, 'endpoint': None}},
                        {'selection': None},
                        {'key': {'handle': self.handle, 'binding': self.binding}}):
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                self.service.handle(self.request(**changes), DJANGO)
        self.assertEqual((self.audit_calls, self.custody_calls), ([], []))

    def test_a_round_over_the_grant_reserve_is_refused_as_budget(self):
        with self.assertRaises(DiagnosticDenied) as caught:
            self.service.handle(self.request(grant={'reserve_micro_usd': 1}), DJANGO)
        self.assertEqual(caught.exception.diagnostic['code'], 'budget-exhausted')
        self.assertEqual(self.audit_calls, [])

    def test_a_provider_failure_records_unknown_and_returns_no_partial_answer(self):
        service = self.make(transport=FakeTransport(events=[
            {'type': 'response.output_text.delta', 'delta': 'partial'}], failure=ProviderDenied('upstream text')))
        with self.assertRaises(ProviderDenied) as caught:
            service.handle(self.request(), DJANGO)
        self.assertNotIn('upstream', str(caught.exception))
        self.assertEqual(self.audit_calls[-1]['outcome'], 'unknown')
        service = self.make(transport=FakeTransport(events=[], failure=DiagnosticDenied('provider-authentication')))
        with self.assertRaises(ProviderDenied) as caught:
            service.handle(self.request(), DJANGO)
        self.assertEqual(caught.exception.diagnostic['code'], 'provider-authentication')
        self.assertNotIn('partial', str(caught.exception))
        from .anthropic_model import AnthropicStreamSelectionDenied
        from .remote_llama import ModelStreamSelectionDenied
        for failure, expected_code in (
                (ModelStreamSelectionDenied(502, 'provider-error-other'), 'model-service-error'),
                (ModelStreamSelectionDenied(401, 'authentication'), 'provider-authentication'),
                (ModelStreamSelectionDenied(429, 'rate-limit'), 'provider-rate-limit'),
                (ModelStreamSelectionDenied(200, 'content-type'), 'provider-response-invalid'),
                (AnthropicStreamSelectionDenied(503, 'http-status'), 'model-service-error'),
                (AnthropicStreamSelectionDenied(429, 'http-status', 'rate-limit'), 'provider-rate-limit'),
                (AnthropicStreamSelectionDenied(401, 'http-status'), 'provider-authentication'),
                (AnthropicStreamSelectionDenied(403, 'http-status'), 'provider-authentication'),
                (AnthropicStreamSelectionDenied(429, 'http-status'), 'provider-rate-limit'),
                (AnthropicStreamSelectionDenied(200, 'content-type'), 'provider-response-invalid'),
        ):
            with self.subTest(failure=type(failure).__name__, status=failure.status, code=expected_code):
                svc = self.make(transport=FakeTransport(events=[], failure=failure))
                with self.assertRaises(ProviderDenied) as caught:
                    svc.handle(self.request(), DJANGO)
                self.assertEqual(caught.exception.diagnostic['code'], expected_code)

    def test_a_custody_refusal_records_failed(self):
        def refuse(request):
            raise ProviderDenied('Model-key binding is unavailable.')
        with self.assertRaises(ProviderDenied):
            self.make(custody=refuse).handle(self.request(), DJANGO)
        self.assertEqual(self.audit_calls[-1]['outcome'], 'failed')
        self.assertEqual(self.transport.credentials, [])

    def test_a_keyless_endpoint_sends_no_credential(self):
        endpoint = {'revision': 1, 'label': 'Qwen', 'kind': 'openai', 'base_url': 'https://models.example.com',
                    'model': 'qwen3.8-flash-next', 'context_tokens': 32768, 'max_output_tokens': 4096,
                    'digest': None, 'key': None}
        request = self.request(key=None, selection={'tenant': self.tenant, 'revision': 7, 'transport': 'endpoint',
                                                    'local_model': None, 'endpoint': endpoint})
        self.service.handle(request, DJANGO)
        self.assertEqual(self.transport.credentials, [None])
        self.assertEqual(self.custody_calls, [])
        self.check_spend_fields(self.audit_calls[0])

    def test_the_collector_needs_a_terminal_usage_event(self):
        async def run():
            return await collect(FakeTransport(events=[{'type': 'response.output_text.delta', 'delta': 'x'}]), {}, None)
        with self.assertRaises(ProviderDenied):
            asyncio.run(run())

    def test_collection_settles_after_failure_and_missing_usage(self):
        for failure in (None, ProviderDenied('private upstream error')):
            transport = FakeTransport(events=[], failure=failure)
            with self.subTest(failure=failure), self.assertRaises(ProviderDenied):
                asyncio.run(collect(transport, {}, None))
            self.assertTrue(transport.settled)

    def test_unsettled_transport_cannot_complete_a_round(self):
        class Unsettled(FakeTransport):
            async def settle(self):
                return False
        with self.assertRaises(ProviderDenied):
            self.make(transport=Unsettled()).handle(self.request(), DJANGO)
        self.assertEqual(self.audit_calls[-1]['outcome'], 'unknown')

    def test_cancellation_still_settles_the_transport(self):
        async def run():
            started = asyncio.Event()

            class Waiting(FakeTransport):
                async def events(self, payload, credential):
                    started.set()
                    await asyncio.Event().wait()
                    yield {}

            transport = Waiting()
            task = asyncio.create_task(collect(transport, {}, None))
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(transport.settled)
        asyncio.run(run())

    def test_collection_closes_the_anthropic_pool_on_success_and_failure(self):
        import aiohttp
        from .anthropic_model import AnthropicTransport

        async def run(failure):
            class ScriptedAnthropic(AnthropicTransport):
                async def events(self, payload, credential):
                    self._connector = aiohttp.TCPConnector()
                    self.saved_connector = self._connector
                    if failure:
                        raise ProviderDenied('upstream failed')
                    yield {'type': 'response.completed', 'response': {
                        'usage': {'input_tokens': 1, 'output_tokens': 1}}}

            transport = ScriptedAnthropic()
            if failure:
                with self.assertRaises(ProviderDenied):
                    await collect(transport, {}, None)
            else:
                await collect(transport, {}, None)
            self.assertTrue(transport.saved_connector.closed)
            self.assertIsNone(transport._connector)
        for failure in (False, True):
            with self.subTest(failure=failure):
                asyncio.run(run(failure))

        from .admin_model_round import model_for
        from .bedrock_model import BedrockProfileV2, BedrockTransport
        bedrock_ep = {
            'revision': 2, 'label': 'Bedrock', 'kind': 'bedrock',
            'base_url': 'https://bedrock-runtime.us-east-1.amazonaws.com',
            'model': 'anthropic.claude-sonnet-4-5-20250929-v1:0',
            'context_tokens': 200000, 'max_output_tokens': 4096, 'digest': None,
            'key': {'handle': self.handle, 'provider_workspace': 'aws', 'key_id': 'k1', 'key_version': 1},
        }
        sel = {'tenant': self.tenant, 'revision': 7, 'transport': 'endpoint',
               'local_model': None, 'endpoint': bedrock_ep}
        for prompt_test in (False, True):
            prof, transp, prov = model_for(sel, prompt_test=prompt_test)
            self.assertIsInstance(prof, BedrockProfileV2)
            self.assertIsInstance(transp, BedrockTransport)
            self.assertEqual(prov, 'aws-bedrock')

        async def run_bedrock(failure):
            class ScriptedBedrock(BedrockTransport):
                async def events(self, payload, credential):
                    self._connector = aiohttp.TCPConnector()
                    self.saved_connector = self._connector
                    if failure:
                        raise ProviderDenied('upstream failed')
                    yield {'type': 'response.completed', 'response': {
                        'usage': {'input_tokens': 2, 'output_tokens': 3}}}

            transport = ScriptedBedrock(bedrock_ep, BedrockProfileV2(bedrock_ep))
            if failure:
                with self.assertRaises(ProviderDenied):
                    await collect(transport, {}, None)
            else:
                await collect(transport, {}, None)
            self.assertTrue(transport.saved_connector.closed)
            self.assertIsNone(transport._connector)

        for failure in (False, True):
            with self.subTest(bedrock_failure=failure):
                asyncio.run(run_bedrock(failure))
