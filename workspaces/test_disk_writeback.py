import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from .disk_writeback import disk_writeback_profile, parse_mountinfo
from .encrypted_disks import EncryptedJailerBackend
from .firecracker import JailerBackend, ProviderDenied


def mount(identifier, device, point, *, filesystem="ext4", options="rw,relatime",
          super_options="rw,data=ordered"):
    return (f"{identifier} 1 {device} / {point} {options} - "
            f"{filesystem} /dev/synthetic {super_options}\n")


class DiskWritebackProfileTests(SimpleTestCase):
    control = "/srv/agent-platform/control"
    disks = "/srv/agent-platform-disks"

    @staticmethod
    def devices(control, disks):
        values = {
            "/srv/agent-platform/control": os.makedev(*map(int, control.split(":"))),
            "/srv/agent-platform-disks": os.makedev(*map(int, disks.split(":"))),
        }
        return lambda path: SimpleNamespace(st_dev=values[str(path)])

    def test_exact_separate_filesystem_is_accepted(self):
        raw = (mount(10, "8:1", "/srv/agent-platform")
               + mount(11, "8:2", self.disks, filesystem="xfs", super_options="rw"))
        profile = disk_writeback_profile(
            self.control, self.disks, mountinfo=raw, stat_path=self.devices("8:1", "8:2"))
        self.assertEqual(profile, {
            "schema": 1,
            "mode": "separate-filesystem-v1",
            "control_mount": 10,
            "disk_mount": 11,
            "disk_device": "8:2",
            "filesystem": "xfs",
        })

    def test_shared_ext4_data_writeback_is_accepted(self):
        raw = mount(10, "8:1", "/srv", super_options="rw,data=writeback")
        profile = disk_writeback_profile(
            self.control, self.disks, mountinfo=raw, stat_path=self.devices("8:1", "8:1"))
        self.assertEqual(profile["mode"], "ext4-data-writeback-v1")
        self.assertEqual(profile["control_mount"], profile["disk_mount"])


    def test_read_only_unknown_and_device_mismatch_are_denied(self):
        cases = (
            (mount(10, "8:1", "/srv/agent-platform")
             + mount(11, "8:2", self.disks, options="ro,relatime"), "8:1", "8:2"),
            (mount(10, "8:1", "/srv/agent-platform")
             + mount(11, "8:2", self.disks, filesystem="btrfs"), "8:1", "8:2"),
            (mount(10, "8:1", "/srv/agent-platform")
             + mount(11, "8:2", self.disks), "8:1", "8:3"),
        )
        for raw, control_device, disk_device in cases:
            with self.subTest(raw=raw), self.assertRaises(ProviderDenied):
                disk_writeback_profile(
                    self.control, self.disks, mountinfo=raw,
                    stat_path=self.devices(control_device, disk_device))

    def test_parser_is_closed_and_decodes_mount_points(self):
        parsed = parse_mountinfo(mount(10, "8:1", "/srv/with\\040space"))
        self.assertEqual(str(parsed[0].point), "/srv/with space")
        for raw in ("", "not mount info", mount(10, "8:1", "/srv") * 2):
            with self.subTest(raw=raw), self.assertRaises(ProviderDenied):
                parse_mountinfo(raw)

    def test_same_directory_is_denied_even_with_writeback(self):
        with self.assertRaises(ProviderDenied):
            disk_writeback_profile(
                self.control, self.control,
                mountinfo=mount(10, "8:1", "/srv", super_options="rw,data=writeback"),
                stat_path=lambda path: SimpleNamespace(st_dev=os.makedev(8, 1)))


class DiskWritebackBackendTests(SimpleTestCase):
    def test_backend_uses_external_disk_root_and_revalidates_before_identity(self):
        backend = JailerBackend.__new__(JailerBackend)
        backend.root = Path("/srv/agent-platform/control")
        backend.disk_root = Path("/srv/agent-platform-disks")
        backend.require_disk_writeback_isolation = True
        state = {"owner": {"workspace": "workspace"}, "disk_generation": 3, "uid": 1000}
        with patch("workspaces.disk_writeback.disk_writeback_profile",
                   return_value={"disk_device": "8:2"}) as checked:
            self.assertEqual(backend.disk(state), Path("/srv/agent-platform-disks/workspace-3.ext4"))
            backend.disk = Mock()
            disk = backend.disk.return_value
            disk.is_file.return_value = True
            disk.is_symlink.return_value = False
            disk.stat.return_value = SimpleNamespace(
                st_uid=1000, st_size=64 * 1024 * 1024,
                st_mode=0o100600, st_dev=os.makedev(8, 2), st_ino=4)
            self.assertEqual(backend.disk_identity(state)["device"], os.makedev(8, 2))
        checked.assert_called_once_with(backend.root, backend.disk_root)

    def test_encrypted_identity_denies_mount_replacement(self):
        backend = EncryptedJailerBackend.__new__(EncryptedJailerBackend)
        backend.require_disk_writeback_isolation = True
        backend.disk = Mock()
        backend.envelope = Mock(return_value={"handle": "key"})
        backend._check_disk_writeback = Mock(return_value={"disk_device": "8:2"})
        disk = backend.disk.return_value
        disk.is_file.return_value = True
        disk.is_symlink.return_value = False
        disk.stat.return_value = SimpleNamespace(
            st_uid=0, st_size=backend.DISK_BYTES, st_mode=0o100600,
            st_dev=os.makedev(8, 3), st_ino=4)
        with self.assertRaisesRegex(ProviderDenied, "writeback isolation"):
            backend.disk_identity({})
