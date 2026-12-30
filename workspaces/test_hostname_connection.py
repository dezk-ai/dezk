"""Hostile tests for generation-bound hostname connection authority metadata."""

from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from testing.hostname_state_test_support import SelectedHostnameStores
from .hostname_gateway import (
    HostnameConnectionDenied,
    HostnameConnectionError,
    HostnameConnectionStore,
)
from .hostname_mapping import HostnameMappingStore
from .hostname_policy import compile_policy
from .hostname_policy_binding import HostnamePolicyBindingStore


NOW = 2_000_000_000


def rule(hostname):
    return {"hostname": hostname, "protocol": "https", "ports": [443],
            "starts_at": None, "expires_at": None}


def compiled(*, expires_at=NOW + 300):
    return compile_policy({
        "schema": 1,
        "mode": "defaults-plus-team",
        "policy_revision": 1,
        "platform_revision": 1,
        "evaluated_at": NOW,
        "expires_at": expires_at,
        "company_defaults": [rule("portal.example.com")],
        "company_restrictions": [],
        "company_locks": [],
        "teams": [],
        "platform_denials": [],
        "mandatory_mediation": [],
    }, public_suffixes={"com"})


class HostnameConnectionTests(SelectedHostnameStores, unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.root.chmod(0o700)
        self.binding_store = HostnamePolicyBindingStore(
            self.root / "bindings.sqlite", initialize=True)
        self.addCleanup(self.binding_store.close)
        self.mapping_store = HostnameMappingStore(
            self.root / "mappings.sqlite", initialize=True, capacity=32)
        self.addCleanup(self.mapping_store.close)
        self.connection_store = HostnameConnectionStore(
            self.root / "connections.sqlite", initialize=True, capacity=16)
        self.addCleanup(self.connection_store.close)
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
        self.mapping = self.observe()

    def observe(self, *, policy=None, owner=None, generation=1, window=None,
                addresses=None, synthetic_number=1, now=NOW):
        policy = self.policy if policy is None else policy
        owner = self.owner if owner is None else owner
        window = self.window if window is None else window
        return self.mapping_store.observe(
            policy,
            self.binding_store,
            {
                "schema": 1,
                "hostname": "portal.example.com",
                "aliases": [],
                "addresses": (["8.8.8.8", "2606:4700:4700::1111"]
                              if addresses is None else addresses),
                "ttl": 60,
            },
            owner=owner,
            generation=generation,
            window=window,
            protocol="https",
            port=443,
            synthetic_ipv4=f"198.18.0.{synthetic_number}",
            synthetic_ipv6=f"fd76:6167:656e:7400::{synthetic_number}",
            now=now,
        )

    def open(self, *, connection_id=None, policy=None, owner=None, generation=1,
             window=None, destination=None, protocol="https", port=443, now=NOW):
        return self.connection_store.open(
            self.policy if policy is None else policy,
            self.binding_store,
            self.mapping_store,
            connection_id=str(uuid4()) if connection_id is None else connection_id,
            owner=self.owner if owner is None else owner,
            generation=generation,
            window=self.window if window is None else window,
            synthetic_destination=(self.mapping["synthetic_ipv4"]
                                   if destination is None else destination),
            protocol=protocol,
            port=port,
            now=now,
        )

    def require(self, connection, *, policy=None, owner=None, generation=1,
                window=None, protocol="https", port=443, now=NOW):
        return self.connection_store.require(
            self.policy if policy is None else policy,
            self.binding_store,
            self.mapping_store,
            connection["connection_id"],
            owner=self.owner if owner is None else owner,
            generation=generation,
            window=self.window if window is None else window,
            protocol=protocol,
            port=port,
            now=now,
        )

    def test_open_binds_synthetic_route_and_retained_upstreams(self):
        connection = self.open()
        ipv6_connection = self.open(destination=self.mapping["synthetic_ipv6"])
        self.assertFalse(connection["duplicate"])
        self.assertEqual(connection["mapping_digest"], self.mapping["mapping_digest"])
        self.assertEqual(connection["answer_digest"], self.mapping["answer_digest"])
        self.assertEqual(connection["upstream_addresses"],
                         ["8.8.8.8", "2606:4700:4700::1111"])
        self.assertEqual(connection["expires_at"], NOW + 60)
        self.assertEqual(self.require(connection)["hostname"], "portal.example.com")
        self.assertEqual(
            self.require(ipv6_connection)["synthetic_destination"],
            "fd76:6167:656e:7400::1",
        )

    def test_direct_real_ip_and_guessed_synthetic_bypass_are_denied(self):
        for destination in (
                "8.8.8.8", "2606:4700:4700::1111", "127.0.0.1",
                "198.18.0.99", "fd76:6167:656e:7400::99", "198.018.0.1"):
            with self.subTest(destination=destination), self.assertRaises(
                    HostnameConnectionDenied):
                self.open(destination=destination)
        self.assertEqual(self.selected_sql(self.connection_store,
            "SELECT count(*) FROM connections").fetchone()[0], 0)

    def test_synthetic_address_from_another_owner_is_denied(self):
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
        foreign_mapping = self.observe(
            owner=foreign, window=foreign_window, synthetic_number=2)
        with self.assertRaises(HostnameConnectionDenied):
            self.open(destination=foreign_mapping["synthetic_ipv4"])
        with self.assertRaises(HostnameConnectionDenied):
            self.open(
                owner=foreign,
                window=foreign_window,
                destination=self.mapping["synthetic_ipv4"],
            )

    def test_wrong_generation_window_protocol_and_port_are_denied(self):
        values = (
            {"generation": 2},
            {"window": str(uuid4())},
            {"protocol": "http"},
            {"protocol": "tcp"},
            {"port": 80},
            {"port": True},
        )
        for changes in values:
            with self.subTest(changes=changes), self.assertRaises(
                    HostnameConnectionDenied):
                self.open(**changes)

    def test_policy_expiry_invalidates_connection_authority(self):
        owner = {field: str(uuid4()) for field in ("tenant", "subject", "workspace")}
        window = str(uuid4())
        policy = compiled(expires_at=NOW + 10)
        self.binding_store.install(
            policy,
            owner=owner,
            generation=1,
            window=window,
            window_expires_at=NOW + 120,
            now=NOW,
        )
        mapping = self.observe(
            policy=policy, owner=owner, window=window, synthetic_number=3)
        connection = self.open(
            policy=policy,
            owner=owner,
            window=window,
            destination=mapping["synthetic_ipv4"],
        )
        with self.assertRaises(HostnameConnectionDenied):
            self.require(
                connection, policy=policy, owner=owner, window=window, now=NOW + 10)

    def test_rebinding_poison_invalidates_open_and_new_connections(self):
        # A denied re-resolution poisons the route (ADR 0026 amendment,
        # 2026-09-18: a changed public answer inside the TTL no longer does).
        connection = self.open()
        self.mapping_store.poison(
            self.policy, self.binding_store, owner=self.owner, generation=1, window=self.window,
            hostname=self.mapping["hostname"], protocol="https", port=443, now=NOW + 1)
        with self.assertRaises(HostnameConnectionDenied):
            self.require(connection, now=NOW + 1)
        with self.assertRaises(HostnameConnectionDenied):
            self.open(destination=self.mapping["synthetic_ipv4"], now=NOW + 1)

    def test_exact_open_and_terminal_replays_do_not_reopen(self):
        connection_id = str(uuid4())
        first = self.open(connection_id=connection_id)
        duplicate = self.open(connection_id=connection_id)
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["connection_digest"], first["connection_digest"])
        with self.assertRaises(HostnameConnectionError):
            self.open(connection_id=connection_id, now=NOW + 1)
        finished = self.connection_store.finish(
            connection_id,
            owner=self.owner,
            generation=1,
            window=self.window,
            outcome="closed",
            now=NOW + 2,
        )
        self.assertFalse(finished["duplicate"])
        repeated = self.connection_store.finish(
            connection_id,
            owner=self.owner,
            generation=1,
            window=self.window,
            outcome="closed",
            now=NOW + 2,
        )
        self.assertTrue(repeated["duplicate"])
        with self.assertRaises(HostnameConnectionError):
            self.connection_store.finish(
                connection_id,
                owner=self.owner,
                generation=1,
                window=self.window,
                outcome="failed",
                now=NOW + 2,
            )
        with self.assertRaises(HostnameConnectionDenied):
            self.require(first, now=NOW + 2)
        with self.assertRaises(HostnameConnectionError):
            self.open(connection_id=connection_id, now=NOW + 2)

    def test_terminal_rows_consume_capacity_without_replacement(self):
        self.connection_store.close()
        self.connection_store = HostnameConnectionStore(
            self.root / "small-connections.sqlite", initialize=True, capacity=1)
        self.addCleanup(self.connection_store.close)
        connection = self.open()
        self.connection_store.finish(
            connection["connection_id"],
            owner=self.owner,
            generation=1,
            window=self.window,
            outcome="closed",
            now=NOW + 1,
        )
        with self.assertRaisesRegex(HostnameConnectionDenied, "capacity"):
            self.open()
        row = self.selected_sql(self.connection_store,
            "SELECT state FROM connections").fetchone()
        self.assertEqual(row, ("terminal",))
        with self.subTest(store="memory"):
            from .hostname_state import memory_records
            memory_path = self.root / "memory-connections.sqlite"
            memory_connections = HostnameConnectionStore(
                memory_path, capacity=2,
                records=memory_records(
                    self.selected_records(memory_path, "connections", {"capacity": 2}),
                    "connections",
                ),
            )
            self.addCleanup(memory_connections.close)
            self.connection_store = memory_connections
            first = self.open()
            second = self.open()
            memory_connections.finish(
                first["connection_id"], owner=self.owner, generation=1,
                window=self.window, outcome="closed", now=NOW + 1)
            memory_connections.finish(
                second["connection_id"], owner=self.owner, generation=1,
                window=self.window, outcome="fenced", now=NOW + 1)
            third = self.open(now=NOW + 2)
            self.assertEqual(set(memory_connections.db.records._tables["rows"]),
                             {second["connection_id"], third["connection_id"]})
            with self.assertRaises(HostnameConnectionError):
                memory_connections.finish(
                    second["connection_id"], owner=self.owner, generation=1,
                    window=self.window, outcome="failed", now=NOW + 2)
            fourth = self.open(now=NOW + 2)
            self.assertEqual(set(memory_connections.db.records._tables["rows"]),
                             {third["connection_id"], fourth["connection_id"]})
            with self.assertRaisesRegex(HostnameConnectionDenied, "capacity"):
                self.open(now=NOW + 2)
            memory_connections.finish(
                third["connection_id"], owner=self.owner, generation=1,
                window=self.window, outcome="closed", now=NOW + 3)
            fifth = self.open(now=NOW + 3)
            self.assertEqual(set(memory_connections.db.records._tables["rows"]),
                             {fourth["connection_id"], fifth["connection_id"]})
            self.assertEqual(self.require(fourth, now=NOW + 3)["connection_id"],
                             fourth["connection_id"])

    def test_generation_transition_fences_old_active_records(self):
        old = self.open()
        replacement_window = str(uuid4())
        self.binding_store.install(
            self.policy,
            owner=self.owner,
            generation=2,
            window=replacement_window,
            window_expires_at=NOW + 120,
            now=NOW + 1,
        )
        replacement_mapping = self.observe(
            generation=2,
            window=replacement_window,
            synthetic_number=2,
            now=NOW + 1,
        )
        current = self.open(
            generation=2,
            window=replacement_window,
            destination=replacement_mapping["synthetic_ipv4"],
            now=NOW + 1,
        )
        with self.assertRaises(HostnameConnectionDenied):
            self.require(old, now=NOW + 1)
        row = self.selected_sql(self.connection_store,
            "SELECT body,state FROM connections WHERE connection_id=?",
            (old["connection_id"],),
        ).fetchone()
        self.assertEqual(row[1], "terminal")
        self.assertIn('"terminal_outcome":"fenced"', row[0])
        self.assertEqual(self.require(
            current,
            generation=2,
            window=replacement_window,
            now=NOW + 1,
        )["generation"], 2)

    def test_fence_terminalizes_every_connection_and_is_idempotent(self):
        first = self.open()
        second = self.open()
        result = self.connection_store.fence(
            owner=self.owner, generation=1, now=NOW + 1)
        self.assertEqual(result, {"fenced": 2, "generation": 1, "duplicate": False})
        repeated = self.connection_store.fence(
            owner=self.owner, generation=1, now=NOW + 1)
        self.assertEqual(repeated, {"fenced": 0, "generation": 1, "duplicate": True})
        for connection in (first, second):
            with self.assertRaises(HostnameConnectionDenied):
                self.require(connection, now=NOW + 1)
        with self.assertRaises(HostnameConnectionDenied):
            self.open(now=NOW + 1)

    def test_finish_hides_guessed_and_cross_owner_connections(self):
        connection = self.open()
        foreign = {**self.owner, "subject": str(uuid4())}
        for connection_id, owner in ((str(uuid4()), self.owner),
                                     (connection["connection_id"], foreign)):
            with self.subTest(connection_id=connection_id), self.assertRaises(
                    HostnameConnectionDenied):
                self.connection_store.finish(
                    connection_id,
                    owner=owner,
                    generation=1,
                    window=self.window,
                    outcome="uncertain",
                    now=NOW + 1,
                )

if __name__ == "__main__":
    unittest.main()
