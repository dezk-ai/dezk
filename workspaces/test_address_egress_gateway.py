import socket
import struct
from unittest import TestCase
from uuid import uuid4

from testing.edition_test_support import commercial_support
from .address_egress import (
    AddressEgressError,
    GenerationAddressGateway,
    original_ipv4_destination,
)
from .hostname_policy import intrinsic_platform_address_denied


class OriginalSocket(socket.socket):
    def __init__(self, raw):
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        self.raw = raw

    def getsockopt(self, level, option, length):
        return self.raw


class Stub:
    def __init__(self, **methods):
        self.__dict__.update(methods)


class AddressEgressGatewayTests(TestCase):
    def setUp(self):
        self.context = {
            "owner": {
                field: str(uuid4())
                for field in ("tenant", "subject", "workspace")
            },
            "generation": 2,
        }
        self.policy = {"digest": "a" * 64}
        self.binding = {"window": str(uuid4()), "expires_at": 100}
        self.admitted = None
        self.events = []

    def gateway(self, decision, *, dial=None):
        gateway = GenerationAddressGateway.__new__(GenerationAddressGateway)
        gateway.context = self.context
        gateway.clock = lambda: 10
        gateway.host_addresses = lambda: frozenset()
        gateway.policies = Stub(require=lambda context, now: self.policy)
        gateway.bindings = Stub(
            current=lambda policy, **kwargs: self.admitted or self.binding,
            require=lambda policy, **kwargs: self.binding,
        )
        gateway.windows = Stub(
            consume=lambda *args, **kwargs: self.events.append("capacity"))
        gateway.audit = Stub(
            reserve=lambda *args, **kwargs: self.events.append("reserve") or str(uuid4()),
            finish=lambda *args, **kwargs: self.events.append(
                ("finish", kwargs["outcome"])),
        )
        gateway.connection_factory = dial or (
            lambda destination, timeout: (_ for _ in ()).throw(OSError("down")))
        self.decision = decision
        return gateway

    def test_original_ipv4_destination_is_canonical(self):
        raw = (struct.pack("=H", socket.AF_INET)
               + struct.pack("!H", 8443)
               + socket.inet_aton("203.0.113.9")
               + b"\0" * 8)
        connection = OriginalSocket(raw)
        self.addCleanup(connection.close)
        self.assertEqual(
            original_ipv4_destination(connection), ("203.0.113.9", 8443))


    def test_host_interface_address_denial_overrides_an_allow(self):
        gateway = self.gateway("allow")
        gateway.host_addresses = lambda: frozenset({"203.0.113.9"})
        from unittest.mock import patch
        with patch(
                "workspaces.address_egress.decide_address",
                return_value={
                    "schema": 1, "policy_digest": "a" * 64,
                    "address": "203.0.113.9", "address_class": "public",
                    "protocol": "tcp", "port": 443, "rule": {},
                    "decision": "allow", "reason": "allowed",
                }):
            result = gateway.handle(
                object(), address="203.0.113.9", port=443)
        self.assertEqual(result, {"outcome": "denied", "bytes": 0})
        self.assertEqual(self.events, ["reserve", ("finish", "denied")])
        import tempfile
        root = tempfile.mkdtemp()
        configuration = {"schema": 1, "context": self.context, "generation_policy_store": root + "/p",
                         "binding_store": root + "/b", "window_audit_store": root + "/w", "state_root": root}
        # Issue 461: no child gateway opens without this host's selected hostname records.
        with self.assertRaises(AddressEgressError):
            GenerationAddressGateway(configuration)
        support = commercial_support()
        if support is not None:
            # docs/editions.md: a child gateway on the stores of another owner is the extension's.
            support.host_link_checks.address_gateway(self, configuration, self.gateway("deny"))
        # Host 0 borrows its DNS authority's policy, binding and window stores; the authority closes them.
        closed = []
        authority = Stub(**{name: Stub(close=lambda name=name: closed.append(name))
                            for name in ("policies", "bindings", "audit")})
        records = Stub(recent_enrollment=lambda context: None, generation_records=lambda *args: object())
        with patch("workspaces.address_egress.memory_records"), patch(
                "workspaces.address_egress.AddressEgressAuditStore",
                return_value=Stub(close=lambda: closed.append("own audit"))):
            child = GenerationAddressGateway(configuration, records_factory=records, shared=authority)
        self.assertEqual((child.policies, child.bindings, child.windows),
                         (authority.policies, authority.bindings, authority.audit))
        child.close()
        self.assertEqual(closed, ["own audit"])

class AddressEgressObservationTests(AddressEgressGatewayTests):
    """ADR 0120 observe mode in the address gateway: an admitted flow the
    candidate would deny is recorded; nothing changes the enforced decision."""

    def setUp(self):
        super().setUp()
        self.policy = self.compiled(grants=["203.0.113.0/24"])
        self.candidate = self.compiled(grants=["198.51.100.0/24"], revision=2)
        self.records = []

    @staticmethod
    def compiled(*, grants=(), restrictions=(), revision=1):
        from .hostname_policy import compile_policy

        def rules(cidrs):
            return [{"cidr": cidr, "protocol": "tcp", "port_start": 443, "port_end": 443,
                     "starts_at": None, "expires_at": None} for cidr in cidrs]
        return compile_policy({
            "schema": 1, "mode": "defaults-plus-team", "policy_revision": revision, "platform_revision": 1,
            "evaluated_at": 0, "expires_at": 2_000_000_000, "company_defaults": [], "company_restrictions": [],
            "company_locks": [], "teams": [], "platform_denials": [], "mandatory_mediation": [],
            "company_address_grants": rules(grants), "company_address_restrictions": rules(restrictions),
        }, public_suffixes={"com"})

    def observing(self, *, candidate=None, record=None):
        gateway = self.gateway("allow")
        gateway.observed = Stub(current=lambda: self.candidate if candidate is None else candidate)
        gateway.observations = Stub(record=record or (lambda **row: self.records.append(row)))
        return gateway

    def handle(self, gateway):
        return gateway.handle(object(), address="203.0.113.9", port=443)


    def test_a_denied_flow_stays_denied_and_is_not_observed(self):
        self.policy = self.compiled(grants=["203.0.113.0/24"], restrictions=["203.0.113.9/32"])
        gateway = self.observing()
        self.assertEqual(self.handle(gateway), {"outcome": "denied", "bytes": 0})
        self.assertEqual(self.records, [])
        self.policy = self.compiled(grants=["203.0.113.0/24"])
        gateway.host_addresses = lambda: frozenset({"203.0.113.9"})
        self.assertEqual(self.handle(gateway), {"outcome": "denied", "bytes": 0})
        self.assertEqual(self.records, [])


    def test_a_failing_store_or_corrupt_candidate_changes_nothing(self):
        def explode(**_row):
            raise RuntimeError("store down")
        gateway = self.observing(record=explode)
        self.assertEqual(self.handle(gateway), {"outcome": "connect-failed", "bytes": 0})
        self.assertEqual(gateway.observation_errors, 1)
        corrupt = self.observing(candidate={"not": "a policy"})
        self.assertEqual(self.handle(corrupt), {"outcome": "connect-failed", "bytes": 0})
        self.assertEqual((corrupt.observation_errors, self.records), (1, []))

    def test_without_a_candidate_file_or_store_nothing_is_observed(self):
        gateway = self.observing()
        gateway.observed = Stub(current=lambda: None)
        self.handle(gateway)
        self.assertEqual(self.records, [])
        plain = self.gateway("allow")
        self.assertEqual(self.handle(plain), {"outcome": "connect-failed", "bytes": 0})
        self.assertEqual(plain.observation_errors, 0)


class ServerNameAtAddressTests(TestCase):
    """ADR 0089: an address allow does not turn a denied hostname into an
    allowed one. A direct connection to an allowed range once passed whatever
    TLS server name it presented (backlog row "Reconcile ADR 0089 with the
    address gateway"); the name now has to pass the hostname policy before
    any guest byte reaches the upstream."""

    def setUp(self):
        from .test_hostname_policy import rule
        AddressEgressGatewayTests.setUp(self)
        from .hostname_policy import compile_policy
        self.policy = compile_policy({
            "schema": 1, "mode": "defaults-plus-team", "policy_revision": 1, "platform_revision": 1,
            "evaluated_at": 0, "expires_at": 2_000_000_000,
            "company_defaults": [rule("allowed.example")],
            "company_restrictions": [rule("denied.example")],
            "company_locks": [], "teams": [], "platform_denials": [], "mandatory_mediation": [],
            "company_address_grants": [{"cidr": "203.0.113.0/24", "protocol": "tcp", "port_start": 443,
                                        "port_end": 443, "starts_at": None, "expires_at": None}],
            "company_address_restrictions": [],
        }, public_suffixes={"example"})

    gateway = AddressEgressGatewayTests.gateway

    def run_flow(self, sent, *, upstream_first=b""):
        """Relay ``sent`` from the guest; return (result, bytes the upstream got)."""
        import threading
        upstream, upstream_peer = socket.socketpair()
        self.addCleanup(upstream.close); self.addCleanup(upstream_peer.close)
        guest, guest_peer = socket.socketpair()
        self.addCleanup(guest.close); self.addCleanup(guest_peer.close)
        gateway = self.gateway("allow", dial=lambda destination, timeout: upstream)
        received = bytearray()

        def upstream_side():
            upstream_peer.settimeout(5)
            if upstream_first:
                upstream_peer.sendall(upstream_first)
            try:
                while True:
                    chunk = upstream_peer.recv(65536)
                    if not chunk:
                        break
                    received.extend(chunk)
                    if len(received) >= len(sent):
                        break
            except (TimeoutError, OSError):
                pass
            try:
                upstream_peer.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        thread = threading.Thread(target=upstream_side, daemon=True)
        thread.start()
        results = []

        def run():
            from unittest.mock import patch
            with patch("workspaces.address_egress.binding_covers", return_value=True):
                results.append(gateway.handle(guest, address="203.0.113.9", port=443))
        relay = threading.Thread(target=run, daemon=True)
        relay.start()
        if upstream_first:
            guest_peer.settimeout(5)
            self.assertEqual(guest_peer.recv(len(upstream_first)), upstream_first)
        guest_peer.sendall(sent)
        guest_peer.shutdown(socket.SHUT_WR)
        relay.join(timeout=10)
        upstream.close()
        thread.join(timeout=5)
        self.assertEqual(len(results), 1)
        return results[0], bytes(received)

    def test_a_denied_server_name_at_an_allowed_address_is_refused_before_any_byte(self):
        from .test_tls_client_hello import client_hello
        for name in ("denied.example", "unlisted.example"):
            with self.subTest(name=name):
                self.events.clear()
                result, received = self.run_flow(client_hello(name))
                self.assertEqual(result, {"outcome": "denied", "bytes": 0})
                self.assertEqual(received, b"")
                self.assertEqual(self.events, ["reserve", "capacity", ("finish", "denied")])

    def test_an_allowed_server_name_or_no_name_keeps_the_address_decision(self):
        from .test_tls_client_hello import client_hello
        for hello in (client_hello("allowed.example"), client_hello(None)):
            with self.subTest(named=hello is not None):
                self.events.clear()
                result, received = self.run_flow(hello)
                self.assertEqual(result["outcome"], "closed")
                self.assertEqual(received, hello)

    def test_an_encrypted_or_garbled_hello_is_refused(self):
        import struct as packing
        from .test_tls_client_hello import _append_extension, client_hello
        hidden = _append_extension(bytearray(client_hello("allowed.example")),
                                   packing.pack("!HH", 0xFE0D, 4) + b"\x00\x00\x00\x00")
        garbled = b"\x16\x03\x01\x00\x05\x01\x00\x00\x01\x00"
        for sent in (bytes(hidden), garbled):
            with self.subTest(size=len(sent)):
                result, received = self.run_flow(sent)
                self.assertEqual(result, {"outcome": "denied", "bytes": 0})
                self.assertEqual(received, b"")

    def test_traffic_that_is_not_tls_or_where_the_upstream_speaks_first_keeps_the_address_decision(self):
        result, received = self.run_flow(b"GET / HTTP/1.1\r\nHost: denied.example\r\n\r\n")
        self.assertEqual(result["outcome"], "closed")
        self.assertTrue(received.startswith(b"GET / HTTP/1.1"))
        result, received = self.run_flow(b"EHLO bot\r\n", upstream_first=b"220 ready\r\n")
        self.assertEqual(result["outcome"], "closed")
        self.assertEqual(received, b"EHLO bot\r\n")
        # ADR 0177 amendment: the renewed window (100) carries a connection
        # admitted under an expiry (5) that has passed.
        self.admitted = {**self.binding, "expires_at": 5}
        result, received = self.run_flow(b"EHLO bot\r\n")
        self.assertEqual(result["outcome"], "closed")
        self.assertEqual(received, b"EHLO bot\r\n")
