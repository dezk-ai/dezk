"""Tests for durable generation-local synthetic address allocation."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from testing.hostname_state_test_support import SelectedHostnameStores
from .hostname_mapping import (
    SyntheticAddressAllocationError,
    SyntheticAddressAllocator,
)


class SyntheticAddressAllocatorTests(SelectedHostnameStores, TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.root.chmod(0o700)
        self.path = self.root / "allocations.sqlite3"
        self.context = "a" * 64
        self.allocator = SyntheticAddressAllocator(
            self.path, context_digest=self.context, initialize=True, capacity=2)
        self.addCleanup(self.allocator.close)
        self.window = str(uuid4())

    def test_exact_route_replays_and_distinct_routes_never_share_addresses(self):
        first = self.allocator("one.example.com", 3, self.window)
        self.assertEqual(first, self.allocator("one.example.com", 3, self.window))
        second = self.allocator("two.example.com", 3, self.window)
        self.assertEqual(first["synthetic_ipv4"], "198.18.0.1")
        self.assertEqual(second["synthetic_ipv4"], "198.18.0.2")
        self.assertNotEqual(first["synthetic_ipv6"], second["synthetic_ipv6"])

    def test_restart_preserves_allocation_and_capacity_fails_closed(self):
        first = self.allocator("one.example.com", 3, self.window)
        self.allocator.close()
        self.allocator = SyntheticAddressAllocator(
            self.path, context_digest=self.context, capacity=2)
        self.assertEqual(first, self.allocator("one.example.com", 3, self.window))
        self.allocator("two.example.com", 3, self.window)
        with self.assertRaisesRegex(SyntheticAddressAllocationError, "capacity"):
            self.allocator("three.example.com", 3, self.window)

    def test_context_or_route_conflict_is_denied(self):
        with self.assertRaisesRegex(
                SyntheticAddressAllocationError, "configuration changed"):
            SyntheticAddressAllocator(
                self.path, context_digest="b" * 64, capacity=2)
        for hostname, generation, window in (
                ("127.0.0.1", 3, self.window),
                ("one.example.com", 0, self.window),
                ("one.example.com", 3, "wrong")):
            with self.subTest(hostname=hostname, generation=generation, window=window), \
                    self.assertRaises(SyntheticAddressAllocationError):
                self.allocator(hostname, generation, window)
