from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied
from .encrypted_disks import EncryptedJailerBackend
from .test_firecracker import SimulatedHost
from types import SimpleNamespace
from .desktop_provider import DesktopBackend


class MappingAccessTests(SimpleTestCase):
    def test_mapping_mode_mismatch_or_unreadable_status_closes_before_return(self):
        from tempfile import TemporaryFile
        backend = object.__new__(EncryptedJailerBackend)
        backend.mapping_name = Mock(return_value='synthetic-mapping')
        backend.envelope = Mock(return_value={'synthetic': True})
        backend.binding = Mock(return_value={'synthetic': True})
        backend.keys = Mock()
        backend.disk = Mock(return_value=Path('/synthetic/ciphertext'))
        backend.cryptsetup = Mock()
        backend.close_mapping = Mock()
        state = {'disk_generation': 1}
        for requested, observed in ((False, 1), (True, 0), (False, 0), (True, 1), (False, None)):
            with self.subTest(requested=requested, observed=observed), TemporaryFile('rb') as device:
                backend.close_mapping.reset_mock()
                def status(_fd, operation, flag, _mutate, *, _observed=observed):
                    self.assertEqual(operation, 0x125E)
                    if _observed is None:
                        raise OSError('Device status unavailable.')
                    flag[0] = _observed
                with patch.object(Path, 'exists', return_value=False), \
                        patch.object(Path, 'open', return_value=device), \
                        patch('workspaces.encrypted_disks.fcntl.ioctl', side_effect=status):
                    if observed is None:
                        with self.assertRaises(OSError):
                            backend.open_mapping(state, readonly=requested)
                    elif bool(observed) != requested:
                        with self.assertRaises(ProviderDenied):
                            backend.open_mapping(state, readonly=requested)
                    else:
                        self.assertEqual(backend.open_mapping(state, readonly=requested),
                                         Path('/dev/mapper/synthetic-mapping'))
                        # ADR 0240: only the writable boot mapping passes discards.
                        self.assertEqual('--allow-discards' in backend.cryptsetup.call_args.args[0], not requested)
                        backend.close_mapping.assert_not_called()
                        continue
                    backend.close_mapping.assert_called_once_with('synthetic-mapping')
        # A launcher's retirement steps run around the key retirement; without them the disk file stays.
        with TemporaryDirectory() as root:
            disk = Path(root) / 'disk.crypt'
            backend.disk = Mock(return_value=disk)
            owner = Owner(uuid4(), uuid4(), uuid4()).fields()
            disk.write_bytes(b'ciphertext')
            disk.chmod(0o600)
            info = disk.stat()
            identity = {'inode': info.st_ino, 'bytes': info.st_size}
            for steps in (None, Mock()):
                backend.retirement = steps
                backend.keys.reset_mock()
                with patch.object(Path, 'iterdir', return_value=iter(())):
                    backend.retire_disk({'owner': owner, 'disk_generation': 1, 'disk_identity': identity})
                backend.keys.retire.assert_called_once()
                self.assertTrue(disk.exists())
                if steps is not None:
                    steps.before.assert_called_once()
                    steps.after.assert_called_once_with(backend, {'owner': owner, 'disk_generation': 1,
                                                                  'disk_identity': identity})
            # A retirement step before the key's retirement that fails stops it; the key is not retired.
            backend.retirement = Mock(before=Mock(side_effect=RuntimeError('before failed')))
            backend.keys.reset_mock()
            with patch.object(Path, 'iterdir', return_value=iter(())), self.assertRaises(RuntimeError):
                backend.retire_disk({'owner': owner, 'disk_generation': 1, 'disk_identity': identity})
            backend.keys.retire.assert_not_called()
            backend.retirement.after.assert_not_called()
            # The open start sets the wipe step. A failed wipe after the key retirement is logged and raised
            # for the journal retry, and the file stays; the retry wipes the bytes and unlinks the file.
            import sys
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
            self.addCleanup(sys.path.remove, sys.path[0])
            from demo_runtime import HostComputers
            backend.retirement = None
            HostComputers().prepare(backend)
            for failure in (None, OSError('synthetic fsync failure'), None):
                if not disk.exists():
                    disk.write_bytes(b'ciphertext')
                    disk.chmod(0o600)
                state = {'owner': owner, 'disk_generation': 1,
                         'disk_identity': {'inode': disk.stat().st_ino, 'bytes': disk.stat().st_size}}
                backend.keys.reset_mock()
                with patch.object(Path, 'iterdir', return_value=iter(())), \
                        patch('workspaces.disk_blocks.os.fsync', side_effect=failure) if failure else nullcontext():
                    if failure is None:
                        backend.retire_disk(state)
                    else:
                        with self.assertRaises(OSError), self.assertLogs('workspaces.encrypted_disks', 'WARNING'):
                            backend.retire_disk(state)
                backend.keys.retire.assert_called_once()
                self.assertEqual(disk.exists(), failure is not None)


class RetirementHost(SimulatedHost):
    def __init__(self):
        super().__init__()
        self.retired = set()
        self.fail_retirement = False
        self.fail_creation = False

    def retire_disk(self, state):
        self.retired.add((state["owner"]["workspace"], state["disk_generation"]))
        if self.fail_retirement:
            raise RuntimeError("lost retirement acknowledgement")

    def create_disk(self, state):
        if self.fail_creation:
            raise RuntimeError("disk allocation failed")
        return {"key_handle": f"{state['owner']['workspace']}-{state['disk_generation']}"}


class EncryptedLifecycleTests(SimpleTestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.host = RetirementHost()
        self.owner = Owner(uuid4(), uuid4(), uuid4())
        self.store = LocalWorkspaceStore(self.directory.name, self.host)
        self.store.provision(self.owner, uuid4())

    def test_reset_rotates_disk_and_rejects_active_or_stale_request(self):
        self.store.boot(self.owner, uuid4(), 0)
        with self.assertRaises(ProviderDenied):
            self.store.reset(self.owner, uuid4(), 1)
        self.store.stop(self.owner, 1)
        command = uuid4()
        result = self.store.reset(self.owner, command, 2)
        self.assertEqual(result["disk_generation"], 2)
        self.assertEqual(result["generation"], 3)
        self.assertEqual(self.store.reset(self.owner, command, 2), result)
        with self.assertRaises(ProviderDenied):
            self.store.reset(self.owner, command, 3)


    def test_delete_recovers_and_tombstone_prevents_reprovision(self):
        self.host.fail_retirement = True
        command = uuid4()
        with self.assertRaises(RuntimeError):
            self.store.delete(self.owner, command, 0)
        self.host.fail_retirement = False
        replacement = LocalWorkspaceStore(self.directory.name, self.host)
        result = replacement.delete(self.owner, command, 0)
        self.assertEqual(result["state"], "deleted")
        self.assertEqual(replacement.delete(self.owner, command, 0), result)
        with self.assertRaises(ProviderDenied):
            replacement.provision(self.owner, uuid4())
        with self.assertRaises(ProviderDenied):
            replacement.boot(self.owner, uuid4(), result["generation"])


class RepairCloneBackend(EncryptedJailerBackend):
    DISK_BYTES = 16

    def __init__(self, root):
        self.root = Path(root)
        self.source = self.root / "source"
        self.target = self.root / "target"
        self.opened = []
        self.closed = []

    def disk_identity(self, state):
        return {"disk": state["disk_generation"], "bytes": self.DISK_BYTES}

    def create_disk(self, state, size=None):
        self.created_size = size
        if not self.target.exists():
            self.target.write_bytes(b"\0" * size)
        return self.disk_identity(state)

    def repair_marker_path(self, state):
        return self.root / "repair-complete.json"

    def disk(self, state):
        # The predecessor's disk file is the source, whose holes the clone skips.
        return self.source if state["disk_generation"] == 1 else self.target

    def mapping_name(self, state, *, creating=False):
        return ("candidate-" if creating else "source-") + str(state["disk_generation"])

    def open_mapping(self, state, *, creating=False, readonly=False):
        self.opened.append((state["disk_generation"], creating, readonly))
        return self.target if creating else self.source

    def close_mapping(self, name):
        self.closed.append(name)

    def clone_device_size(self, descriptor):
        return self.DISK_BYTES


class RepairCloneTests(SimpleTestCase):

    def test_clone_writeback_failure_closes_mappings_without_completion_marker(self):
        with TemporaryDirectory() as root:
            backend = RepairCloneBackend(root)
            backend.source.write_bytes(b'0123456789abcdef')
            owner = Owner(uuid4(), uuid4(), uuid4()).fields()
            predecessor = {'owner': owner, 'uid': 1000, 'generation': 4, 'disk_generation': 1}
            candidate = {**predecessor, 'generation': 5, 'disk_generation': 2}
            with patch('workspaces.encrypted_disks.os.fdatasync', side_effect=OSError('writeback failed')):
                with self.assertRaises(ProviderDenied):
                    backend.clone_disk_for_repair(predecessor, candidate, 'a' * 64)
            self.assertFalse(backend.repair_marker_path(candidate).exists())
            self.assertEqual(backend.closed[-2:], ['candidate-2', 'source-1'])
            # A clone that would leave the volume without its reserve is refused unwritten.
            from types import SimpleNamespace
            with patch('workspaces.encrypted_disks.os.statvfs', return_value=SimpleNamespace(f_bavail=1, f_frsize=4096)):
                with self.assertRaises(ProviderDenied):
                    backend.clone_disk_for_repair(predecessor, candidate, 'a' * 64)
            self.assertFalse(backend.repair_marker_path(candidate).exists())

    def test_repair_candidate_key_handle_is_stable_and_command_bound(self):
        state = {"disk_generation": 7}
        first = {"command_id": str(uuid4())}
        second = {"command_id": str(uuid4())}
        self.assertEqual(
            EncryptedJailerBackend.new_key_handle(state, first),
            EncryptedJailerBackend.new_key_handle(state, first),
        )
        self.assertNotEqual(
            EncryptedJailerBackend.new_key_handle(state, first),
            EncryptedJailerBackend.new_key_handle(state, second),
        )

    def test_clone_is_exact_readonly_and_marker_makes_replay_effect_free(self):
        with TemporaryDirectory() as root:
            backend = RepairCloneBackend(root)
            backend.source.write_bytes(b"0123456789abcdef")
            owner = Owner(uuid4(), uuid4(), uuid4()).fields()
            predecessor = {"owner": owner, "uid": 1000, "generation": 4,
                           "disk_generation": 1}
            candidate = {"owner": owner, "uid": 1000, "generation": 5,
                         "disk_generation": 2}
            identity = backend.clone_disk_for_repair(predecessor, candidate, "a" * 64)
            self.assertEqual(identity, {"disk": 2, "bytes": 16})
            self.assertEqual(backend.created_size, 16)
            self.assertEqual(backend.target.read_bytes(), backend.source.read_bytes())
            self.assertEqual(backend.opened, [(1, False, True), (2, True, False)])
            self.assertEqual(
                backend.closed,
                ["candidate-2", "source-1", "candidate-2", "source-1"],
            )
            backend.opened.clear()
            backend.clone_disk_for_repair(predecessor, candidate, "a" * 64)
            self.assertEqual(backend.opened, [])
        # With a trusted ext4 block map only used blocks are written, so the successor
        # stays sparse; free blocks keep whatever the fresh candidate held.
        dumpe2fs = "\n".join([
            "Filesystem state:         clean", "Filesystem features:      has_journal extent",
            "Block count:              4", "Block size:               4", "Blocks per group:         4", "",
            "Group 0: (Blocks 0-3)", "  2 free blocks, 0 free inodes, 0 directories", "  Free blocks: 1-2"])
        from types import SimpleNamespace
        with TemporaryDirectory() as root:
            backend = RepairCloneBackend(root)
            backend.source.write_bytes(b"0123456789abcdef")
            backend.target.write_bytes(b"X" * 16)
            with patch("workspaces.encrypted_disks.subprocess.run", return_value=SimpleNamespace(stdout=dumpe2fs)):
                backend.clone_disk_for_repair(predecessor, candidate, "a" * 64)
            self.assertEqual(backend.target.read_bytes(), b"0123XXXXXXXXcdef")
            dirty = dumpe2fs.replace("Filesystem state:         clean", "Filesystem state:         not clean")
            with patch("workspaces.encrypted_disks.subprocess.run", return_value=SimpleNamespace(stdout=dirty)):
                self.assertIsNone(EncryptedJailerBackend.used_block_ranges(backend.source, 16))
            mismatch = dumpe2fs.replace("2 free blocks", "1 free blocks")
            with patch("workspaces.encrypted_disks.subprocess.run", return_value=SimpleNamespace(stdout=mismatch)):
                self.assertIsNone(EncryptedJailerBackend.used_block_ranges(backend.source, 16))
            # A stopped computer is killed, so its journal needs recovery and the block
            # map is refused; the clone still copies only the regions the source file holds.
            backend.target.write_bytes(b"X" * 16)
            backend.repair_marker_path(candidate).unlink()
            with patch("workspaces.encrypted_disks.subprocess.run", return_value=SimpleNamespace(stdout=dirty)), \
                    patch.object(EncryptedJailerBackend, "written_ranges", return_value=[(0, 4), (12, 4)]):
                backend.clone_disk_for_repair(predecessor, candidate, "a" * 64)
            self.assertEqual(backend.target.read_bytes(), b"0123XXXXXXXXcdef")
            sparse = Path(root) / "sparse"
            with sparse.open("wb") as out:
                out.truncate(4 << 20)
                out.seek(1 << 20)
                out.write(b"d" * 4096)
            ranges = EncryptedJailerBackend.written_ranges(sparse, 4 << 20)
            self.assertTrue(any(start <= 1 << 20 and (1 << 20) + 4096 <= start + length for start, length in ranges))
            if sparse.stat().st_blocks * 512 < 4 << 20:
                self.assertLess(sum(length for _, length in ranges), 4 << 20)
        # A clone that would break the volume's reserve writes nothing.
        with TemporaryDirectory() as root:
            backend = RepairCloneBackend(root)
            backend.source.write_bytes(b"0123456789abcdef")
            backend.target.write_bytes(b"X" * 16)
            with patch("workspaces.encrypted_disks.subprocess.run", return_value=SimpleNamespace(stdout=dumpe2fs)), \
                    patch("workspaces.volume_space.usage", return_value=(2 * 1024 ** 3, 10 * 1024 ** 3)), \
                    self.assertRaisesRegex(ProviderDenied, "The repair clone needs .* must leave 2.0 GiB free"):
                backend.clone_disk_for_repair(predecessor, candidate, "a" * 64)
            self.assertEqual(backend.target.read_bytes(), b"X" * 16)


    def test_clone_marker_conflict_and_symlink_fail_closed(self):
        with TemporaryDirectory() as root:
            backend = RepairCloneBackend(root)
            backend.source.write_bytes(b"0123456789abcdef")
            owner = Owner(uuid4(), uuid4(), uuid4()).fields()
            predecessor = {"owner": owner, "uid": 1000, "generation": 4,
                           "disk_generation": 1}
            candidate = {"owner": owner, "uid": 1000, "generation": 5,
                         "disk_generation": 2}
            backend.clone_disk_for_repair(predecessor, candidate, "a" * 64)
            with self.assertRaises(ProviderDenied):
                backend.clone_disk_for_repair(predecessor, candidate, "b" * 64)
            backend.repair_marker_path(candidate).unlink()
            backend.repair_marker_path(candidate).symlink_to(backend.source)
            with self.assertRaises(ProviderDenied):
                backend.clone_disk_for_repair(predecessor, candidate, "a" * 64)


# --- Merged from workspaces/test_desktop_disk_size.py ---

class DesktopDiskSizeTests(SimpleTestCase):
    profiles = ((EncryptedJailerBackend, 64 * 1024 * 1024),
                (DesktopBackend, 1024 * 1024 * 1024))

    def test_creation_uses_profile_size_without_allocating_payload(self):
        for profile, expected in self.profiles:
            with self.subTest(profile=profile.__name__), TemporaryDirectory() as directory:
                backend = profile.__new__(profile)
                disk = Path(directory) / 'disk.crypt'
                envelope = Path(directory) / 'key.json'
                envelope.write_text('{}')
                backend.disk = Mock(return_value=disk)
                backend.envelope_path = Mock(return_value=envelope)
                backend.envelope = Mock(return_value={'handle': 'synthetic-key'})
                backend.mapping_name = Mock(return_value='synthetic-mapping')
                backend.close_mapping = Mock()
                backend.open_mapping = Mock(return_value=Path('/dev/mapper/synthetic'))
                backend.disk_identity = Mock(return_value={'bytes': expected})
                with patch('workspaces.encrypted_disks.subprocess.run'):
                    identity = backend.create_disk({})
                self.assertEqual(identity['bytes'], expected)
                self.assertEqual(disk.stat().st_size, expected)
                self.assertEqual(disk.stat().st_mode & 0o777, 0o600)


    def test_desktop_size_does_not_relax_private_host_ownership(self):
        backend = DesktopBackend.__new__(DesktopBackend)
        disk = Mock()
        disk.is_file.return_value = True
        disk.is_symlink.return_value = False
        backend.disk = Mock(return_value=disk)
        backend.envelope = Mock(return_value={'handle': 'synthetic-key'})
        for uid, mode in ((1000, 0o100600), (0, 0o100640), (0, 0o100604)):
            with self.subTest(uid=uid, mode=mode):
                disk.stat.return_value = SimpleNamespace(
                    st_uid=uid, st_size=DesktopBackend.DISK_BYTES,
                    st_mode=mode, st_dev=1, st_ino=2)
                with self.assertRaises(ProviderDenied):
                    backend.disk_identity({})
        disk.is_symlink.return_value = True
        with self.assertRaises(ProviderDenied):
            backend.disk_identity({})

        # Repeated disk grow rollback must verify filesystem size before truncating.
        from .encrypted_disks import DiskGrowFailed
        old_bytes, new_bytes = 1024 * 1024, 2 * 1024 * 1024

        def make_grow_backend(disk, *, fs_bytes=None, open_error=None, e2fsck_error=None):
            grow = object.__new__(EncryptedJailerBackend)
            grow.disk_sizes = Mock(return_value={old_bytes, new_bytes})
            grow._check_disk_writeback = Mock()
            grow.disk = Mock(return_value=disk)
            grow.mapping_name = Mock(return_value='grow-mapping')
            grow.close_mapping = Mock()
            grow.cryptsetup = Mock()
            grow._grow_tool = Mock(side_effect=e2fsck_error) if e2fsck_error is not None else Mock()
            grow.open_mapping = (Mock(side_effect=open_error) if open_error is not None
                                 else Mock(return_value=Path('/dev/mapper/grow-mapping')))
            grow.filesystem_bytes = (Mock(side_effect=fs_bytes) if isinstance(fs_bytes, Exception)
                                     else Mock(return_value=fs_bytes))
            return grow

        def root_stat_patch(disk):
            real_stat = Path.stat

            def root_stat(path, *args, **kwargs):
                res = real_stat(path, *args, **kwargs)
                if path == disk:
                    return SimpleNamespace(st_uid=0, st_mode=res.st_mode, st_size=res.st_size)
                return res

            return patch.object(Path, 'stat', autospec=True, side_effect=root_stat)

        cases = (
            ('repeated_already_grown', new_bytes, new_bytes, None, ProviderDenied('e2fsck failed'), False, new_bytes),
            ('repeated_open_failure', new_bytes, None, ProviderDenied('cannot open'), None, False, new_bytes),
            ('repeated_still_old_size', new_bytes, old_bytes, None, ProviderDenied('e2fsck failed'), True, old_bytes),
            ('fresh_open_failure', old_bytes, None, ProviderDenied('cannot open'), None, True, old_bytes),
        )
        for label, start_size, fs_bytes, open_err, e2fsck_err, expect_rolled_back, expect_size in cases:
            with self.subTest(case=label), TemporaryDirectory() as root:
                target = Path(root) / 'disk.crypt'
                target.write_bytes(b'')
                with target.open('r+b') as handle:
                    handle.truncate(start_size)
                target.chmod(0o600)
                grow = make_grow_backend(target, fs_bytes=fs_bytes, open_error=open_err, e2fsck_error=e2fsck_err)
                with root_stat_patch(target), patch('workspaces.volume_space.require'):
                    with self.assertRaises(DiskGrowFailed) as exc:
                        grow.grow_disk({}, old_bytes, new_bytes)
                self.assertEqual(exc.exception.rolled_back, expect_rolled_back)
                self.assertEqual(target.stat().st_size, expect_size)
