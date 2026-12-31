"""A pure hostname widening adopted in a running generation (ADR 0121).

The node network, its policy, binding and window stores, the generation
DNS authority, and the pass-through gateway with its connection and mapping
stores are the real ones. In the open edition the window store is the
sink store, which keeps no window record. The OS drivers, the public resolver, the
upstream sockets, and the guest are fakes.
"""
import json
import socket
import threading
from unittest import TestCase, skipUnless, mock

from .hostname_dns import GenerationDNSAuthority
from .hostname_passthrough import GenerationPassthroughGateway, HostnamePassthroughDialer
from .test_hostname_generation_dns import query, rcode
from .test_tls_client_hello import client_hello
from . import test_hostname_node_application as fixtures
from testing.edition_test_support import no_extensions
from testing.hostname_postgresql_test_support import POSTGRES, HostnameParentFixture


class Flow:
    """One guest connection relayed by the gateway in its own thread."""

    def __init__(self, gateway, upstreams, hostname, synthetic):
        self.guest, peer = socket.socketpair()
        self.result = {}
        self.upstreams = upstreams
        count = len(upstreams)

        def run():
            try:
                self.result['value'] = gateway.handle(peer, synthetic_destination=synthetic)
            except Exception as exc:  # noqa: BLE001 - asserted by the test
                self.result['error'] = exc
            finally:
                peer.close()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        hello = client_hello(hostname)
        try:
            self.guest.sendall(hello)
        except OSError:
            pass  # a gateway that refused at once has already closed the peer
        self.guest.settimeout(3)
        self.upstream = None
        for _ in range(300):
            if len(upstreams) > count or not self.thread.is_alive():
                break
            self.thread.join(0.01)
        if len(upstreams) > count:
            self.upstream = upstreams[count]
            self.upstream.settimeout(3)
            received = b''
            while len(received) < len(hello):
                received += self.upstream.recv(65536)

    def exchange(self, payload=b'ping'):
        """True when bytes still pass both ways on this open connection."""
        try:
            self.guest.sendall(payload)
            if self.upstream.recv(len(payload)) != payload:
                return False
            self.upstream.sendall(payload[::-1])
            return self.guest.recv(len(payload)) == payload[::-1]
        except OSError:
            return False

    def ended(self):
        self.thread.join(3)
        return not self.thread.is_alive()

    def close(self):
        self.guest.close()
        if self.upstream is not None:
            self.upstream.close()
        self.thread.join(3)


@skipUnless(POSTGRES, 'Requires private verified-TLS PostgreSQL.')
class PureWideningInPlaceTests(HostnameParentFixture, TestCase):
    reuse_hostname_connections = True

    document = fixtures.NodeHostnameApplicationTests.document
    apply = fixtures.NodeHostnameApplicationTests.apply
    widened = fixtures.NodeHostnameApplicationTests.widened
    narrower = fixtures.NodeHostnameApplicationTests.narrower

    def setUp(self):
        fixtures.NodeHostnameApplicationTests.setUp(self)
        self.apply()
        # The host starts the services while packets are denied and installs the policy only after they are ready:
        # they start without a policy and refuse each question until then.
        services = self.lifecycle.runtime.adapter.services
        ready = services.ready

        def start_services(context):
            self.build_services()
            self.assertNotEqual(self.resolve('portal.example.com')[0], 0)
            return ready(context)
        with mock.patch.object(services, 'ready', side_effect=start_services) as started:
            self.network.start(self.state)
        started.assert_called_once()
        self.narrow = self.compiled
        self.flows = []
        self.addCleanup(lambda: [flow.close() for flow in self.flows])

    def build_services(self):
        """The DNS authority and the gateway of the generation, as its closed service builds them at its start."""
        state_root = self.root / 'dns-state'
        state_root.mkdir(mode=0o700)
        self.upstreams = []

        def connect(endpoint, timeout):
            client, peer = socket.socketpair()
            self.upstreams.append(peer)
            self.addCleanup(client.close)
            self.addCleanup(peer.close)
            return client

        def resolve(hostname):
            return {'schema': 1, 'hostname': hostname, 'aliases': [],
                    'addresses': ['93.184.216.34'], 'ttl': 30}

        with no_extensions('tools'):
            self.dns = GenerationDNSAuthority({
                'schema': 1,
                'context': fixtures.generation_context_for(self),
                'generation_policy_store': str(self.lifecycle.store.path.resolve()),
                'binding_store': str(self.lifecycle.binding_store.path.resolve()),
                'window_audit_store': str(self.lifecycle.window_audit_store.path.resolve()),
                'state_root': str(state_root),
                'resolver_endpoints': [['127.0.0.53', 53]],
                'mapping_capacity': 64,
            }, clock=lambda: self.now, resolver=resolve, records_factory=self.parent)
            self.addCleanup(self.dns.close)
            # The host's real interface list needs /usr/sbin/ip, which the CI
            # image lacks; no fake upstream is a host address.
            self.gateway = GenerationPassthroughGateway(self.dns, connection_factory=connect,
                                                        host_addresses=lambda: frozenset())
        self.addCleanup(self.gateway.close)

    def resolve(self, hostname):
        """The DNS rcode and, when answered, the synthetic IPv4 address."""
        response = self.dns.handle_udp(query(hostname))
        code = rcode(response)
        return code, (socket.inet_ntoa(response[-4:]) if code == 0 else None)

    def flow(self, hostname, synthetic):
        flow = Flow(self.gateway, self.upstreams, hostname, synthetic)
        self.flows.append(flow)
        return flow

    def records(self):
        """(hostname, policy digest, window) for each connection record, in order. The records are in the
        generation child's memory (ADR 0026 amendment of 2026-11-12)."""
        rows = self.gateway.connections.db.records._tables['rows'].values()
        bodies = sorted((json.loads(row['body']) for row in rows),
                        key=lambda body: (body['opened_at'], str(body['expires_at'])))
        return [(body['hostname'], body['policy_digest'], body['window']) for body in bodies]

    def widen_and_adopt(self):
        self.events.clear()
        self.compiled = self.widened()
        self.now += 5
        self.apply(revision=2)
        self.assertEqual(self.events, [])
        return self.network.adopt(self.state)

    def test_the_next_dispatch_reaches_the_new_host_and_keeps_open_flows(self):
        # Without extension routes, no DNS observer is attached, the dialer is plain, and no route proxy runs.
        from scripts.hostname_egress_closed_service import route_part_proxy
        self.assertIsNone(self.dns.observe)
        self.assertIs(type(self.gateway.dialer), HostnamePassthroughDialer)
        with no_extensions():
            self.assertIsNone(route_part_proxy(self.dns))
        code, cached = self.resolve('portal.example.com')
        self.assertEqual(code, 0)
        held = self.flow('portal.example.com', cached)
        self.assertTrue(held.exchange())
        self.assertEqual(self.resolve('added.example.com')[0], 5)
        self.events.clear()
        # Acknowledged but not adopted: the run is not widened.
        self.compiled = self.widened()
        self.now += 5
        self.apply(revision=2)
        self.assertEqual(self.events, [])
        self.assertEqual(self.network.renew(self.state)['state'], 'ready')
        self.assertEqual(self.resolve('added.example.com')[0], 5)
        self.assertTrue(held.exchange())
        # The dispatch boundary adopts the wider policy in the same generation.
        self.assertEqual(self.network.adopt(self.state), 'adopted')
        self.assertEqual(self.events, [])
        self.assertTrue(held.exchange(b'after adoption'))
        code, added = self.resolve('added.example.com')
        self.assertEqual(code, 0)
        new = self.flow('added.example.com', added)
        self.assertTrue(new.exchange())
        # A guest's cached answer for the old host still connects, under the
        # policy and window that issued it.
        old = self.flow('portal.example.com', cached)
        self.assertTrue(old.exchange())
        # A fresh answer for the old host comes from the successor window.
        code, fresh = self.resolve('portal.example.com')
        self.assertEqual(code, 0)
        self.assertNotEqual(fresh, cached)
        renewed = self.flow('portal.example.com', fresh)
        self.assertTrue(renewed.exchange())
        narrow, wider = self.narrow['digest'], self.compiled['digest']
        records = self.records()
        windows = {digest: window for _, digest, window in records}
        predecessor, successor = windows[narrow], windows[wider]
        self.window_checks(self.lifecycle.window_audit_store, 'windows', windows=[predecessor, successor])
        self.assertNotEqual(predecessor, successor)
        self.assertCountEqual(records, [
            ('portal.example.com', narrow, predecessor),
            ('added.example.com', wider, successor),
            ('portal.example.com', narrow, predecessor),
            ('portal.example.com', wider, successor),
        ])
        self.assertTrue(held.exchange(b'still open'))

    def test_a_restriction_after_adoption_closes_flows_of_both_windows(self):
        code, cached = self.resolve('portal.example.com')
        held = self.flow('portal.example.com', cached)
        self.assertTrue(held.exchange())
        self.assertEqual(self.widen_and_adopt(), 'adopted')
        added = self.flow('added.example.com', self.resolve('added.example.com')[1])
        self.assertTrue(added.exchange())
        self.compiled = self.narrower()
        self.now += 5
        self.apply(revision=3)
        self.assertIn('services-stopped', self.events)
        for flow in (held, added):
            self.assertTrue(flow.ended())
            self.assertIn('error', flow.result)
        self.assertEqual(self.resolve('added.example.com')[0], 5)
        self.assertEqual(self.resolve('portal.example.com')[0], 5)

    def test_an_old_connection_outlives_its_mapping_only_while_its_window_lasts(self):
        """ADR 0177 amendment 2026-11-15: the connection's own window, not its DNS
        mapping, carries an open connection; the window's lapse still ends it."""
        self.dns.resolver = lambda name: {'schema': 1, 'hostname': name, 'aliases': [],
                                         'addresses': ['93.184.216.34'], 'ttl': 1}
        _, cached = self.resolve('portal.example.com')
        held = self.flow('portal.example.com', cached)
        self.assertTrue(held.exchange())
        self.now += 2
        self.dns.revalidate(cached)
        self.assertTrue(held.exchange())
        fresh = self.flow('portal.example.com', cached)
        self.assertTrue(fresh.exchange())
        self.now += 60
        self.assertTrue(held.ended())

    def test_expired_dns_from_live_predecessor_refreshes_under_original_policy(self):
        self.dns.resolver = lambda name: {'schema': 1, 'hostname': name, 'aliases': [],
                                         'addresses': ['93.184.216.34'], 'ttl': 1}
        _, cached = self.resolve('portal.example.com')
        original_policy, original_binding = self.dns.admitted(cached, self.now)
        self.assertEqual(self.widen_and_adopt(), 'adopted')
        policy, binding = self.dns.revalidate(cached)
        self.assertEqual(policy['digest'], original_policy['digest'])
        self.assertEqual(binding['window'], original_binding['window'])
        flow = self.flow('portal.example.com', cached)
        self.assertTrue(flow.exchange())
        self.assertEqual(self.records()[-1][1:], (policy['digest'], binding['window']))

    def test_a_cached_answer_from_a_lapsed_predecessor_window_is_refused(self):
        """The predecessor is never renewed; it lapses at its own expiry."""
        code, cached = self.resolve('portal.example.com')
        self.assertEqual(self.widen_and_adopt(), 'adopted')
        self.now += 26
        self.apply(revision=3)
        self.assertEqual(self.network.renew(self.state)['state'], 'ready')
        late = self.flow('portal.example.com', cached)
        self.assertTrue(late.ended())
        self.assertIsNone(late.upstream)
        self.assertEqual(self.resolve('portal.example.com')[0], 0)
