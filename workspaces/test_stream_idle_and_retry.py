"""Unit tests for stream idle-progress timeout, retry backoff, draft byte reset, and HTTP 408 retryability."""

import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch
from uuid import uuid4

import aiohttp

from .anthropic_model import AnthropicStreamSelectionDenied
from .model_broker_round import STREAM_IDLE_TIMEOUT_SECONDS, _RespondV2Round, _StreamIdleTimeoutError
from .model_ledger import retryable_provider_refusal
from .model_protocol import LEGACY_ANSWER_BYTES
from .remote_llama import ModelStreamSelectionDenied
from testing.model_broker_v2_fixture import completed, text_event


class _StubRoundBroker:
    def __init__(self, transport, now_box):
        self.transport = transport
        self.now_box = now_box
        self.provider_retries = []
        self.answer_restart = None
        self.provider_retry_delays = (2.0, 8.0, 20.0)
        self.retry_random = lambda: 0.5
        self.wall = lambda: self.now_box[0]
        self.monotonic = lambda: self.now_box[0]
        self.check = lambda channel, grant: grant
        self.credential = lambda grant, request: None
        self._revalidate_model_policy = lambda *a, **kw: None
        self._text_parts = lambda delta: [delta] if delta else []
        self._store_answer = lambda grant, rnd, seq, aseq, text: {"seq": aseq, "text": text}
        self.profile = SimpleNamespace(
            charge=lambda usage: usage["input_tokens"] + usage["output_tokens"],
            max_output_tokens=1024,
            scales_bound=False,
        )


def _make_stub_round(broker):
    rnd = _RespondV2Round.__new__(_RespondV2Round)
    rnd.broker = broker
    rnd.channel = "trusted"
    rnd.grant = {"run_deadline": 2000.0, "owner": {"tenant": str(uuid4())}, "run": str(uuid4())}
    rnd.request = {"request": str(uuid4()), "round": 1}
    rnd.round_number = 1
    rnd.last_round = 8
    rnd.canceled = None
    rnd.deliver = None
    rnd.metadata = {}
    rnd.policy_input = {}
    rnd.payload = {}
    rnd.round_calls = None
    rnd.spent = {"provider_seconds": 0.0, "review_seconds": 0.0, "alignment_seconds": 0.0}
    rnd.connect_retry_used = rnd.stream_retry_used = rnd.timeout_retry_used = False
    rnd.server_retries = 0
    rnd.provider_sequence = -1
    rnd.terminal = False
    rnd.observed = []
    rnd.host_results = []
    rnd.answered_pending = []
    rnd.answer_sequence = 0
    rnd.round_answer_start = 0
    rnd.answer_bytes = 0
    rnd.decoded_text_bytes = 0
    rnd.answer_limit = LEGACY_ANSWER_BYTES
    rnd.round_text = []
    rnd.buffered_text = []
    rnd.separator = ""
    rnd.user_text = "hello"
    rnd.held_turn = False
    rnd.hold_final = False
    rnd.observation_start = 0
    rnd.observation_receipts = []
    rnd.input_bound = 1000
    rnd.declared = []
    rnd.correction_used = False
    rnd.last_content_at = broker.monotonic()
    rnd.outcome = "unknown"
    rnd.usage = rnd.charge = rnd.cache = rnd.terminal_diagnostic = None
    rnd.repeated_prose = SimpleNamespace(feed=lambda text: False)
    return rnd


class Http408RetryClassificationTests(TestCase):
    def test_http_408_is_retryable_across_transports(self):
        self.assertTrue(retryable_provider_refusal(ModelStreamSelectionDenied(408, "provider-error-other")))
        self.assertTrue(retryable_provider_refusal(AnthropicStreamSelectionDenied(408, "http-status", "provider-error-other")))
        self.assertFalse(retryable_provider_refusal(AnthropicStreamSelectionDenied(200, "content-type")))


class BrokerIdleAndRetryTests(IsolatedAsyncioTestCase):
    async def test_stream_idle_timeout_aborts_keepalive_stall_and_retries_once(self):
        class StallingThenOkTransport:
            stream_idle_timeout_seconds = 0.05

            def __init__(self, now_box):
                self.calls = 0
                self.now_box = now_box

            async def events(self, payload, credential):
                self.calls += 1
                if self.calls == 1:
                    yield text_event("draft ")
                    yield {"type": "response.in_progress", "sequence_number": 1}
                    self.now_box[0] += 0.2
                    await asyncio.Event().wait()
                else:
                    for ev in completed(text_event("final answer")):
                        yield ev

        now = [100.0]
        slept = []

        async def fake_sleep(amount):
            slept.append(amount)
            now[0] += amount

        transport = StallingThenOkTransport(now)
        broker = _StubRoundBroker(transport, now)
        rnd = _make_stub_round(broker)
        rnd.stream = transport.events({}, None)
        orig_wait = asyncio.wait

        async def tick_wait(aws, timeout=None):
            res = await orig_wait(aws, timeout=0.01)
            if not res[0]:
                now[0] += 0.06
            return res

        with patch("workspaces.model_broker.asyncio.wait", side_effect=tick_wait), patch(
            "workspaces.model_broker.asyncio.sleep", side_effect=fake_sleep
        ):
            await rnd.consume_provider_stream()
        self.assertEqual(rnd.outcome, "completed")
        self.assertEqual(transport.calls, 2)
        self.assertEqual(broker.provider_retries[0]["stream_break"], {"error": _StreamIdleTimeoutError.__name__})
        self.assertEqual(broker.answer_restart, 1)
        self.assertTrue(0.2 <= sum(slept) <= 0.5)
        self.assertGreater(STREAM_IDLE_TIMEOUT_SECONDS, 0)

    async def test_stream_break_retry_resets_answer_and_decoded_byte_counters(self):
        class HalfThenFullTransport:
            def __init__(self):
                self.calls = 0

            async def events(self, payload, credential):
                self.calls += 1
                chunk_size = LEGACY_ANSWER_BYTES // 2 + 100
                if self.calls == 1:
                    yield text_event("a" * chunk_size)
                    raise aiohttp.ClientPayloadError("dropped")
                for ev in completed(text_event("b" * chunk_size)):
                    yield ev

        now = [100.0]
        transport = HalfThenFullTransport()
        broker = _StubRoundBroker(transport, now)
        broker.retry_random = lambda: 0.0
        rnd = _make_stub_round(broker)
        rnd.stream = transport.events({}, None)

        async def fake_sleep(amount):
            now[0] += amount

        with patch("workspaces.model_broker.asyncio.sleep", side_effect=fake_sleep):
            await rnd.consume_provider_stream()
        self.assertEqual(rnd.outcome, "completed")
        self.assertEqual(transport.calls, 2)
        chunk_size = LEGACY_ANSWER_BYTES // 2 + 100
        # Without resetting answer_bytes / decoded_text_bytes on retry, 2 * chunk_size > answer_limit would fail.
        self.assertEqual(rnd.answer_bytes, chunk_size)
        self.assertEqual(rnd.decoded_text_bytes, chunk_size)

    async def test_connect_timeout_retry_applies_jittered_backoff(self):
        class ConnectTimeoutThenOk:
            retry_pre_send_connect_timeout = True

            def __init__(self):
                self.calls = 0

            async def events(self, payload, credential):
                self.calls += 1
                if self.calls == 1:
                    raise aiohttp.ConnectionTimeoutError()
                for ev in completed(text_event("ok")):
                    yield ev

        now = [100.0]
        slept = []

        async def fake_sleep(amount):
            slept.append(amount)
            now[0] += amount

        transport = ConnectTimeoutThenOk()
        broker = _StubRoundBroker(transport, now)
        broker.retry_random = lambda: 0.5
        rnd = _make_stub_round(broker)
        rnd.stream = transport.events({}, None)
        with patch("workspaces.model_broker.asyncio.sleep", side_effect=fake_sleep):
            await rnd.consume_provider_stream()
        self.assertEqual(rnd.outcome, "completed")
        self.assertEqual(transport.calls, 2)
        self.assertTrue(slept and 0.2 <= sum(slept) <= 0.5)
