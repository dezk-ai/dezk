"""Delivery races through signed consumers and encrypted conversation storage.

Provider events, peer identities, key resolution, and host admission are test
doubles. These tests qualify application guards, not live GPU cancellation,
process isolation, publication transport, or browser behavior.
"""
import asyncio
from copy import deepcopy
import hashlib
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from uuid import uuid4

from . import test_bot_effects
from testing.postgresql_test_support import POSTGRESQL
from .firecracker import ProviderDenied
from testing.model_ledger_test_support import CurrentLedgerSchema, LedgerTables, ModelLedgerPostgreSQLFixture
from testing.service_schema_test_support import content_database
from .test_profiles import CAPACITY, TextProfileV1
from .model_broker import ModelBroker


@skipUnless(POSTGRESQL, 'Requires verified-TLS PostgreSQL.')
class PublishedDeliveryTests(CurrentLedgerSchema, ModelLedgerPostgreSQLFixture, IsolatedAsyncioTestCase):
    def setUp(self):
        self.clear_ledger()
        self.ledger_db = LedgerTables(self.operator)

    def fixture(self):
        fixture = content_database(self, test_bot_effects.BotEffectsTests)
        fixture.setUp()
        return fixture

    def broker(self, fixture, **overrides):
        ledger = self.model_ledger(tenant=fixture.owner['tenant'], budget=CAPACITY * 10)
        self.addCleanup(lambda: ledger.close())
        calls, audit, delivered = [], [], []

        async def events(payload, credential):
            calls.append(deepcopy(payload))
            yield {'sequence_number': 0, 'type': 'response.output_text.delta', 'delta': 'Visible prefix'}
            yield {'sequence_number': 1, 'type': 'response.output_text.delta', 'delta': ' forbidden suffix'}
            yield {'sequence_number': 2, 'type': 'response.completed',
                   'response': {'usage': {'input_tokens': 12, 'output_tokens': 3}}}

        def audit_call(request):
            audit.append(deepcopy(request))
            return str(uuid4()) if request['action'] == 'reserve' else True

        async def deliver(grant, sequence, text):
            delivered.append((sequence, text))

        args = dict(authorize=fixture.model.authorize, context=fixture.model.context,
            credential=lambda grant, request: None, append=fixture.model.append,
            finish_content=fixture.model.finish, audit=audit_call, ledger=ledger,
            profile=TextProfileV1(), transport=SimpleNamespace(events=events), wall=lambda: fixture.now)
        args.update(overrides)
        return SimpleNamespace(broker=ModelBroker(**args), ledger=ledger, calls=calls,
            audit=audit, delivered=delivered, deliver=deliver,
            request={'operation': 'model.respond', 'schema': 1, 'request': str(uuid4())})

    def history(self, fixture):
        return fixture.user('history', conversation=fixture.context['conversation'])[0]

    def uncertain(self, state):
        row = self.ledger_db.execute('SELECT state,usage,charged FROM calls').fetchone()
        self.assertEqual(tuple(row), ('unknown', None, None))
        self.assertEqual(state.audit[-1]['outcome'], 'unknown')
        self.assertIsNone(state.audit[-1]['usage'])

    def restriction(self, fixture, role, *, logout=False):
        consumer = fixture.consumers[role]
        snapshot = {'kind': 'snapshot', 'schema': 1, 'issuer_incarnation': fixture.issuer,
            'consumer_id': role, 'consumer_incarnation': consumer.incarnation,
            'tenant': fixture.owner['tenant'], 'revision': 2, 'manifest_revision': 0,
            'restriction_hwm': 1, 'issued_at': fixture.now, 'expires_at': fixture.now + 30,
            'pending_barrier': True, 'revoked_sessions': [fixture.cookie_digest] if logout else []}
        consumer.apply_snapshot(fixture.sign(snapshot))
        return snapshot

    async def test_local_retirement_ack_failure_preserves_completed_v1_result(self):
        from unittest.mock import patch
        fixture = self.fixture()
        state = self.broker(fixture)
        with patch.object(state.ledger,'acknowledge_audit',side_effect=ProviderDenied('Synthetic retirement marker refusal')):
            outcome = await state.broker.respond(fixture.model,state.request,deliver=state.deliver)
        self.assertEqual(outcome,'completed')
        self.assertEqual(len(state.calls),1)
        self.assertEqual(state.audit[-1]['outcome'],'completed')
        self.assertEqual(self.ledger_db.execute('SELECT state FROM calls').fetchone()[0],'completed')


    async def test_revocation_while_provider_is_silent_closes_pending_read(self):
        fixture = self.fixture()
        closed = asyncio.Event()
        async def waiting(payload, credential):
            try:
                self.restriction(fixture, 'broker', logout=True)
                await asyncio.Event().wait()
                yield {}
            finally:
                closed.set()
        state = self.broker(fixture, transport=SimpleNamespace(events=waiting))
        outcome = await asyncio.wait_for(state.broker.respond(fixture.model, state.request, deliver=state.deliver), 2)
        self.assertEqual(outcome, 'unknown')
        self.assertTrue(closed.is_set())
        self.assertEqual(state.delivered, [])
        self.assertEqual(self.history(fixture)['chunks'], [])
        self.uncertain(state)
