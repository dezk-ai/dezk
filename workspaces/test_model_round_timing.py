"""Per-round wall-time diagnostics: recorded, closed, and never an input."""
from copy import deepcopy
import json
import math
from unittest import TestCase

from scripts.chat_host import round_timing_line

from .alignment import ActionReviewer, check
from .firecracker import ProviderDenied
from .model_broker import ROUND_STAGE_KEYS, round_timing_checked
from testing.model_broker_v2_fixture import (BatchTransport, ModelBrokerV2Fixture, completed,
                                      text_event)


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class SlowTransport(BatchTransport):
    """A fake provider whose every event costs ``seconds`` of the patched clock."""

    def __init__(self, batches, clock, seconds):
        super().__init__(batches)
        self.clock, self.seconds = clock, seconds

    async def events(self, payload, credential):
        async for event in super().events(payload, credential):
            self.clock.now += self.seconds
            yield event


class RoundTimingTests(ModelBrokerV2Fixture):
    def setUp(self):
        super().setUp()
        self.clock = Clock()

        def slow_shell_pass(statement, *, subject, content, operation, mode):
            self.clock.now += .5
            return {**check(statement, subject=subject, content=content,
                            operation=operation, mode=mode),
                    'decision': 'pass', 'reason': 'Synthetic shell review passed.'}

        self.slow_reviewer = ActionReviewer(
            {'published': True, 'version': 6, 'guidance': 'Protect customers.'},
            checker=slow_shell_pass, mode='required')

    def slow_review(self, grant, context):
        self.clock.now += .25
        return self.review(grant, context)

    def slow_append(self, grant, round_number, sequence, origin, record):
        self.clock.now += .125
        return self.agent_append(grant, round_number, sequence, origin, record)

    def stored(self, round_number):
        value = self.ledger_db.execute(
            'SELECT timings FROM rounds WHERE message=? AND round_number=?',
            (self.grant['message'], round_number)).fetchone()[0]
        return None if value is None else json.loads(value)


    async def test_a_broken_clock_does_not_fail_the_round(self):
        transport = BatchTransport([completed(text_event('Hello.'))])
        values = iter([0.0, 1.0, 2.0])

        def clock():
            # Every reading past the third is not finite.
            return next(values, math.inf)

        with self.assertLogs('workspaces.model_broker', 'WARNING'):
            reply = await self.broker(transport, monotonic=clock).respond_v2(
                'trusted', self.request(), deliver=self.deliver)
        self.assertEqual(reply['outcome'], 'completed')
        self.assertIsNone(self.stored(1))


class RoundTimingValueTests(TestCase):
    def valid(self, **changes):
        return {'provider_seconds': 1.23456, 'review_seconds': 0, 'alignment_seconds': .0004,
                'host_seconds': 2, **changes}

    def test_values_are_rounded_closed_and_bounded(self):
        self.assertEqual(round_timing_checked(self.valid()), {
            'provider_seconds': 1.235, 'review_seconds': 0.0, 'alignment_seconds': 0.0,
            'host_seconds': 2.0})
        self.assertEqual(round_timing_checked(self.valid(host_seconds=1e12))['host_seconds'], 86400.0)
        staged = self.valid(**dict.fromkeys(ROUND_STAGE_KEYS, .5))
        self.assertEqual(round_timing_checked(staged)['stage_finish'], .5)
        # A row from before the warm-up stage reads back, and a row may carry the wait before its round.
        legacy = {key: value for key, value in staged.items() if key != 'stage_warmup'}
        self.assertNotIn('stage_warmup', round_timing_checked(legacy))
        self.assertEqual(round_timing_checked({**staged, 'tools_before_seconds': 3.25})['tools_before_seconds'], 3.25)
        # ADR 0316: a job's round may have its cost, in whole millionths of a US dollar.
        self.assertEqual(round_timing_checked(self.valid(cost_micros=11, side_cost_micros=0))['cost_micros'], 11)
        for bad in (self.valid(cost_micros=1.5), self.valid(side_cost_micros=-1), self.valid(host_seconds=-1), self.valid(host_seconds=math.nan),
                    self.valid(host_seconds=math.inf), self.valid(host_seconds=True),
                    self.valid(host_seconds='1'), self.valid(prompt=1.0),
                    {key: value for key, value in self.valid().items() if key != 'host_seconds'},
                    {key: value for key, value in staged.items() if key != 'stage_finish'},
                    None):
            with self.assertRaises(ProviderDenied):
                round_timing_checked(bad)

    def test_journal_line_names_rounds_and_seconds_only(self):
        line = round_timing_line({'round_timings': [
            {'round': 1, 'provider_seconds': 3.0, 'review_seconds': .5,
             'alignment_seconds': .25, 'host_seconds': .125},
            {'round': 2, 'provider_seconds': 1.0, 'review_seconds': 0.0,
             'alignment_seconds': 0.0, 'host_seconds': 0.0}]})
        self.assertTrue(line.endswith(
            ' Model turn rounds: r1 provider=3.00s review=0.50s alignment=0.25s host=0.12s; '
            'r2 provider=1.00s review=0.00s alignment=0.00s host=0.00s'), line)

    def test_journal_line_is_absent_without_readable_timings(self):
        valid = {'round': 1, 'provider_seconds': 1.0, 'review_seconds': 0.0,
                 'alignment_seconds': 0.0, 'host_seconds': 0.0}
        for result in ({}, {'round_timings': []}, {'round_timings': None}, None,
                       {'round_timings': [{**valid, 'prompt': 'secret'}]},
                       {'round_timings': [{**valid, 'round': '1'}]},
                       {'round_timings': [{**valid, 'host_seconds': -1}]}):
            self.assertIsNone(round_timing_line(deepcopy(result)))
