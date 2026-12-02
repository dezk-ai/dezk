import fcntl
import multiprocessing
from pathlib import Path
import tempfile
from unittest import TestCase

from guest.desktop.package_status import status

# Each wait only stops a hung test. A spawned child imports Python before it
# takes the lock, which took more than 3 s on a loaded CI runner. Each wait
# ends as soon as its event is set.
HANG_GUARD_SECONDS = 120


def hold_lock(path, ready, release):
    with open(path, "r+b") as descriptor:
        fcntl.lockf(descriptor, fcntl.LOCK_EX)
        ready.set()
        release.wait(HANG_GUARD_SECONDS)


class PackageStatusTests(TestCase):
    def _paths(self, root):
        locks = tuple(root / name for name in ("dpkg.lock", "frontend.lock"))
        for path in locks:
            path.touch()
        updates = root / "updates"
        updates.mkdir()
        return locks, updates


    def test_diagnostics_have_no_identity_or_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            locks, updates = self._paths(Path(directory))
            result = status(lock_paths=locks, updates_path=updates)
            self.assertEqual(set(result), {"schema", "state", "locks", "quiescent"})
