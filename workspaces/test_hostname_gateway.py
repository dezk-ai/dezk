"""Hostile tests for durable hostname gateway dial coordination."""

from pathlib import Path
import json
import tempfile
import unittest
from uuid import uuid4

from testing.hostname_state_test_support import SelectedHostnameStores
from .hostname_state import memory_records
from .hostname_gateway import (
    HostnameConnectionDenied,
    HostnameConnectionStore,
    HostnameGatewayAuditDenied,
    HostnameGatewayAuditStore,
    HostnameGatewayCoordinator,
    HostnameGatewayDenied,
    HostnameGatewayError,
    HostnameGatewayUncertain,
    _attempt_body,
    _dial_request,
    _record,
)
from .hostname_mapping import HostnameMappingStore
from .hostname_policy import compile_policy
from .hostname_policy_binding import HostnamePolicyBindingStore
import socket
import threading
from unittest import TestCase
from .http_request_head import MAX_REQUEST_HEAD, RequestHeadUnobservable, host_name, read_request_head


NOW = 2_000_000_000


def rule(hostname):
    return {"hostname": hostname, "protocol": "https", "ports": [443],
            "starts_at": None, "expires_at": None}


def compiled():
    return compile_policy({
        "schema": 1,
        "mode": "defaults-plus-team",
        "policy_revision": 1,
        "platform_revision": 1,
        "evaluated_at": NOW,
        "expires_at": NOW + 300,
        "company_defaults": [rule("portal.example.com"), rule("private.example.com")],
        "company_restrictions": [],
        "company_locks": [],
        "teams": [],
        "platform_denials": [],
        "mandatory_mediation": [],
    }, public_suffixes={"com"})


class Dialer:
    def __init__(self):
        self.mode = "connected"
        self.dial_calls = []
        self.reconcile_calls = []
        self.results = {}

    @staticmethod
    def result(request, status, *, receipt=None, upstream_address=None):
        return {
            "schema": 1,
            "idempotency_key": request["idempotency_key"],
            "request_digest": request["request_digest"],
            "status": status,
            "upstream_address": (request["upstream_address"]
                                 if upstream_address is None else upstream_address),
            "protocol": request["protocol"],
            "port": request["port"],
            "receipt": receipt,
        }

    def reconcile(self, request):
        self.reconcile_calls.append(request)
        return self.results.get(
            request["idempotency_key"], self.result(request, "absent"))

    def dial(self, request):
        self.dial_calls.append(request)
        if self.mode == "substitute":
            return self.result(
                request,
                "connected",
                receipt=str(uuid4()),
                upstream_address="9.9.9.9",
            )
        if self.mode in {"failed", "unknown"}:
            return self.result(request, self.mode)
        result = self.result(request, "connected", receipt=str(uuid4()))
        self.results[request["idempotency_key"]] = result
        if self.mode == "loss":
            raise RuntimeError("dial response was lost")
        if self.mode == "crash":
            raise SystemExit("coordinator crashed after committed dial")
        return result

    @staticmethod
    def close(request, receipt):
        return {
            "schema": 1,
            "idempotency_key": request["idempotency_key"],
            "request_digest": request["request_digest"],
            "receipt": receipt,
            "close_receipt": str(uuid4()),
            "status": "closed",
        }


class PacketLifecycle:
    def __init__(self):
        self.acquires = []
        self.releases = []

    def acquire(self, policy, attempt):
        self.acquires.append((policy, attempt["connection_id"], attempt["generation"]))
        return {"connection_id": attempt["connection_id"]}

    def release(self, attempt):
        self.releases.append((attempt["connection_id"], attempt["generation"]))
        return {"released": True}


class HostnameGatewayTests(SelectedHostnameStores, unittest.TestCase):
    reuse_hostname_connections = True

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
            self.root / "connections.sqlite", initialize=True, capacity=32)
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
        self.mapping = self.mapping_store.observe(
            self.policy,
            self.binding_store,
            {
                "schema": 1,
                "hostname": "portal.example.com",
                "aliases": [],
                "addresses": ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"],
                "ttl": 60,
            },
            owner=self.owner,
            generation=1,
            window=self.window,
            protocol="https",
            port=443,
            synthetic_ipv4="198.18.0.1",
            synthetic_ipv6="fd76:6167:656e:7400::1",
            now=NOW,
        )
        self.dialer = Dialer()
        self.audit_store = HostnameGatewayAuditStore(
            self.root / "gateway-audit.sqlite", initialize=True, capacity=32)
        self.addCleanup(self.audit_store.close)
        self.gateway_path = self.root / "gateway.sqlite"
        self.gateway = HostnameGatewayCoordinator(
            self.gateway_path,
            self.connection_store,
            self.mapping_store,
            self.binding_store,
            self.audit_store,
            self.dialer,
            initialize=True,
            capacity=16,
        )
        self.addCleanup(self.gateway.close)

    def prepare(self, *, attempt_id=None, connection_id=None, destination=None, now=NOW):
        return self.gateway.prepare(
            self.policy,
            attempt_id=str(uuid4()) if attempt_id is None else attempt_id,
            connection_id=str(uuid4()) if connection_id is None else connection_id,
            owner=self.owner,
            generation=1,
            window=self.window,
            synthetic_destination=(self.mapping["synthetic_ipv4"]
                                   if destination is None else destination),
            protocol="https",
            port=443,
            now=now,
        )

    def execute(self, attempt, *, now=NOW):
        return self.gateway.execute(
            self.policy,
            attempt["attempt_id"],
            owner=self.owner,
            generation=1,
            window=self.window,
            now=now,
        )

    def test_normal_dial_uses_one_retained_address_and_exact_route(self):
        # The prepare step moves its reserved row to prepared and deletes nothing.
        from unittest.mock import patch
        from workspaces import hostname_gateway
        from workspaces.hostname_state import HostnameOperation as HostnameOp
        real = hostname_gateway._hostname_execute
        ran = []
        with patch.object(hostname_gateway, '_hostname_execute', lambda db, op, *args: ran.append(op) or real(db, op, *args)):
            attempt = self.prepare()
        self.assertIn(HostnameOp.GATEWAY_PREPARE_ATTEMPTS_INSERT, ran)
        self.assertNotIn(HostnameOp.GATEWAY_RELEASE_RESERVATION_RESERVATIONS_DELETE, ran)
        connected = self.execute(attempt)
        self.assertEqual(connected["state"], "connected")
        self.assertFalse(connected["duplicate"])
        self.assertEqual(len(self.dialer.dial_calls), 1)
        request = self.dialer.dial_calls[0]
        self.assertEqual(request["idempotency_key"], attempt["attempt_id"])
        self.assertEqual(request["upstream_address"], "1.1.1.1")
        self.assertIn(request["upstream_address"], self.mapping["upstream_addresses"])
        self.assertEqual((request["protocol"], request["port"]), ("https", 443))
        terminal = self.gateway.finish(
            attempt["attempt_id"],
            owner=self.owner,
            generation=1,
            window=self.window,
            outcome="closed",
            now=NOW + 1,
        )
        self.assertEqual(terminal["terminal_outcome"], "closed")
        with self.assertRaises(HostnameConnectionDenied):
            self.connection_store.require(
                self.policy,
                self.binding_store,
                self.mapping_store,
                attempt["connection_id"],
                owner=self.owner,
                generation=1,
                window=self.window,
                protocol="https",
                port=443,
                now=NOW + 1,
            )

    def test_a_fenced_relay_finishes_its_attempt(self):
        """2026-10-03: a relay fenced by its window was refused at completion
        ("Invalid gateway completion outcome") and its attempt stayed connected."""
        attempt = self.prepare()
        self.execute(attempt)
        terminal = self.gateway.finish(
            attempt["attempt_id"], owner=self.owner, generation=1, window=self.window,
            outcome="fenced", now=NOW + 1)
        self.assertEqual(terminal["terminal_outcome"], "fenced")
        with self.assertRaises(HostnameGatewayError):
            self.gateway.finish(attempt["attempt_id"], owner=self.owner, generation=1,
                                window=self.window, outcome="expired", now=NOW + 1)

    def test_a_fresh_attempt_reads_its_audit_evidence_once_per_check_point(self):
        from unittest.mock import patch
        attempt = self.prepare()
        with patch.object(self.audit_store, "require_bound", wraps=self.audit_store.require_bound) as audit, \
                patch.object(self.connection_store, "require", wraps=self.connection_store.require) as route:
            connected = self.execute(attempt)
        self.assertEqual(connected["state"], "connected")
        # Before admission and right before the dial; the route is still
        # validated before the dial and confirmed after it.
        self.assertEqual(audit.call_count, 2)
        self.assertEqual(route.call_count, 3)
        self.assertEqual(len(self.dialer.dial_calls), 1)

    def test_packet_lifecycle_wraps_exact_dial_and_close_once(self):
        self.gateway.close()
        packet = PacketLifecycle()
        self.gateway = HostnameGatewayCoordinator(
            self.gateway_path,
            self.connection_store,
            self.mapping_store,
            self.binding_store,
            self.audit_store,
            self.dialer,
            packet_lifecycle=packet,
            capacity=16,
        )
        self.addCleanup(self.gateway.close)
        attempt = self.prepare()
        self.execute(attempt)
        replay = self.execute(attempt, now=NOW + 1)
        self.assertTrue(replay["duplicate"])
        self.assertEqual(packet.acquires, [
            (self.policy, attempt["connection_id"], 1),
            (self.policy, attempt["connection_id"], 1),
        ])
        self.gateway.finish(
            attempt["attempt_id"], owner=self.owner, generation=1,
            window=self.window, outcome="closed", now=NOW + 1)
        self.assertEqual(packet.releases, [(attempt["connection_id"], 1)])

    def test_direct_ip_request_never_reaches_dialer_or_leaves_reservation(self):
        # ADR 0026 amendment of 2026-11-12: the generation child keeps the gateway, connection and
        # audit state in memory, and writes a denial, and only a denial or uncertain outcome, durably.
        durable = {"gateway": self.gateway, "connections": self.connection_store,
                   "gateway-audit": self.audit_store}

        def records(path, kind, capacity=32):
            return memory_records(self.selected_records(path, kind, {"capacity": capacity}), kind)

        connections = HostnameConnectionStore(
            self.root / "connections.sqlite", capacity=32,
            records=records(self.root / "connections.sqlite", "connections"))
        self.addCleanup(connections.close)
        audit = HostnameGatewayAuditStore(
            self.root / "gateway-audit.sqlite", capacity=32,
            records=records(self.root / "gateway-audit.sqlite", "gateway-audit"))
        self.addCleanup(audit.close)
        self.gateway = HostnameGatewayCoordinator(
            self.gateway_path, connections, self.mapping_store, self.binding_store, audit,
            self.dialer, capacity=16, records=records(self.gateway_path, "gateway", 16))
        self.addCleanup(self.gateway.close)
        self.prepare()
        attempt_id = str(uuid4())
        connection_id = str(uuid4())
        with self.assertRaises(HostnameGatewayDenied):
            self.prepare(
                attempt_id=attempt_id,
                connection_id=connection_id,
                destination="8.8.8.8",
            )
        self.assertEqual(self.dialer.dial_calls, [])
        self.assertEqual([row["state"] for row in self.gateway.db.records._tables["rows"].values()],
                         ["prepared"])
        self.assertEqual(len(connections.db.records._tables["rows"]), 1)
        evidence = audit.inspect(attempt_id)
        self.assertEqual((evidence["state"], evidence["terminal"]["outcome"]),
                         ("terminal", "denied"))
        for kind, table in (("gateway", "gateway_attempts"), ("connections", "connections")):
            self.assertEqual(self.selected_sql(durable[kind],
                f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(self.selected_sql(durable["gateway-audit"],
            "SELECT attempt_id,state,terminal::jsonb->>'outcome' FROM gateway_events").fetchall(),
            [(attempt_id, "terminal", "denied")])
        # Note: the open store maps only an observation with a public upstream; it takes no address check
        # of a caller, so the former option is an unknown argument.
        from .hostname_mapping import (HostnameMappingError, _mapping_authority, _mapping_body,
                                       _normalized_observation)
        observation = {"schema": 1, "hostname": "private.example.com", "aliases": [], "addresses": [], "ttl": 60}
        mapped = dict(owner=self.owner, generation=1, window=self.window, protocol="https", port=443,
                      synthetic_ipv4="198.18.0.2", synthetic_ipv6="fd76:6167:656e:7400::2", now=NOW)
        with self.assertRaisesRegex(HostnameMappingError, "Invalid resolver address set"):
            self.mapping_store.observe(self.policy, self.binding_store, observation, **mapped)
        with self.assertRaises(TypeError):
            self.mapping_store.observe(self.policy, self.binding_store, observation, **mapped,
                                       addresses_accepted=lambda addresses: not addresses)
        # Note: a mapping with no public upstream that reaches the store another way is refused
        # by the connection store before it records a connection: the reservation is released and the audit
        # records the denial.
        binding, decision, hostname, now = _mapping_authority(
            self.policy, self.binding_store, observation, **{key: mapped[key] for key in (
                "owner", "generation", "window", "protocol", "port", "now")})
        # The store itself refuses a mapping body whose upstreams are not public, unique and in order, or empty.
        for case, upstreams in enumerate((["10.0.0.1"], ["93.184.216.35", "93.184.216.34"],
                                          ["93.184.216.34", "93.184.216.34"], [])):
            with self.subTest(case=case), self.assertRaises(HostnameMappingError):
                self.mapping_store._insert(self.policy, self.binding_store, _mapping_body(
                    binding, decision, hostname, _normalized_observation(hostname, [], upstreams, 60),
                    synthetic_ipv4=mapped["synthetic_ipv4"], synthetic_ipv6=mapped["synthetic_ipv6"], now=now,
                    synthetic_ipv4_network=str(self.mapping_store.synthetic_ipv4_network),
                    synthetic_ipv6_network=str(self.mapping_store.synthetic_ipv6_network)), NOW)
        empty = self.mapping_store._persist(self.policy, self.binding_store, _mapping_body(
            binding, decision, hostname, _normalized_observation(hostname, [], [], 60),
            synthetic_ipv4=mapped["synthetic_ipv4"], synthetic_ipv6=mapped["synthetic_ipv6"], now=now,
            synthetic_ipv4_network=str(self.mapping_store.synthetic_ipv4_network),
            synthetic_ipv6_network=str(self.mapping_store.synthetic_ipv6_network)), NOW)
        empty_attempt = str(uuid4())
        with self.assertRaises(HostnameGatewayDenied):
            self.prepare(attempt_id=empty_attempt, destination=empty["synthetic_ipv4"])
        self.assertEqual(self.dialer.dial_calls, [])
        self.assertEqual([row["state"] for row in self.gateway.db.records._tables["rows"].values()],
                         ["prepared"])
        bodies = [(json.loads(row["body"]), row["state"]) for row in connections.db.records._tables["rows"].values()]
        self.assertEqual(sorted((body["hostname"], state, body["terminal_outcome"]) for body, state in bodies),
                         [("portal.example.com", "active", None)])
        evidence = audit.inspect(empty_attempt)
        self.assertEqual((evidence["state"], evidence["terminal"]["outcome"]), ("terminal", "denied"))
        # A stored attempt with no upstream address refuses in the coordinator's own check; the shape check that an
        # extension's coordinator may use instead admits it.
        stored = self.gateway._load(self.prepare()["attempt_id"])
        body = {key: value for key, value in stored.items() if key != "attempt_digest"}
        body["upstream_address"] = None
        body["request_digest"] = _dial_request(body)["request_digest"]
        with self.assertRaisesRegex(HostnameGatewayError, "Invalid gateway upstream address"):
            self.gateway.checked_attempt(_record(body))
        self.assertIsNone(_attempt_body(_record(body))["upstream_address"])

    def test_generation_change_between_prepare_and_dial_fences_attempt(self):
        attempt = self.prepare()
        replacement_window = str(uuid4())
        self.binding_store.install(
            self.policy,
            owner=self.owner,
            generation=2,
            window=replacement_window,
            window_expires_at=NOW + 120,
            now=NOW + 1,
        )
        with self.assertRaises(HostnameGatewayDenied):
            self.execute(attempt, now=NOW + 1)
        self.assertEqual(self.dialer.dial_calls, [])
        stored = self.gateway._load(attempt["attempt_id"])
        self.assertEqual((stored["state"], stored["terminal_outcome"]),
                         ("terminal", "fenced"))

    def test_hostile_dialer_address_substitution_records_uncertain(self):
        self.dialer.mode = "substitute"
        attempt = self.prepare()
        with self.assertRaises(HostnameGatewayUncertain):
            self.execute(attempt)
        self.assertEqual(self.dialer.dial_calls[0]["upstream_address"], "1.1.1.1")
        stored = self.gateway._load(attempt["attempt_id"])
        self.assertEqual((stored["state"], stored["terminal_outcome"]),
                         ("terminal", "uncertain"))

    def test_response_loss_reconciles_without_duplicate_dial(self):
        self.dialer.mode = "loss"
        attempt = self.prepare()
        connected = self.execute(attempt)
        self.assertEqual(connected["state"], "connected")
        self.assertEqual(len(self.dialer.dial_calls), 1)
        repeat = self.execute(attempt, now=NOW + 1)
        self.assertTrue(repeat["duplicate"])
        self.assertEqual(len(self.dialer.dial_calls), 1)
        evidence = self.audit_store.inspect(attempt["attempt_id"])
        self.assertEqual(evidence["state"], "bound")
        self.assertEqual(evidence["binding_digest"], attempt["audit_digest"])

    def test_crash_after_committed_dial_recovers_by_reconcile_only(self):
        self.dialer.mode = "crash"
        attempt = self.prepare()
        with self.assertRaises(SystemExit):
            self.execute(attempt)
        self.assertEqual(self.gateway._load(attempt["attempt_id"])["state"], "started")
        self.gateway.close()
        self.gateway = HostnameGatewayCoordinator(
            self.gateway_path,
            self.connection_store,
            self.mapping_store,
            self.binding_store,
            self.audit_store,
            self.dialer,
            capacity=16,
        )
        self.addCleanup(self.gateway.close)
        connected = self.execute(attempt, now=NOW + 1)
        self.assertEqual(connected["state"], "connected")
        self.assertTrue(connected["duplicate"])
        self.assertEqual(len(self.dialer.dial_calls), 1)

    def test_failed_and_unknown_dials_have_exact_terminal_outcomes(self):
        for mode, expected_exception, expected_outcome in (
                ("failed", None, "failed"),
                ("unknown", HostnameGatewayUncertain, "uncertain")):
            with self.subTest(mode=mode):
                self.dialer.mode = mode
                attempt = self.prepare()
                if expected_exception is None:
                    result = self.execute(attempt)
                    self.assertEqual(result["terminal_outcome"], expected_outcome)
                else:
                    with self.assertRaises(expected_exception):
                        self.execute(attempt)
                stored = self.gateway._load(attempt["attempt_id"])
                self.assertEqual((stored["state"], stored["terminal_outcome"]),
                                 ("terminal", expected_outcome))

    def test_capacity_denial_occurs_before_connection_open(self):
        self.gateway.close()
        small_path = self.root / "small-gateway.sqlite"
        self.gateway = HostnameGatewayCoordinator(
            small_path,
            self.connection_store,
            self.mapping_store,
            self.binding_store,
            self.audit_store,
            self.dialer,
            initialize=True,
            capacity=1,
        )
        self.addCleanup(self.gateway.close)
        self.prepare()
        connections_before = self.selected_sql(self.connection_store,
            "SELECT count(*) FROM connections").fetchone()[0]
        denied_attempt = str(uuid4())
        with self.assertRaisesRegex(HostnameGatewayDenied, "capacity"):
            self.prepare(attempt_id=denied_attempt)
        self.assertEqual(self.selected_sql(self.connection_store,
            "SELECT count(*) FROM connections").fetchone()[0], connections_before)
        self.assertEqual(self.selected_sql(self.gateway,
            "SELECT count(*) FROM gateway_attempts WHERE state='reserved'").fetchone()[0], 0)
        evidence = self.audit_store.inspect(denied_attempt)
        self.assertEqual((evidence["state"], evidence["terminal"]["outcome"]),
                         ("terminal", "denied"))
        with self.subTest(store="memory"):
            conn_path = self.root / "mem-connections.sqlite"
            audit_path = self.root / "mem-audit.sqlite"
            gw_path = self.root / "mem-gateway.sqlite"
            durable_audit = HostnameGatewayAuditStore(audit_path, initialize=True, capacity=2)
            self.addCleanup(durable_audit.close)

            def mem_records(path, kind, cap=2):
                return memory_records(self.selected_records(path, kind, {"capacity": cap}), kind)

            mem_connections = HostnameConnectionStore(
                conn_path, capacity=2, records=mem_records(conn_path, "connections"))
            self.addCleanup(mem_connections.close)
            mem_audit = HostnameGatewayAuditStore(
                audit_path, capacity=2, records=mem_records(audit_path, "gateway-audit"))
            self.addCleanup(mem_audit.close)
            mem_gateway = HostnameGatewayCoordinator(
                gw_path, mem_connections, self.mapping_store, self.binding_store, mem_audit,
                self.dialer, capacity=2, records=mem_records(gw_path, "gateway"))
            self.addCleanup(mem_gateway.close)
            self.gateway = mem_gateway
            for offset in range(3):
                attempt = self.prepare(now=NOW + offset)
                self.execute(attempt, now=NOW + offset)
                mem_gateway.finish(
                    attempt["attempt_id"], owner=self.owner, generation=1,
                    window=self.window, outcome="closed", now=NOW + offset + 1)
            denied_id = str(uuid4())
            with self.assertRaises(HostnameGatewayDenied):
                self.prepare(attempt_id=denied_id, destination="8.8.8.8", now=NOW + 4)
            failed = self.prepare(now=NOW + 4)
            mem_gateway.abort(
                failed["attempt_id"], owner=self.owner, generation=1,
                window=self.window, now=NOW + 4)
            active1 = self.prepare(now=NOW + 5)
            self.prepare(now=NOW + 5)
            with self.assertRaises(HostnameGatewayDenied):
                self.prepare(now=NOW + 5)
            self.assertEqual(len(mem_gateway.db.records._tables["rows"]), 2)
            self.assertEqual(len(mem_audit.db.records._tables["rows"]), 2)
            self.assertEqual(len(mem_connections.db.records._tables["rows"]), 2)
            self.assertEqual(self.execute(active1, now=NOW + 5)["state"], "connected")
            mem_gateway.finish(
                active1["attempt_id"], owner=self.owner, generation=1,
                window=self.window, outcome="closed", now=NOW + 6)
            before_rollback = dict(mem_audit.db.records._tables["rows"])
            from .hostname_state import HostnameOperation as HostnameOp
            with self.assertRaisesRegex(RuntimeError, "abort"), mem_audit.db.records.transaction():
                mem_audit.db.records.command(
                    HostnameOp.GATEWAY_AUDIT_RESERVE_EVENTS_INSERT,
                    (str(uuid4()), str(uuid4()), self.owner["workspace"], "{}", "0" * 64),
                )
                raise RuntimeError("abort")
            self.assertEqual(mem_audit.db.records._tables["rows"], before_rollback)
            active3 = self.prepare(now=NOW + 6)
            self.assertEqual(active3["state"], "prepared")
            self.assertEqual(
                self.selected_sql(
                    durable_audit,
                    "SELECT attempt_id,state,terminal::jsonb->>'outcome' FROM gateway_events",
                ).fetchall(),
                [(denied_id, "terminal", "denied")],
            )

    def test_prepare_retry_recovers_a_durable_pre_admission_reservation(self):
        attempt_id = str(uuid4())
        connection_id = str(uuid4())
        state = self.gateway._reserve(attempt_id, connection_id, self.owner, 1)
        self.assertEqual(state, "new")
        prepared = self.prepare(attempt_id=attempt_id, connection_id=connection_id)
        self.assertEqual(prepared["state"], "prepared")
        self.assertEqual(self.selected_sql(self.gateway,
            "SELECT count(*) FROM gateway_attempts WHERE state='reserved'").fetchone()[0], 0)
        self.assertEqual(self.selected_sql(self.connection_store,
            "SELECT count(*) FROM connections").fetchone()[0], 1)

    def test_terminal_cross_store_crash_recovers_with_persisted_time(self):
        attempt = self.prepare()
        self.execute(attempt)
        original_replace = self.gateway._replace
        crashed = {"value": False}

        def crash_before_gateway_terminal(current, **values):
            if values["state"] == "terminal" and not crashed["value"]:
                crashed["value"] = True
                raise SystemExit("crash after connection terminal record")
            return original_replace(current, **values)

        self.gateway._replace = crash_before_gateway_terminal
        with self.assertRaises(SystemExit):
            self.gateway.finish(
                attempt["attempt_id"],
                owner=self.owner,
                generation=1,
                window=self.window,
                outcome="closed",
                now=NOW + 2,
            )
        self.gateway._replace = original_replace
        intent = self.gateway._load(attempt["attempt_id"])
        self.assertEqual((intent["state"], intent["observed_at"]),
                         ("finishing", NOW + 2))
        audit = self.audit_store.inspect(attempt["attempt_id"])
        self.assertEqual((audit["state"], audit["terminal"]["outcome"]),
                         ("terminal", "closed"))
        recovered = self.gateway.finish(
            attempt["attempt_id"],
            owner=self.owner,
            generation=1,
            window=self.window,
            outcome="closed",
            now=NOW + 9,
        )
        self.assertTrue(recovered["duplicate"])
        self.assertEqual(recovered["observed_at"], NOW + 2)
        self.assertEqual(recovered["state"], "terminal")

    def test_audit_binding_contains_exact_digests_without_raw_upstream(self):
        attempt = self.prepare()
        evidence = self.audit_store.inspect(attempt["attempt_id"])
        binding = evidence["binding"]
        self.assertEqual(evidence["state"], "bound")
        self.assertEqual(binding["owner"], self.owner)
        self.assertEqual((binding["generation"], binding["window"]), (1, self.window))
        for field in (
                "policy_digest", "binding_digest", "connection_digest", "mapping_digest",
                "request_digest", "upstream_digest", "expiry_digest"):
            self.assertEqual(len(binding[field]), 64)
        self.assertEqual((binding["protocol"], binding["port"]), ("https", 443))
        self.assertEqual(binding["expires_at"], NOW + 60)
        retained = " ".join(value for row in self.selected_sql(self.audit_store,
            "SELECT reservation,binding,coalesce(terminal,'') FROM gateway_events").fetchall()
                            for value in row)
        self.assertNotIn("1.1.1.1", retained)
        self.assertNotIn("8.8.8.8", retained)
        self.execute(attempt)
        terminal = self.gateway.finish(
            attempt["attempt_id"],
            owner=self.owner,
            generation=1,
            window=self.window,
            outcome="closed",
            now=NOW + 1,
        )
        evidence = self.audit_store.inspect(attempt["attempt_id"])
        self.assertEqual(evidence["terminal"]["outcome"], "closed")
        self.assertEqual(evidence["terminal"]["observed_at"], NOW + 1)
        self.assertEqual(len(evidence["terminal"]["dial_receipt_digest"]), 64)
        self.assertNotIn(terminal["dial_receipt"], str(evidence))

    def test_audit_capacity_denies_before_gateway_or_connection_reservation(self):
        self.gateway.close()
        self.audit_store.close()
        self.audit_store = HostnameGatewayAuditStore(
            self.root / "small-audit.sqlite", initialize=True, capacity=1)
        self.addCleanup(self.audit_store.close)
        self.audit_store.reserve(
            attempt_id=str(uuid4()),
            connection_id=str(uuid4()),
            owner=self.owner,
            generation=1,
            window=self.window,
            synthetic_destination=self.mapping["synthetic_ipv4"],
            protocol="https",
            port=443,
            now=NOW,
        )
        self.gateway = HostnameGatewayCoordinator(
            self.root / "audit-capacity-gateway.sqlite",
            self.connection_store,
            self.mapping_store,
            self.binding_store,
            self.audit_store,
            self.dialer,
            initialize=True,
            capacity=16,
        )
        self.addCleanup(self.gateway.close)
        with self.assertRaises(HostnameGatewayDenied):
            self.prepare()
        self.assertEqual(self.selected_sql(self.connection_store,
            "SELECT count(*) FROM connections").fetchone()[0], 0)
        self.assertEqual(self.selected_sql(self.gateway,
            "SELECT count(*) FROM gateway_attempts WHERE state='reserved'").fetchone()[0], 0)
        self.assertEqual(self.dialer.dial_calls, [])

    def test_crash_after_audit_reservation_replays_original_evidence_time(self):
        attempt_id = str(uuid4())
        connection_id = str(uuid4())
        reserved = self.audit_store.reserve(
            attempt_id=attempt_id,
            connection_id=connection_id,
            owner=self.owner,
            generation=1,
            window=self.window,
            synthetic_destination=self.mapping["synthetic_ipv4"],
            protocol="https",
            port=443,
            now=NOW,
        )
        self.assertEqual(reserved["state"], "reserved")
        prepared = self.prepare(
            attempt_id=attempt_id,
            connection_id=connection_id,
            now=NOW + 1,
        )
        self.assertEqual(prepared["created_at"], NOW)
        evidence = self.audit_store.inspect(attempt_id)
        self.assertEqual(evidence["reserved_at"], NOW)
        self.assertEqual(evidence["state"], "bound")

    def test_missing_or_tampered_bound_audit_evidence_denies_before_dial(self):
        attempt = self.prepare()
        self.selected_sql(self.audit_store,
            "UPDATE gateway_events SET binding_digest=? WHERE attempt_id=?",
            ("0" * 64, attempt["attempt_id"]),
        )
        with self.assertRaises(HostnameGatewayDenied):
            self.execute(attempt)
        self.assertEqual(self.dialer.dial_calls, [])

    def test_audit_store_capacity_is_durable_and_fail_closed(self):
        self.audit_store.close()
        path = self.root / "one-audit.sqlite"
        self.audit_store = HostnameGatewayAuditStore(path, initialize=True, capacity=1)
        self.addCleanup(self.audit_store.close)
        values = {
            "attempt_id": str(uuid4()),
            "connection_id": str(uuid4()),
            "owner": self.owner,
            "generation": 1,
            "window": self.window,
            "synthetic_destination": self.mapping["synthetic_ipv4"],
            "protocol": "https",
            "port": 443,
            "now": NOW,
        }
        first = self.audit_store.reserve(**values)
        repeated = self.audit_store.reserve(**{**values, "now": NOW + 1})
        self.assertEqual(first["reservation_digest"], repeated["reservation_digest"])
        with self.assertRaises(HostnameGatewayAuditDenied):
            self.audit_store.reserve(
                **{**values, "attempt_id": str(uuid4()),
                   "connection_id": str(uuid4())})

    def test_policy_change_after_connected_attempt_does_not_redial(self):
        attempt = self.prepare()
        self.execute(attempt)
        replacement_window = str(uuid4())
        self.binding_store.install(
            self.policy,
            owner=self.owner,
            generation=2,
            window=replacement_window,
            window_expires_at=NOW + 120,
            now=NOW + 1,
        )
        with self.assertRaises(HostnameGatewayDenied):
            self.execute(attempt, now=NOW + 1)
        self.assertEqual(len(self.dialer.dial_calls), 1)
        self.assertEqual(self.gateway._load(
            attempt["attempt_id"])["terminal_outcome"], "fenced")

    def test_policy_change_before_crash_reconciliation_fences_committed_dial(self):
        self.dialer.mode = "crash"
        attempt = self.prepare()
        with self.assertRaises(SystemExit):
            self.execute(attempt)
        replacement_window = str(uuid4())
        self.binding_store.install(
            self.policy,
            owner=self.owner,
            generation=2,
            window=replacement_window,
            window_expires_at=NOW + 120,
            now=NOW + 1,
        )
        with self.assertRaises(HostnameGatewayDenied):
            self.execute(attempt, now=NOW + 1)
        self.assertEqual(len(self.dialer.dial_calls), 1)
        stored = self.gateway._load(attempt["attempt_id"])
        self.assertEqual((stored["state"], stored["terminal_outcome"]),
                         ("terminal", "fenced"))

    def test_attempt_and_completion_replays_are_exact(self):
        attempt_id = str(uuid4())
        connection_id = str(uuid4())
        first = self.prepare(attempt_id=attempt_id, connection_id=connection_id)
        second = self.prepare(
            attempt_id=attempt_id, connection_id=connection_id, now=NOW + 1)
        self.assertTrue(second["duplicate"])
        self.assertEqual(first["attempt_digest"], second["attempt_digest"])
        self.execute(first)
        finished = self.gateway.finish(
            attempt_id,
            owner=self.owner,
            generation=1,
            window=self.window,
            outcome="closed",
            now=NOW + 1,
        )
        repeated = self.gateway.finish(
            attempt_id,
            owner=self.owner,
            generation=1,
            window=self.window,
            outcome="closed",
            now=NOW + 1,
        )
        self.assertFalse(finished["duplicate"])
        self.assertTrue(repeated["duplicate"])
        with self.assertRaises(HostnameGatewayError):
            self.gateway.finish(
                attempt_id,
                owner=self.owner,
                generation=1,
                window=self.window,
                outcome="failed",
                now=NOW + 1,
            )


# --- Merged from workspaces/test_http_request_head.py ---

class RequestHeadTests(TestCase):
    def test_one_host_header_names_the_route(self):
        for head, host in ((b'GET / HTTP/1.1\r\nHost: Example.COM\r\n\r\n', 'example.com'),
                           (b'GET //b.com/x HTTP/1.1\r\nHost: a.com\r\n\r\n', 'a.com'),
                           (b'OPTIONS * HTTP/1.1\r\nHost: a.com\r\n\r\n', 'a.com'),
                           (b'POST /a?b HTTP/1.0\r\nhost: example.com:80\r\nX: y\r\n\r\nbody', 'example.com')):
            self.assertEqual(host_name(head), host)
        for head in (b'GET / HTTP/1.1\r\n\r\n', b'GET / HTTP/1.1\r\nHost: a.com\r\nHost: b.com\r\n\r\n',
                     b'GET / HTTP/1.1\r\nHost: a.com:8080\r\n\r\n', b'GET / HTTP/2\r\nHost: a.com\r\n\r\n',
                     b'\x16\x03\x01', b'GET / HTTP/1.1\r\nHost : a.com\r\n\r\n',
                     b'GET / HTTP/1.1\r\nHost: \xc3\xa9.com\r\n\r\n', b'GET / HTTP/1.1\r\nHost: a.com\r\n',
                     # Review: a server uses the request target's own authority over Host (RFC 9112
                     # 3.2.2), and a lenient one splits a header at a bare LF or CR.
                     b'GET http://b.com/ HTTP/1.1\r\nHost: a.com\r\n\r\n',
                     b'GET / HTTP/1.1\r\nX: y\nHost: b.com\r\nHost: a.com\r\n\r\n',
                     b'GET / HTTP/1.1\r\nX: y\rHost: b.com\r\nHost: a.com\r\n\r\n'):
            with self.subTest(head=head), self.assertRaises(RequestHeadUnobservable):
                host_name(head)

    def test_the_head_is_bounded_in_bytes_and_time(self):
        guest, peer = socket.socketpair()
        with guest, peer:
            threading.Thread(target=lambda: guest.sendall(b'GET / HTTP/1.1\r\nX: ' + b'a' * MAX_REQUEST_HEAD),
                             daemon=True).start()
            with self.assertRaises(RequestHeadUnobservable):
                read_request_head(peer, deadline=float('inf'), clock=lambda: 0)
        guest, peer = socket.socketpair()
        with guest, peer:
            with self.assertRaises(RequestHeadUnobservable):
                read_request_head(peer, deadline=1, clock=iter((0, 2, 2, 2)).__next__)


if __name__ == "__main__":
    unittest.main()
