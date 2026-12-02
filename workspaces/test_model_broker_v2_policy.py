"""Policy, audit, budget, and authority tests for the model.respond v2 broker path."""
import json

from testing.model_broker_v2_fixture import ModelBrokerV2Fixture, BatchTransport, completed, text_event


class ModelBrokerV2PolicyTests(ModelBrokerV2Fixture):


    async def test_crash_after_policy_decision_reuses_exact_retained_allow(self):
        class SyntheticCrash(BaseException):
            pass

        crash = True

        def crashing_audit(value):
            nonlocal crash
            if value.get('action') == 'reserve' and crash:
                crash = False
                raise SyntheticCrash()
            return self.audit(value)

        transport = BatchTransport([completed(text_event('answer'))])
        request = self.request()
        with self.assertRaises(SyntheticCrash):
            await self.broker(
                transport, audit=crashing_audit).respond_v2('trusted', request)
        self.assertEqual(self.policy_row(request)['state'], 'decided')
        self.policy_effect = 'deny'
        self.restriction_revision = 2
        self.policy_expires_at = 999.0
        terminal = await self.broker(transport).respond_v2('trusted', request)
        self.assertEqual(terminal['outcome'], 'completed')
        self.assertEqual(len(self.policy_calls), 2)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(json.loads(self.policy_row(request)['outcome'])['state'],
                         'confirmed')
