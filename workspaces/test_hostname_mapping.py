"""Hostile tests for bounded synthetic hostname mapping metadata."""

from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from testing.hostname_state_test_support import SelectedHostnameStores
from .hostname_mapping import (
    HostnameMappingDenied,
    HostnameMappingError,
    HostnameMappingStore,
)
from .hostname_policy import compile_policy
from .hostname_policy_binding import HostnamePolicyBindingStore
from tempfile import TemporaryDirectory
from unittest import TestCase
from .hostname_mapping import SyntheticAddressAllocationError, SyntheticAddressAllocator


NOW = 2_000_000_000


def rule(hostname):
    return {"hostname": hostname, "protocol": "https", "ports": [443],
            "starts_at": None, "expires_at": None}


def compiled(mode="defaults-plus-team", hostname="portal.example.com"):
    return compile_policy({
        "schema": 1,
        "mode": mode,
        "policy_revision": 1,
        "platform_revision": 1,
        "evaluated_at": NOW,
        "expires_at": NOW + 300,
        "company_defaults": [rule(hostname)],
        "company_restrictions": [],
        "company_locks": [],
        "teams": [],
        "platform_denials": [],
        "mandatory_mediation": [],
    }, public_suffixes={"com"})


def observation(hostname="portal.example.com", *, aliases=(), addresses=None, ttl=300):
    return {
        "schema": 1,
        "hostname": hostname,
        "aliases": list(aliases),
        "addresses": ["8.8.8.8", "2606:4700:4700::1111"]
        if addresses is None else list(addresses),
        "ttl": ttl,
    }


class HostnameMappingTests(SelectedHostnameStores, unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.root.chmod(0o700)
        self.binding_store = HostnamePolicyBindingStore(
            self.root / "bindings.sqlite", initialize=True)
        self.addCleanup(self.binding_store.close)
        self.mapping_store = HostnameMappingStore(
            self.root / "mappings.sqlite", initialize=True, capacity=8)
        self.addCleanup(self.mapping_store.close)
        self.owner = {field: str(uuid4()) for field in ("tenant", "subject", "workspace")}
        self.window = str(uuid4())
        self.policy = compiled()
        self.binding_store.install(
            self.policy,
            owner=self.owner,
            generation=1,
            window=self.window,
            window_expires_at=NOW + 120,
            now=NOW,
        )

    def observe(self, value=None, *, owner=None, generation=1, window=None,
                policy=None, synthetic_ipv4="198.18.0.1", synthetic_ipv6="fd76:6167:656e:7400::1",
                now=NOW):
        return self.mapping_store.observe(
            self.policy if policy is None else policy,
            self.binding_store,
            observation() if value is None else value,
            owner=self.owner if owner is None else owner,
            generation=generation,
            window=self.window if window is None else window,
            protocol="https",
            port=443,
            synthetic_ipv4=synthetic_ipv4,
            synthetic_ipv6=synthetic_ipv6,
            now=now,
        )

    def require(self, mapping, *, owner=None, generation=1, window=None,
                policy=None, now=NOW):
        return self.mapping_store.require(
            self.policy if policy is None else policy,
            self.binding_store,
            mapping["mapping_digest"],
            owner=self.owner if owner is None else owner,
            generation=generation,
            window=self.window if window is None else window,
            now=now,
        )

    def test_same_window_renewal_preserves_mapping_without_extending_its_ttl(self):
        mapping = self.observe()
        self.binding_store.renew(self.policy, owner=self.owner, generation=1,
            window=self.window, window_expires_at=NOW + 180, now=NOW + 1)
        current = self.require(mapping, now=NOW + 2)
        self.assertEqual(current['mapping_digest'], mapping['mapping_digest'])
        self.assertEqual(current['expires_at'], mapping['expires_at'])
        repeated = self.observe(now=NOW + 2)
        self.assertTrue(repeated['duplicate'])
        self.assertEqual(repeated['expires_at'], mapping['expires_at'])
        with self.assertRaises(HostnameMappingDenied):
            self.require(mapping, now=mapping['expires_at'])

    def test_window_closure_still_denies_mapping_after_renewal(self):
        mapping = self.observe()
        self.binding_store.renew(self.policy, owner=self.owner, generation=1,
            window=self.window, window_expires_at=NOW + 180, now=NOW + 1)
        self.binding_store.close_window(owner=self.owner, generation=1, window=self.window)
        with self.assertRaises(HostnameMappingDenied):
            self.require(mapping, now=NOW + 2)

    def test_mapping_binds_complete_authority_and_caps_ttl(self):
        mapping = self.observe(observation(ttl=3600))
        self.assertEqual(mapping["ttl"], 60)
        self.assertEqual(mapping["dns_expires_at"], NOW + 60)
        self.assertEqual(mapping["expires_at"], NOW + 60)
        self.assertEqual(mapping["owner"], self.owner)
        self.assertEqual(mapping["generation"], 1)
        self.assertEqual(mapping["window"], self.window)
        self.assertEqual(mapping["policy_digest"], self.policy["digest"])
        self.assertEqual(self.require(mapping)["answer_digest"], mapping["answer_digest"])

    def test_short_window_and_policy_expiries_bound_mapping(self):
        short_window = str(uuid4())
        self.binding_store.install(
            self.policy, owner=self.owner, generation=2, window=short_window,
            window_expires_at=NOW + 10, now=NOW)
        mapping = self.observe(
            generation=2, window=short_window,
            synthetic_ipv4="198.18.0.2", synthetic_ipv6="fd76:6167:656e:7400::2")
        self.assertEqual(mapping["expires_at"], NOW + 10)
        with self.assertRaises(HostnameMappingDenied):
            self.require(mapping, generation=2, window=short_window, now=NOW + 10)

    def test_exact_retry_is_idempotent_without_ttl_extension(self):
        first = self.observe(observation(ttl=60))
        second = self.observe(observation(ttl=600), now=NOW + 20)
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["mapping_digest"], first["mapping_digest"])
        self.assertEqual(second["expires_at"], first["expires_at"])

    def test_policy_denial_and_stale_binding_fail_before_mapping(self):
        denied = compiled(mode="none")
        with self.assertRaises(HostnameMappingDenied):
            self.observe(policy=denied)
        with self.assertRaises(HostnameMappingDenied):
            self.observe(window=str(uuid4()))
        self.assertEqual(self.selected_sql(self.mapping_store,
            "SELECT count(*) FROM mappings").fetchone()[0], 0)

    def test_private_special_and_transition_addresses_are_denied(self):
        addresses = (
            "0.0.0.0", "10.0.0.1", "100.64.0.1", "127.0.0.1", "169.254.1.1",
            "192.0.2.1", "198.18.0.1", "224.0.0.1", "240.0.0.1", "::", "::1",
            "fc00::1", "fe80::1", "ff00::1", "2001:db8::1", "::ffff:8.8.8.8",
            "2002:0808:0808::1", "2001:0000:4136:e378:8000:63bf:3fff:fdd2",
        )
        for address in addresses:
            with self.subTest(address=address), self.assertRaises(HostnameMappingError):
                self.observe(observation(addresses=[address]))

    def test_cname_chain_is_bounded_loop_free_and_not_an_alias_grant(self):
        aliases = ("edge_name.example.net", "shared.cdn.example.net")
        mapping = self.observe(observation(aliases=aliases))
        self.assertEqual(mapping["aliases"], list(aliases))
        with self.assertRaises(HostnameMappingDenied):
            self.observe(
                observation(hostname="edge_name.example.net"),
                synthetic_ipv4="198.18.0.2",
                synthetic_ipv6="fd76:6167:656e:7400::2",
            )
        invalid = (
            observation(aliases=("portal.example.com",)),
            observation(aliases=("one.example.net", "one.example.net")),
            observation(aliases=tuple(f"{index}.example.net" for index in range(9))),
            observation(aliases=("bad/name.example.net",)),
        )
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(HostnameMappingError):
                self.observe(value)

    def test_a_changed_public_answer_keeps_the_live_mapping_and_replaces_it_after_expiry(self):
        """ADR 0026 amendment (2026-09-18): a lookup inside the TTL that answers
        another public address changes nothing (connections use the pinned
        upstream), and after expiry the changed answer replaces the mapping
        under the route's own synthetic pair. A private answer still poisons
        the route through ``poison``."""
        mapping = self.observe()
        kept = self.observe(observation(addresses=["1.1.1.1"]), now=NOW + 1)
        self.assertEqual((kept["duplicate"], kept["upstream_addresses"]),
                         (True, ["8.8.8.8", "2606:4700:4700::1111"]))
        self.assertEqual(self.require(mapping, now=NOW + 1)["mapping_digest"], mapping["mapping_digest"])
        with self.assertRaisesRegex(HostnameMappingError, "another synthetic mapping"):
            self.observe(
                observation(addresses=["1.1.1.1"]),
                synthetic_ipv4="198.18.0.2",
                synthetic_ipv6="fd76:6167:656e:7400::2",
                now=NOW + 2,
            )
        renewed = self.observe(observation(addresses=["1.1.1.1"]), now=NOW + 61)
        self.assertEqual((renewed["duplicate"], renewed["upstream_addresses"], renewed["synthetic_ipv4"]),
                         (False, ["1.1.1.1"], "198.18.0.1"))
        with self.assertRaises(HostnameMappingDenied):
            self.require(mapping, now=NOW + 61)
        self.assertEqual(self.require(renewed, now=NOW + 61)["upstream_addresses"], ["1.1.1.1"])
        self.assertEqual(sorted(state for state, in self.selected_sql(self.mapping_store,
            "SELECT state FROM mappings")), ["active", "retired"])
        self.mapping_store.poison(
            self.policy, self.binding_store, owner=self.owner, generation=1, window=self.window,
            hostname="portal.example.com", protocol="https", port=443, now=NOW + 62)
        with self.assertRaises(HostnameMappingDenied):
            self.require(renewed, now=NOW + 62)
        with self.assertRaises(HostnameMappingDenied):
            self.observe(observation(addresses=["1.1.1.1"]), now=NOW + 63)
        replacement_window = str(uuid4())
        self.binding_store.install(
            self.policy, owner=self.owner, generation=2, window=replacement_window,
            window_expires_at=NOW + 120, now=NOW + 61)
        replacement = self.observe(
            observation(addresses=["1.1.1.1"]),
            generation=2,
            window=replacement_window,
            synthetic_ipv4="198.18.0.3",
            synthetic_ipv6="fd76:6167:656e:7400::3",
            now=NOW + 61,
        )
        self.assertEqual(self.require(
            replacement, generation=2, window=replacement_window, now=NOW + 61
        )["upstream_addresses"], ["1.1.1.1"])

    def test_new_mapping_after_ttl_requires_fresh_synthetic_addresses(self):
        old = self.observe(observation(ttl=1))
        new = self.observe(
            observation(addresses=["1.1.1.1"], ttl=10),
            synthetic_ipv4="198.18.0.2",
            synthetic_ipv6="fd76:6167:656e:7400::2",
            now=NOW + 1,
        )
        self.assertNotEqual(old["mapping_digest"], new["mapping_digest"])
        with self.assertRaises(HostnameMappingDenied):
            self.require(old, now=NOW + 1)
        self.assertEqual(self.require(new, now=NOW + 1)["upstream_addresses"], ["1.1.1.1"])

    def test_synthetic_addresses_are_bounded_and_never_reused(self):
        mapping = self.observe(observation(ttl=1))
        for ipv4, ipv6 in (("8.8.8.8", "fd76:6167:656e:7400::2"),
                           ("198.18.0.2", "2606:4700:4700::1111"),
                           ("198.18.0.0", "fd76:6167:656e:7400::2")):
            with self.subTest(ipv4=ipv4, ipv6=ipv6), self.assertRaises(HostnameMappingError):
                self.observe(synthetic_ipv4=ipv4, synthetic_ipv6=ipv6)
        with self.assertRaisesRegex(HostnameMappingError, "another synthetic mapping"):
            self.observe(
                observation(addresses=["1.1.1.1"]),
                synthetic_ipv4=mapping["synthetic_ipv4"],
                synthetic_ipv6="fd76:6167:656e:7400::2",
                now=NOW,
            )

    def test_synthetic_address_cannot_be_reused_by_another_owner(self):
        mapping = self.observe()
        foreign = {field: str(uuid4()) for field in ("tenant", "subject", "workspace")}
        foreign_window = str(uuid4())
        self.binding_store.install(
            self.policy,
            owner=foreign,
            generation=1,
            window=foreign_window,
            window_expires_at=NOW + 120,
            now=NOW,
        )
        with self.assertRaisesRegex(HostnameMappingError, "already bound"):
            self.observe(
                owner=foreign,
                window=foreign_window,
                synthetic_ipv4=mapping["synthetic_ipv4"],
                synthetic_ipv6="fd76:6167:656e:7400::2",
            )

    def test_cross_owner_and_guessed_mapping_are_uniformly_denied(self):
        mapping = self.observe()
        foreign = {**self.owner, "subject": str(uuid4())}
        messages = set()
        for changes in ({"owner": foreign}, {"window": str(uuid4())}, {"generation": 2}):
            with self.subTest(changes=changes), self.assertRaises(
                    HostnameMappingDenied) as caught:
                self.require(mapping, **changes)
            messages.add(str(caught.exception))
        fake = {**mapping, "mapping_digest": "0" * 64}
        with self.assertRaises(HostnameMappingDenied) as caught:
            self.require(fake)
        messages.add(str(caught.exception))
        self.assertEqual(messages, {"Hostname mapping unavailable."})
        with self.assertRaises(HostnameMappingDenied):
            self.require(mapping, generation=True)

    def test_new_generation_retires_old_mapping_and_stale_generation_cannot_observe(self):
        old = self.observe()
        new_window = str(uuid4())
        self.binding_store.install(
            self.policy, owner=self.owner, generation=2, window=new_window,
            window_expires_at=NOW + 120, now=NOW)
        with self.assertRaises(HostnameMappingDenied):
            self.require(old)
        new = self.observe(
            generation=2,
            window=new_window,
            synthetic_ipv4="198.18.0.2",
            synthetic_ipv6="fd76:6167:656e:7400::2",
        )
        with self.assertRaises(HostnameMappingDenied):
            self.observe(
                generation=1,
                synthetic_ipv4="198.18.0.3",
                synthetic_ipv6="fd76:6167:656e:7400::3",
            )
        self.assertEqual(self.require(new, generation=2, window=new_window)["generation"], 2)

    def test_capacity_exhaustion_does_not_replace_existing_mapping(self):
        self.mapping_store.close()
        path = self.root / "small.sqlite"
        self.mapping_store = HostnameMappingStore(path, initialize=True, capacity=2)
        self.addCleanup(self.mapping_store.close)
        first = self.observe()
        second_policy = compiled(mode="allow-all")
        second_window = str(uuid4())
        self.binding_store.install(
            second_policy, owner=self.owner, generation=2, window=second_window,
            window_expires_at=NOW + 120, now=NOW)
        second = self.observe(
            observation(hostname="second.example.com"),
            policy=second_policy,
            generation=2,
            window=second_window,
            synthetic_ipv4="198.18.0.2",
            synthetic_ipv6="fd76:6167:656e:7400::2",
        )
        third_window = str(uuid4())
        self.binding_store.install(
            second_policy, owner=self.owner, generation=3, window=third_window,
            window_expires_at=NOW + 120, now=NOW)
        with self.assertRaisesRegex(HostnameMappingDenied, "capacity"):
            self.observe(
                observation(hostname="third.example.com"),
                policy=second_policy,
                generation=3,
                window=third_window,
                synthetic_ipv4="198.18.0.3",
                synthetic_ipv6="fd76:6167:656e:7400::3",
            )
        self.assertEqual(self.selected_sql(self.mapping_store,
            "SELECT count(*) FROM mappings").fetchone()[0], 2)
        self.assertEqual(
            sorted(row[0] for row in self.selected_sql(self.mapping_store,
                "SELECT state FROM mappings").fetchall()),
            ["active", "retired"],
        )
        with self.assertRaises(HostnameMappingDenied):
            self.require(first)
        with self.assertRaises(HostnameMappingDenied):
            self.require(
                second, policy=second_policy, generation=2, window=second_window)

    def test_rebound_history_consumes_capacity_until_future_compaction(self):
        self.mapping_store.close()
        self.mapping_store = HostnameMappingStore(
            self.root / "rebound-capacity.sqlite", initialize=True, capacity=1)
        self.addCleanup(self.mapping_store.close)
        self.observe()
        self.mapping_store.poison(
            self.policy, self.binding_store, owner=self.owner, generation=1, window=self.window,
            hostname="portal.example.com", protocol="https", port=443, now=NOW + 1)
        replacement_window = str(uuid4())
        self.binding_store.install(
            self.policy, owner=self.owner, generation=2, window=replacement_window,
            window_expires_at=NOW + 120, now=NOW + 1)
        with self.assertRaisesRegex(HostnameMappingDenied, "capacity"):
            self.observe(
                observation(addresses=["1.1.1.1"]),
                generation=2,
                window=replacement_window,
                synthetic_ipv4="198.18.0.2",
                synthetic_ipv6="fd76:6167:656e:7400::2",
                now=NOW + 1,
            )
        self.assertEqual(self.selected_sql(self.mapping_store,
            "SELECT state FROM mappings").fetchone()[0], "rebound")


# --- Merged from workspaces/test_hostname_synthetic_allocator.py ---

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
