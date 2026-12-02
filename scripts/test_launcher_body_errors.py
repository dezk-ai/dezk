"""Launcher setup refusals must not replace errors from the caller's body.

Private fakes replace root checks, database connections and allocation subprocesses.
No descriptor, service, database, guest or provider is opened by these tests.
"""
from contextlib import ExitStack, contextmanager
import hashlib
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from scripts import host_model_gate_launcher as host
from scripts import model_ledger_launcher as ledger
from scripts import reviewer_database_launcher as reviewer
from workspaces.model_allocation_reuse_contract import RetainedModelLaunchCandidate
from workspaces.denials import RecoverableProviderTimeout
from workspaces.firecracker import ProviderDenied


class FakeBackend:
    def __init__(self, events):
        self.events = events

    def close(self):
        self.events.append('backend.close')


class FakeFactory:
    def __init__(self, events, setup_error=None, cleanup_error=None):
        self.events, self.setup_error, self.cleanup_error = events, setup_error, cleanup_error
        self.profile = SimpleNamespace(schema_version=2)

    def records_type(self):
        from workspaces.service_schema_current import CurrentReviewerRecords
        return CurrentReviewerRecords

    def open_backend(self):
        self.events.append('backend.open')
        if self.setup_error is not None:
            raise self.setup_error
        return FakeBackend(self.events)

    def close(self):
        self.events.append('factory.close')
        if self.cleanup_error is not None:
            raise self.cleanup_error


class LauncherBodyErrorTests(TestCase):
    kinds = ('host', 'ledger', 'reviewer')

    @contextmanager
    def prepared(self, kind, *, setup_error=None, descriptor_error=None, factory_error=None, ledger_retained=True):
        events = []
        factory = FakeFactory(events, setup_error, factory_error)
        profile = b'synthetic profile'
        profile_hash = hashlib.sha256(profile).hexdigest()
        binding = {'synthetic': True}
        module = {'host': host, 'ledger': ledger, 'reviewer': reviewer}[kind]
        with ExitStack() as patches:
            patches.enter_context(patch.object(module.os, 'geteuid', return_value=0))

            def close_descriptor(fd):
                self.assertEqual(fd, 73)
                events.append('descriptor.close')
                if descriptor_error is not None:
                    raise descriptor_error

            patches.enter_context(patch.object(module.os, 'close', side_effect=close_descriptor))
            if kind == 'host':
                patches.enter_context(patch.object(host, 'host_gate_descriptor_for_service', return_value=73))
                patches.enter_context(patch.object(host.os, 'pread', return_value=profile))
                patches.enter_context(patch.object(host, 'HostGateConnectionFactory', return_value=factory))
                patches.enter_context(patch.object(host, 'profile_binding', return_value=binding))
                launcher = host.HostGateLauncher(runtime_profile='/synthetic/profile', profile_sha256=profile_hash,
                    binding=binding, service_uid=1001)
                context = launcher.turn()
                expected = {'profile_fd': 73, 'profile_sha256': profile_hash}
            elif kind == 'ledger':
                # Body/cleanup checks use an explicit retained launch double.
                # Helper setup errors still occur after candidate FD retirement.
                retained = patches.enter_context(patch.object(ledger, 'CheckedRetainedModelAllocation'))
                retained.return_value.checked_candidate.return_value = (
                    RetainedModelLaunchCandidate('a' * 64)
                    if ledger_retained and setup_error is None else None)
                patches.enter_context(patch.object(ledger.subprocess, 'run', side_effect=setup_error,
                    return_value=SimpleNamespace(returncode=0, stdout=b'a' * 64 + b'\n')))
                patches.enter_context(patch.object(ledger, 'model_ledger_descriptor_for_service', return_value=73))
                launcher = ledger.ModelLedgerLauncher(runtime='/synthetic/runtime', python='/synthetic/python',
                    runtime_profile='/synthetic/profile', operator_profile='/synthetic/operator',
                    allocation_root='/synthetic/allocations', service_uid=1001, source_release='b' * 40)
                context = launcher.turn(root=Path('/synthetic/worker'), binding={'run': 'run',
                    'owner': {'tenant': 'tenant', 'subject': 'subject', 'workspace': 'workspace'}})
                expected = {'profile_fd': 73, 'selection_sha256': 'a' * 64}
            else:
                patches.enter_context(patch.object(reviewer.os, 'open', return_value=73))
                patches.enter_context(patch.object(reviewer, 'protect_service_profile'))
                patches.enter_context(patch.object(reviewer, 'ReviewerConnectionFactory', return_value=factory))
                patches.enter_context(patch.object(reviewer, 'service_profile_binding', return_value=binding))
                patches.enter_context(patch.object(reviewer, 'check_service', side_effect=setup_error))
                launcher = reviewer.ReviewerDatabaseLauncher({'runtime_profile': '/synthetic/profile',
                    'profile_sha256': profile_hash, 'binding': binding}, runtime='/synthetic/runtime', python='/synthetic/python')
                context = launcher.process()
                expected = {'profile_fd': 73, 'profile_sha256': profile_hash}
            yield context, expected, events, module.REFUSAL

    def test_success_keeps_capability_and_cleanup_order(self):
        expected_events = {'host': ['backend.open', 'backend.close', 'factory.close', 'body', 'descriptor.close'],
            'ledger': ['body', 'descriptor.close'], 'reviewer': ['body', 'factory.close', 'descriptor.close']}
        for kind in self.kinds:
            with self.subTest(kind=kind), self.prepared(kind) as (context, expected, events, _):
                with context as capability:
                    self.assertEqual(capability, expected)
                    events.append('body')
                self.assertEqual(events, expected_events[kind])

    def test_listed_setup_errors_keep_the_existing_closed_refusal(self):
        for kind in self.kinds:
            errors = [OSError('setup'), ValueError('setup'), TypeError('setup'), KeyError('setup')]
            errors += ([UnicodeError('setup'), subprocess.TimeoutExpired('synthetic', 30)] if kind == 'ledger'
                else [ProviderDenied('setup')])
            for error in errors:
                with self.subTest(kind=kind, error=type(error)), self.prepared(kind, setup_error=error) as (context, _, events, refusal):
                    with self.assertRaises(ProviderDenied) as raised:
                        with context:
                            self.fail('A refused setup must not enter the body.')
                    self.assertEqual(str(raised.exception), refusal)
                    self.assertIsNone(raised.exception.__cause__)
                    self.assertIn('descriptor.close', events)

    def test_unlisted_setup_error_keeps_its_identity(self):
        for kind in self.kinds:
            error = RuntimeError('unlisted setup')
            with self.subTest(kind=kind), self.prepared(kind, setup_error=error) as (context, _, _, _):
                with self.assertRaises(RuntimeError) as raised:
                    with context:
                        self.fail('A failed setup must not enter the body.')
                self.assertIs(raised.exception, error)

    def test_body_error_keeps_exact_identity_and_diagnostic_metadata(self):
        for kind in self.kinds:
            errors = [OSError('body'), ValueError('body'), TypeError('body'), KeyError('body'), ProviderDenied('body'),
                RecoverableProviderTimeout(), subprocess.TimeoutExpired('synthetic', 30), KeyboardInterrupt(), SystemExit(3)]
            for error in errors:
                error.rpc_phase, error.rpc_error_class = 'receive', 'TimeoutError'
                diagnostic = getattr(error, 'diagnostic', None)
                with self.subTest(kind=kind, error=type(error)), self.prepared(kind) as (context, _, events, _):
                    with self.assertRaises(type(error)) as raised:
                        with context:
                            raise error
                    self.assertIs(raised.exception, error)
                    self.assertIs(getattr(raised.exception, 'diagnostic', None), diagnostic)
                    self.assertEqual(raised.exception.rpc_phase, 'receive')
                    self.assertEqual(raised.exception.rpc_error_class, 'TimeoutError')
                    self.assertEqual(events[-1], 'descriptor.close')

    def test_descriptor_cleanup_error_keeps_precedence_over_body_error(self):
        for kind in self.kinds:
            body, cleanup = ValueError('body'), OSError('cleanup')
            with self.subTest(kind=kind), self.prepared(kind, descriptor_error=cleanup) as (context, _, _, _):
                with self.assertRaises(OSError) as raised:
                    with context:
                        raise body
                self.assertIs(raised.exception, cleanup)
                self.assertIs(raised.exception.__context__, body)

    def test_reviewer_factory_cleanup_keeps_order_and_short_circuit(self):
        body, cleanup = ValueError('body'), OSError('factory cleanup')
        with self.prepared('reviewer', factory_error=cleanup) as (context, _, events, _):
            with self.assertRaises(OSError) as raised:
                with context:
                    raise body
            self.assertIs(raised.exception, cleanup)
            self.assertIs(raised.exception.__context__, body)
            self.assertEqual(events, ['factory.close'])

    def test_cleanup_error_keeps_precedence_over_setup_refusal(self):
        setup, cleanup = ValueError('setup'), OSError('factory cleanup')
        for kind in ('host', 'reviewer'):
            with self.subTest(kind=kind), self.prepared(kind, setup_error=setup, factory_error=cleanup) as (context, _, events, refusal):
                with self.assertRaises(OSError) as raised:
                    with context:
                        self.fail('A refused setup must not enter the body.')
                self.assertIs(raised.exception, cleanup)
                self.assertIsInstance(raised.exception.__context__, ProviderDenied)
                self.assertEqual(str(raised.exception.__context__), refusal)
                self.assertNotIn('descriptor.close', events)

    def test_ledger_helper_body_errors_keep_identity_after_preflight(self):
        errors = [OSError('body'), ValueError('body'), TypeError('body'), KeyError('body'),
                  ProviderDenied('body'), RecoverableProviderTimeout(),
                  subprocess.TimeoutExpired('synthetic', 30), KeyboardInterrupt(), SystemExit(3)]
        for error in errors:
            error.rpc_phase, error.rpc_error_class = 'receive', 'TimeoutError'
            diagnostic = getattr(error, 'diagnostic', None)
            with self.subTest(error=type(error)), self.prepared('ledger', ledger_retained=False) as (context, expected, events, _):
                with self.assertRaises(type(error)) as raised:
                    with context as capability:
                        self.assertEqual(capability, expected)
                        self.assertEqual(events, ['descriptor.close'])
                        raise error
                self.assertIs(raised.exception, error)
                self.assertIs(getattr(raised.exception, 'diagnostic', None), diagnostic)
                self.assertEqual(raised.exception.rpc_phase, 'receive')
                self.assertEqual(raised.exception.rpc_error_class, 'TimeoutError')
                self.assertEqual(events, ['descriptor.close', 'descriptor.close'])
