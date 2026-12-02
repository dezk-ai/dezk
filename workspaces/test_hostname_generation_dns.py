"""Tests for generation-bound public DNS composition."""

from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from testing.hostname_state_test_support import SelectedHostnameStores
from .firecracker import ProviderDenied
from .hostname_egress_generation_policy import GenerationHostnamePolicyStore
from .hostname_egress_runtime import generation_context
from .hostname_dns import GenerationDNSAuthority
from .hostname_policy_binding import HostnamePolicyBindingStore


NOW = 2_000_000_000


def source(mode="allow-all", restrictions=()):
    return {
        "schema": 1,
        "mode": mode,
        "policy_revision": 1,
        "platform_revision": 1,
        "evaluated_at": NOW,
        "expires_at": NOW + 600,
        "company_defaults": [],
        "company_restrictions": [
            {"hostname": hostname, "protocol": "https", "ports": [443],
             "starts_at": None, "expires_at": None} for hostname in restrictions],
        "company_locks": [],
        "teams": [],
        "platform_denials": [],
        "mandatory_mediation": [],
    }


def query(hostname="example.com", record_type=1):
    labels = b"".join(bytes([len(label)]) + label.encode("ascii")
                      for label in hostname.split(".")) + b"\0"
    return (struct.pack("!HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0)
            + labels + struct.pack("!HH", record_type, 1))


def rcode(response):
    return struct.unpack("!H", response[2:4])[0] & 0xF


class GenerationDNSAuthorityTests(SelectedHostnameStores, TestCase):
    reuse_hostname_connections = True

    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.root.chmod(0o700)
        self.state_root = self.root / "state"
        self.state_root.mkdir(mode=0o700)
        self.policy_root = self.root / "policies"
        self.policy_root.mkdir(mode=0o700)
        self.binding_root = self.root / "bindings"
        self.binding_root.mkdir(mode=0o700)
        self.policy_path = self.policy_root / "policies.sqlite3"
        self.binding_path = self.binding_root / "bindings.sqlite3"
        self.audit_path = self.root / "window-audit.sqlite3"
        self.policies = GenerationHostnamePolicyStore(
            self.policy_path, initialize=True)
        self.bindings = HostnamePolicyBindingStore(
            self.binding_path, initialize=True)
        # The window store of the edition: the window audit of an extension, or the open sink store.
        self.audit = self.window_store(self.audit_path)
        self.addCleanup(self.policies.close)
        self.addCleanup(self.bindings.close)
        self.addCleanup(self.audit.close)
        self.owner = {field: str(uuid4()) for field in (
            "tenant", "subject", "workspace")}
        self.context = generation_context(
            {"owner": self.owner, "generation": 3}, "allow-all")
        self.policies.install(
            self.context, source(restrictions=["restricted.example"]))
        self.policy = self.policies.require(self.context, now=NOW)
        self.window = str(uuid4())
        self.bindings.install(
            self.policy,
            owner=self.owner,
            generation=3,
            window=self.window,
            window_expires_at=NOW + 60,
            now=NOW,
        )
        binding = self.bindings.require(
            self.policy, owner=self.owner, generation=3,
            window=self.window, now=NOW)
        self.audit.reserve(
            self.policy, owner=self.owner, generation=3,
            window=self.window, expires_at=NOW + 60, now=NOW)
        self.audit.activate(self.policy, binding)
        self.resolutions = []

        def resolve(hostname):
            self.resolutions.append(hostname)
            return {
                "schema": 1,
                "hostname": hostname,
                "aliases": [],
                "addresses": ["93.184.216.34"],
                "ttl": 30,
            }

        self.authority = GenerationDNSAuthority(
            {
                "schema": 1,
                "context": self.context,
                "generation_policy_store": str(self.policy_path),
                "binding_store": str(self.binding_path),
                "window_audit_store": str(self.audit_path),
                "state_root": str(self.state_root),
                "resolver_endpoints": [["127.0.0.53", 53]],
                "mapping_capacity": 4,
            },
            clock=lambda: NOW,
            resolver=resolve,
            records_factory=self.selected_factory(4),
        )
        self.addCleanup(self.authority.close)


    def test_closed_window_and_fenced_policy_refuse_without_resolution(self):
        self.bindings.close_window(
            owner=self.owner, generation=3, window=self.window)
        self.assertEqual(rcode(self.authority.handle_udp(query())), 5)
        self.assertEqual(self.resolutions, [])
        replacement = str(uuid4())
        self.bindings.install(
            self.policy,
            owner=self.owner,
            generation=3,
            window=replacement,
            window_expires_at=NOW + 60,
            now=NOW,
        )
        self.policies.fence(self.context)
        self.assertEqual(rcode(self.authority.handle_udp(query())), 5)
        self.assertEqual(self.resolutions, [])
        # An HTTPS (65) question gets its NOTIMP refusal before any
        # authority read, so a fenced policy does not count it as an error.
        errored = self.authority.counts["errored"]
        https = query(record_type=65)
        self.assertEqual(rcode(self.authority.handle_udp(https)), 4)
        self.assertEqual(rcode(self.authority.handle_tcp(len(https).to_bytes(2, "big") + https)[2:]), 4)
        self.assertEqual((self.authority.counts["unsupported"], self.authority.counts["errored"]), (2, errored))


    def test_tcp_uses_the_same_generation_authority(self):
        message = query()
        frame = len(message).to_bytes(2, "big") + message
        response = self.authority.handle_tcp(frame)
        self.assertEqual(int.from_bytes(response[:2], "big"), len(response) - 2)
        self.assertEqual(rcode(response[2:]), 0)

    def test_packet_callback_runs_after_durable_mapping_and_fails_closed(self):
        observations = []

        # ADR 0026 amendment of 2026-11-12, item 4: the child keeps its mappings in memory.
        def mappings():
            return len(self.authority.mappings.db.records._tables['rows'])

        def install(mapping, *, now):
            observations.append((mapping["synthetic_ipv4"], now, mappings()))

        self.authority.on_mapping = install
        self.assertEqual(rcode(self.authority.handle_udp(query())), 0)
        self.assertEqual(observations[0][1:], (NOW, 1))

        def fail(_mapping, *, now):
            raise OSError(f"packet authority unavailable at {now}")

        self.authority.on_mapping = fail
        self.assertEqual(rcode(self.authority.handle_udp(query("second.example"))), 2)
        self.assertEqual(mappings(), 2)


class GenerationDNSObservationTests(GenerationDNSAuthorityTests):
    """ADR 0120 observe mode through the generation authority: the candidate
    file in the generation root and the node store beside the world."""

    def setUp(self):
        super().setUp()
        from unittest.mock import patch
        from .network_observation import STORE_FILE
        from .node_authority import _canonical
        from .observed_policy import OBSERVED_POLICY_FILE
        from .test_network_observation_service import FakeObservationStore
        self.authority.close()
        self.store_path = self.root / STORE_FILE
        # The PostgreSQL observation store has its own tests; no SQLite store exists.
        self.reader = FakeObservationStore()
        self.enterContext(patch('workspaces.hostname_dns.open_observation_store',
                                return_value=self.reader))
        self.authority = GenerationDNSAuthority(
            {
                "schema": 1,
                "context": self.context,
                "generation_policy_store": str(self.policy_path),
                "binding_store": str(self.binding_path),
                "window_audit_store": str(self.audit_path),
                "state_root": str(self.state_root),
                "resolver_endpoints": [["127.0.0.53", 53]],
                "mapping_capacity": 4,
                "observation_store": str(self.store_path),
            },
            clock=lambda: NOW,
            records_factory=self.selected_factory(4),
            resolver=lambda hostname: self.resolutions.append(hostname) or {
                "schema": 1, "hostname": hostname, "aliases": [], "addresses": ["93.184.216.34"], "ttl": 30},
        )
        self.addCleanup(self.authority.close)
        candidate = dict(source(restrictions=["restricted.example", "example.com"]))
        candidate["policy_revision"] = 2
        from .hostname_egress_generation_policy import compile_hostname_policy
        self.candidate = compile_hostname_policy(candidate)
        (self.state_root / OBSERVED_POLICY_FILE).write_bytes(_canonical(self.candidate))
        (self.state_root / OBSERVED_POLICY_FILE).chmod(0o600)


    def test_a_missing_or_corrupt_candidate_file_observes_nothing_and_answers_as_before(self):
        from .observed_policy import OBSERVED_POLICY_FILE
        path = self.state_root / OBSERVED_POLICY_FILE
        path.write_bytes(b"{corrupt")
        self.assertEqual(rcode(self.authority.handle_udp(query())), 0)
        path.unlink()
        self.authority.observed._checked_at = None
        self.assertEqual(rcode(self.authority.handle_udp(query())), 0)
        self.assertEqual(self.reader.report(self.owner["tenant"], policy_revision=2, since=0)["rows_total"], 0)
        self.assertEqual(self.authority.counts["observed"], 0)
        self.assertEqual(self.authority.observed.counts["invalid"], 1)

    def test_a_relative_store_path_is_refused(self):
        with self.assertRaisesRegex(ProviderDenied, "configuration is invalid"):
            GenerationDNSAuthority({
                "schema": 1, "context": self.context, "generation_policy_store": str(self.policy_path),
                "binding_store": str(self.binding_path), "window_audit_store": str(self.audit_path),
                "state_root": str(self.state_root), "resolver_endpoints": [["127.0.0.53", 53]],
                "mapping_capacity": 4, "observation_store": "relative.sqlite3"}, clock=lambda: NOW,
                records_factory=self.selected_factory(4))


class CachedHostnameRevalidationTests(SelectedHostnameStores, TestCase):
    """Host-derived cached routes never supply their own upstream authority."""

    reuse_hostname_connections = True

    def setUp(self):
        GenerationDNSAuthorityTests.setUp(self)
        import socket
        self.now = NOW
        self.authority.clock = lambda: self.now
        response = self.authority.handle_udp(query())
        self.cached = socket.inet_ntoa(response[-4:])
        self.original = self.authority.mappings.resolve_synthetic(
            self.policy, self.bindings, self.cached, owner=self.owner,
            generation=3, window=self.window, protocol='https', port=443, now=NOW)


    def test_expired_route_of_a_one_second_ttl_name_revalidates_across_a_second(self):
        # ADR 0177 with the 2026-10-23 floor: TTL 1 and upstream latency that
        # crosses a second boundary was a SERVFAIL, so the route never recovered.
        from .hostname_dns import MIN_MAPPING_SECONDS, PublicDNSResolver
        from .test_hostname_public_dns import Exchange, answer
        self.now = NOW + 31.99

        def respond(record_type, value):
            def reply(message):
                self.now += 0.02
                return answer(message, [("example.com", record_type, value, 1)])
            return reply
        self.authority.resolver = PublicDNSResolver(
            [("127.0.0.53", 53)], identifier_factory=lambda: 0x1234, clock=lambda: self.now,
            exchange=Exchange([respond(1, "93.184.216.35"),
                               respond(28, "2606:2800:220:1:248:1893:25c8:1946")]))
        policy, binding = self.authority.revalidate(self.cached)
        self.assertEqual((policy["digest"], binding["window"]), (self.policy["digest"], self.window))
        fresh = self.authority.mappings.resolve_synthetic(
            self.policy, self.bindings, self.cached, owner=self.owner, generation=3,
            window=self.window, protocol='https', port=443, now=NOW + 32)
        self.assertEqual(fresh["upstream_addresses"],
                         ["93.184.216.35", "2606:2800:220:1:248:1893:25c8:1946"])
        self.assertEqual(fresh["expires_at"], NOW + 31 + MIN_MAPPING_SECONDS)

    def test_unknown_raw_wrong_port_and_foreign_routes_do_not_resolve(self):
        for destination, port in [('198.18.9.9', 443), ('8.8.8.8', 443),
                                  (self.cached, 444)]:
            with self.subTest(destination=destination, port=port), self.assertRaises(ProviderDenied):
                self.authority.revalidate(destination, port=port)
        self.authority.context = {**self.context,
                                  'owner': {**self.owner, 'tenant': str(uuid4())}}
        with self.assertRaises(ProviderDenied):
            self.authority.revalidate(self.cached)
        self.assertEqual(self.resolutions, ['example.com'])


    def test_private_answer_poison_is_not_retried(self):
        calls = []
        self.now += 31
        self.authority.resolver = lambda name: (calls.append(name) or {
            'schema': 1, 'hostname': name, 'aliases': [],
            'addresses': ['127.0.0.1'], 'ttl': 30})
        for _ in range(2):
            with self.assertRaises(ProviderDenied):
                self.authority.revalidate(self.cached)
        self.assertEqual(calls, ['example.com'])


    def _other_route_while_resolver_is_held(self, *, live):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        import socket
        if live:
            self.now += 31
        response = self.authority.handle_udp(query('other.example.com'))
        other = socket.inet_ntoa(response[-4:])
        if not live:
            self.now += 31
        entered, release = Event(), Event()
        original = self.authority.resolver
        def held(name):
            if name == 'example.com':
                entered.set()
                if not release.wait(10):
                    raise OSError('test resolver was not released')
            return original(name)
        self.authority.resolver = held
        with ThreadPoolExecutor(max_workers=2) as pool:
            slow = pool.submit(self.authority.revalidate, self.cached)
            self.assertTrue(entered.wait(3))
            try:
                fast = pool.submit(self.authority.revalidate, other)
                policy, binding = fast.result(timeout=3)
                self.assertFalse(release.is_set())
                self.assertEqual((policy['digest'], binding['window']), (self.policy['digest'], self.window))
            finally:
                release.set()
            slow.result(timeout=3)
        self.assertEqual(self.resolutions.count('other.example.com'), 1 if live else 2)
        self.assertEqual(self.resolutions.count('example.com'), 2)

    def test_slow_refresh_does_not_block_another_expired_route(self):
        self._other_route_while_resolver_is_held(live=False)

    def test_slow_refresh_does_not_block_another_live_route(self):
        self._other_route_while_resolver_is_held(live=True)

    def test_same_route_waiter_timeout_does_not_drop_the_holders_lock(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        entered, release = Event(), Event()
        self.now += 31
        original = self.authority.resolver
        def held(name):
            entered.set()
            if not release.wait(10):
                raise OSError('test resolver was not released')
            return original(name)
        self.authority.resolver = held
        with ThreadPoolExecutor(max_workers=2) as pool:
            holder = pool.submit(self.authority.revalidate, self.cached)
            self.assertTrue(entered.wait(3))
            try:
                waiter = pool.submit(self.authority.revalidate, self.cached)
                with self.assertRaisesRegex(ProviderDenied, 'refresh is busy'):
                    waiter.result(timeout=3)
                self.assertFalse(holder.done())
                self.assertEqual(len(self.authority._refresh_routes), 1)
            finally:
                release.set()
            holder.result(timeout=3)
        self.assertEqual(self.authority._refresh_routes, {})
        self.authority.revalidate(self.cached)
        self.assertEqual(self.resolutions, ['example.com', 'example.com'])
