"""Host RPC diagnostics distinguish transport phases without retaining content."""
import json
import threading
from unittest import TestCase, mock

from scripts.published_model_worker import measured_host_call
from workspaces.service_rpc import rpc
from workspaces.firecracker import ProviderDenied


class ModelRPCDiagnosticTests(TestCase):


    def test_success_is_returned_unchanged_and_record_list_stays_bounded(self):
        calls = [{} for _ in range(256)]
        value = {'private-result': 'PRIVATE'}
        with mock.patch('scripts.published_model_worker.rpc', return_value=value) as remote:
            result = measured_host_call({'socket': '/unused', 'uid': 1},
                                        {'action': 'agent.context'}, role='content', calls=calls,
                                        calls_lock=threading.Lock())
        self.assertIs(result, value)
        self.assertEqual(len(calls), 256)
        self.assertEqual(calls[-1]['status'], 'completed')
        self.assertNotIn('PRIVATE', json.dumps(calls))
        self.assertEqual(remote.call_count, 1)
        self.assertIn('response_limit', remote.call_args.kwargs)

    def test_untrusted_metadata_is_not_copied_into_diagnostic(self):
        error = ProviderDenied('PRIVATE')
        error.rpc_phase = error.rpc_error_class = 'PRIVATE'
        calls = []
        with mock.patch('scripts.published_model_worker.rpc', side_effect=error):
            with self.assertRaises(ProviderDenied):
                measured_host_call({'socket': '/unused', 'uid': 1}, {'action': 'PRIVATE'},
                                   role='PRIVATE', calls=calls, calls_lock=threading.Lock())
        self.assertNotIn('PRIVATE', json.dumps(calls))
        self.assertEqual(calls[0]['phase'], 'unknown')
        self.assertEqual(calls[0]['error_class'], 'Exception')
