"""Identity reservations and per-root locks for concurrent fixtures; host-local guards only."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from .firecracker import ProviderDenied
from workspaces.service_identities import IdentityReservations, fixture_root_lock, _installed_identities


class IdentityReservationTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.root.chmod(0o700)
        self.directory = self.root / 'identities'

    def test_reservations_are_disjoint_across_concurrent_callers(self):
        def reserve(tag):
            return IdentityReservations(self.directory).reserve(range(700000, 700100), 3, tag=tag)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(reserve, [f'fixture-{i}' for i in range(8)]))
        chosen = [uid for result in results for uid in result]
        self.assertEqual(len(chosen), 24)
        self.assertEqual(len(set(chosen)), 24)
        held = IdentityReservations(self.directory).held()
        self.assertEqual(set(held), set(chosen))
        self.assertEqual(sorted(set(held.values())), [f'fixture-{i}' for i in range(8)])

    def test_release_frees_only_the_named_uids_and_ranges_exhaust(self):
        store = IdentityReservations(self.directory)
        first = store.reserve(range(700000, 700004), 2, tag='a')
        second = store.reserve(range(700000, 700004), 2, tag='b')
        self.assertEqual(sorted(first + second), [700000, 700001, 700002, 700003])
        with self.assertRaisesRegex(ProviderDenied, 'exhausted'):
            store.reserve(range(700000, 700004), 1, tag='c')
        store.release(first)
        self.assertEqual(store.reserve(range(700000, 700004), 2, tag='c'), first)
        self.assertEqual(set(store.held()), set(first + second))
        with self.assertRaises(ProviderDenied):
            store.reserve(range(700000, 700004), 0, tag='d')

    def test_extra_used_and_live_process_uids_are_excluded(self):
        store = IdentityReservations(self.directory)
        from workspaces.service_identities import _live_uids
        self.assertIn(os.geteuid(), _live_uids())
        # Root's neighbouring IDs are system accounts; use controlled candidates.
        with patch('workspaces.service_identities._live_uids', return_value={700000}):
            chosen = store.reserve(range(700000, 700003), 1, tag='a', extra_used=(700001,))
        self.assertEqual(chosen, [700002])

    def test_stale_reservation_from_an_exited_owner_is_reclaimed(self):
        child = subprocess.run([sys.executable, '-c', f'''
import sys
sys.path.insert(0, {str(self.root.parent.parent)!r})
from workspaces.service_identities import IdentityReservations
IdentityReservations({str(self.directory)!r}).reserve(range(700000, 700002), 1, tag="exited")
'''], capture_output=True, text=True, cwd=str(Path(__file__).resolve().parents[1]))
        self.assertEqual(child.returncode, 0, child.stderr)
        store = IdentityReservations(self.directory)
        self.assertEqual(store.held(), {})
        # docs/editions.md: a launch service gives the identities that the installs of its edition retain. An open
        # tree has no such service and none, a tree with extensions reads its part (a required part), and a
        # process that is not root asks for none.
        from testing.launcher_test_support import launch_parts
        with patch('workspaces.service_identities.os.geteuid', return_value=0):
            with launch_parts(retained_identities=None), patch('workspaces.edition.open_tree', return_value=True):
                self.assertEqual(_installed_identities(), {})
            with launch_parts(retained_identities=lambda: {700000: {'/var/odn-old'}}), \
                    patch('workspaces.edition.open_tree', return_value=False):
                self.assertEqual(_installed_identities(), {700000: {'/var/odn-old'}})
        with patch('workspaces.service_identities.os.geteuid', return_value=1000), \
                launch_parts(retained_identities=lambda: self.fail('A process that is not root asked.')):
            self.assertEqual(_installed_identities(), {})
        held_by_runs = {700000: {'/var/odn-old', '/var/odn-next'}, 700001: {'/var/odn-old', '/var/odn-next'},
                        700002: {'/var/odn-next'}}
        with patch('workspaces.service_identities._installed_identities', return_value=held_by_runs):
            chosen = store.reserve(range(700000, 700006), 3, tag='fixture:/var/private')
            self.assertEqual(chosen, [700003, 700004, 700005])
            # A run reserves its own retained identity, never another run's.
            with self.assertRaisesRegex(ProviderDenied, '700000.*installed-dev:/var/odn-next,/var/odn-old'):
                store.reserve([700000], 1, tag='service:/var/odn-other')
            replayed = store.reserve([700000], 1, tag='service:/var/odn-next')
            self.assertEqual(replayed, [700000])
            with self.assertRaisesRegex(ProviderDenied, '700000.*service:/var/odn-next'):
                store.reserve([700000], 1, tag='service:/var/odn-next')
            store.release(replayed)
            # Releasing a process reservation must not release the retained choice.
            with self.assertRaisesRegex(ProviderDenied, '700000.*installed-dev:'):
                store.reserve([700000], 1, tag='fixture:/var/private')
            with self.assertRaisesRegex(ProviderDenied, '700002.*installed-dev:/var/odn-next'):
                store.reserve([700002], 1, tag='service:/var/odn-old')
        store.release(chosen)
        self.assertEqual(store.reserve(range(700000, 700002), 1, tag='fresh'), [700000])

    def test_root_lock_is_exclusive_per_root_and_independent_across_roots(self):
        locks = self.root / 'locks'
        locks.mkdir(mode=0o700)
        first = fixture_root_lock(self.root / 'run-a', directory=locks)
        with self.assertRaisesRegex(ProviderDenied, 'already owns this root'):
            fixture_root_lock(self.root / 'run-a', directory=locks)
        other = fixture_root_lock(self.root / 'run-b', directory=locks)
        os.close(other)
        os.close(first)
        again = fixture_root_lock(self.root / 'run-a', directory=locks)
        os.close(again)

    def test_root_lock_opens_an_existing_file_without_create(self):
        # fs.protected_regular fails an O_CREAT open of another account's file in sticky /run/lock.
        locks = self.root / 'locks'
        locks.mkdir()
        os.close(fixture_root_lock(self.root / 'run-a', directory=locks))
        real_open = os.open
        flags = []

        def guarded(path, mode, *args):
            flags.append(mode)
            if mode & os.O_CREAT and os.path.lexists(path):
                raise PermissionError(13, 'Permission denied', str(path))
            return real_open(path, mode, *args)
        with patch('workspaces.service_identities.os.open', side_effect=guarded):
            os.close(fixture_root_lock(self.root / 'run-a', directory=locks))
        self.assertEqual(len(flags), 1)
        self.assertFalse(flags[0] & os.O_CREAT)

    def test_root_lock_refuses_a_link_or_special_file(self):
        locks = self.root / 'locks'
        locks.mkdir()
        os.close(fixture_root_lock(self.root / 'run-a', directory=locks))
        (lock,) = locks.iterdir()
        lock.unlink()
        lock.symlink_to(self.root / 'elsewhere')
        with self.assertRaises(OSError):
            fixture_root_lock(self.root / 'run-a', directory=locks)
        self.assertFalse((self.root / 'elsewhere').exists())
        lock.unlink()
        os.mkfifo(lock, 0o600)
        with self.assertRaisesRegex(ProviderDenied, 'Private fixture lock'):
            fixture_root_lock(self.root / 'run-a', directory=locks)
