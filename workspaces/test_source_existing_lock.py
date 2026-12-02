"""Private application-guard checks; no runtime or isolation qualification."""
import fcntl
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from .alert_source import AlertSourceGuard
from .firecracker import ProviderDenied
from .model_ledger_source import ModelLedgerSourceGuard


class ExistingSourceLockTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.uid = os.geteuid() or 65534
        if os.geteuid() == 0:
            os.chown(self.root, self.uid, -1)
        self.source = self.root / 'model.db'
        self.lock = self.root / 'model.db.source-lock'

    def create_lock(self):
        with AlertSourceGuard(self.source, service_uid=self.uid):
            pass
        return self.lock.stat()

    def test_default_creates_and_existing_mode_preserves_lock(self):
        before = self.create_lock()
        with patch('workspaces.alert_source.os.fchown', side_effect=AssertionError('No ownership repair')):
            with ModelLedgerSourceGuard(self.source, service_uid=self.uid,
                                        exclusive=True, require_existing_lock=True):
                after = self.lock.stat()
        self.assertEqual((before.st_dev, before.st_ino, before.st_uid, before.st_mode),
                         (after.st_dev, after.st_ino, after.st_uid, after.st_mode))

    def test_missing_existing_lock_refuses_without_creation(self):
        for guard in (AlertSourceGuard, ModelLedgerSourceGuard):
            with self.subTest(guard=guard.__name__):
                with self.assertRaises(ProviderDenied):
                    guard(self.source, service_uid=self.uid, require_existing_lock=True)
                self.assertFalse(self.lock.exists())

    def test_invalid_option_refuses_before_creation(self):
        for value in (None, 0, 1, 'true'):
            with self.subTest(value=value):
                with self.assertRaises(ProviderDenied):
                    AlertSourceGuard(self.source, service_uid=self.uid, require_existing_lock=value)
                self.assertFalse(self.lock.exists())

    def test_busy_existing_lock_refuses_and_does_not_replace_it(self):
        before = self.create_lock()
        with AlertSourceGuard(self.source, service_uid=self.uid, exclusive=True):
            with self.assertRaises(ProviderDenied):
                ModelLedgerSourceGuard(self.source, service_uid=self.uid,
                                       exclusive=True, require_existing_lock=True)
        self.assertEqual(before.st_ino, self.lock.stat().st_ino)
        with ModelLedgerSourceGuard(self.source, service_uid=self.uid, require_existing_lock=True):
            pass

    def test_replacement_after_flock_refuses_and_closes_opened_descriptor(self):
        before = self.create_lock()
        actual_flock = fcntl.flock
        descriptors = []

        def replace_after_lock(fd, operation):
            actual_flock(fd, operation)
            descriptors.append(fd)
            self.lock.unlink()
            self.create_lock_without_guard()

        with patch('workspaces.alert_source.fcntl.flock', side_effect=replace_after_lock):
            with self.assertRaises(ProviderDenied):
                ModelLedgerSourceGuard(self.source, service_uid=self.uid,
                                       exclusive=True, require_existing_lock=True)
        self.assertNotEqual(before.st_ino, self.lock.stat().st_ino)
        for fd in descriptors:
            with self.assertRaises(OSError):
                os.fstat(fd)

    def create_lock_without_guard(self):
        fd = os.open(self.lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            if os.geteuid() == 0:
                os.fchown(fd, self.uid, -1)
        finally:
            os.close(fd)

    def test_mutated_mode_after_flock_refuses(self):
        self.create_lock()
        actual_flock = fcntl.flock

        def change_after_lock(fd, operation):
            actual_flock(fd, operation)
            os.chmod(self.lock, 0o644)

        with patch('workspaces.alert_source.fcntl.flock', side_effect=change_after_lock):
            with self.assertRaises(ProviderDenied):
                AlertSourceGuard(self.source, service_uid=self.uid, require_existing_lock=True)

    def test_prepared_and_recovery_fences_remain(self):
        self.create_lock()
        for suffix in ('.model-transfer-prepared.json', '.recovery-pending.json'):
            marker = Path(str(self.source) + suffix)
            marker.write_text('{}')
            with self.subTest(suffix=suffix):
                with self.assertRaises(ProviderDenied):
                    ModelLedgerSourceGuard(self.source, service_uid=self.uid,
                                           allow_selected=True, require_existing_lock=True)
            marker.unlink()

    def test_symlink_and_hardlink_refuse(self):
        self.create_lock()
        other = self.root / 'other'
        self.lock.rename(other)
        self.lock.symlink_to(other)
        with self.assertRaises(ProviderDenied):
            AlertSourceGuard(self.source, service_uid=self.uid, require_existing_lock=True)
        self.lock.unlink()
        os.link(other, self.lock)
        with self.assertRaises(ProviderDenied):
            AlertSourceGuard(self.source, service_uid=self.uid, require_existing_lock=True)
