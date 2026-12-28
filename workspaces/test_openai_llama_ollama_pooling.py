"""Unit tests for RemoteLlama/OpenAI connector pooling, preflight caching, prompt_cache_key, and Ollama retries/cache."""

import time
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch
from uuid import uuid4

from .local_model import OllamaDecoder, OllamaTransport
from .openai_model import OpenAIProfile, OpenAITransport
from .remote_llama import PREFLIGHT_TTL_SECONDS, RemoteLlamaProfileV2, RemoteLlamaTransport

import json

KEY = {"handle": str(uuid4()), "provider_workspace": "ws", "key_id": "k1", "key_version": 1}
OPENAI_EP = {
    "revision": 1,
    "label": "test-openai",
    "kind": "openai",
    "base_url": "https://api.openai.com",
    "model": "gpt-6-unlisted",
    "context_tokens": 128000,
    "max_output_tokens": 4096,
    "digest": None,
    "key": KEY,
}


class OpenAIAndOllamaCachingTests(TestCase):
    def test_openai_responses_wire_sets_hashed_prompt_cache_key_when_cache_label_present(self):
        profile = OpenAIProfile(OPENAI_EP)
        transport = OpenAITransport(OPENAI_EP, profile)
        payload, _, _ = profile.request({"instructions": "Be brief.", "messages": [{"role": "user", "content": "hi"}], "tools": []})
        without = transport._wire(payload)
        self.assertNotIn("prompt_cache_key", without)
        transport.cache_label = "conv-secret-label-1"
        with_key = transport._wire(payload)
        self.assertIn("prompt_cache_key", with_key)
        self.assertNotIn("conv-secret-label-1", with_key["prompt_cache_key"])
        self.assertEqual(len(with_key["prompt_cache_key"]), 32)
        self.assertEqual(with_key["prompt_cache_key"], transport._wire(payload)["prompt_cache_key"])

    def test_ollama_decoder_maps_prompt_eval_cached_count_and_transport_enables_connect_retry(self):
        self.assertTrue(OllamaTransport.retry_pre_send_connect_timeout)
        raw = (
            json.dumps({
                "model": "gemma4:26b",
                "message": {"role": "assistant", "content": "hi"},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 100,
                "prompt_eval_cached_count": 64,
                "eval_count": 5,
            }) + "\n"
        ).encode()
        events = OllamaDecoder("gemma4:26b", text_batch_seconds=0).feed(raw)
        self.assertEqual(events[-1]["response"]["cache"], {"read": 64, "write": 0})
        # Out-of-range cached count is omitted.
        bad_raw = (
            json.dumps({
                "model": "gemma4:26b",
                "message": {"role": "assistant", "content": "hi"},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 10,
                "prompt_eval_cached_count": 99,
                "eval_count": 1,
            }) + "\n"
        ).encode()
        bad_events = OllamaDecoder("gemma4:26b", text_batch_seconds=0).feed(bad_raw)
        self.assertNotIn("cache", bad_events[-1]["response"])


class PreflightCacheTests(IsolatedAsyncioTestCase):
    async def test_remote_llama_caches_preflight_within_ttl_and_reruns_after_expiry(self):
        config = {
            "base_url": "http://llama.test:8090",
            "api_key": "k" * 54,
            "model_path": "/models/q.gguf",
            "build": "b1",
            "context_tokens": 262144,
            "ca": "/etc/ssl/certs/ca-certificates.crt",
        }
        profile = RemoteLlamaProfileV2(model=config["model_path"], context_tokens=262144)
        transport = RemoteLlamaTransport(config, profile=profile)
        payload, _, _ = profile.request({"instructions": "x", "messages": [{"role": "user", "content": "hi"}], "tools": []})
        preflight_calls = 0

        async def fake_preflight(_session):
            nonlocal preflight_calls
            preflight_calls += 1

        body = (
            b'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}],'
            b'"usage":{"prompt_tokens":3,"completion_tokens":1}}\n\ndata: [DONE]\n\n'
        )

        class Resp:
            status = 200
            content_type = "text/event-stream"
            headers = {}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            @property
            def content(self):
                class C:
                    async def iter_chunked(self, n):
                        yield body

                return C()

        class Sess:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def post(self, *a, **kw):
                return Resp()

        transport.preflight = fake_preflight
        with patch("workspaces.remote_llama.aiohttp.ClientSession", Sess):
            [e async for e in transport.events(payload, None)]
            [e async for e in transport.events(payload, None)]
            self.assertEqual(preflight_calls, 1)
            cache_key, _ = transport._preflight_ok
            transport._preflight_ok = (cache_key, time.monotonic() - PREFLIGHT_TTL_SECONDS - 1)
            [e async for e in transport.events(payload, None)]
            self.assertEqual(preflight_calls, 2)
            await transport.settle(timeout=5)
