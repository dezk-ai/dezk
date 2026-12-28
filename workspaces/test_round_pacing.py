"""Unit tests for median round duration pacing in ModelBroker._paced()."""
from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from testing.model_broker_v2_fixture import BatchTransport, ModelBrokerV2Fixture, completed, tool_event

from .model_broker import ROUND_TIMING_KEYS, WRAPUP_NOTICE, ModelBroker
from .model_protocol import DEFAULT_ROUNDS


def _make_timing(seconds):
    return {key: (seconds if key == 'host_seconds' else 0.0) for key in ROUND_TIMING_KEYS}


def _stub_broker(timings, *, now=1000.0):
    bound = {}
    broker = object.__new__(ModelBroker)
    broker.profile = SimpleNamespace(presentation=None)
    broker.wall = lambda: now
    broker.attempt_continues = lambda: False
    broker.pacing_timings = lambda _grant: timings
    broker.ledger = SimpleNamespace(
        turn_pacing=lambda _g: (bound.get('wrapup'), bound.get('final')),
        bind_pacing=lambda _g, rn, wrapup=False, final=False, limit=None: (
            bound.__setitem__('wrapup', rn) if wrapup else None,
            bound.__setitem__('final', rn) if final else None,
            (bound.get('wrapup'), bound.get('final')),
        )[-1],
    )
    return broker


class MedianRoundPacingUnitTests(TestCase):
    def test_paced_uses_median_once_three_rounds_recorded(self):
        # Round 1 is a 60s outlier; rounds 2 and 3 take 2s each.
        # Median is 2s -> projected = 1.5*2 + 10 = 13s (not 1.5*60 + 10 = 100s).
        grant = {'run_deadline': 1040}  # 40s left: > 2*13s (26s), << 2*100s (200s)
        timings = {1: _make_timing(60.0), 2: _make_timing(2.0), 3: _make_timing(2.0)}
        broker = _stub_broker(timings)
        wrapup, time_final = broker._pace_turn(grant, 4, DEFAULT_ROUNDS)
        self.assertEqual((wrapup, time_final), ('', False))
        self.assertNotIn(WRAPUP_NOTICE.format(limit='time limit'), wrapup)

        # With fewer than 3 recorded rounds, max still applies as before.
        broker_two = _stub_broker({1: timings[1], 2: timings[2]})
        wrapup_two, time_final_two = broker_two._pace_turn(grant, 3, DEFAULT_ROUNDS)
        self.assertEqual((wrapup_two, time_final_two), ('', True))

    def test_paced_median_with_four_rounds_averages_middle_two(self):
        # Sorted durations: [2, 4, 10, 100] -> median = 7s -> projected = 1.5*7 + 10 = 20.5s.
        # With 50s remaining: >= 2*20.5s (41s) -> no wrapup or final.
        # With 30s remaining: < 2*20.5s (41s), >= 1*20.5s -> wrapup notice.
        timings = {1: _make_timing(100.0), 2: _make_timing(2.0), 3: _make_timing(10.0), 4: _make_timing(4.0)}
        broker_ok = _stub_broker(timings, now=1000.0)
        self.assertEqual(broker_ok._pace_turn({'run_deadline': 1050}, 5, DEFAULT_ROUNDS), ('', False))
        broker_wrap = _stub_broker(timings, now=1000.0)
        wrapup, final = broker_wrap._pace_turn({'run_deadline': 1030}, 5, DEFAULT_ROUNDS)
        self.assertFalse(final)
        self.assertEqual(wrapup, WRAPUP_NOTICE.format(limit='time limit'))


class MedianRoundPacingIntegrationTests(ModelBrokerV2Fixture):
    async def test_paced_uses_median_once_three_rounds_recorded(self):
        clock = {'now': 1000.0}
        self.grant['run_deadline'] = 1040
        self.grant['expires_at'] = 1039
        self.policy_expires_at = self.policy_reevaluate_at = 1039.0
        _, tools = self.host_tools(name='connector.mail.read')
        transport = BatchTransport([
            completed(tool_event(str(uuid4()), 'connector.mail.read', {'message_id': f'm{n}'}))
            for n in range(4)
        ])
        broker = self.broker(transport, host_tools=tools, wall=lambda: clock['now'])
        bound = {}
        broker.ledger = type('FakePacingLedger', (), {
            'turn_pacing': lambda _self, _g: (bound.get('wrapup'), bound.get('final')),
            'bind_pacing': lambda _self, _g, rn, wrapup=False, final=False, limit=None: (
                bound.__setitem__('wrapup', rn) if wrapup else None,
                bound.__setitem__('final', rn) if final else None,
                (bound.get('wrapup'), bound.get('final')),
            )[-1],
        })()
        timings = {1: _make_timing(60.0), 2: _make_timing(2.0), 3: _make_timing(2.0)}
        broker.pacing_timings = lambda _grant: timings
        wrapup, time_final = broker._pace_turn(self.grant, 4, DEFAULT_ROUNDS)
        self.assertEqual((wrapup, time_final), ('', False))
        self.assertNotIn(WRAPUP_NOTICE.format(limit='time limit'), wrapup)
        bound.clear()
        broker.pacing_timings = lambda _grant: {1: timings[1], 2: timings[2]}
        wrapup_two, time_final_two = broker._pace_turn(self.grant, 3, DEFAULT_ROUNDS)
        self.assertEqual((wrapup_two, time_final_two), ('', True))
