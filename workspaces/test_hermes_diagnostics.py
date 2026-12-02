"""Guest diagnostic evidence remains bounded and cannot carry payload strings."""
from contextlib import redirect_stdout
import io
import json
from types import SimpleNamespace
from unittest import TestCase, mock

from guest.hermes import worker
from guest.hermes.console_launcher import STAGES


class HermesDiagnosticsTests(TestCase):
    def run_turn(self):
        bridge = SimpleNamespace(turn={'driver': 'host', 'text': 'PRIVATE PROMPT'})
        output = io.StringIO()
        with mock.patch.object(worker, 'TurnBridge', return_value=bridge), \
                mock.patch('guest.hermes.tool_runner.ToolRunner') as runner, redirect_stdout(output):
            worker.serve_connection(mock.Mock(), mock.Mock())
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertLessEqual(len(rows), 14)
        self.assertTrue(all(set(row) <= {'event', 'schema', 'stage', 'status', 'error_class', 'trust', 'reason', 'elapsed_ms'} for row in rows))
        return rows, runner

    def test_success_reports_stages_without_prompt_response_or_credentials(self):
        rows, runner = self.run_turn()
        self.assertEqual({row['stage'] for row in rows}, STAGES)
        self.assertTrue(all(row['status'] in ('started', 'completed') for row in rows))
        runner.return_value.serve.assert_called_once()


class HermesConsoleSinkTests(TestCase):


    def test_proxy_rejects_raw_extra_duplicate_oversized_and_arbitrary_fields(self):
        from guest.hermes.console_launcher import Records, validate_line
        valid = {'event': 'hermes-guest-stage', 'schema': 1, 'trust': 'guest-declared',
                 'stage': 'tool-runner', 'status': 'started'}
        encoded = json.dumps(valid).encode()
        for raw in (b'PRIVATE', b'x' * 10000,
                    json.dumps({**valid, 'prompt': 'PRIVATE'}).encode(),
                    json.dumps({**valid, 'stage': 'PRIVATE'}).encode(),
                    json.dumps({**valid, 'schema': True}).encode(),
                    b'{"event":"PRIVATE",' + encoded[1:],
                    json.dumps({**valid, 'status': 'failed', 'error_class': 'PRIVATE'}).encode(),
                    json.dumps({**valid, 'reason': 'unexpected-local-conversation-history'}).encode(),
                    json.dumps({**valid, 'status': 'failed', 'error_class': 'HostProtocolError',
                                'reason': 'PRIVATE text'}).encode(),
                    json.dumps({**valid, 'status': 'failed', 'error_class': 'HostProtocolError',
                                'reason': 'a' * 300}).encode()[:250]):
            self.assertIsNone(validate_line(raw))
        # A failed stage may carry the fired rule as a bounded slug.
        failed = {**valid, 'status': 'failed', 'error_class': 'HostProtocolError',
                  'reason': 'every-observed-tool-call-requires-one-local-result'}
        self.assertEqual(json.loads(validate_line(json.dumps(failed).encode())), failed)
        parser = Records()
        self.assertEqual(list(parser.feed(b'x' * 10000)), [])
        self.assertLessEqual(len(parser.buffer), 256)
        accepted = list(parser.feed(b'\n' + encoded[:20]))
        accepted += list(parser.feed(encoded[20:] + b'\n'))
        self.assertEqual(accepted, [validate_line(encoded)])
