"""Connector provider table validation fails closed on malformed or commercial entries."""
import os
from pathlib import Path
import tempfile
from unittest import TestCase

from .connector_host import provider_table
from testing.edition_test_support import as_open_edition
from .firecracker import ProviderDenied


class SharedConnectorHostTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.uid = os.geteuid()
        provider = 'example'
        self.configs = {
            provider: {'provider': provider, 'socket': str(self.root / f'{provider}.sock'),
                       'audit': str(self.root / 'audit.sock'), 'custody': str(self.root / 'custody.sock'),
                       'authority': str(self.root / 'authority.sock'),
                       'quota': {'database': str(self.root / f'{provider}-quota.db'),
                                 'limits': {provider: 100}},
                       'call_log': str(self.root / f'{provider}-calls.db'),
                       'allowed_uid': self.uid},
        }

    def test_invalid_tables_are_refused_before_opening_provider_state(self):
        entry = next(iter(self.configs.values()))
        cases = [{}, {entry['provider']: {**entry, 'extra': True}},
                 {'unknown': entry},
                 {'gitlab': {**entry, 'provider': 'gitlab'}}]
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                provider_table(value)
        # docs/editions.md: a connector service that no registered connector kind gives is refused.
        with as_open_edition(), self.assertRaisesRegex(ProviderDenied, 'Invalid connector provider table'):
            provider_table(self.configs)
        self.assertFalse((self.root / f"{entry['provider']}-quota.db").exists())
