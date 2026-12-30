from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from .hostname_state import memory_records
from testing.hostname_state_test_support import SelectedHostnameStores
from .address_egress import (
    AddressEgressAuditDenied,
    AddressEgressAuditStore,
)


class AddressEgressAuditStoreTests(SelectedHostnameStores, TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.root.chmod(0o700)
        self.path = self.root / "connections.sqlite3"
        self.store = AddressEgressAuditStore(
            self.path, initialize=True, capacity=2)
        self.addCleanup(self.store.close)
        self.context = {
            "owner": {
                field: str(uuid4())
                for field in ("tenant", "subject", "workspace")
            },
            "generation": 4,
        }

    def decision(self, *, result="allow", reason="allowed", port=443):
        return {
            "schema": 1,
            "policy_digest": "a" * 64,
            "address": "203.0.113.8",
            "address_class": "public",
            "protocol": "tcp",
            "port": port,
            "rule": {
                "cidr": "203.0.113.0/24",
                "protocol": "tcp",
                "port_start": port,
                "port_end": port,
                "starts_at": None,
                "expires_at": None,
            },
            "decision": result,
            "reason": reason,
        }

    def test_reserve_precedes_one_exact_terminal_outcome(self):
        attempt = self.store.reserve(self.context, self.decision(), now=10)
        self.assertIsNone(self.store.records()[0]["outcome"])
        self.assertEqual(
            self.store.finish(attempt, outcome="closed", bytes_relayed=25),
            {"finished": True, "duplicate": False},
        )
        record = self.store.records()[0]
        self.assertEqual(record["attempt"], attempt)
        self.assertEqual(record["tenant"], self.context["owner"]["tenant"])
        self.assertEqual(record["address"], "203.0.113.8")
        self.assertEqual(record["rule"]["cidr"], "203.0.113.0/24")
        self.assertEqual(record["outcome"], "closed")
        self.assertEqual(record["bytes"], 25)
        self.assertTrue(
            self.store.finish(
                attempt, outcome="closed", bytes_relayed=25)["duplicate"])

    def test_capacity_denies_without_evicting_prior_records(self):
        for port in (80, 443):
            attempt = self.store.reserve(
                self.context, self.decision(port=port), now=10)
            self.store.finish(attempt, outcome="connect-failed", bytes_relayed=0)
        with self.assertRaisesRegex(
                AddressEgressAuditDenied, "capacity unavailable"):
            self.store.reserve(
                self.context, self.decision(port=8080), now=10)
        self.assertEqual(
            [record["port"] for record in self.store.records()], [80, 443])

    def test_denial_metadata_is_human_readable_and_contains_no_payload(self):
        # ADR 0026 amendment of 2026-11-12: the generation child keeps its attempts in memory and
        # writes only a denial durably; self.store reads the same durable records.
        memory = AddressEgressAuditStore(self.path, capacity=2, records=memory_records(
            self.selected_records(self.path, "address-audit", {"capacity": 2}), "address-audit"))
        self.addCleanup(memory.close)
        allowed = memory.reserve(self.context, self.decision(port=80), now=11)
        memory.finish(allowed, outcome="closed", bytes_relayed=9)
        attempt = memory.reserve(
            self.context,
            self.decision(result="deny", reason="restricted"),
            now=11,
        )
        memory.finish(attempt, outcome="denied", bytes_relayed=0)
        self.assertEqual([(r["attempt"], r["outcome"]) for r in memory.records()],
                         [(allowed, "closed"), (attempt, "denied")])
        [record] = self.store.records()
        self.assertEqual((record["attempt"], record["outcome"], record["bytes"]), (attempt, "denied", 0))
        self.assertEqual(record["decision"], "deny")
        self.assertEqual(record["reason"], "restricted")
        self.assertNotIn("payload", record)
        self.assertNotIn("credential", record)
        self.assertEqual(self.store.fence_pending(), {"fenced": True, "attempts": 0})
        with self.subTest(memory_capacity="evicts_oldest_terminal_and_enforces_active"):
            from .hostname_state import HostnameOperation as Op
            third = memory.reserve(self.context, self.decision(port=8080), now=12)
            self.assertEqual([(r["attempt"], r["outcome"]) for r in memory.records()],
                             [(attempt, "denied"), (third, None)])
            fourth = memory.reserve(self.context, self.decision(port=8443), now=12)
            self.assertEqual([(r["attempt"], r["outcome"]) for r in memory.records()],
                             [(third, None), (fourth, None)])
            with self.assertRaisesRegex(AddressEgressAuditDenied, "capacity unavailable"):
                memory.reserve(self.context, self.decision(port=9000), now=12)
            memory.finish(third, outcome="closed", bytes_relayed=5)
            fifth = memory.reserve(self.context, self.decision(port=9000), now=12)
            self.assertEqual([(r["attempt"], r["outcome"]) for r in memory.records()],
                             [(fourth, None), (fifth, None)])
            memory.finish(fourth, outcome="closed", bytes_relayed=6)
            before_rollback = [(r["attempt"], r["outcome"]) for r in memory.records()]
            sample_insert = memory.db.records._tables["rows"][fifth]["insert"]
            rollback_attempt = str(uuid4())
            with self.assertRaisesRegex(RuntimeError, "abort"), memory.db.records.transaction():
                memory.db.records.command(
                    Op.ADDRESS_AUDIT_RESERVE_ATTEMPTS_INSERT,
                    (rollback_attempt,) + sample_insert[1:],
                )
                raise RuntimeError("abort")
            self.assertEqual([(r["attempt"], r["outcome"]) for r in memory.records()],
                             before_rollback)
            self.assertEqual([(r["attempt"], r["outcome"]) for r in self.store.records()],
                             [(attempt, "denied")])

    def test_process_fence_finalizes_every_pending_attempt(self):
        first = self.store.reserve(self.context, self.decision(port=80), now=12)
        second = self.store.reserve(self.context, self.decision(port=443), now=12)
        self.store.finish(first, outcome="closed", bytes_relayed=7)
        self.assertEqual(
            self.store.fence_pending(), {"fenced": True, "attempts": 1})
        records = {record["attempt"]: record for record in self.store.records()}
        self.assertEqual(records[first]["outcome"], "closed")
        self.assertEqual(records[first]["bytes"], 7)
        self.assertEqual(records[second]["outcome"], "fenced")
        self.assertIsNone(records[second]["bytes"])
