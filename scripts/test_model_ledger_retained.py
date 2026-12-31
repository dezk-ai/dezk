"""Explicit launch doubles; native profile and database proof is separate."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from scripts import model_ledger_launcher as launcher
from workspaces.firecracker import ProviderDenied
from workspaces.model_allocation_reuse_contract import RetainedModelLaunchCandidate


class RetainedModelLauncherTests(TestCase):
    def setUp(self):
        self.instance = launcher.ModelLedgerLauncher(runtime='/synthetic/runtime', python='/synthetic/python',
            runtime_profile='/synthetic/runtime-profile', operator_profile='/synthetic/operator-profile',
            allocation_root='/synthetic/allocation', service_uid=101, service_gid=202,
            supplementary_groups=(303,), source_release='a' * 40)
        self.binding = dict(run=str(uuid4()), owner={k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')})
        self.fds = []
        self.addCleanup(self.close_remaining)

    def descriptor(self, *args, **kwargs):
        fd = os.open('/dev/null', os.O_RDONLY | os.O_CLOEXEC)
        self.fds.append(fd)
        return fd

    def sweep_edition(self):
        """Note: the edition of the sweep in the first test. These tests sweep as the open edition in either tree,
        which holds no namespace; a test that reruns them gives its own tree and the holds of its sweep."""
        from testing.edition_test_support import as_open_edition
        return as_open_edition()

    def swept(self):
        """Note: what the sweep does with a namespace of the tree of :meth:`sweep_edition`."""
        return 'swept'

    def close_remaining(self):
        for fd in self.fds:
            try:
                os.close(fd)
            except OSError:
                pass

    def test_same_run_candidate_skips_helper_and_delivers_borrowed_fd(self):
        # With a hold journal the launcher sweeps on its own clock, not only when a turn ends.
        import threading
        swept = threading.Event()
        with patch('workspaces.run_namespace_cleanup.SWEEP_INTERVAL_SECONDS', 0.01), \
                patch.object(launcher.ModelLedgerLauncher, 'maintain', lambda instance, now=None: swept.set()):
            launcher.ModelLedgerLauncher(runtime='/synthetic/runtime', python='/synthetic/python',
                runtime_profile='/synthetic/runtime-profile', operator_profile='/synthetic/operator-profile',
                allocation_root='/synthetic/allocation', service_uid=101, service_gid=202,
                supplementary_groups=(303,), source_release='a' * 40, hold_root='/synthetic/holds')
            self.assertTrue(swept.wait(5))
        # The tree decides the holds of a sweep, not DEZK_EDITION (:meth:`sweep_edition`).
        seen = []

        def sweep(root, factory, policy, now):
            try:
                with policy.maintenance(SimpleNamespace(tenant='tenant-a')):
                    seen.append('swept')
            except ProviderDenied:
                seen.append('held')
            return ()
        with self.sweep_edition(), \
                patch.object(launcher, 'model_ledger_descriptor_for_service', side_effect=self.descriptor), \
                patch('workspaces.model_ledger_database.ModelLedgerConnectionFactory'), \
                patch('workspaces.run_namespace_cleanup.sweep', sweep):
            self.instance._sweeping = True
            self.instance._sweep(0)
        self.assertEqual(seen, [self.swept()])
        # The browser sweep reads the hold again on each page, not the answer the ledger sweep cached;
        # here the hold is placed after the ledger sweep read the tenant.
        answers, pages = iter((False, True)), []

        def browser_sweep(instance, capability, policy, now):
            try:
                with policy.maintenance(SimpleNamespace(tenant='tenant-a')):
                    pages.append('swept')
            except ProviderDenied:
                pages.append('held')
        retention = SimpleNamespace(holds=lambda root, tenant, owner_uid: next(answers))
        self.instance.hold_root, self.instance.browser_database = '/synthetic/holds', object()
        with patch('workspaces.extensions.provider', return_value=retention), \
                patch.object(launcher, 'model_ledger_descriptor_for_service', side_effect=self.descriptor), \
                patch('workspaces.model_ledger_database.ModelLedgerConnectionFactory'), \
                patch('workspaces.run_namespace_cleanup.sweep', sweep), \
                patch('workspaces.browser_namespace_cleanup.BrowserNamespaceSweep.run_capability', browser_sweep):
            self.instance._sweeping = True
            self.instance._sweep(0)
        self.assertEqual((seen[1:], pages), (['swept'], ['held']))
        with patch.object(launcher.os, 'geteuid', return_value=0), \
                patch.object(launcher, 'model_ledger_descriptor_for_service', side_effect=self.descriptor) as opened, \
                patch.object(launcher, 'CheckedRetainedModelAllocation') as checker, \
                patch.object(launcher.subprocess, 'run', side_effect=AssertionError('No allocation exec')):
            checker.return_value.checked_candidate.return_value = RetainedModelLaunchCandidate('b' * 64)
            with self.instance.turn(root=Path('/synthetic/worker'), binding=self.binding) as value:
                fd = value['profile_fd']
                os.fstat(fd)
                self.assertEqual(value['selection_sha256'], 'b' * 64)
                self.assertEqual(checker.return_value.checked_candidate.call_args.kwargs['profile_fd'], fd)
            with self.assertRaises(OSError):
                os.fstat(fd)
            opened.assert_called_once_with(self.instance.runtime_profile, expected_uid=101,
                                           expected_gid=202, supplementary_groups=(303,))

    def test_normal_helper_starts_after_candidate_fd_is_closed_then_reopens(self):
        def helper(command, **kwargs):
            with self.assertRaises(OSError):
                os.fstat(self.fds[0])
            self.assertEqual(kwargs['pass_fds'], ())
            self.assertEqual(command[command.index('--service-gid') + 1], '202')
            return SimpleNamespace(returncode=0, stdout=b'c' * 64)

        with patch.object(launcher.os, 'geteuid', return_value=0), \
                patch.object(launcher, 'model_ledger_descriptor_for_service', side_effect=self.descriptor) as opened, \
                patch.object(launcher, 'CheckedRetainedModelAllocation') as checker, \
                patch.object(launcher.subprocess, 'run', side_effect=helper) as execute:
            checker.return_value.checked_candidate.return_value = None
            with self.instance.turn(root=Path('/synthetic/worker'), binding=self.binding) as value:
                self.assertEqual(value['profile_fd'], self.fds[-1])
                self.assertEqual(value['selection_sha256'], 'c' * 64)
            self.assertEqual(opened.call_count, 2)
            execute.assert_called_once()
        # ADR 0316: a later attempt attaches its turn's namespace, and only when it can end before the sweep may
        # close that namespace; otherwise the turn ends as interrupted and nothing is allocated.
        from workspaces.dispatch_queue import attempt_run
        turn = self.binding['run']
        later = dict(self.binding, run=attempt_run(turn, 2), message=turn)
        for fits in (True, False):
            with patch.object(launcher.os, 'geteuid', return_value=0), \
                    patch.object(launcher, 'model_ledger_descriptor_for_service', side_effect=self.descriptor), \
                    patch.object(launcher, 'CheckedRetainedModelAllocation') as checker, \
                    patch.object(launcher.ModelLedgerLauncher, 'later_attempt_can_end', return_value=fits) as can_end, \
                    patch.object(launcher.subprocess, 'run', side_effect=helper) as execute:
                checker.return_value.checked_candidate.return_value = None
                if fits:
                    with self.instance.turn(root=Path('/synthetic/worker'), binding=later):
                        pass
                    command = execute.call_args.args[0]
                    self.assertEqual(command[command.index('--run') + 1], turn)
                else:
                    with self.assertRaisesRegex(ProviderDenied, 'restarted'), \
                            self.instance.turn(root=Path('/synthetic/worker'), binding=later):
                        pass
                    execute.assert_not_called()
                self.assertEqual(can_end.call_args.args[0]['run'], turn)
        # A turn that never ran has no namespace, and its later attempt allocates the first one. An allocation that
        # did not complete still refuses it.
        with TemporaryDirectory() as root, \
                patch('workspaces.model_ledger_database.read_model_ledger_profile', return_value=SimpleNamespace(store='s')), \
                patch('workspaces.model_ledger_namespace.namespace_for_run', return_value='n'), \
                patch.object(self.instance, 'allocation_root', Path(root)):
            self.assertTrue(self.instance.later_attempt_can_end(self.binding, 0))
            (Path(root) / 'n').mkdir()
            self.assertFalse(self.instance.later_attempt_can_end(self.binding, 0))

    def test_failed_proof_never_repairs_and_closes_descriptor(self):
        failure = ProviderDenied('synthetic closed refusal')
        with patch.object(launcher.os, 'geteuid', return_value=0), \
                patch.object(launcher, 'model_ledger_descriptor_for_service', side_effect=self.descriptor), \
                patch.object(launcher, 'CheckedRetainedModelAllocation') as checker, \
                patch.object(launcher.subprocess, 'run', side_effect=AssertionError('No repair')):
            checker.return_value.checked_candidate.side_effect = failure
            with self.assertRaises(ProviderDenied) as caught:
                with self.instance.turn(root=Path('/synthetic/worker'), binding=self.binding):
                    self.fail('No launch body after proof refusal')
            self.assertIs(caught.exception, failure)
            with self.assertRaises(OSError):
                os.fstat(self.fds[-1])

    def test_body_exception_keeps_exact_identity(self):
        body_error = RuntimeError('synthetic worker body diagnostic')
        with patch.object(launcher.os, 'geteuid', return_value=0), \
                patch.object(launcher, 'model_ledger_descriptor_for_service', side_effect=self.descriptor), \
                patch.object(launcher, 'CheckedRetainedModelAllocation') as checker:
            checker.return_value.checked_candidate.return_value = RetainedModelLaunchCandidate('b' * 64)
            with self.assertRaises(RuntimeError) as caught:
                with self.instance.turn(root=Path('/synthetic/worker'), binding=self.binding):
                    raise body_error
            self.assertIs(caught.exception, body_error)
            with self.assertRaises(OSError):
                os.fstat(self.fds[-1])

    def test_absent_fenced_source_never_executes_helper_or_creates_lock(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'runs' / self.binding['run'] / 'model.db'
            source.parent.mkdir(mode=0o700, parents=True)
            for suffix in ('.recovery-pending.json', '.model-transfer-prepared.json'):
                fence = Path(str(source) + suffix)
                fence.write_text('{}')
                with self.subTest(suffix=suffix), \
                        patch.object(launcher.os, 'geteuid', return_value=0), \
                        patch.object(launcher, 'model_ledger_descriptor_for_service', side_effect=self.descriptor), \
                        patch.object(launcher.subprocess, 'run', side_effect=AssertionError('No helper before fence refusal')):
                    with self.assertRaises(ProviderDenied):
                        with self.instance.turn(root=root, binding=self.binding):
                            self.fail('No body after fence refusal')
                    self.assertFalse(Path(str(source) + '.source-lock').exists())
                fence.unlink()
