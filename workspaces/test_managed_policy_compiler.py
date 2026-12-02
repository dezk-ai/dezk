"""Deterministic normalized-policy application tests."""
from dataclasses import replace
from unittest import TestCase
from uuid import uuid4

from .firecracker import ProviderDenied
from .managed_policy_compiler import Dimension, NormalizedPolicy


class ManagedPolicyCompilerTests(TestCase):
    def setUp(self):
        self.tenant = str(uuid4())
        self.epoch = str(uuid4())
        self.subject = str(uuid4())
        self.base = NormalizedPolicy(
            self.tenant, self.epoch, self.subject, 1_000, 2_000, '1' * 64,
            (3, 7), (
                Dimension('browser', 'boolean', True),
                Dimension('destinations', 'destination-set', ['a.example', 'b.example']),
                Dimension('expiry', 'expiry', 10_000),
                Dimension('obligations', 'obligations', ['audit']),
                Dimension('operations', 'allowed-set', ['read', 'write']),
                Dimension('retention', 'retention', {'minimum_ms': 10, 'maximum_ms': 100}),
                Dimension('runs', 'ceiling', 10),
                Dimension('visibility', 'visibility', 'team'),
            ))

    def test_invalid_retention_and_unordered_values_fail_closed(self):
        with self.assertRaises(ProviderDenied):
            Dimension('retention', 'retention', {'minimum_ms': 101, 'maximum_ms': 100})
        with self.assertRaises(ProviderDenied):
            Dimension('operations', 'allowed-set', ['write', 'read'])
        with self.assertRaises(ProviderDenied):
            Dimension('operations', 'allowed-set', ['read', 'read'])

    def test_policy_rejects_stale_reevaluation_and_unordered_dimensions(self):
        with self.assertRaises(ProviderDenied):
            replace(self.base, next_reevaluation_ms=999).encode()
        with self.assertRaises(ProviderDenied):
            replace(self.base, dimensions=tuple(reversed(self.base.dimensions))).encode()
