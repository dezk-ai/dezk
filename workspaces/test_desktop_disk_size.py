"""Pinned desktop disk capacity and host ownership application guards.

These checks do not qualify filesystem capacity or encrypted guest isolation.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from .desktop_provider import DesktopBackend
from .encrypted_disks import EncryptedJailerBackend
from .firecracker import ProviderDenied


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
