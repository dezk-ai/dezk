"""Fresh wire/profile refusals; no database or stopped-writer proof is doubled here."""
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from .alert_selection import _check_fresh_profile, _fresh_exclusion
from .firecracker import ProviderDenied


class FreshAlertRefusalTests(TestCase):
    def test_shape_compatible_fences_and_a_root_lock_are_not_complete_exclusion(self):
        from scripts.test_current_database_creation import FakeFreshDatabasePreparation
        candidates = (None, True, FakeFreshDatabasePreparation(), SimpleNamespace(require_current=lambda: None),
                      SimpleNamespace(require_current=lambda: None, duplicate_state_lock=lambda state: 3))
        for candidate in candidates:
            with self.subTest(candidate=type(candidate).__name__), self.assertRaises(ProviderDenied):
                _fresh_exclusion(candidate, Path('/tmp/not-an-admitted-state'))

    def test_fresh_consumer_compares_exact_bytes_while_legacy_shape_stays_unchanged(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'profile'
            path.write_bytes(b'private profile bytes')
            descriptor = os.open(path, os.O_RDONLY)
            try:
                selected = dict(schema=2, fresh=dict(profile_sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
                _check_fresh_profile(selected, descriptor)
                path.write_bytes(b'changed profile bytes')
                with self.assertRaises(ValueError):
                    _check_fresh_profile(selected, descriptor)
                _check_fresh_profile(dict(schema=1), descriptor)
                # docs/editions.md: an open tree holds no further receipt, so a schema 1 or 4 selection refuses.
                from unittest.mock import patch
                from .alert_selection import checked_selection
                with patch('workspaces.edition.open_tree', return_value=True):
                    for schema in (1, 4):
                        with self.subTest(schema=schema), self.assertRaises(ValueError):
                            checked_selection(dict(schema=schema), Path(directory), 1)
            finally:
                os.close(descriptor)
