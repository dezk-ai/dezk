"""Confirmed provider refusals do not erase prior effects or uncertainty."""

import aiohttp

from .denials import diagnostic, provider_refusal, public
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
        fixture = self.subject_fixture()
        refused = ScriptedTransport(ModelStreamSelectionDenied(429, 'rate-limit'), completed(text_event('answer')))
        other = fixture.broker(refused)
        self.assertEqual((await other.respond_v2('trusted', fixture.request()))['outcome'], 'failed')
        self.assertEqual(len(refused.calls), 1)
        self.assertEqual(other.provider_retries, [])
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
