"""Tests for bounded unrestricted HTTPS pass-through streaming."""

import socket
import threading
import time
from unittest import TestCase

from .hostname_gateway import HostnameGatewayDenied
from .hostname_passthrough import relay_stream
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID
from testing.hostname_state_test_support import SelectedHostnameStores
from .hostname_gateway import _dial_request
from .hostname_passthrough import HostnamePassthroughDialer


def policy(mode="allow-all", **changes):
    value = {
        "mode": mode,
        "restrictions": [],
        "locks": [],
        "platform_denials": [],
        "mandatory_mediation": [],
    }
    value.update(changes)
    return value


class Destinations:
    """A recording destination meter (ADR 0228)."""
    def __init__(self):
        self.events = []

    def connection(self, hostname, path, *, denied=False):
        self.events.append(("connection", hostname, path, denied))

    def __call__(self, hostname, path, outbound, inbound):
        self.events.append(("bytes", hostname, path, outbound, inbound))


class HostnamePassthroughTests(TestCase):

    def test_relay_streams_both_directions_and_checks_current_authority(self):
        guest, guest_peer = socket.socketpair()
        upstream, upstream_peer = socket.socketpair()
        self.addCleanup(guest_peer.close)
        self.addCleanup(upstream_peer.close)
        checks = []
        result = []
        errors = []
        metered = []

        def run():
            try:
                # ADR 0177 amendment: the stream outlives its admitted deadline
                # (10) because each check returns the renewed window's (100).
                result.append(relay_stream(
                    guest, upstream,
                    current=lambda: checks.append(True) or 100,
                    deadline=10,
                    clock=lambda: 50,
                    initial=b"hi",
                    meter=lambda sent, received: metered.append((sent, received)),
                ))
            except Exception as exc:  # noqa: BLE001 - asserted below
                errors.append(exc)
            finally:
                guest.close()
                upstream.close()

        thread = threading.Thread(target=run)
        thread.start()
        guest_peer.sendall(b"request")
        forwarded = b""
        while len(forwarded) < 9:
            forwarded += upstream_peer.recv(9 - len(forwarded))
        self.assertEqual(forwarded, b"hirequest")
        upstream_peer.sendall(b"response")
        self.assertEqual(guest_peer.recv(8), b"response")
        guest_peer.shutdown(socket.SHUT_WR)
        upstream_peer.shutdown(socket.SHUT_WR)
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        # ADR 0147 outbound data: the guest's bytes, its ClientHello prefix included, are outbound.
        self.assertEqual(result, [{"bytes": 17, "outbound": 9, "inbound": 8, "outcome": "closed"}])
        self.assertEqual((sum(sent for sent, _ in metered), sum(received for _, received in metered)), (9, 8))
        self.assertTrue(checks)

    def test_a_stream_stopped_at_its_bound_still_meters_what_it_moved(self):
        guest, guest_peer = socket.socketpair()
        upstream, upstream_peer = socket.socketpair()
        metered = []
        try:
            guest_peer.sendall(b"abc")
            with self.assertRaisesRegex(ValueError, "byte limit"):
                relay_stream(guest, upstream, current=lambda: None, deadline=int(time.time()) + 3,
                             byte_limit=2, meter=lambda sent, received: metered.append((sent, received)))
            self.assertEqual(metered, [(3, 0)])
            # An earlier or absent renewal keeps the admitted deadline.
            for renewed in (None, 20):
                with self.assertRaisesRegex(ValueError, "expired"):
                    relay_stream(guest, upstream, current=lambda *, _renewed=renewed: _renewed, deadline=10, clock=lambda: 50)
            with self.assertRaisesRegex(ValueError, "configuration"):
                relay_stream(guest, upstream, current=lambda: None, deadline=1, meter="no")
            # An idle stream reads its authority at most once a second,
            # not on each relay loop; the deadline is still checked on each loop.
            ticks, elapsed, checks = iter(range(1, 100)), iter(range(100)), []
            with self.assertRaisesRegex(ValueError, "expired"):
                relay_stream(guest, upstream, current=lambda: checks.append(True), deadline=3,
                             clock=lambda: next(ticks) / 2, check_clock=lambda: next(elapsed) / 2)
            self.assertEqual(len(checks), 2)
            # Revalidation does not stop when the policy clock stays fixed.
            elapsed, checks = iter((0, 0.25, 0.5, 1)), []
            def current():
                checks.append(True)
                if len(checks) == 2:
                    raise HostnameGatewayDenied('synthetic restriction')
            with self.assertRaisesRegex(HostnameGatewayDenied, 'synthetic restriction'):
                relay_stream(guest, upstream, current=current, deadline=100, clock=lambda: 50,
                             check_clock=lambda: next(elapsed))
            self.assertEqual(len(checks), 2)
            # A relay marks its service lease reclaimable and active, and a
            # reclaimed lease ends the stream at the next loop.
            from .hostname_passthrough import RELAY_LEASE, StreamLease
            ticks = iter((1.0, 7.0))
            lease = StreamLease("198.18.0.9", clock=lambda: next(ticks))
            lease.reclaimed = True
            RELAY_LEASE.value = lease
            try:
                result = relay_stream(guest, upstream, current=lambda: None, deadline=100, clock=lambda: 50)
            finally:
                RELAY_LEASE.value = None
            self.assertEqual(result["outcome"], "reclaimed")
            self.assertEqual((lease.reclaimable, lease.last), (True, 7.0))
        finally:
            for value in (guest, guest_peer, upstream, upstream_peer):
                value.close()


class ServerNameValidatedPassthroughTests(TestCase):
    """ADR 0026 amendment 2026-09-18: a restricted policy relays TLS only when the
    guest's ClientHello names exactly the mapped hostname; allow-all relays raw."""

    def gateway(self, policy_value, *, hostname="allowed.example", meter=None, metered="hostname", destinations=None):
        from unittest.mock import Mock
        from .hostname_passthrough import HostnamePassthroughDialer, HostnamePassthroughGateway
        from .test_tls_client_hello import client_hello
        attempt = {"attempt_id": "a" * 36, "hostname": hostname, "upstream_address": "203.0.113.5",
                   "protocol": "https", "port": 443, "expires_at": 200}
        coordinator = Mock()
        coordinator.prepare.return_value = attempt
        coordinator.execute.return_value = {**attempt, "state": "connected", "dial_receipt": "r", "expires_at": 200}
        upstream, upstream_peer = socket.socketpair()
        self.addCleanup(upstream.close); self.addCleanup(upstream_peer.close)
        dialer = Mock(spec=HostnamePassthroughDialer); dialer.take.return_value = upstream
        bindings = Mock(); bindings.current.return_value = {"window": "w"}; bindings.require.return_value = {"window": "w", "expires_at": 300}

        class Gateway(HostnamePassthroughGateway):
            # A gateway of another dialer can name another metering path for a connection.
            def _metered_path(self, connection):
                return metered if connection is upstream else "hostname"
        gateway = Gateway(
            coordinator=coordinator, dialer=dialer, policy=policy_value, binding_store=bindings,
            owner={"tenant": "t", "subject": "s", "workspace": "w"},
            generation=1, clock=lambda: 100,
            host_addresses=lambda: frozenset(), meter=meter, destinations=destinations)
        return gateway, coordinator, upstream_peer, client_hello


    def test_stream_is_metered_by_path_with_the_hello_as_outbound(self):
        """ADR 0147 outbound data: a stream is metered on the path that its gateway names for the connection
        (``hostname`` by default)."""
        from unittest.mock import patch
        for path in ("hostname", "routed"):
            with self.subTest(path=path):
                readings, destinations = [], Destinations()
                gateway, _coordinator, upstream_peer, client_hello = self.gateway(
                    policy("allow-all"), meter=lambda *reading, _readings=readings: _readings.append(reading), metered=path,
                    destinations=destinations)
                guest, guest_peer = socket.socketpair()
                self.addCleanup(guest.close); self.addCleanup(guest_peer.close)
                hello = client_hello("allowed.example")
                guest_peer.sendall(hello)
                guest_peer.shutdown(socket.SHUT_WR)
                def upstream_side(*, _hello=hello, _upstream_peer=upstream_peer):
                    received = 0
                    while received < len(_hello):
                        chunk = _upstream_peer.recv(65536)
                        if not chunk:
                            break
                        received += len(chunk)
                    _upstream_peer.sendall(b"reply")
                    _upstream_peer.shutdown(socket.SHUT_WR)
                thread = threading.Thread(target=upstream_side, daemon=True); thread.start()
                from .hostname_passthrough import relay_stream
                with patch("workspaces.hostname_passthrough.binding_covers", return_value=True), \
                        patch("workspaces.hostname_passthrough.decide_address_denial", return_value=None), \
                        patch("workspaces.hostname_passthrough.relay_stream", wraps=relay_stream) as relay:
                    result = gateway.handle(guest, synthetic_destination="198.18.0.1")
                    # An internal issue, ADR 0177 amendment 2026-11-15: the stream starts at the mapping's expiry
                    # (200), and each check returns its own renewed window's expiry (300).
                    self.assertEqual(relay.call_args.kwargs["deadline"], 200)
                    self.assertEqual(relay.call_args.kwargs["current"](), 300)
                thread.join(timeout=5)
                self.assertEqual((result["outbound"], result["inbound"]), (len(hello), 5))
                self.assertEqual({reading[0] for reading in readings}, {path})
                self.assertEqual((sum(reading[1] for reading in readings), sum(reading[2] for reading in readings)),
                                 (len(hello), 5))
                # ADR 0228: the mapped hostname gets one connection and the same bytes.
                self.assertEqual(destinations.events[0], ('connection', 'allowed.example', path, False))
                self.assertEqual((sum(event[3] for event in destinations.events[1:]),
                                  sum(event[4] for event in destinations.events[1:])), (len(hello), 5))

    def test_sibling_host_header_inside_a_matching_tunnel_is_relayed_and_bound_to_the_mapped_hostname(self):
        """ADR 0120 test 19 (authority switch) at the pass-through boundary.

        The guest's ClientHello names the mapped hostname, so the tunnel opens;
        the HTTP request inside it names a sibling in its Host header. The
        bytes are relayed unchanged and the connection record is the one
        prepared for the mapped hostname only. ADR 0120 records the limit: "a
        shared front that serves both hostnames on one address cannot be told
        apart at this boundary, and the hostname policy is therefore an
        address-and-hostname-resolution control, not a request-authority
        control." The sibling's own name in the handshake is denied (subtest),
        which is what the server-name check does control.
        """
        gateway, coordinator, upstream_peer, client_hello = self.gateway(policy("defaults-plus-team"))
        guest, guest_peer = socket.socketpair()
        self.addCleanup(guest.close); self.addCleanup(guest_peer.close)
        hello = client_hello("allowed.example")
        request = b"GET / HTTP/1.1\r\nHost: sibling.example\r\n\r\n"
        received = bytearray()
        def upstream_side():
            while len(received) < len(hello) + len(request):
                chunk = upstream_peer.recv(65536)
                if not chunk:
                    break
                received.extend(chunk)
            upstream_peer.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            upstream_peer.shutdown(socket.SHUT_WR)
        thread = threading.Thread(target=upstream_side, daemon=True); thread.start()
        guest_peer.sendall(hello)
        def guest_side():
            time.sleep(.2); guest_peer.sendall(request); guest_peer.shutdown(socket.SHUT_WR)
        threading.Thread(target=guest_side, daemon=True).start()
        with __import__("unittest.mock").mock.patch(
                "workspaces.hostname_passthrough.binding_covers", return_value=True), \
                __import__("unittest.mock").mock.patch(
                    "workspaces.hostname_passthrough.decide_address_denial",
                    return_value=None):
            result = gateway.handle(guest, synthetic_destination="198.18.0.1")
        thread.join(timeout=5)
        self.assertEqual(bytes(received), hello + request)
        self.assertIn(b"Host: sibling.example", bytes(received))
        self.assertEqual(result["outcome"], "closed")
        coordinator.abort.assert_not_called()
        # The record is the attempt prepared from the synthetic mapping: it names
        # allowed.example and nothing the request authority said.
        prepared = coordinator.prepare.return_value
        self.assertEqual(prepared["hostname"], "allowed.example")
        self.assertEqual(coordinator.prepare.call_args.kwargs["synthetic_destination"], "198.18.0.1")
        self.assertNotIn("sibling.example", repr(coordinator.prepare.call_args))
        self.assertEqual(coordinator.finish.call_args.args[0], prepared["attempt_id"])
        self.assertEqual(coordinator.finish.call_args.kwargs["outcome"], "closed")
        self.assertNotIn("sibling.example", repr(coordinator.finish.call_args))
        with self.subTest(shared_front="sibling SNI on the mapped address is denied"):
            gateway, coordinator, _upstream_peer, client_hello = self.gateway(policy("defaults-plus-team"))
            guest, guest_peer = socket.socketpair()
            self.addCleanup(guest.close); self.addCleanup(guest_peer.close)
            guest_peer.sendall(client_hello("sibling.example")); guest_peer.shutdown(socket.SHUT_WR)
            with self.assertRaisesRegex(HostnameGatewayDenied, "does not match the mapped hostname"):
                gateway.handle(guest, synthetic_destination="198.18.0.1")
            coordinator.abort.assert_called_once()
            coordinator.execute.assert_not_called()

    def test_other_or_missing_server_name_is_denied_and_the_attempt_aborted(self):
        from .test_tls_client_hello import client_hello
        for hello in (client_hello("other.example"), client_hello(None), b"GET / HTTP/1.1\r\n\r\n"):
            destinations = Destinations()
            gateway, coordinator, upstream_peer, _ = self.gateway(policy("defaults-plus-team"), destinations=destinations)
            guest, guest_peer = socket.socketpair()
            self.addCleanup(guest.close); self.addCleanup(guest_peer.close)
            guest_peer.sendall(hello); guest_peer.shutdown(socket.SHUT_WR)
            with self.subTest(hello=hello[:8]), self.assertRaises(HostnameGatewayDenied):
                gateway.handle(guest, synthetic_destination="198.18.0.1")
            coordinator.abort.assert_called_once()
            coordinator.execute.assert_not_called()
            # ADR 0228: the refusal counts for the mapped hostname.
            self.assertEqual(destinations.events, [('connection', 'allowed.example', 'hostname', True)])


    def test_a_stream_at_its_byte_bound_ends_as_a_failed_outcome_not_an_uncertain_one(self):
        from .hostname_passthrough import MAX_STREAM_BYTES, PassthroughStreamBounded
        self.assertEqual(MAX_STREAM_BYTES, 2 * 1024 * 1024 * 1024)  # a 74 MB installer fits (2026-09-23)
        gateway, coordinator, upstream_peer, _ = self.gateway(policy())
        gateway.byte_limit = 8
        guest, guest_peer = socket.socketpair()
        self.addCleanup(guest.close); self.addCleanup(guest_peer.close)
        threading.Thread(target=lambda: upstream_peer.recv(100), daemon=True).start()
        guest_peer.sendall(b'more than eight bytes')
        with __import__('unittest.mock').mock.patch(
                'workspaces.hostname_passthrough.binding_covers', return_value=True), \
                __import__('unittest.mock').mock.patch(
                    'workspaces.hostname_passthrough.decide_address_denial',
                    return_value=None), self.assertRaises(PassthroughStreamBounded):
            gateway.handle(guest, synthetic_destination='198.18.0.1')
        self.assertEqual(coordinator.finish.call_args.kwargs['outcome'], 'failed')
        coordinator.abort.assert_not_called()


    def test_host_interface_address_aborts_before_hostname_upstream_dial(self):
        gateway, coordinator, _upstream_peer, client_hello = self.gateway(
            policy("defaults-plus-team"))
        gateway.host_addresses = lambda: frozenset({"203.0.113.5"})
        guest, guest_peer = socket.socketpair()
        self.addCleanup(guest.close)
        self.addCleanup(guest_peer.close)
        guest_peer.sendall(client_hello("allowed.example"))
        with __import__("unittest.mock").mock.patch(
                "workspaces.hostname_passthrough.decide_address_denial",
                return_value=None), self.assertRaisesRegex(
                    HostnameGatewayDenied, "denied by address policy"):
            gateway.handle(guest, synthetic_destination="198.18.0.1")
        coordinator.abort.assert_called_once()
        coordinator.execute.assert_not_called()
        # An attempt without an upstream (a coordinator paired with the wrong dialer) is denied and aborted, before
        # any address policy reads it.
        gateway, coordinator, _upstream_peer, client_hello = self.gateway(policy("defaults-plus-team"))
        coordinator.prepare.return_value = {**coordinator.prepare.return_value, "upstream_address": None}
        guest, guest_peer = socket.socketpair()
        self.addCleanup(guest.close)
        self.addCleanup(guest_peer.close)
        guest_peer.sendall(client_hello("allowed.example"))
        with __import__("unittest.mock").mock.patch(
                "workspaces.hostname_passthrough.decide_address_denial") as decide, self.assertRaisesRegex(
                    HostnameGatewayDenied, "denied by address policy"):
            gateway.handle(guest, synthetic_destination="198.18.0.1")
        decide.assert_not_called()
        coordinator.abort.assert_called_once()
        coordinator.execute.assert_not_called()


# --- Merged from workspaces/test_hostname_passthrough_dialer.py ---

class HostnamePassthroughDialerTests(SelectedHostnameStores, TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.root.chmod(0o700)
        self.client, self.upstream = socket.socketpair()
        self.addCleanup(self.client.close)
        self.addCleanup(self.upstream.close)
        self.calls = []

        def connect(endpoint, timeout):
            self.calls.append((endpoint, timeout))
            return self.client

        values = iter((
            UUID("00000000-0000-4000-8000-000000000001"),
            UUID("00000000-0000-4000-8000-000000000002"),
        ))
        self.path = self.root / "dialer.sqlite3"
        self.dialer = HostnamePassthroughDialer(
            self.path,
            connection_factory=connect,
            uuid_factory=lambda: next(values),
            initialize=True,
            capacity=2,
        )
        self.addCleanup(self.dialer.close_store)
        self.request = _dial_request({
            "attempt_id": "10000000-0000-4000-8000-000000000001",
            "hostname": "example.com",
            "upstream_address": "93.184.216.34",
            "protocol": "https",
            "port": 443,
            "expires_at": 2_000_000_030,
        })

    def test_dial_commits_before_socket_is_exposed_and_close_is_exact(self):
        result = self.dialer.dial(self.request)
        self.assertEqual(result["status"], "connected")
        self.assertIs(
            self.dialer.take(self.request, result["receipt"]), self.client)
        self.assertEqual(self.calls, [(('93.184.216.34', 443), 2.0)])
        closed = self.dialer.close(self.request, result["receipt"])
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(
            self.dialer.close(self.request, result["receipt"]), closed)
        with self.subTest(store="memory"):
            from .hostname_passthrough import HostnamePassthroughDialerError
            from .hostname_state import memory_records
            should_fail = [False]
            opened = []

            def factory(endpoint, timeout):
                if should_fail[0]:
                    raise OSError("refused")
                left, right = socket.socketpair()
                opened.extend((left, right))
                return left

            self.addCleanup(lambda: [s.close() for s in opened])

            def req(number):
                return _dial_request({
                    "attempt_id": f"20000000-0000-4000-8000-{number:012d}",
                    "hostname": "example.com",
                    "upstream_address": "93.184.216.34",
                    "protocol": "https",
                    "port": 443,
                    "expires_at": 2_000_000_030,
                })

            mem_path = self.root / "mem-dialer.sqlite3"
            mem_dialer = HostnamePassthroughDialer(
                mem_path,
                connection_factory=factory,
                capacity=2,
                records=memory_records(
                    self.selected_records(mem_path, "passthrough-dialer", {"capacity": 2}),
                    "passthrough-dialer",
                ),
            )
            self.addCleanup(mem_dialer.close_store)
            r1 = mem_dialer.dial(req(1))
            self.assertEqual(r1["status"], "connected")
            self.assertEqual(mem_dialer.close(req(1), r1["receipt"])["status"], "closed")
            should_fail[0] = True
            r2 = mem_dialer.dial(req(2))
            self.assertEqual(r2["status"], "failed")
            should_fail[0] = False
            r3 = mem_dialer.dial(req(3))
            self.assertEqual(r3["status"], "connected")
            self.assertEqual(mem_dialer.reconcile(req(1))["status"], "absent")
            self.assertEqual(mem_dialer.reconcile(req(2))["status"], "failed")
            r4 = mem_dialer.dial(req(4))
            self.assertEqual(r4["status"], "connected")
            self.assertEqual(mem_dialer.reconcile(req(2))["status"], "absent")
            with self.assertRaisesRegex(HostnamePassthroughDialerError, "capacity unavailable"):
                mem_dialer.dial(req(5))
            self.assertEqual(mem_dialer.close(req(3), r3["receipt"])["status"], "closed")
            r5 = mem_dialer.dial(req(5))
            self.assertEqual(r5["status"], "connected")
            self.assertEqual(len(mem_dialer.db.records._tables["rows"]), 2)

    def test_restart_reports_connected_socket_as_unknown(self):
        result = self.dialer.dial(self.request)
        self.dialer.db.close()
        self.dialer.live.clear()
        self.dialer = HostnamePassthroughDialer(self.path, capacity=2)
        self.assertEqual(self.dialer.reconcile(self.request)["status"], "unknown")
        self.assertIsNotNone(result["receipt"])

    def test_failed_connect_has_a_durable_terminal_result(self):
        other_path = self.root / "failed.sqlite3"
        failed = HostnamePassthroughDialer(
            other_path,
            connection_factory=lambda endpoint, timeout: (_ for _ in ()).throw(
                OSError("denied")),
            initialize=True,
        )
        self.addCleanup(failed.close_store)
        result = failed.dial(self.request)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(failed.reconcile(self.request), result)
