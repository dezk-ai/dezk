"""Executable tests for deterministic broker policy application evidence."""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from .desktop_authority import canonical_bytes
from .firecracker import ProviderDenied
from .policy_decision import (PolicyDecisionStore, compile_policy_input,
                              compile_terminal_outcome, evaluate_policy,
                              obligation_binding_digest)
from .policy_fixture_records import fixture_policy_store


class PolicyDecisionTests(TestCase):
    def setUp(self):
        self.owner = {name: str(uuid4())
                      for name in ('tenant', 'subject', 'workspace')}
        self.request = str(uuid4())
        self.values = {
            'owner': self.owner, 'generation': 4, 'run': str(uuid4()),
            'dispatch': str(uuid4()), 'request': self.request,
            'operation_class': 'connector',
            'operation': 'mail.send',
            'arguments': {'to': 'person@example.test', 'body': 'Hello'},
            'destination': 'mail.example.test', 'audience': ['person@example.test'],
            'ceiling': ['connector:send'], 'required_capability': 'connector:send',
            'restriction_revision': 7, 'current_restriction_revision': 7,
            'policy_revisions': {'company': 11, 'team': 5},
            'current_policy_revisions': {'company': 11, 'team': 5},
            'policy_effect': 'allow', 'evaluated_at': 1000.0,
            'reevaluate_at': 1010.0, 'expires_at': 1020.0,
        }

    def compiled(self, **changes):
        return compile_policy_input(**{**self.values, **changes})

    def test_same_exact_input_produces_byte_equal_allow_and_digest(self):
        first = self.compiled()
        second = self.compiled()
        self.assertEqual(first, second)
        self.assertEqual(evaluate_policy(first), evaluate_policy(second))
        self.assertEqual(evaluate_policy(first)['decision'], 'allow')
        self.assertEqual(set(evaluate_policy(first)), {'schema', 'decision', 'reason_codes', 'obligations',
                                                       'policy_input_digest', 'expires_at', 'reevaluate_at',
                                                       'result_digest'})


    def test_stale_missing_unknown_and_conflicting_inputs_deny(self):
        stale = (
            {'current_restriction_revision': 8},
            {'current_policy_revisions': {'company': 12, 'team': 5}},
            {'required_capability': 'connector:admin'},
            {'policy_effect': 'deny'},
            {'evaluated_at': 1010.0},
            {'evaluated_at': 1020.0},
        )
        for change in stale:
            with self.subTest(change=change):
                self.assertEqual(evaluate_policy(self.compiled(**change))['decision'], 'deny')
        valid = self.compiled()
        malformed = (
            {key: value for key, value in valid.items() if key != 'owner'},
            {**valid, 'unknown': True},
            {**valid, 'ceiling_digest': '0' * 64},
            None,
        )
        for value in malformed:
            with self.subTest(value=value):
                decision = evaluate_policy(value)
                self.assertEqual(decision['decision'], 'deny')
                self.assertEqual(decision['reason_codes'], ['invalid-input'])

    def test_exact_obligation_receipt_allows_but_cannot_override_denial(self):
        base = self.compiled(obligations=['alignment-review'])
        receipt = {
            'obligation': 'alignment-review',
            'binding_digest': obligation_binding_digest(base, 'alignment-review'),
            'source': 'alignment-reviewer', 'source_digest': 'a' * 64,
            'valid_from': 990.0, 'expires_at': 1015.0,
        }
        allowed = self.compiled(
            obligations=['alignment-review'], obligation_receipts=[receipt])
        self.assertEqual(evaluate_policy(allowed)['decision'], 'allow')
        changed = deepcopy(receipt)
        changed['binding_digest'] = 'b' * 64
        unsatisfied = self.compiled(
            obligations=['alignment-review'], obligation_receipts=[changed])
        self.assertEqual(evaluate_policy(unsatisfied)['decision'], 'deny')
        with self.assertRaises(ProviderDenied):
            self.compiled(
                obligations=['alignment-review'], obligation_receipts=[receipt, receipt])
        denied = self.compiled(
            obligations=['alignment-review'], obligation_receipts=[receipt],
            policy_effect='deny')
        decision = evaluate_policy(denied)
        self.assertEqual(decision['decision'], 'deny')
        self.assertIn('policy-deny', decision['reason_codes'])


class PolicyDecisionStoreTests(TestCase):
    def setUp(self):
        self.store = fixture_policy_store(capacity=2)
        self.addCleanup(self.store.close)
        owner = {name: str(uuid4())
                 for name in ('tenant', 'subject', 'workspace')}
        self.request = str(uuid4())
        self.value = compile_policy_input(
            owner=owner, generation=2, run=str(uuid4()), dispatch=str(uuid4()),
            request=self.request,
            operation_class='tool', operation='records.read', arguments={'id': 'one'},
            destination=None, audience=None, ceiling=['records:read'],
            required_capability='records:read', restriction_revision=3,
            current_restriction_revision=3, policy_revisions={'company': 4},
            current_policy_revisions={'company': 4}, policy_effect='allow',
            evaluated_at=100.0, reevaluate_at=110.0, expires_at=120.0)

    def reopen(self, capacity=2):
        # The same rows, as a restarted process opens its store.
        result = PolicyDecisionStore.from_records(self.store.records.reopen(), capacity=capacity)
        self.addCleanup(result.close)
        return result

    def stored(self, request):
        return self.store.records.rows[request]

    @staticmethod
    def terminal(state='confirmed', *, result=None, evidence=None):
        if result is None and state in {'confirmed', 'failed'}:
            result = {'provider_status': 200}
        if evidence is None:
            evidence = {'audit_event': str(uuid4())}
        return compile_terminal_outcome(
            state=state, result=result, evidence=evidence)

    def test_reserve_record_finish_are_exact_and_idempotent(self):
        reserved = self.store.reserve(self.request, self.value)
        self.assertEqual(reserved['state'], 'reserved')
        self.assertEqual(self.store.reserve(self.request, self.value), reserved)
        decision = evaluate_policy(self.value)
        # A decision and a finish answer from the row they read and the fields they wrote, without a
        # read after the write, and the answer is the stored record.
        with patch.object(self.store.records, 'policy_row', wraps=self.store.records.policy_row) as reads:
            recorded = self.store.decide(self.request, self.value)
            self.assertEqual(recorded, self.store.inspect(self.request))
            self.assertEqual(self.store.decide(self.request, self.value), recorded)
            outcome = self.terminal()
            finished = self.store.finish(self.request, self.value, outcome)
            self.assertEqual(finished, self.store.inspect(self.request))
        self.assertEqual(reads.call_count, 5)  # one read in each write and one in each inspect
        self.assertEqual(recorded['state'], 'decided')
        self.assertEqual(recorded['decision'], decision)
        self.assertEqual(finished['outcome'], outcome)
        self.assertEqual(self.store.finish(self.request, self.value, outcome), finished)
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting'):
            self.store.finish(
                self.request, self.value,
                {**outcome, 'evidence_digest': '0' * 64})

    def test_compact_execution_identity_and_distinct_lineage_reopen(self):
        same = {**self.value, 'dispatch': self.value['run']}
        self.store.decide(self.request, same)
        second_request = str(uuid4())
        distinct = {**self.value, 'request': second_request}
        self.store.decide(second_request, distinct)
        for value in (same, distinct):
            stored = json.loads(self.stored(value['request'])['policy_input'])
            self.assertEqual(stored['schema'], 2)
            self.assertNotIn('dispatch', stored)
            self.assertEqual(stored['run'], value['run'])
            if value['dispatch'] == value['run']:
                self.assertNotIn('lineage', stored)
            else:
                self.assertEqual(stored['lineage'], value['dispatch'])
        self.store.close()
        self.store = self.reopen()
        for value in (same, distinct):
            self.assertEqual(self.store.policy_input(value['request']), value)
            self.assertEqual(self.store.find_policy_input(value['request']), value)
            self.assertEqual(self.store.decide(value['request'], value)['decision'], evaluate_policy(value))
            outcome = self.terminal()
            self.assertEqual(self.store.finish(value['request'], value, outcome)['outcome'], outcome)

    def test_old_pending_and_finished_inputs_replay_without_rewriting_evidence(self):
        values = [self.value, {**self.value, 'request': str(uuid4()), 'dispatch': self.value['run']}]
        outcome = self.terminal()
        for index, value in enumerate(values):
            self.store.reserve(value['request'], value)
            if index:
                self.store.decide(value['request'], value)
                self.store.finish(value['request'], value, outcome)
            # Exact pre-change storage representation; table schema is unchanged.
            self.stored(value['request'])['policy_input'] = canonical_bytes(value).decode('ascii')
        before = sorted(map(dict, self.store.records.rows.values()), key=lambda row: row['request'])
        self.store.close()
        self.store = self.reopen()
        for value in values:
            self.assertEqual(self.store.policy_input(value['request']), value)
            self.assertEqual(self.store.find_policy_input(value['request']), value)
            self.store.reserve(value['request'], value)
        after = sorted(map(dict, self.store.records.rows.values()), key=lambda row: row['request'])
        self.assertEqual(after, before)
        self.store.decide(values[0]['request'], values[0])
        for value in values:
            self.assertEqual(self.store.finish(value['request'], value, outcome)['outcome'], outcome)

    def test_compact_retries_reject_changed_attribution(self):
        value = {**self.value, 'dispatch': self.value['run']}
        self.store.decide(self.request, value)
        changes = [
            {'owner': {**value['owner'], 'tenant': str(uuid4())}},
            {'owner': {**value['owner'], 'subject': str(uuid4())}},
            {'generation': value['generation'] + 1},
            {'run': str(uuid4())}, {'dispatch': str(uuid4())},
            {'request': str(uuid4())},
            {'evaluated_at': int(value['evaluated_at'])},
        ]
        for change in changes:
            changed = {**value, **change}
            with self.subTest(change=change):
                with self.assertRaises(ProviderDenied):
                    self.store.reserve(self.request, changed)
                with self.assertRaises(ProviderDenied):
                    self.store.finish(self.request, changed, self.terminal())
        self.assertEqual(self.store.policy_input(self.request), value)
        self.assertEqual(self.store.inspect(self.request)['state'], 'decided')

    def test_corrupt_storage_never_returns_reconstructed_authority(self):
        value = {**self.value, 'dispatch': self.value['run']}
        self.store.decide(self.request, value)
        original = json.loads(self.stored(self.request)['policy_input'])
        corrupt = [
            {**original, 'schema': 3},
            {**original, 'dispatch': original['run']},
            {**original, 'lineage': original['run']},
            {**original, 'lineage': str(uuid4())},
            {**original, 'generation': 99},
            {**original, 'request': str(uuid4())},
            [],
        ]
        for stored in corrupt:
            with self.subTest(stored=stored):
                self.stored(self.request)['policy_input'] = json.dumps(stored)
                for read in (self.store.policy_input, self.store.find_policy_input):
                    with self.assertRaises(ProviderDenied):
                        read(self.request)
                with self.assertRaises(ProviderDenied):
                    self.store.reserve(self.request, value)
                with self.assertRaises(ProviderDenied):
                    self.store.finish(self.request, value, self.terminal())

    def test_crash_after_reservation_reopens_and_records_same_decision(self):
        reserved = self.store.reserve(self.request, self.value)
        self.store.close()
        self.store = self.reopen()
        self.assertEqual(self.store.reserve(self.request, self.value), reserved)
        recorded = self.store.decide(self.request, self.value)
        self.assertEqual(recorded['state'], 'decided')

    def test_tamper_replay_and_denial_cannot_record_effect(self):
        self.store.reserve(self.request, self.value)
        changed = {**self.value, 'operation': 'records.delete'}
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting'):
            self.store.reserve(self.request, changed)
        decision = evaluate_policy(self.value)
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting'):
            self.store.record(
                self.request, self.value,
                {**decision, 'result_digest': '0' * 64})
        denied_request = str(uuid4())
        denied_value = compile_policy_input(**{
            **{key: value for key, value in self.value.items()
               if key not in {'schema', 'arguments_digest', 'destination_digest',
                              'audience_digest', 'ceiling_digest',
                              'obligation_receipts'}},
            'arguments': {'id': 'one'}, 'destination': None, 'audience': None,
            'policy_effect': 'deny', 'request': denied_request,
        })
        denied = evaluate_policy(denied_value)
        self.store.decide(denied_request, denied_value)
        with self.assertRaisesRegex(ProviderDenied, 'cannot record an effect'):
            self.store.finish(
                denied_request, denied_value, self.terminal('confirmed'))
        denied_outcome = self.terminal('denied')
        self.assertEqual(
            self.store.finish(denied_request, denied_value, denied_outcome)['outcome'],
            denied_outcome)

    def test_capacity_is_reserved_before_decision_and_bound_across_reopen(self):
        second_request = str(uuid4())
        second = {**self.value, 'request': second_request}
        self.store.decide(self.request, self.value)
        self.store.reserve(second_request, second)
        third_request = str(uuid4())
        with self.assertRaisesRegex(ProviderDenied, 'capacity unavailable'):
            self.store.reserve(
                third_request, {**self.value, 'request': third_request})
        self.store.close()
        with self.assertRaisesRegex(ProviderDenied, 'configuration changed'):
            self.reopen(capacity=3)
        self.store = self.reopen()
        self.assertEqual(
            self.store.reserve(second_request, second)['state'], 'reserved')

    def test_terminal_compiler_binds_result_and_evidence(self):
        first = self.terminal(
            result={'provider_status': 200}, evidence={'audit_event': 'one'})
        changed_result = self.terminal(
            result={'provider_status': 201}, evidence={'audit_event': 'one'})
        changed_evidence = self.terminal(
            result={'provider_status': 200}, evidence={'audit_event': 'two'})
        self.assertNotEqual(first['result_digest'], changed_result['result_digest'])
        self.assertNotEqual(first['evidence_digest'], changed_evidence['evidence_digest'])
        self.assertIsNone(self.terminal('unknown')['result_digest'])
        with self.assertRaises(ProviderDenied):
            compile_terminal_outcome(
                state='unknown', result={'unexpected': True}, evidence={})

    def test_unknown_terminal_can_resolve_without_changing_decision(self):
        self.store.decide(self.request, self.value)
        unknown = self.terminal('unknown', evidence={'attempt': 1})
        self.store.finish(self.request, self.value, unknown)
        confirmed = self.terminal(
            'confirmed', result=None, evidence={'attempt': 1, 'lookup': 1})
        # An update that changed no row, as when a purge took the row, refuses instead of answering.
        with patch.object(self.store.records, 'policy_outcome', return_value=0), \
                self.assertRaisesRegex(ProviderDenied, 'unavailable'):
            self.store.finish(self.request, self.value, confirmed)
        resolved = self.store.finish(self.request, self.value, confirmed)
        self.assertEqual(resolved['outcome'], confirmed)
        self.assertEqual(resolved, self.store.inspect(self.request))
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting'):
            self.store.finish(
                self.request, self.value,
                self.terminal('failed', result={'error': 'late'}))
