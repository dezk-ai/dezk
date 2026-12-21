"""Confirmed provider refusals do not erase prior effects or uncertainty."""

from unittest.mock import patch

import aiohttp

from .anthropic_model import AnthropicStreamSelectionDenied
from .denials import (MAX_RETRY_AFTER_SECONDS, NoEffectDiagnosticDenied, diagnostic,
                      provider_refusal, public, retry_after_seconds)
from .model_ledger import PROVIDER_RETRY_DELAYS, provider_retry_delay, retryable_provider_refusal
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture, completed, text_event, tool_event
from .remote_llama import ModelStreamSelectionDenied


class ProviderRefusalTests(ModelBrokerV2Fixture):


    def test_closed_messages_distinguish_provider_limits_from_platform_caps(self):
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
