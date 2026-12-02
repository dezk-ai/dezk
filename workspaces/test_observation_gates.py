"""The broker's use of the ADR 0036 ledger: silence per round, and withheld classes.

The model ledger, policy and observation records run on PostgreSQL only (ADR 0198).
"""
from unittest import skipUnless
from uuid import uuid4

from django.conf import settings

from .firecracker import ProviderDenied
from .model_broker import ModelLedger
from testing.model_broker_v2_fixture import (BatchTransport, ModelBrokerV2Fixture, completed,
                                      text_event, tool_event)
from .service_schema_current import CurrentPolicyRecords
from .policy_decision import PolicyDecisionStore
from .test_model_worker_postgresql import WorkerStateFixture


@skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql',
            'Requires isolated PostgreSQL.')
class ObservationGateTests(WorkerStateFixture, ModelBrokerV2Fixture):
    def setUp(self):
        super().setUp()
        self.ledger.close()
        self.policy_store.close()
        self.now = [1_789_000_000.0]
        self.generation = self.grant['generation']
        self.run = self.grant['run']
        self.capacity = 64
        self.store = self.worker_namespace(self.owner, self.run, self.capacity)
        self.ledger = ModelLedger.from_records(self.backend(self.store), self.owner['tenant'], attempt_limit=10)
        self.addCleanup(self.ledger.close)
        self.policy_store = PolicyDecisionStore.from_records(
            self.worker_records(CurrentPolicyRecords), capacity=self.capacity)
        self.addCleanup(self.policy_store.close)
        self.ledger_store = self.reopen_observations()
        self.ledger_store.admit(self.generation, self.run, readiness_budget=30.0)

    def batch(self, sequence, round_number=1):
        return {'operation': 'model.observation', 'schema': 2, 'generation': self.generation,
                'run': self.grant['run'], 'round': round_number, 'sequence': sequence,
                'sensor_started_at': 1_789_000_000.0,
                'observations': [{'kind': 'process', 'at': 1_789_000_001.0, 'detail': 'ran'}]}

    def tools(self, observation_class='host-read'):
        calls = []

        def execute(grant, request, call):
            calls.append(call['name'])
            return 'result text'
        return calls, {'connector.drive.read': {
            'declaration': self.declaration('connector.drive.read'), 'execute': execute,
            'action_class': 'connector', 'observation_class': observation_class}}

    def transport(self):
        return BatchTransport([completed(tool_event(str(uuid4()), 'connector.drive.read')),
                               completed(text_event('done'))])

    async def test_a_round_with_a_batch_records_no_silence(self):
        calls, tools = self.tools()
        broker = self.broker(self.transport(), host_tools=tools, observations=self.ledger_store)
        self.ledger_store.record(self.generation, self.grant['run'], self.batch(1, 1))
        result = await broker.respond_v2('trusted', self.request(1), deliver=self.deliver)
        self.assertEqual(result['outcome'], 'tool_results_required')
        self.assertEqual(calls, ['connector.drive.read'])
        self.assertEqual(self.ledger_store.gaps(self.generation), [])

    def test_broker_binds_an_identity_free_wire_report_to_its_channel_grant(self):
        broker = self.broker(self.transport(), observations=self.ledger_store)
        binding = broker.begin_observations('trusted-channel')
        self.assertEqual(binding['next_sequence'], 1)
        report = {key: value for key, value in self.batch(1, 1).items()
                  if key not in {'generation', 'run'}}
        self.assertEqual(broker.record_observation(binding, report), 1)
        self.assertEqual(broker.begin_observations('trusted-channel')['next_sequence'], 2)
        recorded = self.ledger_store.observations(self.generation)
        self.assertEqual(len(recorded), 1)
        self.assertNotIn('generation', report)
        self.assertNotIn('run', report)
        self.assertEqual(broker.stop_observations(binding, final_sequence=1), [])

    async def test_a_round_with_no_batch_after_the_budget_records_no_gap(self):
        calls, tools = self.tools()
        broker = self.broker(self.transport(), host_tools=tools, observations=self.ledger_store)
        self.now[0] += 31
        await broker.respond_v2('trusted', self.request(1), deliver=self.deliver)
        # ADR 0243: no guest asks for a round now, so its silence is not a gap.
        self.assertEqual(self.ledger_store.gaps(self.generation), [])
        self.assertEqual(calls, ['connector.drive.read'])

    async def test_an_open_gap_withholds_a_declared_external_write_tool(self):
        calls, tools = self.tools(observation_class='external-write')
        broker = self.broker(self.transport(), host_tools=tools, observations=self.ledger_store)
        self.now[0] += 31
        self.ledger_store.readiness_check(self.generation)
        # The denial reaches the turn the way any host tool denial does: the effect
        # never runs and the round ends uncertain rather than pretending to succeed.
        result = await broker.respond_v2('trusted', self.request(1), deliver=self.deliver)
        self.assertEqual(result['outcome'], 'unknown')
        self.assertEqual(calls, [])

    async def test_an_accepted_gap_lets_the_withheld_tool_run(self):
        calls, tools = self.tools(observation_class='external-write')
        broker = self.broker(self.transport(), host_tools=tools, observations=self.ledger_store)
        self.now[0] += 31
        gap = self.ledger_store.readiness_check(self.generation)
        self.ledger_store.accept(self.generation, gap, 'security-reviewer')
        result = await broker.respond_v2('trusted', self.request(1), deliver=self.deliver)
        self.assertEqual(result['outcome'], 'tool_results_required')
        self.assertEqual(calls, ['connector.drive.read'])

    async def test_a_broker_without_a_ledger_behaves_exactly_as_before(self):
        calls, tools = self.tools(observation_class='external-write')
        broker = self.broker(self.transport(), host_tools=tools)
        self.assertIsNone(broker.observations)
        result = await broker.respond_v2('trusted', self.request(1), deliver=self.deliver)
        self.assertEqual(result['outcome'], 'tool_results_required')
        self.assertEqual(calls, ['connector.drive.read'])
        self.assertEqual(self.ledger_store.gaps(self.generation), [])

    async def test_the_table_refuses_an_unknown_observation_class_or_ledger(self):
        _, tools = self.tools(observation_class='not-a-class')
        with self.assertRaises(ProviderDenied):
            self.broker(self.transport(), host_tools=tools, observations=self.ledger_store)
        _, good = self.tools()
        with self.assertRaisesRegex(ProviderDenied, 'Invalid observation ledger'):
            self.broker(self.transport(), host_tools=good, observations=object())

    async def test_host_reads_and_model_turns_proceed_while_a_gap_is_open(self):
        calls, tools = self.tools()
        broker = self.broker(self.transport(), host_tools=tools, observations=self.ledger_store)
        self.now[0] += 31
        self.ledger_store.readiness_check(self.generation)
        first = await broker.respond_v2('trusted', self.request(1), deliver=self.deliver)
        second = await broker.respond_v2('trusted', self.request(2), deliver=self.deliver)
        self.assertEqual((first['outcome'], second['outcome']), ('tool_results_required', 'completed'))
        self.assertEqual(calls, ['connector.drive.read'])
        self.assertTrue(self.ledger_store.open_gaps(self.generation))
