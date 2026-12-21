"""Host RPC diagnostics distinguish transport phases without retaining content."""
import json
import threading
from types import SimpleNamespace
from unittest import TestCase, mock

from scripts.published_model_worker import broker_diagnostics, delegated_diagnostics, measured_host_call
from workspaces.denials import diagnostic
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
        child = SimpleNamespace(
            tool_routing_reasons=['alias-resolved'], argument_refusals=[{'tool': 'terminal'}],
            follow_through_corrections=[{'round': 2, 'kind': 'stopped_early'}], follow_through_count=1,
            ending_checks=[{'round': 2, 'verdict': 'not_finished'}],
            provider_retries=[{'round': 2, 'status': 503}],
            trajectory_facts={'tool_calls': 2, 'tool_errors': 1, 'tool_errors_unrecovered': 1,
                              'repeated_tool_calls': 1},
            correction_limit_reached=2, correction_limit_final_round=3,
            hidden_context={2: {'round': 2, 'cleared': 1, 'condensed': 2, 'window_dropped': 0}},
            repeat_stop={'round': 3, 'rounds': 3},
            round_timings=[{'round': 2, 'provider_seconds': 1.2, 'review_seconds': 0.0,
                            'alignment_seconds': 0.0, 'host_seconds': 0.1}],
            reply_observations=[{'round': 2, 'provider_text_bytes': 12, 'decoded_text_bytes': 12,
                                 'broker_text_bytes': 12, 'finish_reason': 'stop'}],
            last_failure={'code': 'provider_rate_limit', 'stage': 'stream'},
            last_review_failure={'type': 'TimeoutError', 'frames': []},
            last_diagnostic=diagnostic('provider-rate-limit'),
        )
        parent = SimpleNamespace(
            tool_routing_reasons=[], argument_refusals=[], follow_through_corrections=[],
            follow_through_count=0, ending_checks=[], provider_retries=[],
            trajectory_facts={'tool_calls': 1, 'tool_errors': 0, 'tool_errors_unrecovered': 0,
                              'repeated_tool_calls': 0},
            hidden_context={}, repeat_stop=None,
            _delegations={
                ('call-b', 1): {'refused': True, 'refusal_reason': 'blocked-tool'},
                ('call-a', 0): {'broker': child, 'refused': False},
            },
        )
        self.assertEqual(broker_diagnostics(parent)['trajectory_facts']['tool_calls'], 1)
        rolled = delegated_diagnostics(parent)
        self.assertEqual(len(rolled), 2)
        self.assertEqual((rolled[0]['delegation'], rolled[0]['task'], rolled[0]['refused']), (0, 0, False))
        self.assertEqual(rolled[0]['round_timings'], child.round_timings)
        self.assertEqual(rolled[0]['provider_retries'], child.provider_retries)
        self.assertEqual(rolled[0]['ending_checks'], child.ending_checks)
        self.assertEqual(rolled[0]['trajectory_facts'], child.trajectory_facts)
        self.assertEqual((rolled[0]['tool_results_cleared'], rolled[0]['context_window_dropped']), (3, 0))
        self.assertEqual(rolled[0]['diagnostic']['code'], 'provider-rate-limit')
        self.assertEqual(rolled[1], {'delegation': 1, 'task': 1, 'refused': True, 'refusal_reason': 'blocked-tool'})
        self.assertEqual(delegated_diagnostics(SimpleNamespace(_delegations={})), [])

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
        child = SimpleNamespace(
            tool_routing_reasons=[], argument_refusals=[], follow_through_corrections=[],
            follow_through_count=0, ending_checks=[], provider_retries=[],
            trajectory_facts={}, hidden_context={}, repeat_stop=None,
            round_timings=[], reply_observations=[],
            last_failure=None, last_review_failure=None, last_diagnostic={'code': 'PRIVATE'},
        )
        rolled = delegated_diagnostics(SimpleNamespace(_delegations={
            ('PRIVATE-call-id', 0): {'broker': child, 'refused': True, 'refusal_reason': 'PRIVATE'},
        }))
        self.assertNotIn('PRIVATE', json.dumps(rolled))
        self.assertNotIn('refusal_reason', rolled[0])
        self.assertEqual(rolled[0]['diagnostic'], diagnostic('turn-failed'))
