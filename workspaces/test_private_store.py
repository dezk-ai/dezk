"""The shared private SQLite store opener (D3)."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from .connector_service import QuotaLedger
from .firecracker import ProviderDenied
from .private_store import open_private_store


class PrivateStoreTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.root.chmod(0o700)
        self.path = self.root / 'store.db'


    def test_refuses_an_unsafe_directory_file_link_or_missing_store(self):
        with self.assertRaises(FileNotFoundError):
            open_private_store(self.path, initialize=False)
        open_private_store(self.path, initialize=True).close()
        self.path.chmod(0o640)
        with self.assertRaisesRegex(ProviderDenied, 'Private store required'):
            open_private_store(self.path, initialize=False)
        self.path.chmod(0o600)
        os.link(self.path, self.root / 'second')
        with self.assertRaisesRegex(ProviderDenied, 'Private store required'):
            open_private_store(self.path, initialize=False)
        (self.root / 'second').unlink()
        link = self.root / 'link.db'
        link.symlink_to(self.path)
        with self.assertRaisesRegex(ProviderDenied, 'Private store required'):
            open_private_store(link, initialize=False)
        with self.assertRaises(FileExistsError):
            open_private_store(link, initialize=True)
        self.root.chmod(0o750)
        with self.assertRaisesRegex(ProviderDenied, 'Private store directory required'):
            open_private_store(self.path, initialize=False)


    def test_a_store_that_masked_group_and_other_bits_now_needs_exactly_0600(self):
        """A store opener accepted any owner-only mode, such as 0700."""
        open_private_store(self.path, initialize=True).close()
        self.path.chmod(0o700)
        with self.assertRaisesRegex(ProviderDenied, 'Private store required'):
            open_private_store(self.path, initialize=False)
        self.path.chmod(0o600)
        open_private_store(self.path, initialize=False).close()

    def test_translate_names_the_steps_whose_os_error_becomes_a_refusal(self):
        missing = self.root / 'absent' / 'store.db'
        with self.assertRaises(FileNotFoundError):
            open_private_store(missing, initialize=False)
        with self.assertRaisesRegex(ProviderDenied, 'Private store directory required'):
            open_private_store(missing, initialize=False, translate=('directory',))
        with self.assertRaisesRegex(ProviderDenied, 'Private store required'):
            open_private_store(self.path, initialize=False, translate=('file',))
        open_private_store(self.path, initialize=True).close()
        with self.assertRaisesRegex(ProviderDenied, 'Private store required'):
            open_private_store(self.path, initialize=True, translate=('create',))
        with self.assertRaises(ValueError):
            open_private_store(self.path, initialize=False, translate=('parent',))
