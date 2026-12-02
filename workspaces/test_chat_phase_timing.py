"""Diagnostic failures must not become admission decisions."""
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from .chat_phase_timing import PhaseTimeline


class PhaseTimingTests(TestCase):

    def test_no_request_values_or_unknown_stages_and_bounded_storage(self):
        timeline = PhaseTimeline(wall=lambda: 100, monotonic=lambda: 10)
        timeline.mark('secret prompt text')
        self.assertEqual(timeline.rows, [])
        for _ in range(150):
            timeline.mark('gate_acquired')
        self.assertEqual(len(timeline.rows), 128)
        self.assertTrue(all(set(row) == {'stage', 'at', 'monotonic'} for row in timeline.rows))
        self.assertNotIn('secret', json.dumps(timeline.rows))

    def test_invalid_or_failed_clock_is_absent_evidence(self):
        for value in (True, 'private text', -1, math.nan, math.inf):
            timeline = PhaseTimeline(wall=lambda: value)
            timeline.mark('dispatched')
            self.assertEqual(timeline.rows, [])
        timeline = PhaseTimeline(wall=lambda: 1 / 0)
        timeline.mark('dispatched')
        self.assertEqual(timeline.rows, [])

    def test_failed_persistence_does_not_raise_or_log_payload(self):
        timeline = PhaseTimeline()
        timeline.mark('dispatched')
        with patch('workspaces.chat_phase_timing.durable_json',
                   side_effect=OSError('private request text')), \
                self.assertLogs('workspaces.chat_phase_timing', 'WARNING') as captured:
            timeline.persist(Path('/tmp') / 'not-written-chat-phase.json')
        self.assertEqual(captured.output, [
            'WARNING:workspaces.chat_phase_timing:Chat phase timing not recorded: OSError'])
