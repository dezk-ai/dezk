"""Diagnostics cross host hops without changing authority or retaining payloads."""
import json
import os
from pathlib import Path
import socketserver
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase, mock

from .service_rpc import Handler, rpc
from .denials import (DiagnosticDenied, RecoverableProviderTimeout, diagnostic, from_exception, public, relabeled)
from .firecracker import FreshnessUnavailable, ProviderDenied


class DenialTests(TestCase):
    def test_a_relabeled_denial_keeps_its_reason_class_and_retry_bit_not_its_text(self):
        # Iteration 181 (2026-09-23): a wrapper dropped a freshness lapse's reason.
        lapse = FreshnessUnavailable('PRIVATE service text')
        lapse.diagnostic, lapse.retryable = diagnostic('freshness-unavailable'), True
        wrapped = relabeled('Trusted model policy admission is unavailable.', lapse)
        self.assertIsInstance(wrapped, FreshnessUnavailable)
        self.assertIs(wrapped.retryable, True)
        self.assertEqual(from_exception(wrapped), diagnostic('freshness-unavailable'))
        self.assertNotIn('PRIVATE', str(wrapped))
        final = ProviderDenied('PRIVATE')
        final.diagnostic = diagnostic('tool-not-admitted')
        self.assertEqual(from_exception(relabeled('Wrapped.', final)), diagnostic('tool-not-admitted'))
        plain = relabeled('Wrapped.', ValueError('PRIVATE'))
        self.assertEqual(type(plain), ProviderDenied)
        self.assertEqual(from_exception(plain), diagnostic('operation-denied'))
        self.assertFalse(hasattr(plain, 'retryable'))


    def test_preflight_network_failures_do_not_claim_key_refusal(self):
        import aiohttp
        from .denials import model_preflight_denied
        from .model_broker import ModelNotAttempted
        cases = ((aiohttp.ClientSSLError(None, OSError('PRIVATE TLS')), 'model-connection-security'),
                 (aiohttp.ClientConnectionError('PRIVATE network'), 'model-connection-failed'),
                 (TimeoutError('PRIVATE timeout'), 'provider-unreachable'),
                 (ValueError('PRIVATE metadata'), 'provider-response-invalid'),
                 (ProviderDenied('PRIVATE binding'), 'model-unavailable'),
                 (DiagnosticDenied('service-unavailable'), 'service-unavailable'))
        for cause, code in cases:
            with self.subTest(code=code):
                error = model_preflight_denied(cause)
                self.assertIsInstance(error, ModelNotAttempted)
                self.assertEqual(from_exception(error), diagnostic(code))
                self.assertNotIn('PRIVATE', str(error))

    def test_real_rpc_preserves_closed_diagnostic_and_existing_retry_flag(self):
        for error, code, retry in (
            (DiagnosticDenied('provider-response-invalid'), 'provider-response-invalid', False),
            *[(DiagnosticDenied('budget-exhausted', cap=cap), 'budget-exhausted', False)
              for cap in ('member', 'company-monthly', 'both')],
            (DiagnosticDenied('model-context-limit'), 'model-context-limit', False),
            (DiagnosticDenied('model-context-size-limit'), 'model-context-size-limit', False),
            (DiagnosticDenied('computer-start-timeout'), 'computer-start-timeout', False),
            (DiagnosticDenied('computer-recovery-required'), 'computer-recovery-required', False),
            (FreshnessUnavailable('PRIVATE'), 'freshness-unavailable', True),
            (ProviderDenied('PRIVATE'), 'operation-denied', False),
        ):
            with self.subTest(code=code), TemporaryDirectory() as directory:
                path = Path(directory) / 'service.sock'
                with socketserver.UnixStreamServer(str(path), Handler) as server:
                    server.core = mock.Mock()
                    server.core.handle.side_effect = error
                    worker = Thread(target=server.handle_request)
                    worker.start()
                    try:
                        with self.assertRaises(ProviderDenied) as caught:
                            rpc(path, {'action': 'check'}, expected_uid=os.getuid())
                        self.assertEqual(from_exception(caught.exception),
                                         diagnostic(code, cap=getattr(error, 'diagnostic', {}).get('cap')))
                        self.assertEqual(caught.exception.retryable, retry)
                        self.assertNotIn('PRIVATE', str(caught.exception))
                        shown = public(from_exception(caught.exception))['message']
                        self.assertNotIn('workspace', shown.lower())
                    finally:
                        worker.join(timeout=5)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(server.core.handle.call_count, 1)

    def test_failed_worker_report_carries_only_closed_metadata(self):
        from scripts.fixture_helpers import model_worker_result
        for stdout, expected in (
            (json.dumps({'diagnostic': diagnostic('model-context-limit'),
                         'failure_detail': 'PRIVATE'}), 'model-context-limit'),
            (json.dumps({'diagnostic': diagnostic('provider-response-invalid'),
                         'failure_detail': 'PRIVATE'}), 'provider-response-invalid'),
            (json.dumps({'diagnostic': {'code': 'PRIVATE', 'stage': 'PRIVATE'}}), 'turn-failed'),
            # docs/editions.md (R9-S): a further field that no extension names is not a closed diagnostic.
            (json.dumps({'diagnostic': {**diagnostic('model-context-limit'), 'further': 'PRIVATE'}}), 'turn-failed'),
            ('PRIVATE not JSON', 'worker-failed'),
            ('[]', 'worker-failed'),
        ):
            with self.subTest(expected=expected), self.assertRaises(DiagnosticDenied) as caught:
                model_worker_result(stdout, 1)
            self.assertEqual(from_exception(caught.exception)['code'], expected)
            self.assertNotIn('PRIVATE', str(caught.exception))
        # ADR 0316 amendment of 2026-12-28: a turn that waits for its model provider gives the provider's reset time or
        # None, only with the code of a refusal that passes. Any other shape is a failure, not a wait.
        for code, wait, kept in (('provider-rate-limit', {'until': 1300.5}, {'until': 1300.5}),
                                 ('model-service-error', {'until': None}, {'until': None}),
                                 ('provider-unreachable', {'until': None}, {'until': None}),
                                 ('provider-billing', {'until': None}, None), ('provider-rate-limit', None, None),
                                 ('provider-rate-limit', {'until': 'PRIVATE'}, None), ('provider-rate-limit', {'until': True}, None),
                                 ('provider-rate-limit', {'until': 2.0**41}, None), ('provider-rate-limit', {}, None),
                                 ('provider-rate-limit', {'until': 5, 'further': 1}, None)):
            with self.subTest(code=code, wait=wait), self.assertRaises(DiagnosticDenied) as caught:
                model_worker_result(json.dumps({
                    'diagnostic': diagnostic(code), 'provider_wait': wait, 'outcome': 'unknown', 'host_gate_idle': True,
                    'failure_stage': 'model-rounds', 'stream_settled': True, 'audit_stopped': True,
                    'broker_failure': {'type': 'ProviderTransportTimeout'}}), 1)
            self.assertEqual(getattr(caught.exception, 'provider_wait', None), kept)
        # The host log names where the worker stopped, from closed fields only.
        report = {'diagnostic': diagnostic('operation-denied'), 'failure': 'ProviderDenied',
                  'failure_stage': 'model-rounds', 'failure_detail': 'PRIVATE',
                  'failure_frames': [{'file': 'model_broker.py', 'function': 'respond_v2', 'line': 4396},
                                     {'file': 'anthropic_model.py', 'function': '_messages', 'line': 520}]}
        # The line goes with the refusal; the dispatch loop logs it unless a Stop ended the worker.
        def line():
            with self.assertRaises(DiagnosticDenied) as caught:
                model_worker_result(json.dumps(report), 1)
            return caught.exception.worker_failure
        self.assertEqual(line(), ('Model worker failed: code=operation-denied '
                                         'stage=model-rounds failure=ProviderDenied at=anthropic_model.py:_messages:520 < model_broker.py:respond_v2:4396 '
                                         'rule=- wanted=-'))
        # A completion rule and the reads it wanted are named; free text is not.
        report['broker_failure'] = {'code': 'missing_connector_read', 'stage': 'follow_through',
                                    'kind': 'missing_connector_read', 'missing': ['drive.search', 'PRIVATE text']}
        self.assertTrue(line().endswith(' rule=missing_connector_read wanted=drive.search'))
        # The broker's first error is named when a later check raised the reported one.
        report['broker_failure'] = {'type': 'ProviderDenied', 'frames': [
            {'function': 'respond_v2', 'line': 6200}, {'function': '_execute_host_tool', 'line': 3329},
            {'function': 'execute', 'line': 1840}]}
        self.assertTrue(line().endswith(
            ' cause=ProviderDenied cause_at=execute:1840 < _execute_host_tool:3329 < respond_v2:6200'))
        report['broker_failure'].update(rpc_service='content.sock', rpc_action='agent.round')
        self.assertTrue(line().endswith(' refused_by=content.sock:agent.round'))
        report['broker_failure'].update(rpc_service='PRIVATE text!', rpc_action='x')
        self.assertNotIn('PRIVATE', line())
        # A broken provider stream adds the transport's closed facts; free text is dropped.
        report['broker_failure']['stream_break'] = {
            'error': 'ClientPayloadError<TransferEncodingError', 'reused': True, 'idle_seconds': 312.4,
            'bytes': 48213, 'stream_seconds': 114.2, 'model': 'claude-opus-5-5', 'round': 7}
        self.assertTrue(line().endswith(' stream=ClientPayloadError<TransferEncodingError reused=1 idle_s=312.4 '
                                        'bytes=48213 stream_s=114.2 model=claude-opus-5-5 round=7'))
        report['broker_failure']['stream_break'].update(model='PRIVATE text', bytes='PRIVATE')
        self.assertTrue(line().endswith(' bytes=- stream_s=114.2 model=- round=7'))
        report['broker_failure']['stream_break']['error'] = 'PRIVATE text'
        self.assertNotIn(' stream=', line())
        # Closed provider refusal fields appear in the failure line; untrusted values are dropped.
        report['broker_failure'].update(provider_http_status=400, provider_error_category='invalid-request-other',
                                        provider_error_param='messages', provider_stream_reason='http-status')
        self.assertTrue(line().endswith(' http=400 category=invalid-request-other param=messages reason=http-status'))
        report['broker_failure'].update(provider_http_status='400', provider_error_category='PRIVATE text',
                                        provider_error_param='attacker_field', provider_stream_reason='PRIVATE!')
        self.assertNotIn(' http=', line())
        self.assertNotIn(' category=', line())
        self.assertNotIn(' param=', line())
        self.assertNotIn(' reason=', line())
        self.assertNotIn('PRIVATE', line())
        report.update(failure='PRIVATE text', failure_stage='PRIVATE', failure_frames=[{'file': '../PRIVATE'}],
                      broker_failure={'kind': 'PRIVATE text', 'missing': 'PRIVATE'})
        self.assertNotIn('PRIVATE', line())
        with self.assertRaises(DiagnosticDenied) as caught:
            model_worker_result(json.dumps({'completed': False}), 0)
        self.assertEqual(from_exception(caught.exception)['code'], 'outcome-unconfirmed')
        result = {'completed': True, 'host_gate_idle': True, 'usage': {'tokens': 3}}
        self.assertEqual(model_worker_result(json.dumps(result), 0), result)

    def test_only_settled_terminal_provider_timeout_can_preserve_guest(self):
        from scripts.fixture_helpers import model_worker_result
        report = {'diagnostic': diagnostic('provider-unreachable'), 'outcome': 'failed',
                  'failure_stage': 'model-rounds', 'host_gate_idle': True,
                  'stream_settled': True, 'audit_stopped': True,
                  'broker_failure': {'type': 'ProviderTransportTimeout'}, 'completed': False}
        with self.assertRaises(RecoverableProviderTimeout):
            model_worker_result(json.dumps(report), 1)
        preflight = {**report, 'outcome': 'denied',
                     'broker_failure': {'type': 'ModelNotAttempted'}}
        with self.assertRaises(RecoverableProviderTimeout):
            model_worker_result(json.dumps(preflight), 1)
        for changed in ({'outcome': 'unknown', 'stream_settled': False},
                        {'host_gate_idle': False}, {'audit_stopped': False},
                        {'broker_failure': {'type': 'ProviderDenied'}},
                        {'failure_stage': 'startup'},
                        {'diagnostic': diagnostic('worker-failed')}):
            with self.subTest(changed=changed), self.assertRaises(DiagnosticDenied) as caught:
                model_worker_result(json.dumps({**report, **changed}), 1)
            self.assertNotIsInstance(caught.exception, RecoverableProviderTimeout)

    def test_a_denial_before_the_first_round_names_the_lane_that_refused(self):
        """A turn refused during assembly reached the reader as "a host service
        refused the operation", with the reason only in the worker's stderr
        (the oversized host tool table, iteration 182, 2026-09-23)."""
        from .denials import PRE_ROUND_STAGES, staged
        generic = diagnostic('operation-denied')
        self.assertEqual(staged(generic, 'published-session'), diagnostic('turn-not-assembled'))
        self.assertEqual(staged(generic, 'startup'), diagnostic('worker-unavailable'))
        # Every stage before the first round names one, and each is a closed code.
        for stage, code in PRE_ROUND_STAGES.items():
            with self.subTest(stage=stage):
                self.assertEqual(staged(generic, stage)['code'], code)
                self.assertNotEqual(code, 'operation-denied')
        # A raise site that named its own reason keeps it, and a stage at or
        # after the first round is left alone.
        self.assertEqual(staged(diagnostic('freshness-unavailable'), 'published-session'),
                         diagnostic('freshness-unavailable'))
        self.assertEqual(staged(generic, 'model-rounds'), generic)
        self.assertEqual(staged(generic, 'completed'), generic)
        # The reader is told something they can act on, not a code alone.
        self.assertIn('nothing ran', public(diagnostic('turn-not-assembled'))['message'])

    def test_lost_reply_is_uncertain_without_a_retry_instruction(self):
        for phase, expected in (('connect', 'service-unavailable'),
                                ('send', 'outcome-unconfirmed'),
                                ('receive', 'outcome-unconfirmed'),
                                ('decode', 'invalid-service-response')):
            error = ProviderDenied('PRIVATE')
            error.rpc_phase = phase
            self.assertEqual(from_exception(error), diagnostic(expected))
            self.assertNotIn('retry', from_exception(error))
