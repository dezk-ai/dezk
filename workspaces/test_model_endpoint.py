"""ADR 0076: a registered model endpoint's closed shape, the worker built from it, and the Test probe."""
import ast
import base64
import json
import re
import socket
import threading
import time
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest import mock
from unittest.mock import AsyncMock
from uuid import uuid4

from .anthropic_model import AnthropicTransport
from .denials import DiagnosticDenied, from_exception
from .firecracker import ProviderDenied
from .local_model import VERSION, OllamaDecoder, OllamaTransport
from .model_broker import ModelNotAttempted
from .model_endpoint import (OUTCOMES, EndpointInvalid, clamp_effort, endpoint_checked, normalized_base_url, probe,
                             probe_target_checked, result_checked)
from .model_endpoint_transport import (EndpointAnthropicProfileV2, EndpointLlamaProfileV2, EndpointOllamaProfileV2,
                                       EndpointOllamaTransport, NoGate, select_endpoint_transport)
from .model_selection_registry import ModelSelectionRegistry, launch_model, resolve_turn_model
from .remote_llama import RemoteLlamaTransport
from .worker_assembly import select_profile, select_transport, worker_mode

DIGEST = 'c' * 64
KEY = {'handle': str(uuid4()), 'provider_workspace': 'ws', 'key_id': 'k1', 'key_version': 2}


def endpoint(**changes):
    return {'revision': 3, 'label': 'lab', 'kind': 'ollama', 'base_url': 'https://ollama.example.test:11434',
            'model': 'gemma4:26b-a4b-it-mtp-q4_K_M', 'context_tokens': 65536, 'max_output_tokens': 1024,
            'digest': DIGEST, 'key': None, **changes}


LLAMA = endpoint(kind='llama-server', base_url='https://llm.example.test', model='/models/q.gguf',
                 context_tokens=131072, max_output_tokens=4096, digest=None)
ANTHROPIC = endpoint(kind='anthropic', base_url='https://api.anthropic.com', model='claude-sonnet-5',
                     context_tokens=200000, max_output_tokens=4096, digest=None, key=KEY)
CONTEXT = {'instructions': 'brief', 'messages': [{'role': 'user', 'content': 'hello'}], 'tools': []}


class EndpointShapeTests(TestCase):
    def test_the_base_url_is_https_or_http_for_a_private_host_with_no_path(self):
        for value, expected in (('https://models.example.test:8443/', 'https://models.example.test:8443'),
                                ('HTTPS://Models.Example.test', 'https://models.example.test'),
                                ('http://127.0.0.1:11434', 'http://127.0.0.1:11434'),
                                ('http://10.2.3.4:11434', 'http://10.2.3.4:11434'),
                                ('http://172.16.0.9', 'http://172.16.0.9'),
                                ('http://localhost:11434', 'http://localhost:11434'),
                                ('https://[2001:db8::1]:8443', 'https://[2001:db8::1]:8443')):
            with self.subTest(value=value):
                self.assertEqual(normalized_base_url(value), expected)
        for bad in ('http://models.example.test', 'http://8.8.8.8', 'https://models.example.test/v1',
                    'https://u:p@models.example.test', 'https://models.example.test?x', 'ftp://x', '', None,
                    'https://', 'https://exa mple.test', 'x' * 254):
            with self.subTest(bad=bad), self.assertRaises(EndpointInvalid):
                normalized_base_url(bad)
        from .model_endpoint import openai_api_path, openai_relative_path
        for value, expected in (('https://api.openai.com/v1', 'https://api.openai.com'),
                                ('https://openrouter.ai/api/v1/', 'https://openrouter.ai/api/v1'),
                                ('https://generativelanguage.googleapis.com/v1beta/openai', 'https://generativelanguage.googleapis.com/v1beta/openai'),
                                ('https://api.groq.com/openai/v1', 'https://api.groq.com/openai/v1')):
            with self.subTest(allow_path=value):
                self.assertEqual(normalized_base_url(value, allow_path=True), expected)
        for bad_path in ('https://openrouter.ai/api/../v1', 'https://openrouter.ai/api//v1',
                         'https://openrouter.ai/api/%2e%2e/v1', 'https://openrouter.ai/api/v1?x=1'):
            with self.subTest(bad_path=bad_path), self.assertRaises(EndpointInvalid):
                normalized_base_url(bad_path, allow_path=True)
        self.assertEqual(openai_api_path('https://api.openai.com', 'models'), '/v1/models')
        self.assertEqual(openai_api_path('https://openrouter.ai/api/v1', 'models'), '/api/v1/models')
        self.assertEqual(openai_relative_path('https://api.openai.com', 'chat/completions'), '/v1/chat/completions')
        self.assertEqual(openai_relative_path('https://openrouter.ai/api/v1', 'chat/completions'), '/chat/completions')

    def test_path_variants_never_match_a_wider_path(self):
        """ADR 0120 test 20: an Anthropic model id is one `/v1/models/` segment,
        so a separator, dot segment or encoding is refused; a dot segment is
        refused for every kind, while dots and slashes inside names stay."""
        from .model_endpoint import normalized_model
        for candidate in ("..", ".", "../messages", "models%2F..", "%2e%2e", "%2E%2E", "a//b", "a/./b", "a%00", "a\\b", "x/y"):
            with self.subTest(probe=candidate), self.assertRaises(EndpointInvalid):
                normalized_model("anthropic", candidate)
        for kind, candidate in (("ollama", ".."), ("llama-server", "/models/../x.gguf"), ("openai", "./x"), ("ollama", ".")):
            with self.subTest(kind=kind, probe=candidate), self.assertRaises(EndpointInvalid):
                normalized_model(kind, candidate)
        self.assertEqual(normalized_model("anthropic", "claude-sonnet-5"), "claude-sonnet-5")
        self.assertEqual(normalized_model("anthropic", "Claude-Sonnet-5"), "Claude-Sonnet-5")
        self.assertEqual(normalized_model("ollama", "qwen3.8:27b-mtp-q4_K_M"), "qwen3.8:27b-mtp-q4_K_M")
        self.assertEqual(normalized_model("llama-server", "/models/qwen.gguf"), "/models/qwen.gguf")
        self.assertEqual(normalized_model("openai", "org/model-1.5"), "org/model-1.5")

    def test_the_registry_answer_endpoint_is_closed(self):
        self.assertEqual(endpoint_checked(endpoint()), endpoint())
        self.assertEqual(endpoint_checked(LLAMA), LLAMA)
        self.assertEqual(endpoint_checked(ANTHROPIC), ANTHROPIC)
        # An Anthropic answer may carry the tested thinking capability; no other kind may.
        self.assertEqual(endpoint_checked({**ANTHROPIC, 'thinking': 'required'})['thinking'], 'required')
        # An administrator's effort is a ladder level, for an Anthropic or OpenAI endpoint only.
        self.assertEqual(endpoint_checked({**ANTHROPIC, 'effort': 'xhigh'})['effort'], 'xhigh')
        # ADR 0289: an Anthropic model's prompt caching is present only as True.
        self.assertIs(endpoint_checked({**ANTHROPIC, 'prompt_cache': True})['prompt_cache'], True)
        # ADR 0289: a Behaves like choice for a name the family table does not list.
        self.assertEqual(endpoint_checked({**ANTHROPIC, 'model': 'claude-fable-5-1', 'family': 'claude-haiku-5'})['family'],
                         'claude-haiku-5')
        self.assertIs(endpoint_checked({**LLAMA, 'images': True})['images'], True)  # ADR 0289: image input
        self.assertIs(endpoint_checked({**ANTHROPIC, 'strict_tools': False})['strict_tools'], False)
        self.assertEqual(endpoint_checked({**LLAMA, 'skill_list': 'matches'})['skill_list'], 'matches')
        self.assertEqual(endpoint_checked({**LLAMA, 'compact_at': 75})['compact_at'], 75)  # ADR 0290
        self.assertIs(endpoint_checked({**LLAMA, 'cache_warmup': True})['cache_warmup'], True)  # ADR 0289 §8
        self.assertIs(endpoint_checked({**ANTHROPIC, 'check_ending': True})['check_ending'], True)  # An internal issue
        self.assertIs(endpoint_checked({**endpoint(kind='openai', base_url='https://api.x.ai', model='grok-4.7',
                                                   key=KEY, digest=None), 'x_search': True})['x_search'], True)
        self.assertEqual(endpoint_checked({**LLAMA, 'correction_limit': 3})['correction_limit'], 3)  # An internal issue
        # ADR 0289: the administrator's round limit and run time reach the profile's presentation and version.
        from .model_endpoint_transport import select_endpoint_profile
        limited = select_endpoint_profile({**ANTHROPIC, 'rounds': 40, 'run_seconds': 600})
        plain = select_endpoint_profile(LLAMA)
        neutral = select_endpoint_profile({**LLAMA, 'rounds': 12})
        self.assertEqual([(p.presentation.round_limit, p.presentation.run_limit, p.version.split('+', 1)[-1] if '+r' in p.version else '')
                          for p in (limited, plain, neutral)],
                         [(40, 600, limited.version.split('+', 1)[-1]), (50, 900, ''), (12, 900, 'rounds-12')])
        self.assertTrue(limited.version.endswith('+rounds-40+time-600'))
        # ADR 0289: a self-hosted model's sampling replaces the family's on the wire, and the version records it.
        sampled = select_endpoint_profile({**LLAMA, 'sampling': {'top_k': 40, 'temperature': 0.6}})
        payload, _, _ = sampled.request({'instructions': 'Host.', 'tools': [], 'messages': [{'role': 'user', 'content': 'Hi'}]})
        self.assertEqual(({key: payload[key] for key in ('temperature', 'top_k')}, '+sampling-' in sampled.version),
                         ({'temperature': 0.6, 'top_k': 40}, True))
        # Pinned Hermes's clamp: as it is, else the nearest weaker level, else the weakest.
        self.assertEqual([clamp_effort(level, ('low', 'high')) for level in ('high', 'xhigh', 'medium', 'none')],
                         ['high', 'high', 'low', 'low'])
        self.assertIsNone(clamp_effort('high', ()))
        from .model_endpoint import endpoint_dialect, endpoint_key_provider
        arn_model = 'arn:aws:bedrock:us-east-1:123456789012:inference-profile/' + ('a' * 150)
        bedrock = {
            'revision': 2, 'label': 'Bedrock', 'kind': 'bedrock',
            'base_url': 'https://bedrock-runtime.us-east-1.amazonaws.com',
            'model': arn_model, 'context_tokens': 200000, 'max_output_tokens': 4096,
            'digest': None, 'key': KEY, 'prompt_cache': True, 'images': True,
            'rounds': 40, 'run_seconds': 600,
        }
        checked_bedrock = endpoint_checked(bedrock)
        self.assertEqual((checked_bedrock['model'], checked_bedrock['prompt_cache'], checked_bedrock['images']),
                         (arn_model, True, True))
        self.assertEqual(endpoint_key_provider('bedrock', bedrock['base_url']), 'aws-bedrock')
        self.assertEqual(endpoint_dialect('bedrock', bedrock['base_url']), 'bedrock-converse')
        self.assertIsNone(endpoint_key_provider('bedrock', 'https://example.com'))
        for bad_bedrock in (
                {**bedrock, 'base_url': 'https://example.com'},
                {**bedrock, 'base_url': 'http://bedrock-runtime.us-east-1.amazonaws.com'},
                {**bedrock, 'base_url': 'https://bedrock-runtime.us-east-1.amazonaws.com:8443'},
                {**bedrock, 'key': None},
                {**bedrock, 'model': 'anthropic.claude%3A0'},
                {**bedrock, 'model': 'anthropic\\claude'},
                {**bedrock, 'thinking': 'required'},
                {**bedrock, 'effort': 'medium'},
                {**bedrock, 'sampling': {'temperature': 0.5}},
        ):
            with self.subTest(bad_bedrock=bad_bedrock), self.assertRaises(ProviderDenied):
                endpoint_checked(bad_bedrock)
        for bad in ({**ANTHROPIC, 'thinking': 'maybe'}, {**endpoint(), 'thinking': 'optional'},
                    {**ANTHROPIC, 'effort': 'ultra'}, {**endpoint(), 'effort': 'low'}, endpoint(revision=0),
                    {**ANTHROPIC, 'prompt_cache': False}, {**endpoint(), 'prompt_cache': True},
                    {**ANTHROPIC, 'model': 'claude-haiku-5-5', 'family': 'claude-thinking'},
                    {**ANTHROPIC, 'model': 'claude-fable-5-1', 'family': 'qwen-flash'}, {**endpoint(), 'family': 'qwen-flash'},
                    {**ANTHROPIC, 'images': True}, {**LLAMA, 'images': False}, {**endpoint(), 'images': True},
                    {**ANTHROPIC, 'rounds': 1}, {**ANTHROPIC, 'rounds': 101}, {**ANTHROPIC, 'run_seconds': 299},
                    {**ANTHROPIC, 'run_seconds': 901}, {**ANTHROPIC, 'rounds': '40'}, {**endpoint(), 'rounds': 40},
                    {**LLAMA, 'sampling': {}}, {**LLAMA, 'sampling': {'temperature': 2.5}}, {**LLAMA, 'sampling': {'seed': 1}},
                    {**LLAMA, 'sampling': {'temperature': 1}}, {**ANTHROPIC, 'sampling': {'temperature': 0.5}},
                    {**ANTHROPIC, 'strict_tools': True}, {**LLAMA, 'strict_tools': 'off'}, {**LLAMA, 'skill_list': 'described'}, {**LLAMA, 'compact_at': 0}, {**LLAMA, 'compact_at': '75'},
                    {**ANTHROPIC, 'cache_warmup': True}, {**LLAMA, 'cache_warmup': False}, {**LLAMA, 'check_ending': False},
                    {**LLAMA, 'x_search': True},
                    {**endpoint(kind='openai', base_url='https://api.openai.com', model='grok-4.7', key=KEY, digest=None), 'x_search': True},
                    {**endpoint(kind='openai', base_url='https://api.x.ai', model='grok-4.7', key=KEY, digest=None), 'x_search': False},
                    {**endpoint(kind='openai', base_url='https://api.x.ai', model='gpt-5', key=KEY, digest=None), 'x_search': True},
                    {**LLAMA, 'correction_limit': 0}, {**LLAMA, 'correction_limit': 100}, {**LLAMA, 'correction_limit': '3'},
                    endpoint(kind='openai'), endpoint(base_url='https://x/v1'),
                    endpoint(base_url='https://ollama.example.test:11434/'), endpoint(model=''),
                    endpoint(context_tokens=4095), endpoint(context_tokens='65536'), endpoint(max_output_tokens=32769),
                    endpoint(context_tokens=4096, max_output_tokens=4096), endpoint(digest=None), endpoint(digest='abc'),
                    endpoint(key=KEY), {**LLAMA, 'digest': DIGEST}, {**ANTHROPIC, 'key': None},
                    {**ANTHROPIC, 'key': {**KEY, 'key_version': 0}}, {**ANTHROPIC, 'key': {**KEY, 'extra': 1}},
                    {k: v for k, v in endpoint().items() if k != 'label'}, {**endpoint(), 'extra': 1}, 'nope', None):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                endpoint_checked(bad)

    def test_probe_targets_and_results_are_closed(self):
        target = {'kind': 'ollama', 'base_url': 'https://x.example.test', 'model': 'm', 'digest': None, 'build': None}
        self.assertEqual(probe_target_checked(target), target)
        # An Anthropic target may carry the key reference the registry resolves; no other kind may.
        keyed = {**target, 'kind': 'anthropic', 'model': 'claude-sonnet-5', 'key': KEY}
        self.assertEqual(probe_target_checked(keyed), keyed)
        self.assertEqual(probe_target_checked({**keyed, 'key': None}), {k: v for k, v in keyed.items() if k != 'key'})
        for bad in ({**target, 'kind': 'x'}, {**target, 'digest': ''}, {**target, 'build': 5}, {**target, 'extra': 1}, 'x',
                    {**target, 'key': KEY}, {**keyed, 'key': {**KEY, 'handle': 'h'}}, {**keyed, 'key': {**KEY, 'key_version': 0}},
                    {**keyed, 'key': {**KEY, 'secret': 'x'}}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                probe_target_checked(bad)
        result = {'outcome': 'reachable', 'server_version': 'v' * 100, 'model_digest': DIGEST, 'model_path': ''}
        self.assertEqual(result_checked(result)['server_version'], 'v' * 64)
        pending = {**result, 'outcome': 'key-refused', 'credential_unavailable': True}
        self.assertIs(result_checked(pending)['credential_unavailable'], True)
        self.assertIs(result_checked({**result, 'model_unverified': True})['model_unverified'], True)
        self.assertNotIn('model_unverified', result_checked(result))
        for bad in ({**result, 'credential_unavailable': True}, {**pending, 'credential_unavailable': 1},
                    {**pending, 'credential_unavailable': False}, {**pending, 'model_unverified': True},
                    {**result, 'model_unverified': 1}):
            with self.assertRaises(ProviderDenied):
                result_checked(bad)
        for bad in ({**result, 'outcome': 'ok'}, {**result, 'server_version': 1}, {**result, 'extra': 1}, None):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                result_checked(bad)
        self.assertEqual(OUTCOMES, ('reachable', 'unreachable', 'tls-refused', 'model-missing', 'digest-changed',
                                    'version-mismatch', 'key-refused', 'unsupported'))

        # Discovery lifecycle extraction and closed validation.
        from workspaces.model_endpoint import _discover_entries, discover_result_checked, listed_model
        entries = _discover_entries('openai', [
            {'id': 'moonshotai/kimi-k3', 'name': 'Kimi K3', 'lifecycle': 'retiring',
             'retires_on': '2027-01-30', 'replacement': 'moonshotai/kimi-k3.1', 'prose': 'ignored'},
            {'id': 'bad/retiring', 'name': 'Bad', 'lifecycle': 'retiring', 'retires_on': 'not-a-date'},
            {'id': 'active/ok', 'name': 'Active', 'lifecycle': 'active'},
            {'id': 'active/warn', 'name': 'Active Warn', 'lifecycle': 'active',
             'retires_on': '2027-06-01', 'replacement': 'active/ok'},
            {'id': 'plain/old', 'name': 'Plain'},
            {'id': 'old/gone', 'name': 'Gone', 'lifecycle': 'retired'},
        ])
        by_id = {item['id']: item for item in entries}
        self.assertEqual(by_id['moonshotai/kimi-k3']['lifecycle'], 'retiring')
        self.assertEqual(by_id['moonshotai/kimi-k3']['retires_on'], '2027-01-30')
        self.assertEqual(by_id['moonshotai/kimi-k3']['replacement'], 'moonshotai/kimi-k3.1')
        self.assertNotIn('prose', by_id['moonshotai/kimi-k3'])
        self.assertEqual(by_id['bad/retiring']['lifecycle'], 'legacy')
        self.assertNotIn('retires_on', by_id['bad/retiring'])
        self.assertEqual(by_id['active/ok']['lifecycle'], 'active')
        self.assertEqual(
            (by_id['active/warn']['lifecycle'], by_id['active/warn']['retires_on'], by_id['active/warn']['replacement']),
            ('active', '2027-06-01', 'active/ok'),
        )
        self.assertNotIn('lifecycle', by_id['plain/old'])
        bedrock_entries = _discover_entries('bedrock', [
            {'modelId': 'anthropic.claude-sonnet-4-5', 'modelName': 'Sonnet 4.5', 'modelLifecycle': {'status': 'LEGACY'}},
            {'modelId': 'anthropic.claude-sonnet-5-5', 'modelName': 'Sonnet 5.5', 'modelLifecycle': {'status': 'ACTIVE'}},
        ])
        b_map = {item['id']: item for item in bedrock_entries}
        self.assertEqual(b_map['anthropic.claude-sonnet-4-5']['lifecycle'], 'legacy')
        self.assertEqual(b_map['anthropic.claude-sonnet-5-5']['lifecycle'], 'active')
        self.assertEqual(discover_result_checked({'outcome': 'ok', 'models': entries})['models'], entries)
        for bad_entry in (
            {'id': 'a', 'label': '', 'context_tokens': None, 'max_output_tokens': None, 'lifecycle': 'deprecated'},
            {'id': 'a', 'label': '', 'context_tokens': None, 'max_output_tokens': None, 'lifecycle': 'retiring'},
            {'id': 'a', 'label': '', 'context_tokens': None, 'max_output_tokens': None, 'lifecycle': 'legacy', 'retires_on': '2027-02-30'},
            {'id': 'a', 'label': '', 'context_tokens': None, 'max_output_tokens': None, 'lifecycle': 'legacy', 'replacement': 'a'},
            {'id': 'a', 'label': '', 'context_tokens': None, 'max_output_tokens': None, 'extra': 'prose'},
        ):
            with self.subTest(bad_entry=bad_entry), self.assertRaises(ProviderDenied):
                discover_result_checked({'outcome': 'ok', 'models': [bad_entry]})
        self.assertFalse(listed_model({'data': [{'id': 'old/gone', 'lifecycle': 'retired'}]}, 'old/gone'))
        self.assertTrue(listed_model({'data': [{'id': 'warn/m', 'lifecycle': 'retiring'}]}, 'warn/m'))


class EndpointWorkerTests(TestCase):
    """The worker builds its profile and transport from the turn's endpoint; the profile version names it."""

    def mode(self, value):
        return worker_mode({'model_protocol_version': 2, 'model_transport': 'endpoint', 'model_endpoint': value})


    def test_each_kind_selects_its_profile_and_transport_with_the_registered_bounds(self):
        gate = NoGate()
        ollama = select_profile(self.mode(endpoint()))
        self.assertIsInstance(ollama, EndpointOllamaProfileV2)
        self.assertEqual((ollama.model, ollama.version, ollama.context_tokens, ollama.max_output_tokens),
                         ('gemma4:26b-a4b-it-mtp-q4_K_M', 'endpoint-r3-ollama-v2-tools', 65536, 1024))
        transport = select_transport(self.mode(endpoint()), ollama, gate=gate)
        self.assertIsInstance(transport, EndpointOllamaTransport)
        self.assertEqual((transport.base_url, transport.model, transport.context_length), ('https://ollama.example.test:11434', ollama.model, 65536))
        self.assertIsInstance(transport.gate, NoGate)  # another host: no host gate
        loopback = endpoint(base_url='http://127.0.0.1:11434')
        self.assertIs(select_transport(self.mode(loopback), select_profile(self.mode(loopback)), gate=gate).gate, gate)
        with self.assertRaises(ProviderDenied):
            select_transport(self.mode(loopback), select_profile(self.mode(loopback)), gate=None)
        # A Models prompt test reaches these kinds; the administrative assistant never does.
        from .admin_model_round import model_for
        remote = {'transport': 'endpoint', 'endpoint': endpoint(), 'revision': 3, 'local_model': None}
        with self.assertRaises(ProviderDenied):
            model_for(remote)
        profile, transport, provider = model_for(remote, prompt_test=True)
        self.assertEqual((type(transport.gate), provider), (NoGate, None))
        context = {'instructions': 'Test.', 'messages': [{'role': 'user', 'content': 'Hello.'}], 'tools': []}
        self.assertLessEqual(profile.request(context)[1], profile.context_tokens)
        with self.assertRaises(ProviderDenied):
            model_for({**remote, 'endpoint': loopback}, prompt_test=True)
        # The payload the profile builds carries the registered bounds, and the transport accepts only it.
        payload, bound, total = ollama.request({**CONTEXT, 'tools': []})
        self.assertEqual((payload['model'], payload['options']), (ollama.model, {'num_ctx': 65536, 'num_predict': 1024}))
        transport._validate(payload)
        for bad in ({**payload, 'model': 'qwen3.8:27b-mtp-q4_K_M'}, {**payload, 'options': {'num_ctx': 73728, 'num_predict': 1024}}):
            with self.subTest(bad=list(bad)), self.assertRaises(ProviderDenied):
                transport._validate(bad)
        small = endpoint(context_tokens=4096, max_output_tokens=2048)
        with self.assertRaises(ProviderDenied):  # the input reservation follows the registered context
            select_profile(self.mode(small)).request({**CONTEXT, 'messages': [{'role': 'user', 'content': 'x' * 3000}]})
        llama = select_profile(self.mode(LLAMA))
        self.assertIsInstance(llama, EndpointLlamaProfileV2)
        self.assertEqual((llama.model, llama.version, llama.context_tokens, llama.max_output_tokens),
                         ('/models/q.gguf', 'endpoint-r3-llama-server-v3', 131072, 4096))
        remote = select_transport(self.mode(LLAMA), llama, gate=gate)
        self.assertIsInstance(remote, RemoteLlamaTransport)
        self.assertEqual((remote.config['base_url'], remote.config['model_path'], remote.config['build'], remote.config['api_key'],
                          remote.config['context_tokens']), ('https://llm.example.test', '/models/q.gguf', None, '', 131072))
        self.assertEqual(remote._headers(), {'Accept': 'text/event-stream'})  # no key leaves for an unkeyed endpoint
        self.assertEqual(llama.request({**CONTEXT, 'tools': []})[0]['model'], '/models/q.gguf')
        anthropic = select_profile(self.mode(ANTHROPIC))
        self.assertIsInstance(anthropic, EndpointAnthropicProfileV2)
        self.assertEqual((anthropic.model, anthropic.version, anthropic.max_output_tokens),
                         ('claude-sonnet-5', anthropic.presentation.versioned('endpoint-r3-anthropic-v1'), 4096))
        direct = select_transport(self.mode(ANTHROPIC), anthropic, gate=gate)
        self.assertIsInstance(direct, AnthropicTransport)
        self.assertEqual(direct.endpoint, 'https://api.anthropic.com/v1/messages')
        self.assertEqual(anthropic.request(CONTEXT)[0]['model'], 'claude-sonnet-5')
        from .model_endpoint import KNOWN_OUTPUT_LIMITS
        self.assertEqual((KNOWN_OUTPUT_LIMITS['claude-opus-5'], KNOWN_OUTPUT_LIMITS['claude-haiku-5-5']), (128000, 128000))
        from .bedrock_model import BedrockProfileV2, BedrockTransport
        bedrock_ep = {
            'revision': 4, 'label': 'Bedrock', 'kind': 'bedrock',
            'base_url': 'https://bedrock-runtime-fips.us-gov-west-1.amazonaws.com',
            'model': 'anthropic.claude-sonnet-4-5-20250929-v1:0',
            'context_tokens': 200000, 'max_output_tokens': 4096, 'digest': None,
            'key': KEY, 'prompt_cache': True, 'images': True,
        }
        bedrock_profile = select_profile(self.mode(bedrock_ep))
        self.assertIsInstance(bedrock_profile, BedrockProfileV2)
        self.assertEqual((bedrock_profile.model, bedrock_profile.accepts_images,
                          bedrock_profile.accepts_tool_images, bedrock_profile.accepts_closed_tools),
                         ('anthropic.claude-sonnet-4-5-20250929-v1:0', True, True, True))
        bedrock_transport = select_transport(self.mode(bedrock_ep), bedrock_profile, gate=gate)
        self.assertIsInstance(bedrock_transport, BedrockTransport)
        from .aws_sigv4 import sts_host_for_bedrock_host
        self.assertEqual((bedrock_transport.region, bedrock_transport.control_host, bedrock_transport.sts_host),
                         ('us-gov-west-1', 'bedrock-fips.us-gov-west-1.amazonaws.com', 'sts.us-gov-west-1.amazonaws.com'))
        self.assertEqual(sts_host_for_bedrock_host('bedrock-runtime-fips.us-east-1.amazonaws.com'),
                         'sts-fips.us-east-1.amazonaws.com')
        b_prof, b_transp, b_prov = model_for({'transport': 'endpoint', 'endpoint': bedrock_ep, 'revision': 4,
                                              'local_model': None})
        self.assertIsInstance(b_prof, BedrockProfileV2)
        self.assertIsInstance(b_transp, BedrockTransport)
        self.assertEqual(b_prov, 'aws-bedrock')
        # A profile for another endpoint or kind is refused by the transport selection.
        with self.assertRaises(ProviderDenied):
            select_endpoint_transport(endpoint(), llama, gate=gate, sock_read_timeout=30)
        with self.assertRaises(ProviderDenied):
            select_endpoint_transport(LLAMA, ollama, gate=gate, sock_read_timeout=30)
        with self.assertRaises(ProviderDenied):
            EndpointOllamaProfileV2(LLAMA)

    def test_the_turn_resolves_an_endpoint_selection_and_denies_an_unservable_one(self):
        launch = launch_model(key_store=False)
        selection = {'tenant': 't', 'revision': 4, 'transport': 'endpoint', 'local_model': None, 'endpoint': endpoint()}
        turn = resolve_turn_model(launch, selection)
        self.assertEqual((turn['transport'], turn['source'], turn['revision'], turn['endpoint']), ('endpoint', 'selected', 4, endpoint()))
        self.assertEqual(resolve_turn_model(launch, {**selection, 'endpoint': LLAMA})['endpoint'], LLAMA)
        with self.assertRaises(DiagnosticDenied) as caught:
            resolve_turn_model(launch, {**selection, 'endpoint': ANTHROPIC})
        self.assertEqual(from_exception(caught.exception)['code'], 'model-unavailable')
        self.assertIn('Admin, Models', str(caught.exception))
        served = launch_model(key_store=True)
        self.assertEqual(resolve_turn_model(served, {**selection, 'endpoint': ANTHROPIC})['endpoint'], ANTHROPIC)

class EndpointTransportTests(IsolatedAsyncioTestCase):
    async def test_the_ollama_preflight_checks_a_minimum_version_and_the_recorded_digest_only(self):
        transport = EndpointOllamaTransport(endpoint())
        valid = [{'version': VERSION}, {'models': [{'name': endpoint()['model'], 'digest': DIGEST}]}]
        transport.metadata = AsyncMock(side_effect=deepcopy(valid))
        await transport.preflight(None)
        self.assertEqual([call.args[1] for call in transport.metadata.call_args_list], ['/api/version', '/api/tags'])
        # A newer Ollama passes; the exact pin was the launcher's own model's (ADR 0022).
        transport.metadata = AsyncMock(side_effect=[{'version': '0.34.0'}, valid[1]])
        await transport.preflight(None)
        for index, replacement in ((0, {'version': 'different'}), (0, {'version': '0.32.12'}), (1, {'models': []}),
                                   (1, {'models': [{'name': endpoint()['model'], 'digest': 'd' * 64}]}),
                                   (1, {'models': [{'name': 'other', 'digest': DIGEST}]})):
            responses = deepcopy(valid)
            responses[index] = replacement
            transport.metadata = AsyncMock(side_effect=responses)
            with self.subTest(index=index), self.assertRaises(ProviderDenied):
                await transport.preflight(None)
        # A failed preflight ends the turn before any request: ModelNotAttempted, which the
        # worker reports as the fixed model-unavailable diagnostic.
        payload, _, _ = EndpointOllamaProfileV2(endpoint()).request({**CONTEXT, 'tools': []})
        with self.assertRaises(ModelNotAttempted):
            await anext(EndpointOllamaTransport(endpoint(base_url='http://127.0.0.1:9'), gate=NoGate()).events(payload, None))
        # The rounds of a turn share one connection and each checks the model again; the end of the turn closes it.
        from aiohttp import web
        seen, chat = [], json.dumps({'model': endpoint()['model'], 'message': {'role': 'assistant', 'content': 'ok'},
                                     'done': True, 'done_reason': 'stop', 'prompt_eval_count': 5, 'eval_count': 1})

        async def answer(request):
            seen.append((request.path, request.transport))
            if request.path == '/api/chat':
                return web.Response(text=chat + '\n', content_type='application/x-ndjson')
            return web.json_response(valid[0] if request.path == '/api/version' else valid[1])
        app = web.Application()
        app.router.add_route('*', '/{path:.*}', answer)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, '127.0.0.1', 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        turn = EndpointOllamaTransport(endpoint(base_url=f'http://127.0.0.1:{port}'), gate=NoGate())
        for _ in range(2):
            self.assertEqual([event async for event in turn.events(payload, None)][-1]['type'], 'response.completed')
        self.assertEqual([path for path, _ in seen], ['/api/version', '/api/tags', '/api/chat'] * 2)
        self.assertEqual(len({id(connection) for _, connection in seen}), 1)
        connector = turn._connector
        self.assertTrue(await turn.settle())
        self.assertTrue(connector.closed)
        # The decoder accepts the registered model name; ADR 0200 removed the pins.
        self.assertEqual(OllamaDecoder('some:model').model, 'some:model')
        self.assertEqual(EndpointOllamaTransport(endpoint()).base_url, endpoint()['base_url'])
        self.assertFalse(hasattr(OllamaTransport, 'base_url'))
        # Delegated children clone EndpointOllamaTransport using its validated endpoint; remote
        # endpoints stay unserialized (NoGate), while loopback endpoints serialize on the shared gate.
        from .model_delegation import _SerializedTransport, _child_transport
        remote_parent = EndpointOllamaTransport(endpoint())
        remote_child = _child_transport(remote_parent)
        self.assertIsInstance(remote_child, EndpointOllamaTransport)
        self.assertIsNot(remote_child, remote_parent)
        self.assertEqual(remote_child.endpoint, remote_parent.endpoint)
        self.assertIn(remote_child, remote_parent._child_transports)
        import asyncio
        from .async_host_gate import AsyncHostGate, GateCompletion
        class SingleOpGate(AsyncHostGate):
            def __init__(self):
                self.in_op = False
                self.held = False
                self.order = []
            async def _run(self, name, delay=0.0):
                if self.in_op:
                    raise ProviderDenied('Local model admission unavailable.')
                self.in_op = True
                try:
                    if delay:
                        await asyncio.sleep(delay)
                    if name == 'acquire':
                        if self.held:
                            raise ProviderDenied('Local model admission unavailable.')
                        self.held = True
                    elif name == 'release':
                        self.held = False
                    self.order.append(name)
                    return GateCompletion(name, len(self.order))
                finally:
                    self.in_op = False
            async def acquire(self): return await self._run('acquire')
            async def attempted(self): return await self._run('attempted')
            async def terminal(self): return await self._run('terminal', delay=0.01)
            async def release(self): return await self._run('release', delay=0.01)
            async def idle(self): return not self.held
            async def close(self): pass
        shared_gate = SingleOpGate()
        loopback_parent = EndpointOllamaTransport(endpoint(base_url='http://127.0.0.1:11434'), gate=shared_gate)
        loopback_a = _child_transport(loopback_parent)
        loopback_b = _child_transport(loopback_parent)
        self.assertIsInstance(loopback_a, _SerializedTransport)
        self.assertIsInstance(loopback_b, _SerializedTransport)
        self.assertIs(loopback_a._lock, loopback_b._lock)
        self.assertIsInstance(loopback_a._transport, EndpointOllamaTransport)
        self.assertIs(loopback_a._transport.gate, loopback_parent.gate)
        self.assertEqual(len(loopback_parent._child_transports), 2)
        # Error-before-release and early-close must both hold the serialization lock until the
        # background reader finishes draining and releases the shared single-operation host gate.
        def fake_events(child_transport, *, mode):
            async def _events(_payload, _credential):
                await child_transport._gate.acquire()
                await child_transport._gate.attempted()
                q = asyncio.Queue()
                async def _reader():
                    try:
                        if mode == 'error':
                            await q.put(ProviderDenied('Synthetic output error.'))
                            await asyncio.sleep(0.02)
                        elif mode == 'early':
                            await q.put({'type': 'response.output_text.delta', 'delta': 'part'})
                            await asyncio.sleep(0.02)
                        else:
                            await q.put({'type': 'response.completed'})
                        await child_transport._gate.terminal()
                    finally:
                        await child_transport._gate.release()
                        q.put_nowait(None)
                task = asyncio.create_task(_reader())
                child_transport._readers.add(task)
                task.add_done_callback(child_transport._readers.discard)
                while True:
                    item = await q.get()
                    if item is None:
                        return
                    if isinstance(item, BaseException):
                        raise item
                    yield item
            return _events
        loopback_a._transport.events = fake_events(loopback_a._transport, mode='error')
        loopback_b._transport.events = fake_events(loopback_b._transport, mode='ok')
        async def consume_error():
            with self.assertRaisesRegex(ProviderDenied, 'Synthetic output error'):
                async for _ in loopback_a.events({}, None):
                    pass
        async def consume_ok():
            return [ev async for ev in loopback_b.events({}, None)]
        _, got_b = await asyncio.gather(consume_error(), consume_ok())
        self.assertEqual(got_b, [{'type': 'response.completed'}])
        self.assertEqual(shared_gate.order,
                         ['acquire', 'attempted', 'terminal', 'release',
                          'acquire', 'attempted', 'terminal', 'release'])
        # Early consumer close on child A also waits for reader cleanup and gate release before child B acquires.
        shared_gate.order.clear()
        loopback_a._transport.events = fake_events(loopback_a._transport, mode='early')
        loopback_b._transport.events = fake_events(loopback_b._transport, mode='ok')
        async def consume_early():
            stream = loopback_a.events({}, None)
            try:
                first = await anext(stream)
                self.assertEqual(first['type'], 'response.output_text.delta')
            finally:
                await stream.aclose()
        _, got_b2 = await asyncio.gather(consume_early(), consume_ok())
        self.assertEqual(got_b2, [{'type': 'response.completed'}])
        self.assertEqual(shared_gate.order,
                         ['acquire', 'attempted', 'terminal', 'release',
                          'acquire', 'attempted', 'terminal', 'release'])

    async def test_the_llama_preflight_checks_the_model_path_without_a_pinned_build(self):
        from .model_endpoint_transport import llama_transport
        transport = llama_transport(LLAMA, EndpointLlamaProfileV2(LLAMA))
        props = {'build_info': 'whatever', 'model_path': '/models/q.gguf', 'default_generation_settings': {'n_ctx': 8192}}
        models = {'data': [{'id': '/models/q.gguf'}]}
        transport.metadata = AsyncMock(side_effect=[props, models])
        await transport.preflight(None)
        transport.metadata = AsyncMock(side_effect=[{**props, 'model_path': '/other.gguf'}, models])
        with self.assertRaises(ProviderDenied):
            await transport.preflight(None)
        # A server started with --alias lists only the alias.
        aliased = llama_transport({**LLAMA, 'model': 'q-alias'}, EndpointLlamaProfileV2({**LLAMA, 'model': 'q-alias'}))
        aliased.metadata = AsyncMock(side_effect=[{**props, 'model_alias': 'q-alias'}, {'data': [{'id': 'q-alias'}]}])
        await aliased.preflight(None)
        for bad in ([{**props, 'model_alias': 'other'}, {'data': [{'id': 'q-alias'}]}],
                    [{**props, 'model_alias': 'q-alias'}, {'data': [{'id': 'q-alias'}, {'id': 'x'}]}],
                    [['not', 'props'], {'data': [{'id': 'q-alias'}]}],
                    [{**props, 'model_alias': 'q-alias'}, ['q-alias']],
                    [{'model_alias': 'q-alias'}, {'data': [{'id': 'q-alias'}]}]):
            aliased.metadata = AsyncMock(side_effect=bad)
            with self.assertRaises(ProviderDenied):
                await aliased.preflight(None)


class Handler(BaseHTTPRequestHandler):
    routes = {}
    seen = []
    keys = []  # the x-api-key header of every request, None when absent
    posts = []  # (path, x-api-key, JSON body) of every POST
    stream = b''

    def do_POST(self):
        """A fake Anthropic Messages endpoint: one fixed SSE body for a POST."""
        length = int(self.headers.get('Content-Length', '0'))
        Handler.posts.append((self.path, self.headers.get('x-api-key'), json.loads(self.rfile.read(length))))
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(Handler.stream)))
        self.end_headers()
        self.wfile.write(Handler.stream)

    def do_GET(self):
        Handler.seen.append((self.path, self.headers.get('Authorization')))
        Handler.keys.append(self.headers.get('x-api-key'))
        status, body = self.routes.get(self.path, (404, {}))
        if status == 'redirect':
            self.send_response(302)
            self.send_header('Location', 'http://127.0.0.1:9/elsewhere')
            self.end_headers()
            return
        if status == 'hang':
            time.sleep(30)
            return
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class ProbeTests(TestCase):
    """The Test button's probe: fixed outcomes, no prompt, bounded time."""

    def setUp(self):
        Handler.routes, Handler.seen, Handler.keys, Handler.posts = {}, [], [], []
        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def target(self, kind='ollama', model='gemma4:26b-a4b-it-mtp-q4_K_M', digest=None, build=None):
        return {'kind': kind, 'base_url': self.base, 'model': model, 'digest': digest, 'build': build}

    def test_ollama_outcomes(self):
        Handler.routes = {'/api/version': (200, {'version': VERSION}),
                          '/api/tags': (200, {'models': [{'name': 'gemma4:26b-a4b-it-mtp-q4_K_M', 'digest': DIGEST}]})}
        self.assertEqual(probe(self.target()), {'outcome': 'reachable', 'server_version': VERSION, 'model_digest': DIGEST, 'model_path': ''})
        self.assertEqual(probe(self.target(digest=DIGEST))['outcome'], 'reachable')
        self.assertEqual(probe(self.target(digest='e' * 64)), {'outcome': 'digest-changed', 'server_version': VERSION, 'model_digest': DIGEST, 'model_path': ''})
        self.assertEqual(probe(self.target(model='other'))['outcome'], 'model-missing')
        self.assertEqual([path for path, _ in Handler.seen], ['/api/version', '/api/tags'] * 4)
        # A newer Ollama is reachable; one older than the qualified version is not.
        Handler.routes['/api/version'] = (200, {'version': '0.33.1'})
        self.assertEqual(probe(self.target()), {'outcome': 'reachable', 'server_version': '0.33.1', 'model_digest': DIGEST, 'model_path': ''})
        Handler.routes['/api/version'] = (200, {'version': '0.1.0'})
        self.assertEqual(probe(self.target()), {'outcome': 'version-mismatch', 'server_version': '0.1.0', 'model_digest': '', 'model_path': ''})
        Handler.routes['/api/version'] = (200, {'version': 'x' * 200, 'note': 'ignored'})
        self.assertEqual(probe(self.target())['server_version'], 'x' * 64)
        Handler.routes['/api/version'] = (500, {'error': 'boom'})
        self.assertEqual(probe(self.target()), {'outcome': 'unreachable', 'server_version': '', 'model_digest': '', 'model_path': ''})
        Handler.routes['/api/version'] = ('redirect', None)
        self.assertEqual(probe(self.target())['outcome'], 'unreachable')  # never followed
        self.assertNotIn('/elsewhere', [path for path, _ in Handler.seen])
        self.assertTrue(all(auth is None for _, auth in Handler.seen))  # no key ever leaves
        # Model discovery reads closed fields from Ollama and OpenAI-compatible servers and maps 404/401 cleanly.
        from .model_endpoint import discover_models
        self.assertEqual(discover_models({'kind': 'ollama', 'base_url': self.base}),
                         {'outcome': 'ok', 'models': [{'id': 'gemma4:26b-a4b-it-mtp-q4_K_M', 'label': '',
                                                       'context_tokens': None, 'max_output_tokens': None}]})
        Handler.routes = {'/api/v1/models': (200, {'data': [
            {'id': 'anthropic/claude-sonnet-4.5', 'name': 'Anthropic: Claude Sonnet 4.5',
             'context_length': 1_000_000, 'top_provider': {'max_completion_tokens': 64_000}, 'extra': 'ignored'},
            {'id': 'bad id with spaces'},
        ]})}
        self.assertEqual(discover_models({'kind': 'openai', 'base_url': self.base + '/api/v1'}, credential='sk-test'),
                         {'outcome': 'ok', 'models': [{'id': 'anthropic/claude-sonnet-4.5',
                                                       'label': 'Anthropic: Claude Sonnet 4.5',
                                                       'context_tokens': 1_000_000, 'max_output_tokens': 64_000}]})
        Handler.routes = {'/openai/v1/models': (404, {})}
        self.assertEqual(discover_models({'kind': 'openai', 'base_url': self.base + '/openai/v1'}, credential='sk-test'),
                         {'outcome': 'unsupported', 'models': []})
        Handler.routes = {'/v1/models': (401, {})}
        self.assertEqual(discover_models({'kind': 'openai', 'base_url': self.base}, credential='sk-bad'),
                         {'outcome': 'key-refused', 'models': []})
        # Anthropic discovery requires a key and follows bounded after_id pagination across pages.
        from unittest.mock import patch
        with patch('workspaces.model_endpoint.ANTHROPIC_API_BASE', self.base):
            self.assertEqual(discover_models({'kind': 'anthropic', 'base_url': self.base}),
                             {'outcome': 'key-refused', 'models': []})
            Handler.routes = {
                '/v1/models?limit=1000': (200, {
                    'data': [{'id': 'claude-opus-5-5', 'display_name': 'Claude Opus 5.5'}],
                    'has_more': True, 'last_id': 'claude-opus-5-5',
                }),
                '/v1/models?limit=1000&after_id=claude-opus-5-5': (200, {
                    'data': [{'id': 'claude-opus-5-6', 'display_name': 'Claude Opus 5.6',
                              'max_input_tokens': 1_000_000, 'max_tokens': 128_000}],
                    'has_more': False, 'last_id': 'claude-opus-5-6',
                }),
            }
            self.assertEqual(discover_models({'kind': 'anthropic', 'base_url': self.base}, credential='sk-ant-test'),
                             {'outcome': 'ok', 'models': [
                                 {'id': 'claude-opus-5-5', 'label': 'Claude Opus 5.5',
                                  'context_tokens': None, 'max_output_tokens': None},
                                 {'id': 'claude-opus-5-6', 'label': 'Claude Opus 5.6',
                                  'context_tokens': 1_000_000, 'max_output_tokens': 128_000},
                             ]})

    def test_llama_server_and_anthropic_outcomes(self):
        Handler.routes = {'/props': (200, {'build_info': 'b10798', 'model_path': '/models/q.gguf', 'model_alias': 'q'}),
                          '/v1/models': (200, {'data': [{'id': '/models/q.gguf'}]})}
        self.assertEqual(probe(self.target('llama-server', '/models/q.gguf')),
                         {'outcome': 'reachable', 'server_version': 'b10798', 'model_digest': '', 'model_path': '/models/q.gguf'})
        # An endpoint may name the --alias, which the server then lists alone.
        self.assertEqual(probe(self.target('llama-server', 'q'))['outcome'], 'model-missing')
        Handler.routes['/v1/models'] = (200, {'data': [{'id': 'q'}]})
        self.assertEqual(probe(self.target('llama-server', 'q')),
                         {'outcome': 'reachable', 'server_version': 'b10798', 'model_digest': '', 'model_path': '/models/q.gguf'})
        self.assertEqual(probe(self.target('llama-server', 'q', build='b10798'))['outcome'], 'model-missing')
        self.assertEqual(probe(self.target('llama-server', 'other'))['outcome'], 'model-missing')
        Handler.routes['/v1/models'] = (500, {})
        self.assertEqual(probe(self.target('llama-server', 'q'))['outcome'], 'unreachable')
        Handler.routes['/v1/models'] = (200, [{'id': 'q'}])
        self.assertEqual(probe(self.target('llama-server', 'q'))['outcome'], 'unreachable')
        Handler.routes['/v1/models'] = (200, {'data': [{'id': '/models/q.gguf'}]})
        self.assertEqual(probe(self.target('llama-server', '/models/q.gguf', build='b10798'))['outcome'], 'reachable')
        self.assertEqual(probe(self.target('llama-server', '/models/q.gguf', build='b1'))['outcome'], 'version-mismatch')
        self.assertEqual(probe(self.target('llama-server', '/models/x.gguf')), {'outcome': 'model-missing', 'server_version': 'b10798', 'model_digest': '', 'model_path': '/models/q.gguf'})
        Handler.routes['/props'] = (401, {})
        self.assertEqual(probe(self.target('llama-server', '/models/q.gguf'))['outcome'], 'unsupported')
        Handler.routes = {'/v1/models': (401, {'type': 'error'})}
        self.assertEqual(probe(self.target('anthropic', 'claude-sonnet-5')), {'outcome': 'reachable', 'server_version': '', 'model_digest': '', 'model_path': ''})
        Handler.routes = {'/v1/models': (200, {'data': []})}
        self.assertEqual(probe(self.target('anthropic', 'claude-sonnet-5'))['outcome'], 'reachable')
        Handler.routes = {}
        self.assertEqual(probe(self.target('anthropic', 'claude-sonnet-5'))['outcome'], 'unreachable')
        self.assertEqual(probe(self.target('llama-server', '/models/q.gguf'))['outcome'], 'unreachable')
        self.assertTrue(all(key is None for key in Handler.keys))  # a keyless probe sends no key

    def test_an_anthropic_endpoint_with_its_key_verifies_the_model_id(self):
        """ADR 0076: with the registered key the probe retrieves the named model
        (no prompt, no tokens); the key is a request header and nothing else."""
        secret = 'sk-ant-probe-secret'
        target = {**self.target('anthropic', 'claude-sonnet-5'), 'key': KEY}
        Handler.routes = {'/v1/models/claude-sonnet-5': (200, {'id': 'claude-sonnet-5', 'type': 'model', 'display_name': 'Claude'})}
        result = probe(target, credential=secret)
        self.assertEqual(result, {'outcome': 'reachable', 'server_version': '', 'model_digest': '', 'model_path': ''})
        self.assertEqual(Handler.seen[-1][0], '/v1/models/claude-sonnet-5')
        self.assertEqual(Handler.keys, [secret])
        # The provider's capabilities say whether the model refuses thinking
        # disabled, and which effort levels it accepts.
        for supported, thinking in ((False, 'required'), (True, 'optional')):
            Handler.routes = {'/v1/models/claude-sonnet-5': (200, {'id': 'claude-sonnet-5', 'capabilities': {
                'thinking': {'types': {'disabled': {'supported': supported}}},
                'effort': {'supported': True, 'low': {'supported': True}, 'medium': {'supported': False},
                           'max': {'supported': True}, 'ultra': {'supported': True}}}})}
            result = probe(target, credential=secret)
            self.assertEqual((result['thinking'], result['efforts']), (thinking, 'low,max'))
            self.assertEqual(result_checked(result), result)
        with self.assertRaises(ProviderDenied):
            result_checked({**result, 'efforts': 'max,low'})
        Handler.routes = {'/v1/models/claude-sonnet-5': (404, {'type': 'error', 'error': {'type': 'not_found_error'}})}
        self.assertEqual(probe(target, credential=secret)['outcome'], 'model-missing')
        Handler.routes = {'/v1/models/claude-sonnet-5': (200, {'id': 'claude-sonnet-4-5'})}
        self.assertEqual(probe(target, credential=secret)['outcome'], 'model-missing')
        for status in (401, 403):
            Handler.routes = {'/v1/models/claude-sonnet-5': (status, {'type': 'error', 'error': {'type': 'authentication_error'}})}
            self.assertEqual(probe(target, credential=secret)['outcome'], 'key-refused')
        Handler.routes = {'/v1/models/claude-sonnet-5': (500, {'type': 'error'})}
        self.assertEqual(probe(target, credential=secret)['outcome'], 'unreachable')
        # The model id is one path segment; a name with a slash or a dot segment
        # is refused before any request (ADR 0120 test 20), so nothing leaves
        # the models route.
        Handler.routes = {'/v1/models/../messages': (200, {'id': '../messages'})}
        with self.assertRaises(ProviderDenied):
            probe({**target, 'model': '../messages'}, credential=secret)
        self.assertTrue(all(path.startswith('/v1/models/') for path, _ in Handler.seen))
        # Nothing of the key is in any result; only the models route ever saw it.
        self.assertNotIn(secret, json.dumps([probe(target, credential=secret)]))
        self.assertTrue(all(key == secret for key in Handler.keys))
        # A credential for a kind without a key, or a malformed one, is refused before any request.
        requests = len(Handler.seen)
        for bad_target, credential in ((self.target(), secret), (target, ''), (target, 'sk ant'), (target, 'x' * 5000), (target, 7)):
            with self.subTest(credential=credential), self.assertRaises(ProviderDenied):
                probe(bad_target, credential=credential)
        self.assertEqual(len(Handler.seen), requests)

        # Bedrock probe and discovery: JSON credential (even spaced) + control-plane/runtime fallback.
        from .model_endpoint import discover_models
        bedrock_secret = json.dumps({
            'mode': 'access_key',
            'access_key_id': 'TESTBEDROCKKEY000001',
            'secret_access_key': 'test-secret',
        })
        bedrock_target = {
            'kind': 'bedrock',
            'base_url': 'https://bedrock-runtime.us-east-1.amazonaws.com',
            'model': 'anthropic.claude-sonnet-4-5-20250929-v1:0',
            'digest': None,
            'build': None,
            'key': KEY,
        }
        self.assertEqual(probe(bedrock_target, credential=None)['outcome'], 'key-refused')
        self.assertEqual(discover_models({'kind': 'bedrock', 'base_url': bedrock_target['base_url']},
                                         credential=None)['outcome'], 'key-refused')
        with self.assertRaises(ProviderDenied):
            probe(bedrock_target, credential='not-json')
        with self.assertRaises(ProviderDenied):
            discover_models({'kind': 'bedrock', 'base_url': bedrock_target['base_url']}, credential='not-json')

        probe_calls = []

        class FakeBedrockProbe:
            responses = {}

            def __init__(self, base_url, timeout):
                self.base_url = base_url

            def get(self, path, headers=None):
                return self.send('GET', path, None, headers)

            def send(self, method, path, body, headers=None):
                probe_calls.append((self.base_url, method, path, dict(headers or {})))
                status, payload = self.responses[(self.base_url, method, path)]
                return status, json.dumps(payload).encode()

        with mock.patch('workspaces.model_endpoint._Probe', FakeBedrockProbe):
            ctrl = 'https://bedrock.us-east-1.amazonaws.com'
            rt = 'https://bedrock-runtime.us-east-1.amazonaws.com'
            enc_model = 'anthropic.claude-sonnet-4-5-20250929-v1%3A0'
            FakeBedrockProbe.responses = {
                (ctrl, 'GET', f'/inference-profiles/{enc_model}'): (404, {}),
                (ctrl, 'GET', f'/foundation-models/{enc_model}'): (200, {'modelId': bedrock_target['model']}),
            }
            res = probe(bedrock_target, credential=bedrock_secret)
            self.assertEqual(res['outcome'], 'reachable')
            self.assertIn('Authorization', probe_calls[-1][3])
            self.assertNotIn('test-secret', json.dumps(res))

            FakeBedrockProbe.responses = {
                (ctrl, 'GET', f'/inference-profiles/{enc_model}'): (403, {}),
                (rt, 'POST', f'/model/{enc_model}/converse'): (400, {'message': 'messages empty'}),
            }
            res = probe(bedrock_target, credential=bedrock_secret)
            self.assertEqual((res['outcome'], res.get('model_unverified')), ('reachable', True))

            FakeBedrockProbe.responses[(rt, 'POST', f'/model/{enc_model}/converse')] = (
                400, {'message': 'The provided model identifier is invalid.'},
            )
            self.assertEqual(probe(bedrock_target, credential=bedrock_secret)['outcome'], 'model-missing')

            FakeBedrockProbe.responses[(rt, 'POST', f'/model/{enc_model}/converse')] = (404, {})
            self.assertEqual(probe(bedrock_target, credential=bedrock_secret)['outcome'], 'model-missing')

            FakeBedrockProbe.responses[(rt, 'POST', f'/model/{enc_model}/converse')] = (403, {})
            self.assertEqual(probe(bedrock_target, credential=bedrock_secret)['outcome'], 'key-refused')

            FakeBedrockProbe.responses = {
                (ctrl, 'GET', '/inference-profiles'): (200, {'inferenceProfileSummaries': [
                    {'inferenceProfileId': 'us.anthropic.claude-sonnet-4-5-20250929-v1:0',
                     'inferenceProfileName': 'US Claude Sonnet 4.5', 'extra': 'drop'},
                ], 'nextToken': 'page2'}),
                (ctrl, 'GET', '/inference-profiles?nextToken=page2'): (200, {'inferenceProfileSummaries': [
                    {'inferenceProfileId': 'us.anthropic.claude-haiku-4-5-20251001-v1:0',
                     'inferenceProfileName': 'US Claude Haiku 4.5'},
                ]}),
                (ctrl, 'GET', '/foundation-models'): (200, {'modelSummaries': [
                    {'modelId': 'anthropic.claude-sonnet-4-5-20250929-v1:0', 'modelName': 'Claude Sonnet 4.5',
                     'responseStreamingSupported': True, 'inferenceTypesSupported': ['ON_DEMAND']},
                    {'modelId': 'anthropic.claude-provisioned-only-v1:0', 'modelName': 'Provisioned Only',
                     'responseStreamingSupported': True, 'inferenceTypesSupported': ['PROVISIONED']},
                    {'modelId': 'amazon.titan-embed-text-v1', 'modelName': 'Titan Embed',
                     'responseStreamingSupported': False},
                ]}),
            }
            listed = discover_models({'kind': 'bedrock', 'base_url': rt}, credential=bedrock_secret)
            self.assertEqual(listed, {
                'outcome': 'ok',
                'models': [
                    {'id': 'us.anthropic.claude-sonnet-4-5-20250929-v1:0', 'label': 'US Claude Sonnet 4.5',
                     'context_tokens': None, 'max_output_tokens': None},
                    {'id': 'us.anthropic.claude-haiku-4-5-20251001-v1:0', 'label': 'US Claude Haiku 4.5',
                     'context_tokens': None, 'max_output_tokens': None},
                    {'id': 'anthropic.claude-sonnet-4-5-20250929-v1:0', 'label': 'Claude Sonnet 4.5',
                     'context_tokens': None, 'max_output_tokens': None},
                ],
            })

            # Bedrock OpenAI-compatible runtime host with a bearer API key reads the derived control-host catalog.
            api_key = 'bedrock-api-key-secret'
            rt_openai = f'{rt}/openai/v1'
            auth_bearer = {'Authorization': f'Bearer {api_key}'}
            catalog_responses = {
                (ctrl, 'GET', '/inference-profiles'): (200, {'inferenceProfileSummaries': [
                    {'inferenceProfileId': 'us.xai.grok-4.7', 'inferenceProfileName': 'US Grok 4.7', 'extra': 'drop'},
                ], 'nextToken': 'page2'}),
                (ctrl, 'GET', '/inference-profiles?nextToken=page2'): (200, {'inferenceProfileSummaries': [
                    {'inferenceProfileId': 'us.moonshotai.kimi-k3.1', 'inferenceProfileName': 'US Kimi K3.1'},
                    {'inferenceProfileId': 'us.anthropic.claude-haiku-5-5', 'inferenceProfileName': 'US Claude Haiku 5.5',
                     'models': [{'modelArn': 'arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-haiku-5-5'}]},
                ]}),
                (ctrl, 'GET', '/foundation-models'): (200, {'modelSummaries': [
                    {'modelId': 'amazon.ergo-1.0', 'modelName': 'Amazon Ergo 1.0',
                     'responseStreamingSupported': True, 'inferenceTypesSupported': ['ON_DEMAND']},
                    {'modelId': 'xai.grok-4.7', 'modelName': 'Grok 4.7', 'inferenceAPIsSupported': {'openAiChatCompletions': True},
                     'responseStreamingSupported': True, 'inferenceTypesSupported': ['INFERENCE_PROFILE']},
                    # The OpenAI-compatible route does not serve these two, so no list and no test accepts them.
                    {'modelId': 'anthropic.claude-haiku-5-5', 'inferenceAPIsSupported': {'openAiChatCompletions': False},
                     'responseStreamingSupported': True, 'inferenceTypesSupported': ['INFERENCE_PROFILE']},
                    {'modelId': 'amazon.nova-micro-v1:0', 'inferenceAPIsSupported': {'openAiChatCompletions': False},
                     'responseStreamingSupported': True, 'inferenceTypesSupported': ['ON_DEMAND']},
                    {'modelId': 'amazon.titan-embed-text-v1', 'modelName': 'Titan Embed',
                     'responseStreamingSupported': False},
                ]}),
            }
            FakeBedrockProbe.responses = dict(catalog_responses)
            probe_calls.clear()
            listed_api = discover_models({'kind': 'openai', 'base_url': rt_openai}, credential=api_key)
            self.assertEqual(listed_api, {
                'outcome': 'ok',
                'models': [
                    {'id': 'us.xai.grok-4.7', 'label': 'US Grok 4.7',
                     'context_tokens': None, 'max_output_tokens': None},
                    {'id': 'us.moonshotai.kimi-k3.1', 'label': 'US Kimi K3.1',
                     'context_tokens': None, 'max_output_tokens': None},
                    {'id': 'amazon.ergo-1.0', 'label': 'Amazon Ergo 1.0',
                     'context_tokens': None, 'max_output_tokens': None},
                ],
            })
            self.assertTrue(all(call[0] == ctrl and call[3] == auth_bearer for call in probe_calls))

            FakeBedrockProbe.responses = {
                (ctrl, 'GET', '/inference-profiles'): (403, {}),
                (ctrl, 'GET', '/foundation-models'): (403, {}),
            }
            self.assertEqual(discover_models({'kind': 'openai', 'base_url': rt_openai}, credential=api_key),
                             {'outcome': 'unsupported', 'models': []})

            FakeBedrockProbe.responses = {
                (ctrl, 'GET', '/inference-profiles'): (401, {}),
                (ctrl, 'GET', '/foundation-models'): (401, {}),
            }
            self.assertEqual(discover_models({'kind': 'openai', 'base_url': rt_openai}, credential=api_key),
                             {'outcome': 'key-refused', 'models': []})

            fips_rt = 'https://bedrock-runtime-fips.us-gov-west-1.amazonaws.com/openai/v1'
            fips_ctrl = 'https://bedrock-fips.us-gov-west-1.amazonaws.com'
            FakeBedrockProbe.responses = {
                (fips_ctrl, 'GET', '/inference-profiles'): (200, {'inferenceProfileSummaries': [
                    {'inferenceProfileId': 'us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0',
                     'inferenceProfileName': 'Gov Claude Sonnet 4.5'},
                ]}),
                (fips_ctrl, 'GET', '/foundation-models'): (200, {'modelSummaries': []}),
            }
            probe_calls.clear()
            self.assertEqual(discover_models({'kind': 'openai', 'base_url': fips_rt}, credential=api_key)['outcome'], 'ok')
            self.assertTrue(all(call[0] == fips_ctrl and call[3] == auth_bearer for call in probe_calls))

            for other_base, expected_path in (
                ('https://bedrock-mantle.us-east-1.api.aws/v1', '/v1/models'),
                ('https://bedrock-runtime.us-east-1.amazonaws.com:8443/openai/v1', '/openai/v1/models'),
                ('https://bedrock-runtime.us-east-1.amazonaws.com.evil.test/openai/v1', '/openai/v1/models'),
            ):
                normalized_other = normalized_base_url(other_base, allow_path=True)
                FakeBedrockProbe.responses = {(normalized_other, 'GET', expected_path): (200, {'data': [{'id': 'm1'}]})}
                probe_calls.clear()
                self.assertEqual(discover_models({'kind': 'openai', 'base_url': other_base}, credential=api_key),
                                 {'outcome': 'ok', 'models': [{'id': 'm1', 'label': '', 'context_tokens': None,
                                                               'max_output_tokens': None}]})
                self.assertEqual([(call[0], call[2]) for call in probe_calls], [(normalized_other, expected_path)])
                self.assertNotIn(ctrl, [call[0] for call in probe_calls])

            openai_bedrock_target = {
                'kind': 'openai', 'base_url': rt_openai, 'model': 'us.xai.grok-4.7',
                'digest': None, 'build': None, 'key': KEY,
            }
            FakeBedrockProbe.responses = {
                **catalog_responses,
                (rt_openai, 'POST', '/openai/v1/chat/completions'): (400, {'error': {'message': 'messages empty'}}),
            }
            res = probe(openai_bedrock_target, credential=api_key)
            self.assertEqual((res['outcome'], res.get('model_unverified')), ('reachable', None))
            self.assertNotIn(api_key, json.dumps(res))

            for name in ('xai.grok-4.7', 'us.anthropic.claude-haiku-5-5', 'amazon.nova-micro-v1:0'):
                self.assertEqual(probe({**openai_bedrock_target, 'model': name}, credential=api_key)['outcome'], 'model-missing')

            app_profile_arn = 'arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/abc123'
            res = probe({**openai_bedrock_target, 'model': app_profile_arn}, credential=api_key)
            self.assertEqual((res['outcome'], res.get('model_unverified')), ('reachable', True))

            # The key reads the catalog, so a refusal is about the model that AWS has not opened to the account.
            FakeBedrockProbe.responses[(rt_openai, 'POST', '/openai/v1/chat/completions')] = (403, {})
            self.assertEqual(probe(openai_bedrock_target, credential=api_key)['outcome'], 'model-missing')

            FakeBedrockProbe.responses = {
                (ctrl, 'GET', '/inference-profiles'): (403, {}),
                (ctrl, 'GET', '/foundation-models'): (403, {}),
                (rt_openai, 'POST', '/openai/v1/chat/completions'): (400, {'error': {'message': 'messages empty'}}),
            }
            res = probe(openai_bedrock_target, credential=api_key)
            self.assertEqual((res['outcome'], res.get('model_unverified')), ('reachable', True))

            FakeBedrockProbe.responses[(rt_openai, 'POST', '/openai/v1/chat/completions')] = (401, {})
            self.assertEqual(probe(openai_bedrock_target, credential=api_key)['outcome'], 'key-refused')

            FakeBedrockProbe.responses = {
                (ctrl, 'GET', '/inference-profiles'): (401, {}),
                (ctrl, 'GET', '/foundation-models'): (401, {}),
            }
            self.assertEqual(probe(openai_bedrock_target, credential=api_key)['outcome'], 'key-refused')

            FakeBedrockProbe.responses = {
                (ctrl, 'GET', '/inference-profiles'): (200, {'inferenceProfileSummaries': []}),
                (ctrl, 'GET', '/foundation-models'): (403, {}),
                (rt_openai, 'POST', '/openai/v1/chat/completions'): (400, {'error': {'message': 'messages empty'}}),
            }
            res = probe({**openai_bedrock_target, 'model': 'amazon.ergo-1.0'}, credential=api_key)
            self.assertEqual((res['outcome'], res.get('model_unverified')), ('reachable', True))

    def test_an_unreachable_or_silent_endpoint_ends_within_the_bounded_timeout(self):
        started = time.monotonic()
        self.assertEqual(probe({'kind': 'ollama', 'base_url': 'http://127.0.0.1:9', 'model': 'm', 'digest': None, 'build': None},
                               timeout=2)['outcome'], 'unreachable')
        self.assertLess(time.monotonic() - started, 2)
        # A socket that accepts and never answers: the deadline ends the probe.
        silent = socket.socket()
        silent.bind(('127.0.0.1', 0))
        silent.listen(1)
        self.addCleanup(silent.close)
        started = time.monotonic()
        result = probe({'kind': 'llama-server', 'base_url': f'http://127.0.0.1:{silent.getsockname()[1]}', 'model': '/m',
                        'digest': None, 'build': None}, timeout=1)
        self.assertEqual(result['outcome'], 'unreachable')
        self.assertLess(time.monotonic() - started, 3)
        # A TLS endpoint that is a plain server: the handshake fails as tls-refused, not as server text.
        result = probe({'kind': 'ollama', 'base_url': f'https://127.0.0.1:{self.server.server_port}', 'model': 'm',
                        'digest': None, 'build': None}, timeout=2)
        self.assertIn(result['outcome'], ('tls-refused', 'unreachable'))
        with self.assertRaises(ProviderDenied):
            probe(self.target(), timeout=0)


class FakeModelKeyCustody:
    """The model-provider key store of a web world, in process: the open secret
    store (docs/editions.md decision 4a) and the key authority (registry mode, no frozen
    key) over a private directory, holding one key registered from the page. The
    control plane's identity (`REGISTRAR`) registers, retires and tests; the model
    account (`MODEL`) resolves for an admitted round. Never a real key."""
    MODEL, REGISTRAR, CUSTODY = 100, 510001, 101

    def __init__(self, tenant, key, secret, grant=None, provider='anthropic'):
        import tempfile
        from .model_provider_key_runtime import ModelProviderKeyAuthority
        from .secret_store import OpenSecretRecords, OpenSecretStore
        self.tenant, self.key, self.requests = tenant, key, []
        self.binding = {'class': 'model-provider-key', 'owner': {'tenant': tenant}, 'provider': provider,
                        'provider_workspace': key['provider_workspace'], 'key_id': key['key_id'],
                        'key_version': key['key_version']}
        self.current = {'handle': key['handle'], 'binding': self.binding}
        self.grant = grant
        self.authority = ModelProviderKeyAuthority(lambda run: self.grant, allowed_uid=self.CUSTODY,
                                                   registry=lambda tenant, provider=None: self.current, tenant=tenant)
        self.directory = tempfile.TemporaryDirectory()
        self.custody = OpenSecretStore(OpenSecretRecords(self.directory.name, 'model-provider-key'),
                                       lambda request: self.authority.handle(request, self.CUSTODY),
                                       resolver_uid=self.MODEL, registrar_uid=self.REGISTRAR)
        self.custody.handle({'action': 'create', 'handle': key['handle'], 'binding': self.binding,
                             'secret': base64.b64encode(secret.encode()).decode()}, self.REGISTRAR)

    def resolve(self, request):
        """What the registry process sends over the custody socket."""
        self.requests.append(deepcopy(request))
        return self.custody.handle(request, self.REGISTRAR)

    def rpc(self, socket_path, request, *, expected_uid=None, **_):
        """The worker's `rpc` to the custody socket, as the model account."""
        self.requests.append(deepcopy(request))
        return self.custody.handle(request, self.MODEL)

    def retire(self):
        self.custody.handle({'action': 'retire', 'handle': self.key['handle'], 'binding': self.binding}, self.REGISTRAR)
        self.current = None

    def close(self):
        self.custody.close()
        self.directory.cleanup()


class RegistryTestActionTests(TestCase):
    """The registry's `test` action: the control plane's own uid and a registered target (ADR 0200: no pins)."""

    def setUp(self):
        self.tenant = str(uuid4())
        self.probed = []

        def fake_probe(target):
            self.probed.append(target)
            return {'outcome': 'reachable', 'server_version': VERSION, 'model_digest': DIGEST, 'model_path': ''}
        self.core = ModelSelectionRegistry(lambda tenant, subject: None, allowed_uid=0, tester_uid=1001, probe=fake_probe)

    def test_the_tester_runs_the_probe_against_a_registered_target_and_nothing_else(self):
        target = {'kind': 'ollama', 'base_url': 'https://ollama.example.test:11434', 'model': 'm', 'digest': None, 'build': None}
        result = self.core.handle({'action': 'test', 'tenant': self.tenant, 'endpoint': target}, 1001)
        self.assertEqual(result['outcome'], 'reachable')
        self.assertEqual(self.probed, [target])
        pin = 'local:gemma4:26b-a4b-it-mtp-q4_K_M'
        for bad, uid in (({'action': 'test', 'tenant': self.tenant, 'endpoint': target}, 0),
                         ({'action': 'test', 'tenant': self.tenant, 'endpoint': target}, 1002),
                         ({'action': 'test', 'tenant': self.tenant, 'pin': 'anthropic-direct'}, 1001),
                         ({'action': 'test', 'tenant': self.tenant, 'pin': pin}, 1001),
                         ({'action': 'test', 'tenant': self.tenant, 'pin': pin, 'endpoint': target}, 1001),
                         ({'action': 'test', 'tenant': 'x', 'endpoint': target}, 1001),
                         ({'action': 'test', 'tenant': self.tenant, 'endpoint': {**target, 'kind': 'x'}}, 1001),
                         ({'action': 'test', 'tenant': self.tenant}, 1001),
                         ({'action': 'current', 'tenant': self.tenant}, 1001)):
            with self.subTest(bad=bad, uid=uid), self.assertRaises(ProviderDenied):
                self.core.handle(bad, uid)
        self.assertEqual(len(self.probed), 1)
        # The launcher's own identity still answers `current`; a registry without a tester refuses every test.
        subject = str(uuid4())
        self.assertIsNone(self.core.handle({'action': 'current', 'tenant': self.tenant, 'subject': subject}, 0))
        with self.assertRaises(ProviderDenied):
            ModelSelectionRegistry(lambda tenant, subject: None, allowed_uid=0).handle(
                {'action': 'test', 'tenant': self.tenant, 'endpoint': target}, 0)
        # A probe answer outside the fixed outcomes never leaves the registry.
        bad_core = ModelSelectionRegistry(lambda tenant, subject: None, allowed_uid=0, tester_uid=1001,
                                          probe=lambda target: {'outcome': 'weird', 'server_version': 'x', 'model_digest': '', 'model_path': ''})
        with self.assertRaises(ProviderDenied):
            bad_core.handle({'action': 'test', 'tenant': self.tenant, 'endpoint': target}, 1001)
        # Model discovery enforces the same tester identity and closed result shape.
        discovered = []
        disc_core = ModelSelectionRegistry(
            lambda tenant, subject: None, allowed_uid=0, tester_uid=1001,
            discover=lambda target, **kw: (discovered.append((target, kw.get('credential'))),
                                           {'outcome': 'ok', 'models': [{'id': 'm1', 'label': 'Model 1',
                                                                         'context_tokens': 8192, 'max_output_tokens': 2048}]})[1],
            credential=lambda tenant, key, **kw: 'sk-discovered')
        disc_target = {'kind': 'openai', 'base_url': 'https://openrouter.ai/api/v1', 'key': KEY}
        self.assertEqual(disc_core.handle({'action': 'list_models', 'tenant': self.tenant, 'endpoint': disc_target}, 1001)['models'][0]['id'], 'm1')
        self.assertEqual(discovered, [(disc_target, 'sk-discovered')])
        with self.assertRaises(ProviderDenied):
            disc_core.handle({'action': 'list_models', 'tenant': self.tenant, 'endpoint': disc_target}, 0)

    def test_a_keyed_anthropic_test_resolves_the_key_inside_the_registry_and_never_returns_it(self):
        """ADR 0076: the registry resolves the endpoint's key reference through
        custody (as the registrar identity, reason `model.test`), probes with
        it, and answers a fixed outcome; without custody the test is unsupported."""
        from .model_selection_registry import resolved_credential
        target = {'kind': 'anthropic', 'base_url': 'https://api.anthropic.com', 'model': 'claude-sonnet-5',
                  'digest': None, 'build': None, 'key': KEY}
        probed = []

        def keyed_probe(target, *, credential=None):
            probed.append((target, credential))
            return {'outcome': 'reachable', 'server_version': '', 'model_digest': '', 'model_path': ''}
        custody = FakeModelKeyCustody(self.tenant, KEY, 'sk-ant-registered')
        core = ModelSelectionRegistry(lambda tenant, subject: None, allowed_uid=0, tester_uid=1001, probe=keyed_probe,
                                      credential=lambda tenant, key: resolved_credential(custody.resolve, tenant, key))
        result = core.handle({'action': 'test', 'tenant': self.tenant, 'endpoint': target}, 1001)
        self.assertEqual(result['outcome'], 'reachable')
        self.assertEqual(probed[-1][1], 'sk-ant-registered')
        self.assertEqual(probed[-1][0]['key'], KEY)
        self.assertNotIn('sk-ant-registered', json.dumps(result))
        self.assertEqual(custody.requests[-1], {'action': 'resolve', 'handle': KEY['handle'], 'reason': 'model.test',
                                                'binding': {'class': 'model-provider-key', 'owner': {'tenant': self.tenant},
                                                            'provider': 'anthropic', 'provider_workspace': 'ws',
                                                            'key_id': 'k1', 'key_version': 2}})
        # A key custody no longer resolves (retired, or not the tenant's current one) is `key-refused`, with no probe.
        custody.retire()
        refused = core.handle({'action': 'test', 'tenant': self.tenant, 'endpoint': target}, 1001)
        self.assertEqual(refused['outcome'], 'key-refused')
        self.assertIs(refused['credential_unavailable'], True)
        self.assertEqual(len(probed), 1)
        # A registry without custody cannot test a keyed endpoint; the outcome says so.
        bare = ModelSelectionRegistry(lambda tenant, subject: None, allowed_uid=0, tester_uid=1001, probe=keyed_probe)
        self.assertEqual(bare.handle({'action': 'test', 'tenant': self.tenant, 'endpoint': target}, 1001)['outcome'], 'unsupported')
        self.assertEqual(len(probed), 1)
        # A custody answer that is not a key is a denial, not a probe with garbage.
        with self.assertRaises(ProviderDenied):
            resolved_credential(lambda request: 'not base64!', self.tenant, KEY)
        with self.assertRaises(ProviderDenied):
            resolved_credential(custody.resolve, self.tenant, KEY, reason='model.respond')
        self.check_dictation()
        with self.assertRaises(ProviderDenied):
            resolved_credential(lambda request: '', self.tenant, KEY)
        with self.assertRaises(ProviderDenied):
            ModelSelectionRegistry(lambda tenant, subject: None, allowed_uid=0, credential='nope')


    def check_dictation(self):
        """ADR 0305 section 3: the control plane's identity sends one clip with the company's speech endpoint; the
        registry resolves the key under `speech.transcribe`, posts the clip to /v1/audio/transcriptions with a
        bearer key, and answers the text or a fixed failure class. The key never leaves the registry."""
        from .model_selection_registry import resolved_credential
        from .speech_transcription import MAX_CLIP_BYTES, answer_checked, transcribe

        class Speech(BaseHTTPRequestHandler):
            answers, posts, further = [], [], []

            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                Speech.further.append(self.headers.get('X-Further'))
                auth = self.headers.get('Authorization')
                if auth is None and self.headers.get('xi-api-key') is not None:
                    auth = 'xi-api-key:' + self.headers.get('xi-api-key')
                Speech.posts.append((self.path, auth, body))
                status, data = Speech.answers.pop(0)
                if status == 'hang':
                    time.sleep(0.6)
                    return
                if status == 'trickle':
                    # A provider that keeps sending, a byte at a time: each read is quick, the whole is not.
                    self.send_response(200)
                    self.send_header('Content-Length', '100')
                    # A closing reply: the response object takes the socket over from the connection.
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    for _ in range(100):
                        try:
                            self.wfile.write(b' '); self.wfile.flush()
                        except OSError:
                            return
                        time.sleep(0.03)
                    return
                self.send_response(status)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass
        server = HTTPServer(('127.0.0.1', 0), Speech)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        custody = FakeModelKeyCustody(self.tenant, KEY, 'sk-speech-company', provider='openai')
        self.addCleanup(custody.close)
        core = ModelSelectionRegistry(lambda tenant, subject: None, allowed_uid=0, tester_uid=1001,
                                      credential=lambda tenant, key, **options: resolved_credential(
                                          custody.resolve, tenant, key, **options))
        clip = b'\x1a\x45\xdf\xa3' + b'opus' * 64
        endpoint = {'provider': 'openai', 'base_url': f'http://127.0.0.1:{server.server_port}', 'model': 'whisper-1',
                    'key': KEY}
        request = {'action': 'transcribe', 'tenant': self.tenant, 'endpoint': endpoint, 'clip': base64.b64encode(clip).decode(),
                   'container': 'webm', 'language': 'en'}
        Speech.answers.append((200, b'{"text": " Book the room for Friday. "}'))
        self.assertEqual(core.handle(request, 1001), {'outcome': 'succeeded', 'text': 'Book the room for Friday.'})
        path, authorization, body = Speech.posts[-1]
        self.assertEqual((path, authorization), ('/v1/audio/transcriptions', 'Bearer sk-speech-company'))
        self.assertIn(clip, body)
        self.assertIn(b'name="model"\r\n\r\nwhisper-1', body)
        self.assertIn(b'name="language"\r\n\r\nen', body)
        self.assertEqual(custody.requests[-1]['reason'], 'speech.transcribe')
        # The further headers that an extension names go with the clip and the text, beside the key.
        Speech.answers.append((200, b'{"text": "ok"}'))
        core.handle({**request, 'headers': {'X-Further': 'one'}}, 1001)
        Speech.answers.append((200, b'ID3sound'))
        core.handle({'action': 'speak', 'tenant': self.tenant, 'endpoint': endpoint, 'text': 'Hello.', 'voice': 'nova',
                     'headers': {'X-Further': 'two'}}, 1001)
        self.assertEqual(Speech.further, [None, 'one', 'two'])
        self.assertEqual(Speech.posts[-1][1], 'Bearer sk-speech-company')
        # Each provider answer maps to one failure class; nothing else the provider said comes back.
        for status, data, kind in ((401, b'{"error": "bad key sk-speech-company"}', 'key-refused'),
                                   (400, b'{}', 'refused'), (503, b'busy', 'provider-error'),
                                   (402, b'{"error": {"code": "insufficient_credit"}}', 'credit-exhausted'),
                                   (429, b'{"error": {"code": "insufficient_quota"}}', 'credit-exhausted'),
                                   (429, b'{"error": {"code": "rate_limit_exceeded"}}', 'rate-limited'),
                                   (429, b'slow down', 'rate-limited'), (429, b'[]', 'rate-limited'),
                                   (200, b'not json', 'malformed'), (200, b'{"text": 7}', 'malformed')):
            Speech.answers.append((status, data))
            with self.subTest(status=status, data=data):
                self.assertEqual(answer_checked(core.handle(request, 1001)), {'outcome': 'failed', 'failure': kind})
        Speech.answers.append(('hang', b''))
        self.assertEqual(transcribe(endpoint, clip, 'webm', None, 'sk-speech-company', deadline=0.2),
                         {'outcome': 'failed', 'failure': 'timeout'})
        # One deadline covers the whole exchange, also when the provider keeps sending.
        Speech.answers.append(('trickle', b''))
        began = time.monotonic()
        # The deadline outlasts the server's previous answer, so the headers come first and the body runs past it.
        self.assertEqual(transcribe(endpoint, clip, 'webm', None, 'sk-speech-company', deadline=0.8),
                         {'outcome': 'failed', 'failure': 'timeout'})
        self.assertLess(time.monotonic() - began, 1.5)
        # An OpenAI-compatible server with a path prefix (Groq: https://api.groq.com/openai/v1) keeps it.
        prefixed = {**request, 'endpoint': {**endpoint, 'base_url': endpoint['base_url'] + '/openai/v1'}}
        Speech.answers.append((200, b'{"text": "ok"}'))
        self.assertEqual(core.handle(prefixed, 1001), {'outcome': 'succeeded', 'text': 'ok'})
        self.assertEqual(Speech.posts[-1][0], '/openai/v1/audio/transcriptions')
        self.assertEqual(transcribe({**endpoint, 'base_url': 'http://127.0.0.1:9'}, clip, 'webm', None, 'k'),
                         {'outcome': 'failed', 'failure': 'unreachable'})
        # ElevenLabs and Deepgram batch STT dialects use provider-specific auth headers, paths, and payload schemas.
        base_local = endpoint['base_url']
        with mock.patch('workspaces.speech_transcription.ELEVENLABS_API_BASE', base_local):
            Speech.answers.append((200, b'{"text": "Read my morning mail."}'))
            el_ep = {**endpoint, 'model': 'scribe_v2'}
            self.assertEqual(transcribe(el_ep, clip, 'webm', 'en', 'sk-speech-company'),
                             {'outcome': 'succeeded', 'text': 'Read my morning mail.'})
            self.assertEqual((Speech.posts[-1][0], Speech.posts[-1][1]), ('/v1/speech-to-text', 'xi-api-key:sk-speech-company'))
            self.assertIn(b'name="model_id"\r\n\r\nscribe_v2', Speech.posts[-1][2])
            self.assertIn(b'name="language_code"\r\n\r\nen', Speech.posts[-1][2])
        with mock.patch('workspaces.speech_transcription.DEEPGRAM_API_BASE', base_local):
            Speech.answers.append((200, b'{"results": {"channels": [{"alternatives": [{"transcript": " Check Slack. "}]}]}}'))
            dg_ep = {**endpoint, 'model': 'nova-3'}
            self.assertEqual(transcribe(dg_ep, clip, 'webm', 'en', 'sk-speech-company'),
                             {'outcome': 'succeeded', 'text': 'Check Slack.'})
            self.assertEqual((Speech.posts[-1][0], Speech.posts[-1][1], Speech.posts[-1][2]),
                             ('/v1/listen?model=nova-3&smart_format=true&language=en', 'Token sk-speech-company', clip))
        posts = len(Speech.posts)
        # Only the tester sends a clip; the clip must be the container it names and at most 4 MiB; an OpenAI API
        # key goes only to the OpenAI API origin.
        for bad, uid in ((request, 0), (request, 1002), ({**request, 'container': 'mp4'}, 1001),
                         ({**request, 'clip': base64.b64encode(b'RIFF....WAVE').decode()}, 1001),
                         ({**request, 'clip': base64.b64encode(clip[:4] + bytes(MAX_CLIP_BYTES)).decode()}, 1001),
                         ({**request, 'language': 'English'}, 1001), ({**request, 'extra': 1}, 1001),
                         ({**request, 'headers': {'Authorization': 'Bearer x'}}, 1001),
                         ({**request, 'endpoint': {**endpoint, 'provider': 'openai-api'}}, 1001),
                         ({**request, 'endpoint': {**endpoint, 'provider': 'anthropic'}}, 1001),
                         ({**request, 'tenant': 'x'}, 1001)):
            with self.subTest(bad=list(bad)[-1], uid=uid), self.assertRaises(ProviderDenied):
                core.handle(bad, uid)
        self.assertEqual(len(Speech.posts), posts)
        # A key that custody no longer resolves is `key-unavailable`, with no call; the request line may hold one
        # whole clip for the tester only.
        # Clips use at most two of the registry's workers; a third clip is `busy` at once, with no key and no call.
        resolves = len(custody.requests)
        core.clips.acquire(); core.clips.acquire()
        self.assertEqual(core.handle(request, 1001), {'outcome': 'failed', 'failure': 'busy'})
        core.clips.release(); core.clips.release()
        self.assertEqual(len(custody.requests), resolves)
        self.check_speech_output(core, custody, endpoint, Speech)
        posts = len(Speech.posts)
        custody.retire()
        self.assertEqual(core.handle(request, 1001), {'outcome': 'failed', 'failure': 'key-unavailable'})
        speak = {'action': 'speak', 'tenant': self.tenant, 'endpoint': endpoint, 'text': 'Hello.', 'voice': 'nova'}
        self.assertEqual(core.handle(speak, 1001), {'outcome': 'failed', 'failure': 'key-unavailable'})
        self.assertEqual(len(Speech.posts), posts)
        self.assertGreater(core.peer_request_limit(1001), 4 * MAX_CLIP_BYTES // 3)
        self.assertIsNone(core.peer_request_limit(0))
        # ADR 0305 streaming dictation: OpenAI Realtime session minting + sanitized event parsing.
        from .speech_stream import (mint_session, parse_upstream_event, session_answer_checked,
                                    session_request_checked, supports_streaming)
        openai_ep = {'provider': 'openai-api', 'base_url': 'https://api.openai.com',
                     'model': 'gpt-4o-mini-transcribe', 'key': KEY}
        self.assertTrue(supports_streaming(openai_ep))
        self.assertFalse(supports_streaming(endpoint))
        self.assertFalse(supports_streaming({**openai_ep, 'model': 'custom-asr'}))
        self.assertEqual(session_request_checked({'action': 'transcribe_session', 'tenant': self.tenant,
                                                  'endpoint': openai_ep, 'language': 'en'}), (openai_ep, 'en'))
        with self.assertRaises(ProviderDenied):
            session_request_checked({'action': 'transcribe_session', 'tenant': self.tenant,
                                     'endpoint': endpoint, 'language': None})
        Speech.answers.append((200, b'{"value": "ek_live_secret_123", "expires_at": 1800000000}'))
        local_ep = {'provider': 'openai', 'base_url': f'http://127.0.0.1:{server.server_port}',
                    'model': 'gpt-4o-mini-transcribe', 'key': KEY}
        minted = mint_session(local_ep, 'en', 'sk-speech-company')
        self.assertEqual(session_answer_checked(minted),
                         {'outcome': 'succeeded', 'client_secret': 'ek_live_secret_123', 'expires_at': 1800000000})
        self.assertEqual(Speech.posts[-1][0], '/v1/realtime/client_secrets')
        self.assertEqual(Speech.posts[-1][1], 'Bearer sk-speech-company')
        req_body = json.loads(Speech.posts[-1][2])
        self.assertEqual(req_body['session']['type'], 'transcription')
        self.assertEqual(req_body['session']['audio']['input']['transcription'],
                         {'model': 'gpt-4o-mini-transcribe', 'language': 'en'})
        self.assertEqual(req_body['session']['audio']['input']['format'], {'type': 'audio/pcm', 'rate': 24000})
        custody_api = FakeModelKeyCustody(self.tenant, KEY, 'sk-openai-live', provider='openai-api')
        self.addCleanup(custody_api.close)
        seen_mint = []
        stream_core = ModelSelectionRegistry(
            lambda tenant, subject: None, allowed_uid=0, tester_uid=1001,
            credential=lambda tenant, key, **options: resolved_credential(
                custody_api.resolve, tenant, key, **options),
            mint_speech_session=lambda ep, lang, sec: (seen_mint.append((ep, lang, sec)),
                                                       {'outcome': 'succeeded', 'client_secret': 'ek_tok', 'expires_at': 99})[1])
        self.assertEqual(stream_core.handle({'action': 'transcribe_session', 'tenant': self.tenant,
                                             'endpoint': openai_ep, 'language': None}, 1001),
                         {'outcome': 'succeeded', 'client_secret': 'ek_tok', 'expires_at': 99})
        self.assertEqual(seen_mint[-1][2], 'sk-openai-live')
        self.assertEqual(parse_upstream_event('{"type":"conversation.item.input_audio_transcription.delta","item_id":"i1","delta":"Check "}'),
                         {'type': 'delta', 'item_id': 'i1', 'text': 'Check '})
        self.assertEqual(parse_upstream_event('{"type":"conversation.item.input_audio_transcription.completed","item_id":"i1","transcript":" Check my mail. "}'),
                         {'type': 'completed', 'item_id': 'i1', 'text': 'Check my mail.'})
        err_evt = parse_upstream_event('{"type":"error","error":{"message":"secret sk-123"}}')
        self.assertEqual(err_evt['type'], 'error')
        self.assertNotIn('sk-123', err_evt['error'])
        self.assertIsNone(parse_upstream_event('{"type":"session.created","session":{"secret":"ek_x"}}'))
        # Deepgram streaming dialect: Nova-3 / auth grant / live interim replacement and Finalize sync.
        from .speech_stream import DEEPGRAM_API_BASE, parse_deepgram_event, stream_dialect
        dg_stream_ep = {'provider': 'openai', 'base_url': DEEPGRAM_API_BASE, 'model': 'nova-3', 'key': KEY}
        self.assertEqual(stream_dialect(dg_stream_ep), 'deepgram')
        self.assertTrue(supports_streaming(dg_stream_ep))
        self.assertFalse(supports_streaming({**dg_stream_ep, 'model': 'whisper-1'}))
        with mock.patch('workspaces.speech_stream.DEEPGRAM_API_BASE', endpoint['base_url']):
            Speech.answers.append((200, b'{"access_token": "dg_jwt_tok", "expires_in": 30}'))
            dg_mint = mint_session(endpoint | {'model': 'nova-3'}, 'en', 'sk-speech-company')
            self.assertEqual(Speech.posts[-1][0], '/v1/auth/grant')
            self.assertEqual(Speech.posts[-1][1], 'Token sk-speech-company')
            self.assertEqual(session_answer_checked(dg_mint)['client_secret'], 'dg_jwt_tok')
        self.assertEqual(
            parse_deepgram_event('{"type":"Results","is_final":false,"channel":{"alternatives":[{"transcript":"hello wor"}]}}', 'dg-0'),
            [{'type': 'delta', 'item_id': 'dg-0', 'text': 'hello wor', 'replace': True}])
        self.assertEqual(
            parse_deepgram_event('{"type":"Results","is_final":true,"speech_final":true,'
                                 '"channel":{"alternatives":[{"transcript":" hello "}]}}', 'dg-0'),
            [{'type': 'completed', 'item_id': 'dg-0', 'text': 'hello'},
             {'type': 'speech_stopped'}])
        self.assertEqual(
            parse_deepgram_event('{"type":"Results","is_final":true,"speech_final":true,"from_finalize":true,'
                                 '"channel":{"alternatives":[{"transcript":" hello world "}]}}', 'dg-1'),
            [{'type': 'completed', 'item_id': 'dg-1', 'text': 'hello world'},
             {'type': 'commit_synced'},
             {'type': 'speech_stopped'}])


    def check_speech_output(self, core, custody, endpoint, Speech):
        """ADR 0305 slice 2: the control plane's identity sends one part of a reply's speech text, the voice and the
        company's speech endpoint; the registry resolves the key under `speech.speak`, posts JSON to /v1/audio/speech
        with a bearer key, and answers MP3 audio or a fixed failure class. The speech text follows the page's rules."""
        from .speech_output import (MAX_AUDIO_BYTES, PART_CHARS, STREAM_FIRST_PART_CHARS, STREAM_PART_CHARS,
                                    answer_checked, has_running_tool, is_silent_ignore_reply, reply_text, speak,
                                    speech_parts, speech_text, spoken_seconds, stable_streaming_markdown,
                                    streaming_markdown_parts, streaming_reply_text, streaming_speech_parts)
        # Silent-ignore sentinels for non-directed background chatter produce no speech text.
        self.assertTrue(is_silent_ignore_reply('NO_RESPONSE'))
        self.assertTrue(is_silent_ignore_reply('[IGNORE]'))
        self.assertFalse(is_silent_ignore_reply('Ignore that warning.'))
        self.assertEqual((speech_text('NO_RESPONSE'), speech_text('[IGNORE]'),
                          streaming_markdown_parts('NO_RESPONSE', final=True),
                          speech_text('Ignore that warning.')),
                         ('', '', [], 'Ignore that warning.'))
        # The page's own example reply (frontend/tests/chat.spec.ts) gives the same speech text here.
        reply = ('Your **Q3 invoice run** finished:\n\n```python\ntotal += Decimal(row["amount"])\n```\n\n~~~sh\n'
                 'rm -rf build_dir\n~~~\n\n| Region | Orders |\n|---|---|\n| North | 1,204 |\n\nSaved as '
                 '`reports/q3_v2.csv`, log at https://example.com/logs/7f3a9c \U0001f4de. The deploy hash was 4e1c9b2a7d. '
                 + 'This sentence is long enough to need its own part of the speech. ' * 9)
        text = speech_text(reply)
        self.assertTrue(text.startswith('Your Q3 invoice run finished. Region, Orders. Saved as, log at. '
                                        'The deploy hash was. This sentence'))
        parts = speech_parts(text)
        self.assertEqual((len(parts), max(map(len, parts)) <= PART_CHARS, ' '.join(parts)), (2, True, text))
        self.assertEqual((spoken_seconds('a' * 31), spoken_seconds('Hi.')), (3, 1))
        no_ids = speech_text(
            'Check git.example.com/org/repo/-/merge_requests/42 and app.example.com/accounts/login/. '
            'The address 0xdeadbeef12345678 and zero 0x0000000000000000 finished. '
            'The stack a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d digested sha256:4f89c82ed59a70b49afb. '
            'Instance i-0a1b2c3d4e5f67890 with role arn:aws:iam::123456789012:role/support and token '
            'ghp_aBcDeFgHiJkLmNoPqRsTuVwXyZ123456 on account 123456789012. '
            'Keep config.yaml, $12.50, (v1.5), 1,250,000, 2026, and [the staging page](https://example.com/deploy/123).'
        )
        for hidden in ('example.com', '0xdeadbeef12345678', '0x0000000000000000', 'a1b2c3d4', '-e5f6-', 'sha256:',
                       '4f89c82ed59a70b49afb', 'i-0a1b2c3d4e5f67890', 'arn:aws:', 'ghp_', '123456789012'):
            self.assertNotIn(hidden, no_ids)
        for kept in ('config.yaml', '$12.50', '(v1.5)', '1,250,000', '2026', 'the staging page'):
            self.assertIn(kept, no_ids)
        # Streaming speech parts stay append-only as words arrive, never exceeding STREAM_PART_CHARS,
        # and keep inline decimals, filenames, and quoted endings intact.
        stream_sample = (
            'Sure! The total is $12.50 in config.yaml (v1.5) for all three items today. '
            'He said, "Check your calendar for the nine o\'clock review." '
            'Let me know if you want changes.'
        )
        words, previous = stream_sample.split(), []
        for idx in range(1, len(words) + 1):
            so_far = streaming_speech_parts(' '.join(words[:idx]), final=False)
            self.assertEqual(so_far[:len(previous)], previous)
            self.assertTrue(all(len(p) <= STREAM_PART_CHARS for p in so_far))
            previous = so_far
        self.assertTrue(len(previous) >= 2)
        self.assertIn('$12.50', previous[0])
        self.assertIn('config.yaml', previous[0])
        final_parts = streaming_speech_parts(stream_sample, final=True)
        self.assertEqual(final_parts[:len(previous)], previous)
        self.assertEqual(' '.join(final_parts), stream_sample)
        self.assertEqual(streaming_speech_parts('Working.', final=False), [])
        # Linear-time scanning handles pathological punctuation runs and unpunctuated tails without stalling,
        # using the shorter STREAM_FIRST_PART_CHARS cap for Part 0 and STREAM_PART_CHARS for later parts.
        dots_parts = streaming_speech_parts('.' * 4000, final=False)
        self.assertEqual((dots_parts[0], dots_parts[1]), ('.' * STREAM_FIRST_PART_CHARS, '.' * STREAM_PART_CHARS))
        self.assertTrue(len(streaming_speech_parts('word ' * 200, final=False)) >= 4)
        # Fast Part 0: a short opening sentence emits on trailing space and a long opening sentence emits on a clause
        # break while preserving decimals, thousands commas, and bare Markdown block prefixes without losing prefix invariance.
        self.assertEqual(streaming_markdown_parts('You have three meetings today. ', final=False),
                         ['You have three meetings today.'])
        self.assertEqual(streaming_markdown_parts('Here is a quick breakdown of the latest updates, s', final=False),
                         ['Here is a quick breakdown of the latest updates,'])
        self.assertEqual(streaming_markdown_parts('The budget is 1,250,000 dollars at 10:30 AM', final=False), [])
        for sample in (
            'You have three meetings today. Your first meeting is at 9 AM with Sarah.',
            'Here is a quick breakdown of the latest updates, starting with the deployment. Everything looks green.',
            '### Summary of your day\n- First item at 9:00 AM\n- Second item at 2:00 PM\n\nLet me know.',
            'Working on that:\n- First item\n\nAll done now.',
        ):
            seen = []
            for idx in range(1, len(sample) + 1):
                cur = streaming_markdown_parts(sample[:idx], final=False)
                self.assertEqual(cur[:len(seen)], seen)
                seen = cur
            self.assertEqual(streaming_markdown_parts(sample, final=True)[:len(seen)], seen)
        # Unclosed Markdown constructs (long image alt text, inline code, tables) stay buffered until closed
        # so completing them never removes already-emitted speech text or shifts later part indices.
        long_alt = 'chart description ' * 20
        md_mid = f'Here is the opening summary with enough words to speak now. Look: ![{long_alt}'
        md_done = (f'{md_mid}](https://example.com/chart.png) '
                   'Now the closing summary explains the result clearly.')
        parts_mid = streaming_speech_parts(speech_text(stable_streaming_markdown(md_mid)), final=False)
        parts_done = streaming_speech_parts(speech_text(md_done), final=True)
        self.assertEqual(parts_mid, ['Here is the opening summary with enough words to speak now.'])
        self.assertEqual(parts_done[:len(parts_mid)], parts_mid)
        self.assertNotIn('chart description', ' '.join(parts_mid))
        self.assertIn('closing summary explains the result clearly', ' '.join(parts_done))
        self.assertEqual(stable_streaming_markdown('Intro.\n| Col A | Col B'), 'Intro.\n')
        self.assertEqual(stable_streaming_markdown('Intro `reports/very_long_path'), 'Intro ')
        # Closed links/images whose URL or alt text contains '__' or '<' stay intact, and '[' inside `...` does not stall.
        closed_img = 'See ![sales < target](https://example.com/my__chart.png) and `arr[` done.'
        self.assertEqual(stable_streaming_markdown(closed_img), closed_img)
        self.assertNotIn('sales', speech_text(stable_streaming_markdown(closed_img)))
        # A short pre-tool acknowledgment flushes immediately while a tool runs and keeps its exact part index
        # across the tool_result gap and once the post-tool answer arrives after the cross-round blank line,
        # while later short paragraphs batch together and stray brackets never swallow blank lines or stall.
        self.assertEqual(streaming_markdown_parts('Working on that.', final=False, flush_tail=False), [])
        self.assertEqual(streaming_markdown_parts('Working on that.', final=False, flush_tail=True), ['Working on that.'])
        self.assertEqual(streaming_markdown_parts('Working on that: ', final=False, flush_tail=True), ['Working on that.'])
        self.assertEqual(streaming_markdown_parts('Working on that.\n', final=False, flush_tail=True), ['Working on that.'])
        # Mid-sentence trailing horizontal space stays joined by the broker, so flush_tail must not emit it early.
        self.assertEqual(streaming_markdown_parts('The price is ', final=False, flush_tail=True), [])
        self.assertEqual(streaming_markdown_parts('Let me check ', final=False, flush_tail=True), [])
        self.assertEqual(streaming_markdown_parts('Working on that.\n\nYou have two meetings today.', final=True),
                         ['Working on that.', 'You have two meetings today.'])
        self.assertEqual(streaming_markdown_parts('Intro.\n\nShort one.\n\nShort two.\n\nShort three.', final=True),
                         ['Intro.', 'Short one. Short two. Short three.'])
        self.assertEqual(streaming_markdown_parts('Press [1.\n\nSee [docs](https://example.com).', final=True),
                         ['Press [1.', 'See docs.'])
        self.assertEqual(streaming_markdown_parts('[' * 4000, final=True)[0], '[' * STREAM_FIRST_PART_CHARS)
        self.assertTrue(has_running_tool({'outcome': 'incomplete', 'actions': [{'type': 'tool_call', 'call_id': 'c1'}]}))
        self.assertFalse(has_running_tool({'outcome': 'incomplete', 'actions': [
            {'type': 'tool_call', 'call_id': 'c1'}, {'type': 'tool_result', 'call_id': 'c1'}]}))
        # A round-2 single-paragraph stream after a tool_result (with no pre-tool ack) must not flush early on bare '.'.
        no_ack_turn = {'outcome': 'incomplete', 'chunks': ['Your meeting is at 3.'], 'actions': [
            {'type': 'tool_call', 'call_id': 'c1'}, {'type': 'tool_result', 'call_id': 'c1'}]}
        self.assertFalse(has_running_tool(no_ack_turn))
        self.assertEqual(streaming_markdown_parts('Your meeting is at 3.', final=False,
                                                  flush_tail=has_running_tool(no_ack_turn)), [])
        self.assertEqual(streaming_markdown_parts('Your meeting is at 3. It is in room B.', final=True),
                         ['Your meeting is at 3.', 'It is in room B.'])
        # Only a completed or unverified reply is spoken, without the draft the agent set aside.
        self.assertEqual([reply_text(turn) for turn in ({'outcome': 'completed', 'chunks': ['draft ', 'Answer.'], 'set_aside': 1},
                                                       {'outcome': 'incomplete', 'chunks': ['Working.']}, None)],
                         ['Answer.', '', ''])
        self.assertEqual([streaming_reply_text(turn) for turn in (
            {'outcome': 'incomplete', 'chunks': ['Working ', 'now.']},
            {'outcome': 'incomplete', 'chunks': ['draft '], 'set_aside': 1},
            {'outcome': 'completed', 'chunks': ['draft ', 'Answer.'], 'set_aside': 1},
            {'outcome': 'canceled', 'chunks': ['Stopped.']},
        )], [('Working now.', False), ('', False), ('Answer.', True), ('', True)])
        audio = b'ID3\x04' + b'\x00' * 64
        speak_request = {'action': 'speak', 'tenant': self.tenant, 'endpoint': endpoint, 'text': parts[0], 'voice': 'nova'}
        Speech.answers.append((200, audio))
        answer = core.handle(speak_request, 1001)
        self.assertEqual(answer_checked(answer), {'outcome': 'succeeded', 'audio': audio})
        path, authorization, body = Speech.posts[-1]
        self.assertEqual((path, authorization), ('/v1/audio/speech', 'Bearer sk-speech-company'))
        self.assertEqual(json.loads(body), {'model': 'whisper-1', 'input': parts[0], 'voice': 'nova', 'response_format': 'mp3'})
        self.assertEqual(custody.requests[-1]['reason'], 'speech.speak')
        # ElevenLabs and Deepgram TTS dialects + curated voice choice/label helpers + frontend catalog parity.
        from .speech_output import (DEEPGRAM_API_BASE, DEEPGRAM_AURA1_VOICES, DEEPGRAM_AURA2_VOICES,
                                    DEZK_MANAGED_AI_BASE, ELEVENLABS_API_BASE, ELEVENLABS_VOICES,
                                    OPENAI_LEGACY_VOICES, OPENAI_MINI_TTS_VOICES, preview_text, voice_choices_for)
        templates_src = (Path(__file__).resolve().parents[1] / 'frontend/src/voice-templates.ts').read_text(encoding='utf-8')
        ts_str = r'''(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")'''

        def _ts_array(name):
            head = re.search(rf'\bexport\s+const\s+{name}\b', templates_src)
            self.assertIsNotNone(head, f'Missing {name} in frontend/src/voice-templates.ts')
            i, n, quote, depth, seen_eq, start, out = head.end(), len(templates_src), None, 0, False, -1, []
            while i < n:
                ch = templates_src[i]
                if quote:
                    if start >= 0:
                        out.append(ch)
                    if ch == '\\' and i + 1 < n:
                        if start >= 0:
                            out.append(templates_src[i + 1])
                        i += 2
                        continue
                    if ch == quote:
                        quote = None
                elif templates_src[i:i + 2] == '//':
                    if start >= 0:
                        out.append(' ')
                    nl = templates_src.find('\n', i)
                    i = n if nl < 0 else nl + 1
                    continue
                elif templates_src[i:i + 2] == '/*':
                    if start >= 0:
                        out.append(' ')
                    end = templates_src.find('*/', i + 2)
                    i = n if end < 0 else end + 2
                    continue
                elif ch in ("'", '"'):
                    quote = ch
                    if start >= 0:
                        out.append(ch)
                elif start < 0:
                    if ch in '{[(':
                        if seen_eq and ch == '[' and depth == 0:
                            start, depth = i, 1
                        else:
                            depth += 1
                    elif ch in '}])':
                        depth -= 1
                    elif ch == '=' and depth == 0:
                        seen_eq = True
                else:
                    if ch == '[':
                        depth += 1
                    elif ch == ']':
                        depth -= 1
                        if depth == 0:
                            return ''.join(out)
                    out.append(ch)
                i += 1
            self.fail(f'Unterminated array for {name} in frontend/src/voice-templates.ts')

        def _ts_pairs(name):
            block = _ts_array(name)
            obj_re = re.compile(r'''\{((?:[^}'"]|''' + ts_str + r''')*)\}''')
            entries = []
            for match in obj_re.finditer(block):
                fields = {k: ast.literal_eval(v) for k, v in re.findall(rf'\b(id|label)\s*:\s*({ts_str})', match.group(1))}
                self.assertEqual(set(fields), {'id', 'label'}, f'Malformed voice entry in {name}: {match.group(0)}')
                entries.append((fields['id'], fields['label']))
            self.assertTrue(entries, f'Empty {name} in frontend/src/voice-templates.ts')
            self.assertEqual(obj_re.sub('', block).strip(', \n\r\t'), '', f'Unparsed entry in {name}')
            return tuple(entries)

        for name, py_voices in (('OPENAI_LEGACY_VOICES', OPENAI_LEGACY_VOICES),
                                ('OPENAI_MINI_TTS_VOICES', OPENAI_MINI_TTS_VOICES)):
            self.assertEqual(py_voices, tuple(ast.literal_eval(s) for s in re.findall(ts_str, _ts_array(name))), name)
        for name, py_voices in (('ELEVENLABS_VOICES', ELEVENLABS_VOICES),
                                ('DEEPGRAM_AURA2_VOICES', DEEPGRAM_AURA2_VOICES),
                                ('DEEPGRAM_AURA1_VOICES', DEEPGRAM_AURA1_VOICES)):
            self.assertEqual(py_voices, _ts_pairs(name), name)
        ts_urls = {ast.literal_eval(m.group(1)) for m in re.finditer(rf'\burl\s*:\s*({ts_str})', templates_src)}
        for base in (DEZK_MANAGED_AI_BASE, ELEVENLABS_API_BASE, DEEPGRAM_API_BASE):
            self.assertIn(base, ts_urls)
        self.assertEqual(voice_choices_for('openai', 'gpt-4o-mini-tts', base_url=DEZK_MANAGED_AI_BASE),
                         list(OPENAI_MINI_TTS_VOICES))
        self.assertEqual(voice_choices_for('openai', 'tts-1', base_url=DEZK_MANAGED_AI_BASE),
                         list(OPENAI_LEGACY_VOICES))
        self.assertIn('EXAVITQu4vr4xnSDxMaL', voice_choices_for('openai', 'eleven_flash_v2_5', base_url=ELEVENLABS_API_BASE))
        self.assertIn('aura-2-thalia-en', voice_choices_for('openai', 'aura-2', base_url=DEEPGRAM_API_BASE))
        self.assertIn('aura-asteria-en', voice_choices_for('openai', 'aura-1', base_url=DEEPGRAM_API_BASE))
        self.assertEqual(preview_text('EXAVITQu4vr4xnSDxMaL'), 'Hello, this is Sarah.')
        self.assertEqual(preview_text('aura-2-thalia-en'), 'Hello, this is Thalia.')
        self.assertEqual(preview_text('zCustomVoiceId123456'), 'Hello, this is your selected voice.')
        with mock.patch('workspaces.speech_transcription.ELEVENLABS_API_BASE', endpoint['base_url']):
            Speech.answers.append((200, audio))
            el_tts = speak({**endpoint, 'model': 'eleven_flash_v2_5'}, 'Hello there.', 'EXAVITQu4vr4xnSDxMaL', 'sk-el')
            self.assertEqual(el_tts['outcome'], 'succeeded')
            self.assertEqual(Speech.posts[-1][0], '/v1/text-to-speech/EXAVITQu4vr4xnSDxMaL?output_format=mp3_44100_128')
            self.assertEqual(Speech.posts[-1][1], 'xi-api-key:sk-el')
            self.assertEqual(json.loads(Speech.posts[-1][2]), {'text': 'Hello there.', 'model_id': 'eleven_flash_v2_5'})
        with mock.patch('workspaces.speech_transcription.DEEPGRAM_API_BASE', endpoint['base_url']):
            Speech.answers.append((200, audio))
            dg_tts = speak({**endpoint, 'model': 'aura-2'}, 'Hello there.', 'aura-2-thalia-en', 'sk-dg')
            self.assertEqual(dg_tts['outcome'], 'succeeded')
            self.assertEqual(Speech.posts[-1][0], '/v1/speak?model=aura-2-thalia-en&encoding=mp3')
            self.assertEqual(Speech.posts[-1][1], 'Token sk-dg')
            self.assertEqual(json.loads(Speech.posts[-1][2]), {'text': 'Hello there.'})
        # A provider answer that is not MP3 audio, too large, or a refusal maps to one failure class.
        for status, data, kind in ((401, b'{}', 'key-refused'), (400, b'{}', 'refused'), (200, b'{"text": "x"}', 'malformed'),
                                   (402, b'{}', 'credit-exhausted'), (429, b'{}', 'rate-limited'),
                                   (200, b'ID3' + bytes(MAX_AUDIO_BYTES), 'malformed')):
            Speech.answers.append((status, data))
            with self.subTest(status=status, size=len(data)):
                self.assertEqual(answer_checked(core.handle(speak_request, 1001)), {'outcome': 'failed', 'failure': kind})
        # The exchange and its deadline are the dictation clip's (checked above); a refused key never reaches it.
        self.assertEqual(speak(endpoint, 'Hello.', 'nova', ''), {'outcome': 'failed', 'failure': 'key-unavailable'})
        # The registry answer is MP3 audio within its bound; anything else is refused.
        for value in ({'outcome': 'succeeded', 'audio': base64.b64encode(b'RIFF').decode()},
                      {'outcome': 'succeeded', 'audio': '%%'}, {'outcome': 'failed', 'failure': 'other'}):
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                answer_checked(value)
        posts = len(Speech.posts)
        # Only the tester speaks; the part is bounded; the voice is a plain name; parts share the clips' bound.
        for bad, uid in ((speak_request, 0), ({**speak_request, 'text': 'x' * (PART_CHARS + 1)}, 1001),
                         ({**speak_request, 'text': ' '}, 1001), ({**speak_request, 'voice': 'a voice'}, 1001),
                         ({**speak_request, 'extra': 1}, 1001),
                         ({**speak_request, 'endpoint': {**endpoint, 'provider': 'anthropic'}}, 1001)):
            with self.subTest(bad=list(bad)[-1], uid=uid), self.assertRaises(ProviderDenied):
                core.handle(bad, uid)
        core.clips.acquire(); core.clips.acquire()
        self.assertEqual(core.handle(speak_request, 1001), {'outcome': 'failed', 'failure': 'busy'})
        core.clips.release(); core.clips.release()
        self.assertEqual(len(Speech.posts), posts)


class EndpointCredentialPathTests(TestCase):
    """ADR 0076 end to end: a key registered from the page, referenced by an
    Anthropic endpoint registered from the page, reaches the worker as a custody
    handle, is resolved by the model account for an admitted round, and goes to
    the registered origin as a request header and nowhere else."""

    def setUp(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
        Handler.routes, Handler.seen, Handler.keys, Handler.posts = {}, [], [], []
        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.tenant, self.run = str(uuid4()), str(uuid4())
        self.grant = {'run': self.run, 'generation': 3, 'sequence': 1,
                      'owner': {'tenant': self.tenant, 'subject': str(uuid4()), 'workspace': str(uuid4())}}
        self.custody = FakeModelKeyCustody(self.tenant, KEY, 'sk-ant-endpoint-secret', grant=self.grant)
        self.addCleanup(self.custody.close)
        origin = f'http://127.0.0.1:{self.server.server_port}'
        # An Anthropic endpoint names only the Anthropic origin; this fake stands in for it.
        with self.assertRaises(ProviderDenied):
            endpoint_checked(endpoint(kind='anthropic', base_url=origin, model='claude-sonnet-5', context_tokens=200000,
                                      max_output_tokens=4096, digest=None, key=KEY))
        anthropic_origin = mock.patch('workspaces.model_endpoint.ANTHROPIC_API_BASE', origin)
        anthropic_origin.start()
        self.addCleanup(anthropic_origin.stop)
        self.endpoint = endpoint(kind='anthropic', base_url=origin,
                                 model='claude-sonnet-5', context_tokens=200000, max_output_tokens=4096, digest=None, key=KEY)

    def test_the_fixture_binds_the_endpoints_key_and_the_worker_resolves_and_sends_it(self):
        from published_bot_model_fixture import anthropic_credential
        from .anthropic_model import AnthropicCredentialResolver
        from .test_anthropic_model import frame, stream
        from .worker_assembly import configured_model_credential
        turn = resolve_turn_model(launch_model(key_store=True),
                                  {'tenant': self.tenant, 'revision': 2, 'transport': 'endpoint', 'local_model': None,
                                   'endpoint': self.endpoint})
        # The fixture's credential for this turn: the endpoint's key reference as a custody handle, no secret.
        credential = anthropic_credential(turn, '/run/model-provider-custody/custody.sock', 101)
        self.assertEqual(credential, {'socket': '/run/model-provider-custody/custody.sock', 'uid': 101,
                                      'api_key_handle': 'custody://' + KEY['handle'], 'provider_workspace': 'ws',
                                      'key_id': 'k1', 'key_version': 2})
        self.assertNotIn('registry', credential)  # exactly the endpoint's key, not whatever is current
        # A keyless endpoint sends no key; without custody running a keyed turn cannot bind one.
        keyless = {**turn, 'endpoint': LLAMA}
        self.assertIsNone(anthropic_credential(keyless, None, 101))
        with self.assertRaises(ProviderDenied):
            anthropic_credential(turn, None, 101)
        # The worker builds its resolver from that configuration alone and resolves through custody as the model account.
        config = {'model_protocol_version': 2, 'model_transport': 'endpoint', 'model_endpoint': self.endpoint,
                  'binding': {'owner': {'tenant': self.tenant}}, 'anthropic_credential': credential}
        mode = worker_mode(config)
        self.assertTrue(mode.needs_credential())
        resolver = configured_model_credential(config, mode, resolve=self.custody.rpc)
        self.assertIsInstance(resolver, AnthropicCredentialResolver)
        resolved = resolver(self.grant, {'request': str(uuid4()), 'round': 1})
        self.assertEqual(resolved, {'api_key': 'sk-ant-endpoint-secret', 'provider_workspace': 'ws', 'key_id': 'k1', 'key_version': 2})
        self.assertEqual((self.custody.requests[-1]['reason'], self.custody.requests[-1]['dispatch'],
                          self.custody.requests[-1]['handle']), ('model.respond', self.run, KEY['handle']))
        # The transport for the registered endpoint posts to that origin only, key in the header, nothing in the body.
        Handler.stream = stream(frame('content_block_start', index=0, content_block={'type': 'text', 'text': ''}),
                                frame('content_block_delta', index=0, delta={'type': 'text_delta', 'text': 'ok'}),
                                frame('content_block_stop', index=0))
        profile = select_profile(mode)
        transport = select_transport(mode, profile, gate=NoGate(), sock_read_timeout=5)
        self.assertEqual(transport.endpoint, f'http://127.0.0.1:{self.server.server_port}/v1/messages')
        payload, _, _ = profile.request(CONTEXT)

        async def turn_events():
            events = [event async for event in transport.events(payload, resolved)]
            self.assertTrue(await transport.settle(timeout=5))
            return events
        import asyncio
        events = asyncio.run(turn_events())
        self.assertEqual([event['type'] for event in events], ['response.output_text.delta', 'response.completed'])
        self.assertEqual(len(Handler.posts), 1)
        path, key, body = Handler.posts[0]
        self.assertEqual((path, key, body['model'], body['max_tokens']), ('/v1/messages', 'sk-ant-endpoint-secret', 'claude-sonnet-5', 4096))
        self.assertNotIn('sk-ant-endpoint-secret', json.dumps(body))
        self.assertNotIn('sk-ant-endpoint-secret', json.dumps(events))
        # A retired key (the page disabled it) ends the next resolve; nothing is sent. A turn
        # resolves again when its held key passes HOLD_SECONDS, so a running turn stops within that time.
        self.custody.retire()
        resolver.clock = lambda: time.monotonic() + resolver.HOLD_SECONDS
        with self.assertRaises(ProviderDenied):
            resolver(self.grant, {'request': str(uuid4()), 'round': 2})
        self.assertEqual(len(Handler.posts), 1)

        # Bedrock fixture custody routing uses model_credential and BedrockCredentialResolver.
        from .bedrock_model import BedrockCredentialResolver
        bedrock_ep = endpoint(
            kind='bedrock', base_url='https://bedrock-runtime.us-east-1.amazonaws.com',
            model='anthropic.claude-sonnet-4-5-20250929-v1:0', context_tokens=200000,
            max_output_tokens=4096, digest=None, key=KEY,
        )
        b_turn = resolve_turn_model(launch_model(key_store=True),
                                    {'tenant': self.tenant, 'revision': 3, 'transport': 'endpoint',
                                     'local_model': None, 'endpoint': bedrock_ep})
        b_cred = anthropic_credential(b_turn, '/run/model-provider-custody/custody.sock', 101)
        b_cfg = {'model_protocol_version': 2, 'model_transport': 'endpoint', 'model_endpoint': bedrock_ep,
                 'binding': {'owner': {'tenant': self.tenant}}, 'model_credential': b_cred}
        b_mode = worker_mode(b_cfg)
        self.assertIsInstance(configured_model_credential(b_cfg, b_mode, resolve=self.custody.rpc),
                              BedrockCredentialResolver)

    def test_the_transport_takes_https_anywhere_and_http_on_the_loopback_only(self):
        for good in ('https://api.anthropic.com/v1/messages', 'http://127.0.0.1:8080/v1/messages', 'http://localhost/v1/messages',
                     'http://[::1]:9/v1/messages'):
            with self.subTest(good=good):
                self.assertEqual(AnthropicTransport(endpoint=good).endpoint, good)
        for bad in ('http://10.0.0.7/v1/messages', 'http://api.anthropic.com/v1/messages', 'https://api.anthropic.com/v1/other',
                    'https://user:pw@api.anthropic.com/v1/messages', 'https://api.anthropic.com/v1/messages?x=1', 'ftp://127.0.0.1/v1/messages', 7):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                AnthropicTransport(endpoint=bad)
        # A registered endpoint on a private (non-loopback) plain-http address is refused by the transport, not only the page.
        with self.assertRaises(ProviderDenied):
            select_endpoint_transport(endpoint(kind='anthropic', base_url='http://10.0.0.7', model='claude-sonnet-5', digest=None, key=KEY),
                                      EndpointAnthropicProfileV2(endpoint(kind='anthropic', base_url='http://10.0.0.7', model='claude-sonnet-5', digest=None, key=KEY)),
                                      gate=NoGate(), sock_read_timeout=5)
