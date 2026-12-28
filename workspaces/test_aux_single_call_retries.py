"""Unit tests for lean context summaries and transient retries on auxiliary single calls."""

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from uuid import uuid4

import aiohttp

from .model_broker_parts.turns_and_compaction import TurnsAndCompactionMixin
from .remote_llama import ModelStreamSelectionDenied
from testing.model_broker_v2_fixture import completed, text_event


class _StubSingleBroker(TurnsAndCompactionMixin):
    """Minimal in-memory harness to exercise TurnsAndCompactionMixin without PG18."""

    def __init__(self, transport, now_box):
        self.transport = transport
        self.now_box = now_box
        self.profile = SimpleNamespace(
            model="test-model",
            version="test-v1",
            units="tokens",
            max_output_tokens=1024,
            leans_reasoning=True,
            preserves_thinking=False,
            request=lambda ctx, **kw: ({"ctx": ctx, "kw": kw}, 100, 1124),
        )
        self.ledger = SimpleNamespace()
        self.audit = lambda event: str(uuid4())
        self.policy_store = None
        self.policy_adapter = None
        self.round_limits = None
        self.turn_usage = None
        self.turn_rates = None
        self.job_spend = None
        self.turn_route = None
        self.retry_random = lambda: 0.0
        self.wall = lambda: self.now_box[0]
        self.monotonic = lambda: self.now_box[0]
        self.check = lambda channel, grant: grant
        self.credential = lambda grant, value: None
        self.agent_review = lambda grant, raw: {
            "context": raw,
            "alignment": {"decision": "pass"},
            "statement_version": 1,
        }
        self._reservation_refused = lambda exc, n: None


class AuxSingleCallRetryTests(IsolatedAsyncioTestCase):
    async def test_single_call_retries_transient_errors_and_summary_uses_lean(self):
        class TransientOnceTransport:
            retry_pre_send_connect_timeout = True

            def __init__(self, calls):
                self.calls = calls

            async def events(self, payload, credential):
                self.calls.append(1)
                if len(self.calls) == 1:
                    raise ModelStreamSelectionDenied(503, "provider-error-other")
                if len(self.calls) == 2:
                    raise aiohttp.ConnectionTimeoutError()
                for ev in completed(text_event("summary ok")):
                    yield ev

        class FakeChildBroker:
            def __init__(self, **kwargs):
                self.transport = kwargs["transport"]
                self.profile = kwargs["profile"]
                self.append = kwargs["append"]
                self.call_refusal = None

            async def respond(self, channel, request, *, canceled=None, _policy_metadata=None):
                async for ev in self.transport.events({}, None):
                    if ev["type"] == "response.output_text.delta":
                        self.append({}, 0, ev["delta"])
                    elif ev["type"] == "response.completed":
                        return "completed"
                return "unknown"

        now = [100.0]
        calls = []
        transport = TransientOnceTransport(calls)
        broker = _StubSingleBroker(transport, now)
        grant = {"message": str(uuid4()), "owner": {}, "run": str(uuid4()), "generation": 1,
                 "bot_version": "1", "run_deadline": 2000.0}
        lean_calls = []
        orig_single = broker._single_call

        async def capture_single(*args, **kwargs):
            lean_calls.append(kwargs.get("lean"))
            return await orig_single(*args, **kwargs)

        broker._single_call = capture_single

        async def fake_sleep(amount):
            now[0] += amount

        with patch("workspaces.model_broker.ModelBroker", FakeChildBroker), patch(
            "workspaces.model_broker._CallLedger", lambda ledger, req: ledger
        ), patch("workspaces.model_broker.asyncio.sleep", side_effect=fake_sleep):
            summary = await broker._summary("trusted", grant, "Turn 1 history", canceled=None)
        self.assertEqual(summary, "summary ok")
        self.assertEqual(lean_calls, [True])
        self.assertEqual(len(calls), 3)

    async def test_single_call_stops_after_two_retries(self):
        class Always503Transport:
            def __init__(self, calls):
                self.calls = calls

            async def events(self, payload, credential):
                self.calls.append(1)
                raise ModelStreamSelectionDenied(503, "provider-error-other")
                yield

        class FakeChildBroker:
            def __init__(self, **kwargs):
                self.transport = kwargs["transport"]
                self.call_refusal = None

            async def respond(self, channel, request, *, canceled=None, _policy_metadata=None):
                try:
                    async for _ in self.transport.events({}, None):
                        pass
                except Exception as exc:
                    self.call_refusal = type(exc).__name__
                    return "unknown"
                return "completed"

        now = [100.0]
        calls = []
        transport = Always503Transport(calls)
        broker = _StubSingleBroker(transport, now)
        grant = {"message": str(uuid4()), "owner": {}, "run": str(uuid4()), "generation": 1,
                 "bot_version": "1", "run_deadline": 2000.0}
        reviewed = broker.agent_review(
            grant, {"instructions": "Check.", "messages": [{"role": "user", "content": "hi"}], "tools": []}
        )

        async def fake_sleep(amount):
            now[0] += amount

        with patch("workspaces.model_broker.ModelBroker", FakeChildBroker), patch(
            "workspaces.model_broker._CallLedger", lambda ledger, req: ledger
        ), patch("workspaces.model_broker.asyncio.sleep", side_effect=fake_sleep):
            outcome, chunks = await broker._single_call(
                "trusted", grant, "test-retry-cap", reviewed, canceled=None
            )
        self.assertEqual((outcome, chunks, len(calls)), ("unknown", [], 3))
