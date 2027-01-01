"""Durable model round ledger application tests without a provider or guest."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from uuid import uuid4

from testing.postgresql_test_support import POSTGRESQL
from .firecracker import ProviderDenied
from testing.model_ledger_test_support import CurrentLedgerSchema, LedgerTables, ModelLedgerPostgreSQLFixture
from .test_profiles import CAPACITY, TextProfileV1
from copy import deepcopy

from .model_broker import CONTEXT_PRELOAD_KIND, PINNED_GUEST_TOOLS, context_preload_records
from .conversations import ConversationStore


@skipUnless(POSTGRESQL, 'Requires verified-TLS PostgreSQL.')
class ModelRoundLedgerTests(CurrentLedgerSchema, ModelLedgerPostgreSQLFixture, TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.grant = {key: str(uuid4())
                      for key in ('run', 'bot_version', 'conversation', 'message')}
        self.grant.update(owner=self.owner, generation=1, statement_version=1,
                          session_digest='a' * 64,
                          session_epoch=1, permission_revision=0, consumers={},
                          expires_at=1030, run_deadline=1120)
        self.clear_ledger()
        self.ledger_db = LedgerTables(self.operator)
        self.ledger = self.open_ledger(initialize=True)
        self.addCleanup(self.close_ledger)

    def close_ledger(self):
        if self.ledger is not None:
            self.ledger.close()
            self.ledger = None

    def open_ledger(self, initialize=False):
        """With `initialize`, a new namespace; without it, the same namespace as a restarted process."""
        return self.model_ledger(budget=CAPACITY * 20) if initialize else self.reopen_ledger()

    def request(self, round_number, request_id=None, **changes):
        value = {'operation': 'model.respond', 'schema': 2,
                 'request': request_id or str(uuid4()), 'round': round_number,
                 'segment': [], 'tools': []}
        value.update(changes)
        return value

    @staticmethod
    def segment_record(record):
        if record['role'] == 'tool':
            return {'type': 'tool_result', 'tool_call_id': record['tool_call_id'],
                    'name': record['name'], 'content': record['content']}
        return {'type': 'message', 'role': record['role'],
                'content': record['content']}

    def receipt(self, sequence, round_number, origin, record):
        wrapper = ConversationStore.agent_record(round_number, origin, record)
        return {'schema': 1, 'message': self.grant['message'],
                'generation': self.grant['generation'], 'sequence': sequence,
                'transcript_end': sequence + 1, 'round': round_number,
                'origin': origin, 'record_digest': hashlib.sha256(
                    ConversationStore.agent_record_bytes(wrapper)).hexdigest()}

    @staticmethod
    def call(name='terminal.run', call_id=None, arguments=None):
        return {'type': 'tool_call', 'id': call_id or str(uuid4()), 'name': name,
                'arguments': {} if arguments is None else arguments}

    def reserve(self, request, *, ledger=None, payload=None, amount=100,
                base_cursor=1, transcript_start=0, transcript_end=None,
                outstanding_calls=(), input_receipts=None, audit_event=None,
                round_limit=8):
        records = [self.segment_record(record)
                   for record in request.get('segment', [])]
        if transcript_end is None:
            transcript_end = transcript_start + len(records)
        if input_receipts is None:
            input_receipts = [self.receipt(transcript_start + offset - 1,
                              request['round'], 'guest-declared', record)
                              for offset, record in enumerate(records, 1)]
        return (ledger or self.ledger).reserve_round(
            self.grant, request, TextProfileV1.version,
            payload or {'messages': [{'role': 'user', 'content': 'round'}]},
            amount, audit_event or str(uuid4()), base_cursor=base_cursor,
            transcript_start=transcript_start, transcript_end=transcript_end,
            round_limit=round_limit,
            outstanding_calls=outstanding_calls, input_receipts=input_receipts)

    def finish(self, request, outcome, usage=None, charged=None, *, no_effect=False,
               observed_calls=(), observation_start=None, observation_end=None,
               content_receipts=None):
        if observation_start is None:
            observation_start = self.ledger_db.execute(
                '''SELECT transcript_end FROM rounds WHERE subject=? AND message=?
                   AND round_number=?''',
                (self.owner['subject'], self.grant['message'],
                 request['round'])).fetchone()[0]
        records = list(observed_calls)
        if observation_end is None:
            observation_end = observation_start + len(records)
        if content_receipts is None:
            content_receipts = [self.receipt(observation_start + offset - 1,
                                request['round'], 'host-observed', record)
                                for offset, record in enumerate(records, 1)]
        return self.ledger.finish_round(
            self.grant, request, outcome, usage, charged, no_effect=no_effect,
            observed_calls=observed_calls,
            content_receipt_values=content_receipts,
            observation_start=observation_start,
            observation_end=observation_end)

    @staticmethod
    def declaration():
        return {'type': 'function', 'function': {'name': 'terminal.run',
                'parameters': {'type': 'object', 'properties': {}, 'required': [],
                               'additionalProperties': False}}}


    @staticmethod
    def preload_declarations():
        return [deepcopy(PINNED_GUEST_TOOLS[name]) for name in ('project_context', 'workspace_notes')]

    def preload(self, request, calls=None, **changes):
        calls = context_preload_records(self.grant['message']) if calls is None else calls
        values = dict(base_cursor=1, round_limit=8, declarations=self.preload_declarations(),
                      observed_calls=calls,
                      content_receipt_values=[self.receipt(offset, 1, 'host-observed', call)
                                              for offset, call in enumerate(calls)])
        values.update(changes)
        return self.ledger.record_preload_round(self.grant, request, TextProfileV1.version, **values)

    def test_preload_round_spends_nothing_and_round_two_continues_it(self):
        """ADR 0024 amendment 2026-10-07: the host-authored first round."""
        budget = tuple(self.ledger_db.execute('SELECT available,remaining FROM budget').fetchone())
        first = self.request(1, tools=self.preload_declarations())
        status = self.preload(first)
        self.assertTrue(status['accepted'])
        self.assertEqual((status['state'], status['expected_round'], status['charged']),
                         ('tool_results_required', 2, 0))
        row = self.ledger_db.execute('SELECT * FROM rounds').fetchone()
        self.assertEqual((row['kind'], row['reserved'], row['observation_start'], row['observation_end']),
                         (CONTEXT_PRELOAD_KIND, 0, 0, 2))
        self.assertEqual(tuple(self.ledger_db.execute('SELECT available,remaining FROM budget').fetchone()),
                         budget)
        replay = self.preload(first)
        self.assertFalse(replay['accepted'])
        self.assertEqual(self.ledger_db.execute('SELECT count(*) FROM rounds').fetchone()[0], 1)
        calls = context_preload_records(self.grant['message'])
        second = self.request(2, segment=[
            {'role': 'tool', 'tool_call_id': call['id'], 'name': call['name'], 'content': 'ok'}
            for call in calls], tools=self.preload_declarations())
        accepted = self.reserve(second, transcript_start=2, outstanding_calls=calls)
        self.assertTrue(accepted['accepted'])
        self.assertEqual(accepted['round'], 2)

    def test_preload_round_refuses_a_conflict_or_an_existing_turn(self):
        first = self.request(1, tools=self.preload_declarations())
        self.preload(first)
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting model round'):
            self.preload(first, declarations=self.preload_declarations()
                         + [deepcopy(PINNED_GUEST_TOOLS['terminal'])])
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting model round'):
            self.reserve(first)
        self.close_ledger()
        self.ledger = self.open_ledger(initialize=True)
        ordinary = self.request(1)
        self.reserve(ordinary)
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting model round'):
            self.preload(self.request(1, tools=self.preload_declarations()))

    def test_preload_round_needs_a_valid_position_and_declared_calls(self):
        # Since the attachment fetch (ADR 0141 amendment 2026-10-09) any turn may
        # open with the host's round; its position must still be a real one.
        first = self.request(1, tools=self.preload_declarations())
        for base_cursor in (0, -1, '2', 2 ** 63):
            with self.subTest(base_cursor=base_cursor), self.assertRaisesRegex(ProviderDenied, 'Unexpected model round'):
                self.preload(first, base_cursor=base_cursor)
        with self.assertRaisesRegex(ProviderDenied, 'not declared'):
            self.preload(first, declarations=self.preload_declarations()[:1])
        with self.assertRaisesRegex(ProviderDenied, 'requires observed'):
            self.preload(first, calls=[])
        self.assertIsNone(self.ledger_db.execute('SELECT 1 FROM round_turns').fetchone())


    def test_conflict_skip_ninth_active_round_and_resume_identity_are_denied(self):
        self.grant['run'] = self.grant['message']  # A member turn's first attempt runs under its message.
        with self.assertRaisesRegex(ProviderDenied, 'Unexpected'):
            self.reserve(self.request(2))
        with self.assertRaisesRegex(ProviderDenied, 'Unexpected'):
            self.reserve(self.request(9))
        with self.assertRaisesRegex(ProviderDenied, 'Invalid model'):
            self.reserve(self.request(101))
        first = self.request(1)
        self.reserve(first)
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting'):
            self.reserve({**first, 'segment': [{'role': 'user', 'content': 'changed'}]})
        with self.assertRaisesRegex(ProviderDenied, 'already active'):
            self.reserve(self.request(2))
        # ADR 0316: a later attempt continues under its own run; it changes no identity field of the turn.
        from .dispatch_queue import attempt_run
        first_grant, available = dict(self.grant), self.ledger.records.budget()[0]
        later = {**self.grant, 'run': attempt_run(self.grant['message'], 2), 'generation': 2, 'session_epoch': 2,
                 'run_deadline': 1500}
        for refused in ({**later, 'bot_version': str(uuid4())}, {**later, 'permission_revision': 1},
                        {**later, 'run': str(uuid4())}):
            with self.assertRaisesRegex(ProviderDenied, 'cannot resume'):
                self.ledger.resume_turn(refused)
        turn = self.ledger.resume_turn(later)
        self.assertEqual(tuple(self.ledger.resume_turn(later)), tuple(turn))
        self.assertEqual((turn['expected_round'], turn['state'], json.loads(turn['previous_bindings'])),
                         (2, 'active', [self.ledger.binding(first_grant)]))
        # The round in flight is settled as unknown and keeps its reservation; the next round continues.
        row = self.ledger.records.round((self.owner['subject'], self.grant['message'], 1))
        self.assertEqual((row['state'], row['charged'], row['binding']), ('unknown', None, self.ledger.binding(first_grant)))
        self.assertEqual(self.ledger.records.budget()[0], available)
        self.grant = later
        self.reserve(self.request(2))
        self.assertEqual(self.ledger.accepted_bindings(later), {self.ledger.binding(later), self.ledger.binding(first_grant)})


    def run_tool_rounds(self, count, *, round_limit):
        outstanding, transcript_end = [], 0
        for number in range(1, count + 1):
            segment = ([{'role': 'tool', 'tool_call_id': outstanding[0]['id'],
                         'name': outstanding[0]['name'], 'content': 'ok'}]
                       if outstanding else [])
            request = self.request(number, segment=segment, tools=[self.declaration()])
            self.reserve(request, transcript_start=transcript_end,
                         outstanding_calls=outstanding, round_limit=round_limit)
            transcript_end += len(segment)
            self.ledger.attempt_round(self.grant, request)
            outstanding = [self.call()]
            self.finish(request, 'tool_results_required',
                        {'input_tokens': 1, 'output_tokens': 1}, 2,
                        observed_calls=outstanding, observation_start=transcript_end)
            transcript_end += 1
        return outstanding, transcript_end


    def test_reservation_binds_closed_request_cursors_and_declarations(self):
        declaration = self.declaration()
        request = self.request(1, tools=[declaration], segment=[
            {'role': 'user', 'content': 'first'},
            {'role': 'assistant', 'content': 'second'}])
        audit_event = str(uuid4())
        accepted = self.reserve(request, audit_event=audit_event)
        round_cols = {col[0] for col in self.ledger_db.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='model_ledger' AND table_name='rounds'").fetchall()}
        self.assertNotIn('declarations', round_cols)
        self.assertIn('declarations_digest', round_cols)
        row = self.ledger_db.execute(
            '''SELECT r.transcript_start,r.transcript_end,d.declarations,
                      r.declarations_digest FROM rounds r
               JOIN round_declarations d
                 ON d.store=r.store AND d.declarations_digest=r.declarations_digest''').fetchone()
        self.assertEqual(tuple(row[:2]), (0, 2))
        self.assertEqual(json.loads(row['declarations']), [declaration])
        self.assertEqual(accepted['declarations_digest'], row['declarations_digest'])
        # A second round with the same declarations reuses the single stored row.
        outstanding = [self.call()]
        self.ledger.attempt_round(self.grant, request)
        self.finish(request, 'tool_results_required', {'input_tokens': 1, 'output_tokens': 1}, 2,
                    observed_calls=outstanding, observation_start=2, observation_end=3)
        request2 = self.request(2, tools=[declaration], segment=[
            {'role': 'tool', 'tool_call_id': outstanding[0]['id'], 'name': outstanding[0]['name'], 'content': 'ok'}])
        self.reserve(request2, transcript_start=3, transcript_end=4,
                     outstanding_calls=outstanding)
        self.ledger.attempt_round(self.grant, request2)
        self.assertEqual(self.ledger_db.execute('SELECT count(*) FROM round_declarations').fetchone()[0], 1)
        # Deleting a referenced declaration set fails at the foreign key (after disabling delete-phase trigger).
        with self.assertRaises(Exception):
            with self.operator.transaction():
                self.operator.execute('ALTER TABLE model_ledger.round_declarations DISABLE TRIGGER require_delete_phase')
                try:
                    self.operator.execute('DELETE FROM model_ledger.round_declarations')
                finally:
                    self.operator.execute('ALTER TABLE model_ledger.round_declarations ENABLE TRIGGER require_delete_phase')
        # Tampering the stored declaration text fails closed on replay and finish_round.
        self.operator.execute("UPDATE model_ledger.round_declarations SET declarations='[]'")
        with self.assertRaisesRegex(ProviderDenied, 'Durable model declarations unavailable'):
            self.finish(request2, 'completed', {'input_tokens': 1, 'output_tokens': 1}, 2,
                        observation_start=4, observation_end=4)
        with self.assertRaisesRegex(ProviderDenied, 'Durable model declarations unavailable'):
            self.reserve(request, base_cursor=1, audit_event=audit_event)
        # Deleting the stored declaration row fails closed on replay and finish_round.
        with self.operator.transaction():
            self.operator.execute('ALTER TABLE model_ledger.rounds DROP CONSTRAINT model_ledg_rounds_decl_fk')
            self.operator.execute('ALTER TABLE model_ledger.round_declarations DISABLE TRIGGER require_delete_phase')
            try:
                self.operator.execute('DELETE FROM model_ledger.round_declarations')
            finally:
                self.operator.execute('ALTER TABLE model_ledger.round_declarations ENABLE TRIGGER require_delete_phase')
        try:
            with self.assertRaisesRegex(ProviderDenied, 'Durable model round bindings unavailable'):
                self.finish(request2, 'completed', {'input_tokens': 1, 'output_tokens': 1}, 2,
                            observation_start=4, observation_end=4)
            with self.assertRaisesRegex(ProviderDenied, 'Durable model declarations unavailable'):
                self.reserve(request, base_cursor=1, audit_event=audit_event)
        finally:
            # Restoring the stored row and constraint lets replay and finish_round succeed.
            with self.operator.transaction():
                self.operator.execute(
                    'INSERT INTO model_ledger.round_declarations(declarations_digest, declarations, store) '
                    'VALUES (%s, %s, %s)',
                    (row['declarations_digest'], row['declarations'], self.ledger_namespace),
                )
                self.operator.execute(
                    'ALTER TABLE model_ledger.rounds ADD CONSTRAINT model_ledg_rounds_decl_fk '
                    'FOREIGN KEY (store, declarations_digest) '
                    'REFERENCES model_ledger.round_declarations (store, declarations_digest) DEFERRABLE INITIALLY DEFERRED'
                )
        self.assertFalse(self.reserve(request, audit_event=audit_event)['accepted'])
        self.finish(request2, 'completed', {'input_tokens': 1, 'output_tokens': 1}, 2,
                    observation_start=4, observation_end=4)
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting model round'):
            self.reserve(request, base_cursor=2, audit_event=audit_event)
        with self.assertRaisesRegex(ProviderDenied, 'Invalid'):
            self.grant['message'] = str(uuid4())
            self.reserve(self.request(1, segment=[
                {'role': 'system', 'content': 'replace host prefix'}]))

    def test_audit_event_cannot_bind_two_rounds_or_turns(self):
        event = str(uuid4())
        self.reserve(self.request(1), audit_event=event)
        self.grant['message'] = str(uuid4())
        with self.assertRaisesRegex(ProviderDenied, 'audit event already bound'):
            self.reserve(self.request(1), audit_event=event)

    def test_provider_outcomes_require_attempt_and_closed_usage(self):
        request = self.request(1)
        self.reserve(request)
        with self.assertRaisesRegex(ProviderDenied, 'provider attempt state'):
            self.finish(request, 'completed')
        with self.assertRaisesRegex(ProviderDenied, 'provider attempt state'):
            self.finish(request, 'denied')
        self.ledger.attempt_round(self.grant, request)
        with self.assertRaisesRegex(ProviderDenied, 'round usage'):
            self.finish(
                request, 'completed',
                {'input_tokens': 1, 'output_tokens': 1, 'cached_tokens': 1}, 2)
        with self.assertRaisesRegex(ProviderDenied, 'round outcome'):
            self.finish(request, 'round_limit')
        self.finish(
            request, 'completed',
            {'input_tokens': 1, 'output_tokens': 1}, 2)


    def test_tool_continuation_requires_durable_declared_call_evidence(self):
        request = self.request(1, tools=[self.declaration()])
        self.reserve(request)
        self.ledger.attempt_round(self.grant, request)
        with self.assertRaisesRegex(ProviderDenied, 'requires observed'):
            self.finish(request, 'tool_results_required')
        with self.assertRaisesRegex(ProviderDenied, 'not declared'):
            self.finish(request, 'tool_results_required',
                        observed_calls=[self.call('file.read')])
        call = self.call()
        self.finish(
            request, 'tool_results_required',
            observed_calls=[call])
        second = self.request(2, segment=[
            {'role': 'tool', 'tool_call_id': call['id'], 'name': call['name'],
             'content': 'ok'}])
        with self.assertRaises(ProviderDenied):
            self.reserve(second, transcript_start=1, outstanding_calls=[])
        self.assertTrue(self.reserve(
            second, transcript_start=1, outstanding_calls=[call])['accepted'])

    def test_guest_input_requires_exact_ordered_persistence_receipts(self):
        segment = [
            {'role': 'user', 'content': 'one'},
            {'role': 'assistant', 'content': 'two'},
        ]
        request = self.request(1, segment=segment)
        available = self.ledger_db.execute(
            'SELECT available FROM budget').fetchone()[0]
        with self.assertRaisesRegex(ProviderDenied, 'content receipts'):
            self.reserve(request, input_receipts=[])
        receipts = [self.receipt(index, 1, 'guest-declared',
                    self.segment_record(record))
                    for index, record in enumerate(segment)]
        receipts[1] = {**receipts[1], 'record_digest': '0' * 64}
        with self.assertRaisesRegex(ProviderDenied, 'exact trusted'):
            self.reserve(request, input_receipts=receipts)
        self.assertEqual(self.ledger_db.execute(
            'SELECT available FROM budget').fetchone()[0], available)
        self.assertEqual(self.ledger_db.execute(
            'SELECT COUNT(*) FROM rounds').fetchone()[0], 0)
        accepted = self.reserve(request)
        self.assertTrue(accepted['accepted'])
        row = self.ledger_db.execute(
            '''SELECT transcript_start,transcript_end,input_receipts FROM rounds''').fetchone()
        self.assertEqual(tuple(row[:2]), (0, 2))
        stored = json.loads(row['input_receipts'])
        self.assertEqual([receipt['sequence'] for receipt in stored], [0, 1])
        self.assertEqual(stored, [self.receipt(index, 1, 'guest-declared',
            self.segment_record(record)) for index, record in enumerate(segment)])

    def test_observation_receipts_survive_restart_and_fix_next_start(self):
        first = self.request(1, tools=[self.declaration()])
        self.reserve(first)
        self.ledger.attempt_round(self.grant, first)
        call = self.call(arguments={'command': 'pwd'})
        invalid = self.receipt(0, 1, 'host-observed', call)
        invalid['record_digest'] = '0' * 64
        with self.assertRaisesRegex(ProviderDenied, 'trusted content receipt'):
            self.finish(first, 'tool_results_required', observed_calls=[call],
                        content_receipts=[invalid])
        self.assertEqual(self.ledger_db.execute(
            'SELECT state,observation_end FROM rounds').fetchone()['state'],
                         'attempted')
        self.finish(first, 'tool_results_required', observed_calls=[call])
        row = self.ledger_db.execute(
            '''SELECT observation_start,observation_end,observation_receipts,
                      receipt_digests FROM rounds''').fetchone()
        self.assertEqual(tuple(row[:2]), (0, 1))
        self.assertEqual(json.loads(row['observation_receipts'])[0]['sequence'], 0)
        self.assertEqual(len(json.loads(row['receipt_digests'])), 1)
        self.close_ledger()
        self.ledger = self.open_ledger()
        second = self.request(2, segment=[
            {'role': 'tool', 'tool_call_id': call['id'], 'name': call['name'],
             'content': 'ok'}])
        with self.assertRaisesRegex(ProviderDenied, 'continuation evidence'):
            self.reserve(second, transcript_start=0, outstanding_calls=[call])
        self.assertTrue(self.reserve(
            second, transcript_start=1, outstanding_calls=[call])['accepted'])


@skipUnless(POSTGRESQL, 'Requires verified-TLS PostgreSQL.')
class ModelLedgerV1FinishTests(CurrentLedgerSchema, ModelLedgerPostgreSQLFixture, TestCase):
    """Low bugs from the main code review."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.root.chmod(0o700)
        self.tenant = str(uuid4())
        self.ledger = self.model_ledger(tenant=self.tenant, budget=1000)
        self.addCleanup(self.ledger.close)
        self.ledger_db = LedgerTables(self.operator)
        self.grant = {key: str(uuid4())
                      for key in ('run', 'bot_version', 'conversation', 'message')}
        self.grant.update(owner={'tenant': self.tenant, 'subject': str(uuid4()),
                                 'workspace': str(uuid4())},
                          generation=1, statement_version=1, session_digest='a' * 64,
                          session_epoch=1, permission_revision=0, consumers={},
                          expires_at=1030, run_deadline=1120)

    def available(self):
        return self.ledger_db.execute('SELECT available FROM budget').fetchone()[0]

    def test_v1_finish_refuses_a_charge_above_the_reservation(self):
        self.ledger.reserve(self.grant, str(uuid4()), 'profile', {'x': 1}, 100, uuid4())
        self.ledger.attempt(self.grant)
        with self.assertRaisesRegex(ProviderDenied, 'Invalid model usage charge'):
            self.ledger.finish(self.grant, 'completed', charged=101)
        self.assertEqual(self.available(), 900)
        self.ledger.finish(self.grant, 'completed', charged=100)
        self.assertEqual(self.available(), 900)
