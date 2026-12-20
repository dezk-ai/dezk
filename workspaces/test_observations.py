"""Guest observations, collection gaps, and the action table of ADR 0036.

The ledger runs on the model ledger PostgreSQL records only (ADR 0198).
"""
import json
from unittest import TestCase, skipUnless
from uuid import uuid4

from django.conf import settings
from django.test import SimpleTestCase

from .firecracker import ProviderDenied
from .model_protocol import (MAX_OBSERVATIONS, MAX_OBSERVATION_BYTES,
                             validate_guest_observation_report, validate_observation_batch)
from .service_schema_current import CurrentWorkerObservationRecords
from .test_model_worker_postgresql import WorkerStateFixture

POSTGRESQL = settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'


class ObservationFixture(WorkerStateFixture):
    def open_ledger(self):
        self.now = [1_789_000_000.0]
        self.run = str(uuid4())
        self.owner = {k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')}
        self.capacity = 64
        self.store = self.worker_namespace(self.owner, self.run, self.capacity)
        self.ledger = self.reopen_observations()


@skipUnless(POSTGRESQL, 'Requires isolated PostgreSQL.')
class ObservationLedgerTests(ObservationFixture, SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.open_ledger()
        self.generation = 4
        self.ledger.admit(self.generation, self.run, readiness_budget=30.0)

    def batch(self, sequence, round_number=1, **overrides):
        value = {"operation": "model.observation", "schema": 2, "generation": self.generation,
                 "run": self.run, "round": round_number, "sequence": sequence,
                 "sensor_started_at": 1_789_000_000.0,
                 "observations": [{"kind": "process", "at": 1_789_000_001.0, "detail": "python3 started"}]}
        value.update(overrides)
        return value

    def kinds(self, state=None):
        return [(g["kind"], g["state"]) for g in self.ledger.gaps(self.generation, state=state)]

    def test_a_bound_batch_is_recorded_as_a_guest_observation_with_no_gap(self):
        self.assertEqual(self.ledger.next_sequence(self.generation), 1)
        self.assertEqual(self.ledger.record(self.generation, self.run, self.batch(1)), 1)
        self.assertEqual(self.ledger.next_sequence(self.generation), 2)
        recorded = self.ledger.observations(self.generation)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0]["class"], "guest-observation")
        self.assertEqual(recorded[0]["observations"][0]["detail"], "python3 started")
        self.assertFalse(recorded[0]["late"])
        self.assertEqual(self.kinds(), [])
        # An identical batch is idempotent; a conflicting one at the same sequence is not.
        self.assertEqual(self.ledger.record(self.generation, self.run, self.batch(1)), 1)
        with self.assertRaises(ProviderDenied):
            self.ledger.record(self.generation, self.run, self.batch(1, round_number=2))
        self.assertEqual(self.kinds(), [("rejected", "open")])

    def test_a_skipped_sequence_records_the_missing_range(self):
        self.ledger.record(self.generation, self.run, self.batch(1))
        self.ledger.record(self.generation, self.run, self.batch(5))
        gaps = self.ledger.gaps(self.generation)
        self.assertEqual([(g["kind"], g["detail"]) for g in gaps], [("missing", {"from": 2, "to": 4})])
        self.assertEqual(gaps[0]["class"], "trusted-service-evidence")
        with self.assertRaisesRegex(ProviderDenied, "Stale observation sequence"):
            self.ledger.record(self.generation, self.run, self.batch(3))
        self.assertEqual(self.kinds(), [("missing", "open"), ("rejected", "open")])

    def test_a_silent_round_records_a_gap_that_a_later_batch_closes(self):
        self.ledger.record(self.generation, self.run, self.batch(1, round_number=1))
        self.assertIsNone(self.ledger.round_complete(self.generation, 1))
        self.assertIsNotNone(self.ledger.round_complete(self.generation, 2))
        self.assertEqual(self.kinds(), [("silent", "open")])
        self.assertEqual(self.ledger.gaps(self.generation)[0]["detail"], {"round": 2})
        self.ledger.record(self.generation, self.run, self.batch(2, round_number=2))
        self.assertEqual(self.kinds(), [("silent", "closed")])
        self.assertEqual(self.ledger.open_gaps(self.generation), [])

    def test_no_gap_while_the_sensor_still_has_its_readiness_budget(self):
        self.assertIsNone(self.ledger.round_complete(self.generation, 1))
        self.assertIsNone(self.ledger.readiness_check(self.generation))
        self.assertEqual(self.kinds(), [])
        self.now[0] += 31
        self.assertIsNotNone(self.ledger.readiness_check(self.generation))
        self.assertEqual(self.kinds(), [("absent", "open")])
        self.assertEqual(self.ledger.gaps(self.generation)[0]["detail"], {"readiness_budget": 30.0})
        # The same condition does not accumulate duplicate records.
        self.ledger.readiness_check(self.generation)
        self.assertEqual(len(self.ledger.gaps(self.generation)), 1)

    def test_a_rejected_batch_records_a_reason_class_and_never_the_payload(self):
        secret = 'token ya29.super-secret'
        for batch in (self.batch(1, observations=[dict(kind='nope', at=1., detail=secret)]),
                      self.batch(1, run=str(uuid4())), dict(operation='model.observation', secret=secret)):
            with self.assertRaises(ProviderDenied):
                self.ledger.record(self.generation, self.run, batch)
        self.assertEqual([g['detail'] for g in self.ledger.gaps(self.generation)],
                         [dict(reason='malformed'), dict(reason='binding')])
        for table, column in (('observation_batches', 'observations'), ('observation_gaps', 'detail')):
            rows = self.operator.execute(f'SELECT {column} FROM model_ledger.{table} WHERE store=%s',
                                         (self.store,)).fetchall()
            self.assertNotIn(secret, json.dumps(rows))
        with self.assertRaises(ProviderDenied):
            self.ledger.record(self.generation, str(uuid4()), self.batch(1))

    def test_a_batch_after_the_fence_is_linked_as_late_and_never_merged(self):
        self.ledger.record(self.generation, self.run, self.batch(1))
        self.ledger.stop(self.generation, final_sequence=1)
        self.assertEqual(self.kinds(), [])
        self.ledger.record(self.generation, self.run, self.batch(2, round_number=2))
        late = [row for row in self.ledger.observations(self.generation) if row["late"]]
        self.assertEqual([row["sequence"] for row in late], [2])
        self.assertEqual(self.kinds(), [("channel", "closed")])
        self.assertEqual(self.ledger.open_gaps(self.generation), [])

    def test_stop_records_what_never_arrived(self):
        self.ledger.stop(self.generation)
        self.assertEqual(self.kinds(), [("absent", "open")])
        other = 5
        self.ledger.admit(other, self.run)
        self.ledger.record(other, self.run, {**self.batch(1), "generation": other})
        self.ledger.stop(other, final_sequence=4, channel_lost=True, fence_outcome="confirmed")
        gaps = self.ledger.gaps(other)
        self.assertEqual([(g["kind"], g["detail"]) for g in gaps],
                         [("missing", {"from": 2, "to": 4}), ("channel", {"fence_outcome": "confirmed"})])
        third = 6
        self.ledger.admit(third, self.run)
        self.ledger.record(third, self.run, {**self.batch(1), "generation": third})
        self.ledger.stop(third)
        self.assertEqual([g["kind"] for g in self.ledger.gaps(third)], ["stopped"])
        self.assertEqual(self.ledger.gaps(third)[0]["detail"], {"last_sequence": 1})

    def test_the_action_table_withholds_only_the_classes_that_depend_on_knowing_what_ran(self):
        for operation in ("model-turn", "guest-tool", "host-read", "external-write",
                          "cascading-write", "promotion"):
            self.assertTrue(self.ledger.permits(self.generation, operation), operation)
        self.now[0] += 31
        self.ledger.readiness_check(self.generation)
        for operation in ("model-turn", "guest-tool", "host-read"):
            self.assertTrue(self.ledger.permits(self.generation, operation), operation)
            self.ledger.require(self.generation, operation)
        for operation in ("external-write", "cascading-write", "promotion"):
            self.assertFalse(self.ledger.permits(self.generation, operation), operation)
            with self.assertRaisesRegex(ProviderDenied, "withholds this operation"):
                self.ledger.require(self.generation, operation)
        with self.assertRaises(ProviderDenied):
            self.ledger.permits(self.generation, "unknown-class")

    def test_a_reviewer_can_accept_a_gap_explicitly_and_that_unblocks_writes(self):
        self.now[0] += 31
        gap = self.ledger.readiness_check(self.generation)
        self.assertFalse(self.ledger.permits(self.generation, "external-write"))
        self.assertTrue(self.ledger.accept(self.generation, gap, "security-reviewer"))
        self.assertFalse(self.ledger.accept(self.generation, gap, "security-reviewer"))
        self.assertTrue(self.ledger.permits(self.generation, "external-write"))
        self.assertEqual(self.kinds(), [("absent", "accepted")])
        self.assertEqual(self.ledger.gaps(self.generation)[0]["reviewer"], "security-reviewer")
        for reviewer in ("", 5, "x" * 400):
            with self.assertRaises(ProviderDenied):
                self.ledger.accept(self.generation, gap, reviewer)
        with self.assertRaises(ProviderDenied):
            self.ledger.accept(self.generation, 9999, "security-reviewer")

    def test_generations_are_separate_and_unknown_ones_are_refused(self):
        self.ledger.admit(7, self.run)
        self.now[0] += 31
        self.ledger.readiness_check(self.generation)
        self.assertFalse(self.ledger.permits(self.generation, "promotion"))
        self.assertTrue(self.ledger.permits(7, "promotion"))
        with self.assertRaisesRegex(ProviderDenied, "Unknown observation generation"):
            self.ledger.record(99, self.run, self.batch(1))
        with self.assertRaisesRegex(ProviderDenied, "Conflicting observation generation"):
            self.ledger.admit(self.generation, str(uuid4()))
        for bad in (0, "4", None):
            with self.assertRaises(ProviderDenied):
                self.ledger.gaps(bad)

    def test_the_ledger_is_durable_across_reopen(self):
        self.ledger.record(self.generation, self.run, self.batch(1))
        self.ledger.record(self.generation, self.run, self.batch(4))
        self.ledger.close()
        again = self.reopen_observations()
        self.assertEqual([g['kind'] for g in again.gaps(self.generation)], ['missing'])
        self.assertEqual(len(again.observations(self.generation)), 2)
        self.assertFalse(again.permits(self.generation, 'external-write'))

    def test_gap_ids_and_scope_are_retained_without_a_sequence_or_quota_reset(self):
        self.now[0] += 31
        first = self.ledger.readiness_check(self.generation)
        self.assertEqual(self.reopen_observations().readiness_check(self.generation), first)
        second = self.ledger.sensor_stopped(self.generation)
        self.assertGreater(second, first)
        self.assertEqual(self.operator.execute(
            'SELECT next_gap_id FROM model_ledger.worker_configuration WHERE store=%s', (self.store,)).fetchone(),
            (second,))
        with self.assertRaises(ProviderDenied):
            self.worker_records(CurrentWorkerObservationRecords, owner=self.owner | dict(subject=str(uuid4())))
        with self.assertRaises(ProviderDenied):
            self.worker_records(CurrentWorkerObservationRecords, run=str(uuid4()))
        with self.assertRaises(ProviderDenied):
            self.ledger.admit(9, str(uuid4()))
        # ADR 0316: a later attempt of this namespace's turn admits its generation under its own run.
        from .dispatch_queue import attempt_run
        with self.assertRaises(ProviderDenied):
            self.ledger.admit(9, attempt_run(str(uuid4()), 2))
        self.assertEqual(self.ledger.admit(9, attempt_run(self.run, 2)), 9)


@skipUnless(POSTGRESQL, 'Requires isolated PostgreSQL.')
class SensorNotExpectedTests(ObservationFixture, SimpleTestCase):
    """A deployment whose guest image has no sensor must not be all gap.

    ADR 0036 assumes a sensor reports. Until one exists, a generation admitted with
    `sensor_expected=False` records no absence and no silence, so the ledger can be
    turned on before the sensor without withholding every external write.
    """

    def setUp(self):
        super().setUp()
        self.open_ledger()
        self.ledger.admit(3, self.run, sensor_expected=False)

    def test_silence_absence_and_stop_record_nothing_when_no_sensor_is_expected(self):
        self.assertFalse(self.ledger.sensor_expected(3))
        self.now[0] += 3600
        self.assertIsNone(self.ledger.readiness_check(3))
        self.assertIsNone(self.ledger.round_complete(3, 1))
        self.assertEqual(self.ledger.stop(3), [])
        self.assertEqual(self.ledger.gaps(3), [])
        for operation in ('model-turn', 'external-write', 'cascading-write', 'promotion'):
            self.assertTrue(self.ledger.permits(3, operation), operation)

    def test_an_explicit_channel_loss_is_still_recorded(self):
        recorded = self.ledger.stop(3, channel_lost=True, fence_outcome='confirmed')
        self.assertEqual(len(recorded), 1)
        self.assertEqual([(gap['kind'], gap['detail']) for gap in self.ledger.gaps(3)],
                         [('channel', {'fence_outcome': 'confirmed'})])
        self.assertFalse(self.ledger.permits(3, 'external-write'))

    def test_a_generation_that_does_expect_a_sensor_still_records_its_absence(self):
        self.ledger.admit(4, self.run, sensor_expected=True)
        self.now[0] += 3600
        self.assertIsNotNone(self.ledger.readiness_check(4))
        self.assertEqual([gap['kind'] for gap in self.ledger.gaps(4)], ['absent'])
        self.assertFalse(self.ledger.permits(4, 'promotion'))
        self.assertTrue(self.ledger.permits(3, 'promotion'))

    def test_the_expectation_is_part_of_the_generation_and_cannot_be_changed(self):
        self.assertEqual(self.ledger.admit(3, self.run, sensor_expected=False), 3)
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting observation generation'):
            self.ledger.admit(3, self.run, sensor_expected=True)
        with self.assertRaises(ProviderDenied):
            self.ledger.admit(5, self.run, sensor_expected='no')

    def test_a_batch_still_records_when_one_arrives_unexpectedly(self):
        batch = {'operation': 'model.observation', 'schema': 2, 'generation': 3, 'run': self.run,
                 'round': 1, 'sequence': 1, 'sensor_started_at': 1.0,
                 'observations': [{'kind': 'process', 'at': 2.0, 'detail': 'ran'}]}
        self.assertEqual(self.ledger.record(3, self.run, batch), 1)
        self.assertEqual(len(self.ledger.observations(3)), 1)
        self.assertEqual(self.ledger.gaps(3), [])


class ObservationBatchValidatorTests(TestCase):
    def base(self, **overrides):
        value = {"operation": "model.observation", "schema": 2, "generation": 1, "run": str(uuid4()),
                 "round": 1, "sequence": 1, "sensor_started_at": 1.0,
                 "observations": [{"kind": "file", "at": 2.0, "detail": "wrote /run/workspace/x"}]}
        value.update(overrides)
        return value

    def test_a_bounded_batch_is_accepted_and_returned_closed(self):
        value = validate_observation_batch(self.base())
        self.assertEqual(set(value), {"operation", "schema", "generation", "run", "round", "sequence",
                                      "sensor_started_at", "observations"})
        self.assertEqual(value["observations"][0]["kind"], "file")
        full = self.base(observations=[{"kind": "process", "at": 1.0, "detail": "x"}
                                       for _ in range(MAX_OBSERVATIONS)])
        self.assertEqual(len(validate_observation_batch(full)["observations"]), MAX_OBSERVATIONS)

    def test_the_guest_wire_report_is_identity_free(self):
        report = {key: value for key, value in self.base().items()
                  if key not in {"generation", "run"}}
        self.assertEqual(validate_guest_observation_report(report), report)
        with self.assertRaisesRegex(ProviderDenied, "Invalid guest observation report"):
            validate_guest_observation_report({**report, "generation": 1})

    def test_unbounded_unknown_or_misshaped_batches_are_refused(self):
        for change in ({"observations": [{"kind": "process", "at": 1.0, "detail": "x"}
                                         for _ in range(MAX_OBSERVATIONS + 1)]},
                       {"observations": [{"kind": "process", "at": 1.0,
                                          "detail": "x" * (MAX_OBSERVATION_BYTES + 1)}]},
                       {"observations": [{"kind": "shell", "at": 1.0, "detail": "x"}]},
                       {"observations": [{"kind": "process", "at": -1.0, "detail": "x"}]},
                       {"observations": [{"kind": "process", "at": 1.0}]},
                       {"observations": "many"}, {"round": 0}, {"round": 101}, {"sequence": 0},
                       {"generation": 0}, {"run": "not-a-uuid"}, {"schema": 1},
                       {"operation": "model.event"}, {"sensor_started_at": True},
                       {"sensor_started_at": -1}):
            with self.subTest(change=list(change)[0]), self.assertRaises(ProviderDenied):
                validate_observation_batch(self.base(**change))
        for value in ({}, [], "batch", {**self.base(), "extra": 1}):
            with self.assertRaises(ProviderDenied):
                validate_observation_batch(value)
