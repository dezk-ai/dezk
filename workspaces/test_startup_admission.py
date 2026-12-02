"""Real provider locks and signed state; synthetic launch and fence effects."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from .desktop_provider import DesktopBackend
from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied, StartupCapacityUnavailable
from .test_firecracker import SimulatedHost


class StartupAdmissionTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.backend = SimulatedHost()
        self.backend.startup_preparation_limit = DesktopBackend.startup_preparation_limit
        self.store = LocalWorkspaceStore(self.root, self.backend)
        self.owners = [Owner(uuid4(), uuid4(), uuid4()) for _ in range(4)]
        for owner in self.owners:
            self.store.provision(owner, uuid4())


    def test_uncertain_launch_and_fence_hold_across_reopen_without_age_release(self):
        self.backend.fail_start = True
        for owner in self.owners[:2]:
            with self.assertRaises(RuntimeError):
                self.store.boot(owner, uuid4(), 0)
        self.backend.fail_start = False
        reopened = LocalWorkspaceStore(self.root, self.backend)
        with self.assertRaises(StartupCapacityUnavailable):
            reopened.boot(self.owners[2], uuid4(), 0)
        self.backend.fail_fence = True
        with self.assertRaises(RuntimeError):
            reopened.stop(self.owners[0], 1)
        self.assertEqual(reopened.inspect(self.owners[0])['state'], 'stopping')
        with self.assertRaises(StartupCapacityUnavailable):
            reopened.boot(self.owners[2], uuid4(), 0)
        self.backend.fail_fence = False
        reopened.stop(self.owners[0], 1)
        reopened.boot(self.owners[2], uuid4(), 0)
        self.assertEqual(reopened.inspect(self.owners[1])['state'], 'starting')

    def test_refusal_keeps_exact_generation_and_runs_no_preflight_or_disk_selection(self):
        self.backend.startup_preparation_limit = 1
        self.backend.fail_start = True
        with self.assertRaises(RuntimeError):
            self.store.boot(self.owners[0], uuid4(), 0)
        before = self.store.inspect(self.owners[1])
        with patch.object(self.store, '_select_boot_image') as select, \
                patch.object(self.store, '_grow_disk') as grow:
            with self.assertRaises(StartupCapacityUnavailable):
                self.store.boot(self.owners[1], uuid4(), 0,
                                preflight=lambda state: self.fail('preflight before capacity'))
        select.assert_not_called()
        grow.assert_not_called()
        self.assertEqual(self.store.inspect(self.owners[1]), before)

    def test_invalid_limit_or_corrupt_inventory_refuses_before_launch(self):
        for limit in (0, True, 65, '2'):
            self.backend.startup_preparation_limit = limit
            with self.assertRaises(ProviderDenied):
                self.store.boot(self.owners[0], uuid4(), 0)
        self.backend.startup_preparation_limit = 2
        self.store._path(self.owners[1]).write_text('{"state":{}}')
        with self.assertRaises(ProviderDenied):
            self.store.boot(self.owners[0], uuid4(), 0)
        self.assertFalse(self.backend.live)
