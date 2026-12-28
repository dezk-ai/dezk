"""Confirmed provider refusals do not erase prior effects or uncertainty."""

from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import aiohttp

from .anthropic_model import AnthropicStreamSelectionDenied
from .denials import (MAX_RETRY_AFTER_SECONDS, NoEffectDiagnosticDenied, diagnostic, model_preflight_denied,
                      provider_refusal, public, response_reset_after, retry_after_seconds)
from .dispatch_queue import attempt_run
from .model_ledger import PROVIDER_RETRY_DELAYS, provider_retry_delay, retryable_provider_refusal
from .model_family import Presentation
from .model_prices import MICRO, RATE_FIELDS
from .model_protocol import DEFAULT_ROUNDS
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture, ToolProfile, completed, text_event, tool_event
from .remote_llama import ModelStreamSelectionDenied


class ScriptedTransport:
    """Each call raises its error or yields its events, in order."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.calls = []

    async def events(self, payload, credential):
        self.calls.append((payload, credential))
        step = self.steps[len(self.calls) - 1]
        if isinstance(step, Exception):
            raise step
        for event in step:
            if isinstance(event, Exception):
                raise event
            yield event


class ProviderServerErrorTests(ModelBrokerV2Fixture):
    """A provider HTTP 5xx on a round with no tool effect."""

    async def test_no_retry_near_the_deadline_or_for_a_client_refusal(self):
        for category, code in (('usage-limit', 'provider-usage-limit'), ('billing', 'provider-billing'),
                ('authentication', 'provider-authentication'), ('rate-limit', 'provider-rate-limit'),
                ('PRIVATE provider text', 'provider-request-refused'), (None, 'provider-request-refused')):
            with self.subTest(category=category):
                value = public(provider_refusal(category))
                self.assertEqual(value['code'], code)
                self.assertEqual(value['stage'], 'provider-response')
                self.assertNotIn('PRIVATE', value['message'])
                self.assertNotIn('nothing ran', value['message'])
        self.assertEqual(diagnostic('budget-exhausted')['stage'], 'authority')
        error = ModelStreamSelectionDenied(503, 'provider-error-other')
        self.grant['run_deadline'] = 1005
        transport = ScriptedTransport(error, completed(text_event('answer')))
        broker = self.broker(transport)
        self.assertEqual((await broker.respond_v2('trusted', self.request()))['outcome'], 'failed')
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(broker.last_diagnostic, diagnostic('model-service-error'))
        # Non-retryable 4xx client refusals (including 429 billing/quota exhaustion) fail immediately.
        quota_bedrock = NoEffectDiagnosticDenied('provider-rate-limit')
        for permanent in (
            ModelStreamSelectionDenied(400, 'invalid-request-other'),
            ModelStreamSelectionDenied(401, 'authentication'),
            ModelStreamSelectionDenied(429, 'billing'),
            AnthropicStreamSelectionDenied(400, 'http-status', 'usage-limit'),
            quota_bedrock,
        ):
            self.assertFalse(retryable_provider_refusal(permanent))
        for permanent in (ModelStreamSelectionDenied(429, 'billing'), quota_bedrock):
            with self.subTest(permanent=type(permanent).__name__, cat=getattr(permanent, 'category', None)):
                fixture = self.subject_fixture()
                refused = ScriptedTransport(permanent, completed(text_event('answer')))
                other = fixture.broker(refused)
                self.assertEqual((await other.respond_v2('trusted', fixture.request()))['outcome'], 'failed')
                self.assertEqual(len(refused.calls), 1)
                self.assertEqual(other.provider_retries, [])
        # Transient 429s (OpenAI/Anthropic) and Bedrock ThrottlingException retry and recover.
        throttled_bedrock = NoEffectDiagnosticDenied('provider-rate-limit')
        throttled_bedrock.provider_http_status = 429
        throttled_bedrock.provider_error_category = 'rate-limit'
        throttled_bedrock.retryable_provider_refusal = True
        self.assertTrue(retryable_provider_refusal(AnthropicStreamSelectionDenied(429, 'http-status', 'rate-limit')))
        for transient in (ModelStreamSelectionDenied(429, 'rate-limit'), throttled_bedrock):
            with self.subTest(transient=type(transient).__name__):
                fixture = self.subject_fixture()
                recovered = ScriptedTransport(transient, completed(text_event('answer')))
                other = fixture.broker(recovered)
                self.assertEqual((await other.respond_v2('trusted', fixture.request()))['outcome'], 'completed')
                self.assertEqual(len(recovered.calls), 2)
                self.assertEqual(other.provider_retries,
                                 [{'round': 1, 'provider_http_status': 429, 'provider_error_category': 'rate-limit'}])
        # Exhausted unclassified 429 and Bedrock throttling both keep provider-rate-limit (never model-service-error).
        for always in (AnthropicStreamSelectionDenied(429, 'http-status', 'unclassified'), throttled_bedrock):
            with self.subTest(exhausted=type(always).__name__):
                fixture = self.subject_fixture()
                exhausted = ScriptedTransport(always, always, always, always)
                other = fixture.broker(exhausted)
                self.assertEqual((await other.respond_v2('trusted', fixture.request()))['outcome'], 'failed')
                self.assertEqual(len(exhausted.calls), 4)
                self.assertEqual(other.last_diagnostic, diagnostic('provider-rate-limit'))
                self.assertEqual(other.last_failure['provider_http_status'], 429)
        # Retry-After parsing and jittered backoff helpers.
        self.assertEqual(retry_after_seconds('5'), 5.0)
        self.assertEqual(retry_after_seconds('1.5'), 1.5)
        self.assertEqual(retry_after_seconds('0'), 0.0)
        self.assertEqual(retry_after_seconds('Wed, 21 Oct 2026 07:28:10 GMT', now=1792567680.0), 10.0)
        self.assertEqual(retry_after_seconds('Wed, 21 Oct 2026 07:27:00 GMT', now=1792567680.0), 0.0)
        for bad_ra in (None, True, '', '-5', 'inf', 'nan', 'not-a-date', '1' * 65, 'Fri, 31 Dec 99999 23:59:59 GMT'):
            self.assertIsNone(retry_after_seconds(bad_ra))
        self.assertEqual(provider_retry_delay(2.0, rand=lambda: 0.0), 1.0)
        self.assertEqual(provider_retry_delay(2.0, rand=lambda: 1.0), 2.0)
        self.assertEqual(provider_retry_delay(2.0, retry_after=5.0, rand=lambda: 0.5), 5.25)
        self.assertEqual(provider_retry_delay(2.0, retry_after=MAX_RETRY_AFTER_SECONDS, rand=lambda: 1.0),
                         MAX_RETRY_AFTER_SECONDS)
        self.assertIsNone(provider_retry_delay(2.0, retry_after=MAX_RETRY_AFTER_SECONDS + 1.0, rand=lambda: 0.0))
        # Broker honors Retry-After with jitter and fails fast when Retry-After exceeds cap.
        now = [100.0]
        slept = []

        async def fake_sleep(amount):
            slept.append(amount)
            now[0] += amount

        fixture = self.subject_fixture()
        hinted = ScriptedTransport(ModelStreamSelectionDenied(429, 'rate-limit', retry_after=5.0),
                                   completed(text_event('answer')))
        other = fixture.broker(hinted, monotonic=lambda: now[0])
        other.provider_retry_delays = PROVIDER_RETRY_DELAYS
        other.retry_random = lambda: 0.5
        with patch('workspaces.model_broker.asyncio.sleep', side_effect=fake_sleep):
            self.assertEqual((await other.respond_v2('trusted', fixture.request()))['outcome'], 'completed')
        self.assertEqual(len(hinted.calls), 2)
        self.assertAlmostEqual(sum(slept), 5.25, places=6)
        fixture = self.subject_fixture()
        too_long = ScriptedTransport(ModelStreamSelectionDenied(429, 'rate-limit', retry_after=60.0),
                                     completed(text_event('answer')))
        other = fixture.broker(too_long)
        self.assertEqual((await other.respond_v2('trusted', fixture.request()))['outcome'], 'failed')
        self.assertEqual(len(too_long.calls), 1)
        self.assertEqual(other.last_diagnostic, diagnostic('provider-rate-limit'))
        # A second break, or a break after a tool call, is not sent again.
        broken = aiohttp.ClientPayloadError('Response payload is not completed')
        for steps in (([broken], [broken], completed(text_event('answer'))),
                      ([tool_event('call-1'), broken], completed(text_event('answer')))):
            with self.subTest(steps=len(steps), first=steps[0][0]['type'] if isinstance(steps[0][0], dict) else 'break'):
                fixture = self.subject_fixture()
                transport = ScriptedTransport(*steps)
                broker = fixture.broker(transport)
                self.assertNotEqual((await broker.respond_v2('trusted', fixture.request()))['outcome'], 'completed')
                self.assertEqual(len(transport.calls), 2 if steps[1] == [broken] else 1)
                self.assertEqual(len(broker.provider_retries), 1 if steps[1] == [broken] else 0)

    async def test_unattended_work_waits_for_a_temporary_refusal_and_continues(self):
        """ADR 0316 amendment of 2026-12-28: a job's or a routine's round that the provider refuses for a time ends the
        attempt, not the turn. The next attempt sends the same request in the next round. A member's turn fails."""
        now = 1_800_000_000.0
        for headers, seconds in (
                ({'Retry-After': '90', 'x-ratelimit-remaining-tokens': '0', 'x-ratelimit-reset-tokens': '6m0s'}, 90),
                ({'retry-after-ms': '1500'}, 1.5), ({'retry-after-ms': '300000'}, 300.0),
                ({'x-ratelimit-remaining-requests': '0', 'x-ratelimit-reset-requests': '1h2m3.5s',
                  'x-ratelimit-remaining-tokens': '12', 'x-ratelimit-reset-tokens': '9h'}, 3723.5),
                ({'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': str(int(now + 45) * 1000)}, 45),
                ({'x-ratelimit-remaining': '0', 'x-ratelimit-reset': str(int(now + 45))}, 45),
                ({'anthropic-ratelimit-tokens-remaining': '0', 'anthropic-ratelimit-tokens-reset': '2027-01-15T08:05:00Z',
                  'anthropic-ratelimit-requests-remaining': '0', 'anthropic-ratelimit-requests-reset': '20ms'}, 300),
                ({'x-ratelimit-remaining': '0', 'x-ratelimit-reset': '2099-01-01T00:00:00Z'}, 86400),
                ({'x-ratelimit-reset-tokens': '6m0s'}, None), ({'x-ratelimit-remaining': '0', 'x-ratelimit-reset': 'soon'}, None),
                ({'x-ratelimit-remaining': '0', 'x-ratelimit-reset': '9' * 40}, 86400), ({}, None)):
            with self.subTest(headers=headers):
                self.assertEqual(response_reset_after(SimpleNamespace(headers=headers), now=now), seconds)

        def attempt(transport, number=1, rounds=None, **context):
            if number == 1:
                self.grant.update(message=str(uuid4()))
                self.records = []
                self.content_outcomes.clear()
            epoch = self.grant['generation'] + 1
            self.grant.update(run=attempt_run(self.grant['message'], number), generation=epoch, session_epoch=epoch)
            profile = ToolProfile()
            profile.presentation = Presentation('neutral', max_rounds=rounds or DEFAULT_ROUNDS)
            broker = self.broker(transport, profile=profile,
                                 agent_context=lambda grant: {**self.agent_context(grant), **context})
            broker.turn_rates = {broker.profile.model: dict.fromkeys(RATE_FIELDS, MICRO)}
            broker.turn('trusted')
            return broker
        job = {'job_turn': True, 'job_deadline': 4600, 'job_spend': 1_000_000}
        limited = ModelStreamSelectionDenied(429, 'rate-limit', retry_after=300, reset_after=300)
        overloaded = AnthropicStreamSelectionDenied(529, 'http-status', 'provider-error-other')
        unreachable = aiohttp.ClientConnectorError(SimpleNamespace(ssl=False, host='h', port=1), OSError('refused'))
        preflight = model_preflight_denied(aiohttp.ServerDisconnectedError())
        fast = patch('workspaces.model_broker.provider_retry_delay', lambda base, hint=None, rand=None: (
            None if (hint or 0) > MAX_RETRY_AFTER_SECONDS else 0))
        fast.start()
        self.addCleanup(fast.stop)
        rounds = 'SELECT round_number,state,charged FROM rounds WHERE message=? ORDER BY round_number'
        for context, refusals, code, until, state in (
                (job, (limited,), 'provider-rate-limit', 1300, 'failed'),
                ({'scheduled_turn': True}, (overloaded,) * 4, 'model-service-error', None, 'failed'),
                (job, (TimeoutError(),), 'provider-unreachable', None, 'unknown'),
                (job, (unreachable, unreachable), 'model-connection-failed', None, 'failed'),
                (job, (preflight,), 'model-connection-failed', None, 'denied')):
            with self.subTest(code=code, state=state):
                call_id = str(uuid4())
                transport = ScriptedTransport(completed(tool_event(call_id)), *refusals, completed(text_event('answer')))
                broker, tools = attempt(transport, **context), [self.declaration()]
                await broker.respond_v2('trusted', self.request(tools=tools), deliver=self.deliver)
                budget = self.ledger.records.budget()[0]
                result = {'role': 'tool', 'tool_call_id': call_id, 'name': 'terminal', 'content': '/workspace'}
                refused = await broker.respond_v2('trusted', self.request(2, tools=tools, segment=[result]),
                                                  deliver=self.deliver)
                self.assertNotEqual(refused['outcome'], 'completed')
                self.assertEqual((broker.last_diagnostic, broker.provider_wait), (diagnostic(code), {'until': until}))
                self.assertEqual(self.content_outcomes, [])  # The turn did not end.
                held = 0 if state != 'unknown' else 1088
                self.assertEqual(budget - self.ledger.records.budget()[0], held)
                if context is job:
                    self.assertEqual(broker.job_spend.total(), 11 + held)
                # The next attempt continues with no result to send again: the refused round recorded it.
                later = attempt(transport, 2, **context)
                self.assertEqual((later.resume_plan['round'], later.resume_plan['segment']), (3, []))
                done = await later.respond_v2('trusted', self.request(3, tools=tools), deliver=self.deliver)
                self.assertEqual((done['outcome'], self.content_outcomes, later.provider_wait),
                                 ('completed', ['completed'], None))
                self.assertEqual(transport.calls[-1][0]['context']['messages'], transport.calls[1][0]['context']['messages'])
                stored = [tuple(row) for row in self.ledger_db.execute(rounds, (self.grant['message'],))]
                self.assertEqual([row[:2] for row in stored], [(1, 'tool_results_required'), (2, state), (3, 'completed')])
                self.assertEqual(stored[1][2], None if held else 0)
        # No later attempt can continue a turn that delegated work, and a delegated child has no attempts of its own.
        self.assertTrue(broker.waits_for_provider([], None))
        self.assertFalse(broker.waits_for_provider([{'record': {'type': 'tool_call', 'name': 'delegate_task'}}], None))
        broker.delegated_child = {'lane': 1}
        self.assertFalse(broker.waits_for_provider([], None))
        # A member's own turn, a permanent refusal, output that the member already has, the last round and a reset past
        # the bounds end the turn as before.
        quota = ModelStreamSelectionDenied(429, 'billing', reset_after=300)
        hard = NoEffectDiagnosticDenied('provider-rate-limit')  # Bedrock: ServiceQuotaExceededException.
        late = ModelStreamSelectionDenied(429, 'rate-limit', retry_after=3550, reset_after=3550)
        for name, context, steps, code in (
                ('member', {}, [limited], 'provider-rate-limit'), ('member-connection', {}, [unreachable] * 2, 'model-connection-failed'),
                ('no-credit', job, [quota], 'provider-billing'), ('hard-quota', job, [hard], 'provider-rate-limit'),
                ('key', job, [ModelStreamSelectionDenied(401, 'authentication')], 'provider-authentication'),
                ('model', job, [ModelStreamSelectionDenied(404, 'not-found')], 'provider-request-refused'),
                ('written', job, [[text_event('partial'), overloaded]], 'model-service-error'),
                ('job-end', job, [late], 'provider-rate-limit'), ('routine-end', {'scheduled_turn': True}, [late], 'provider-rate-limit'),
                ('last-round', job, [completed(tool_event(call_id)), limited], 'provider-rate-limit')):
            with self.subTest(name=name):
                broker = attempt(ScriptedTransport(*steps), rounds=2 if name == 'last-round' else None, **context)
                if name == 'last-round':
                    await broker.respond_v2('trusted', self.request(tools=tools), deliver=self.deliver)
                    await broker.respond_v2('trusted', self.request(2, tools=tools, segment=[
                        {**result, 'tool_call_id': call_id}]), deliver=self.deliver)
                else:
                    await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
                self.assertEqual((broker.last_diagnostic, broker.provider_wait), (diagnostic(code), None))
                self.assertEqual(self.content_outcomes, ['failed'])
