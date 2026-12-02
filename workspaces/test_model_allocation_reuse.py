"""Synthetic retained-proof checks; root/TLS qualification is separate."""
from contextlib import ExitStack
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from .alert_selection import read_private
from .operator_records import digest
from .firecracker import ProviderDenied
from .model_allocation_reuse import CheckedRetainedModelAllocation
from .model_ledger_launch import MODEL_ATTEMPT_LIMIT, MODEL_ATTEMPT_TOKEN_BUDGET
from .model_ledger_source import ModelLedgerSourceGuard
from .model_ledger_namespace import namespace_for_run


class RetainedAllocationProofTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.uid = os.geteuid() or 65534
        self.owner = {k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')}
        self.run = str(uuid4())
        self.binding = dict(owner=self.owner, run=self.run)
        self.profile_binding = dict(store=str(uuid4()), epoch=1, database='ledger')
        self.namespace = namespace_for_run(self.profile_binding['store'], self.owner, self.run)
        self.allocation = self.root / 'allocations'
        self.allocation.mkdir(mode=0o700)
        self.directory = self.allocation / self.namespace
        self.directory.mkdir(mode=0o700)
        self.source = self.root / 'runs' / self.run / 'model.db'
        self.source.parent.mkdir(mode=0o700, parents=True)
        self.source.parent.parent.chmod(0o700)
        if os.geteuid() == 0:
            os.chown(self.source.parent, self.uid, -1)
        with ModelLedgerSourceGuard(self.source, service_uid=self.uid):
            pass
        self.source.mkdir(mode=0o700)
        self.marker = Path(str(self.source) + '.postgresql-selected.json')
        self.request = dict(schema=1, service='model-ledger', operation='allocate',
                            owner=self.owner, run=self.run, namespace=self.namespace,
                            binding=self.profile_binding, budget=MODEL_ATTEMPT_TOKEN_BUDGET * MODEL_ATTEMPT_LIMIT,
                            units='tokens', attempt_limit=MODEL_ATTEMPT_LIMIT,
                            source_release='a' * 40, operator='operator:initial-release')
        self.complete = dict(schema=1, state='complete', request_sha256=digest(self.request), namespace=self.namespace)
        self.value = dict(schema=1, service='model-ledger', backend='postgresql', source=str(self.source),
                          owner=self.owner, run=self.run, namespace=self.namespace,
                          binding=self.profile_binding, allocation_sha256=digest(self.complete))
        for name, value in [('request.json', self.request), ('outcome.json', self.complete),
                            ('reserved-outcome.json', dict(schema=1, state='unknown', request_sha256=digest(self.request)))]:
            self.write(self.directory / name, value)
        (self.directory / 'allocation.lock').touch(mode=0o600)
        self.write(self.source / 'selection.json', self.value)
        self.write(self.marker, self.value)
        if os.geteuid() == 0:
            for p in (self.source, self.source / 'selection.json', self.marker):
                os.chown(p, self.uid, -1)
        self.checker = CheckedRetainedModelAllocation(allocation_root=self.allocation, service_uid=self.uid)

    def write(self, path, value):
        path.write_text(json.dumps(value))
        path.chmod(0o600)

    def check(self):
        # Fake only root ownership and profile acquisition. Record shapes, hashes,
        # source guard, filesystem locks and ownership completion remain real.
        with ExitStack() as stack:
            stack.enter_context(patch('workspaces.model_allocation_reuse.os.geteuid', return_value=0))
            stack.enter_context(patch('workspaces.model_allocation_reuse.root_directory', side_effect=Path))
            stack.enter_context(patch.object(self.checker, '_allocation_lock'))
            stack.enter_context(patch('workspaces.model_allocation_reuse.read_record',
                                      side_effect=lambda p: read_private(p, self.uid)))
            stack.enter_context(patch('workspaces.model_allocation_reuse.read_model_ledger_profile',
                                      return_value=SimpleNamespace(store=self.profile_binding['store'])))
            stack.enter_context(patch('workspaces.model_allocation_reuse.profile_binding', return_value=self.profile_binding))
            stack.enter_context(patch('psycopg.connect', side_effect=AssertionError('No parent SQL')))
            return self.checker.checked_candidate(root=self.root, binding=self.binding, profile_fd=123)

    def test_exact_retained_candidate_has_existing_hash_without_sql(self):
        self.assertEqual(self.check().selection_sha256, digest(self.value))

    def test_new_run_uses_original_helper_path(self):
        self.binding['run'] = str(uuid4())
        self.assertIsNone(self.check())

    def test_exact_partial_publication_uses_helper(self):
        (self.source / 'selection.json').unlink()
        self.assertIsNone(self.check())

    def test_missing_root_record_refuses_not_helper_repair(self):
        for name in ('request.json', 'outcome.json', 'reserved-outcome.json', 'allocation.lock'):
            p = self.directory / name
            original = p.read_bytes()
            p.unlink()
            with self.subTest(name=name), self.assertRaises(ProviderDenied):
                self.check()
            p.write_bytes(original)
            p.chmod(0o600)

    def test_different_owner_cannot_reuse_attachment(self):
        self.binding['owner'] = dict(self.owner, subject=str(uuid4()))
        with self.assertRaises(ProviderDenied):
            self.check()

    def test_changed_selection_is_not_a_cache_miss(self):
        for path in (self.marker, self.source / 'selection.json'):
            changed = deepcopy(self.value)
            changed['allocation_sha256'] = 'b' * 64
            self.write(path, changed)
            with self.subTest(path=path.name), self.assertRaises(ProviderDenied):
                self.check()
            self.write(path, self.value)

    def test_unknown_source_file_refuses(self):
        (self.source / 'unexpected').touch()
        with self.assertRaises(ProviderDenied):
            self.check()

    def test_source_lock_is_never_recreated(self):
        lock = Path(str(self.source) + '.source-lock')
        lock.unlink()
        with self.assertRaises(ProviderDenied):
            self.check()
        self.assertFalse(lock.exists())

    def test_request_budget_mismatch_refuses(self):
        changed = dict(self.request, budget=self.request['budget'] + 1)
        self.write(self.directory / 'request.json', changed)
        with self.assertRaises(ProviderDenied):
            self.check()

    def test_unsafe_worker_root_refuses(self):
        self.root.chmod(0o755)
        with self.assertRaises(ProviderDenied):
            self.check()

    def test_absent_source_with_transfer_or_recovery_fence_refuses(self):
        (self.source / 'selection.json').unlink()
        self.source.rmdir()
        self.marker.unlink()
        lock = Path(str(self.source) + '.source-lock')
        lock.unlink()
        for suffix in ('.recovery-pending.json', '.model-transfer-prepared.json'):
            fence = Path(str(self.source) + suffix)
            fence.write_text('{}')
            with self.subTest(suffix=suffix):
                with self.assertRaises(ProviderDenied):
                    self.check()
                self.assertFalse(lock.exists())
            fence.unlink()
