"""Tests for bounded host-side public DNS resolution."""

import ipaddress
import struct
from unittest import TestCase

from .hostname_dns import (
    DNS_TYPE_A as DNS_A,
    DNS_TYPE_AAAA as DNS_AAAA,
    DNS_TYPE_CNAME as DNS_CNAME,
    MAX_MAPPING_SECONDS,
    MIN_MAPPING_SECONDS,
    PublicDNSResolver,
    PublicDNSResolverError,
    TrustedResolverNegative,
    _name,
    parse_resolver_endpoint,
)


def wire_name(name):
    return b"".join(bytes([len(label)]) + label.encode("ascii")
                    for label in name.split(".")) + b"\0"


def answer(query, records=(), *, flags=0x8180, identifier=None):
    request_id = struct.unpack("!H", query[:2])[0]
    offset = 12
    _question, offset = _name(query, offset)
    question = query[12:offset + 4]
    body = bytearray()
    for name, kind, value, ttl in records:
        if kind == DNS_CNAME:
            payload = wire_name(value)
        else:
            payload = ipaddress.ip_address(value).packed
        body.extend(wire_name(name))
        body.extend(struct.pack("!HHIH", kind, 1, ttl, len(payload)))
        body.extend(payload)
    return (struct.pack("!HHHHHH", request_id if identifier is None else identifier,
                        flags, 1, len(records), 0, 0)
            + question + bytes(body))


class Exchange:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, endpoint, query, *, tcp, timeout):
        self.calls.append((endpoint, query, tcp, timeout))
        value = self.responses.pop(0)
        return value(query) if callable(value) else value


class PublicDNSResolverTests(TestCase):
    def test_host_cli_endpoint_parser_accepts_only_numeric_addresses(self):
        self.assertEqual(parse_resolver_endpoint("127.0.0.53"), ["127.0.0.53", 53])
        self.assertEqual(parse_resolver_endpoint("1.1.1.1:5353"), ["1.1.1.1", 5353])
        self.assertEqual(parse_resolver_endpoint("[2001:4860:4860::8888]:53"),
                         ["2001:4860:4860::8888", 53])
        for value in ("resolver.example", "1.1.1.1:0", "[::1]", "224.0.0.1"):
            with self.subTest(value=value), self.assertRaises(PublicDNSResolverError):
                parse_resolver_endpoint(value)

    def resolver(self, responses):
        self.exchange = Exchange(responses)
        return PublicDNSResolver(
            [("127.0.0.53", 53)], exchange=self.exchange,
            identifier_factory=lambda: 0x1234, clock=lambda: 0)


    def test_cnbc_cname_with_underscore_resolves_without_granting_alias_input(self):
        first = lambda query: answer(query, [
            ("www.cnbc.com", DNS_CNAME, "vs_www.cnbc.com.edgekey.net", 25),
        ])
        second = lambda query: answer(query, [
            ("vs_www.cnbc.com.edgekey.net", DNS_CNAME,
             "e3794.dsca.akamaiedge.net", 20),
        ])
        resolver = self.resolver([
            first, second,
            lambda query: answer(query, [
                ("e3794.dsca.akamaiedge.net", DNS_A, "23.63.156.9", 15),
            ]),
            first, second,
            lambda query: answer(query, [
                ("e3794.dsca.akamaiedge.net", DNS_AAAA,
                 "2600:1403:c400:1380::ed2", 12),
            ]),
        ])
        result = resolver("www.cnbc.com")
        self.assertEqual(result["aliases"], [
            "vs_www.cnbc.com.edgekey.net", "e3794.dsca.akamaiedge.net",
        ])
        self.assertEqual(result["addresses"], [
            "23.63.156.9", "2600:1403:c400:1380::ed2",
        ])
        self.assertEqual(result["ttl"], 12)
        with self.assertRaises(PublicDNSResolverError):
            resolver("vs_www.cnbc.com.edgekey.net")

    def test_udp_truncation_retries_the_same_question_over_tcp(self):
        resolver = self.resolver([
            lambda query: answer(query, flags=0x8380),
            lambda query: answer(query, [
                ("portal.example.com", DNS_A, "93.184.216.34", 30),
            ]),
            lambda query: answer(query, flags=0x8183),
        ])
        result = resolver("portal.example.com")
        self.assertEqual(result["addresses"], ["93.184.216.34"])
        self.assertEqual([call[2] for call in self.exchange.calls], [False, True, False])

    def test_compressed_alias_suffix_is_validated_as_a_complete_hostname(self):
        def cname(query):
            # Same shape as www.wikipedia.org -> dyna.wikimedia.org: the alias
            # uses a pointer to the question's one-label top-level suffix.
            suffix_offset = query.index(b'\x03org\0')
            payload = b'\x04edge\x07example' + struct.pack('!H', 0xc000 | suffix_offset)
            return (struct.pack('!HHHHHH', 0x1234, 0x8180, 1, 1, 0, 0)
                    + query[12:] + b'\xc0\x0c'
                    + struct.pack('!HHIH', DNS_CNAME, 1, 25, len(payload)) + payload)
        resolver = self.resolver([
            cname,
            lambda query: answer(query, [('edge.example.org', DNS_A, '93.184.216.34', 30)]),
            cname,
            lambda query: answer(query, [('edge.example.org', DNS_AAAA, '2606:2800:220:1:248:1893:25c8:1946', 20)]),
        ])
        result = resolver('www.example.org')
        self.assertEqual(result['aliases'], ['edge.example.org'])
        self.assertEqual(len(result['addresses']), 2)
        self.assertEqual(result['ttl'], 20)

    def test_compressed_names_still_reject_loops_invalid_names_and_oversize(self):
        for message, offset in (
                (b'\xc0\x00', 0),
                (b'\x03org\0', 0),
                (b'\x03org\0\x08bad/name\xc0\x00', 5),
                (wire_name('.'.join(['a' * 63] * 3 + ['com']))
                 + bytes([63]) + b'b' * 63 + b'\xc0\x00', 197)):
            with self.subTest(message=message, offset=offset), self.assertRaises(PublicDNSResolverError):
                _name(message, offset)

    def test_transaction_conflict_and_alias_disagreement_fail_closed(self):
        bad = self.resolver([
            lambda query: answer(query, identifier=0x9999),
            lambda query: answer(query, identifier=0x9999),
        ])
        with self.assertRaises(TrustedResolverNegative):
            bad("portal.example.com")
        conflicting = self.resolver([
            lambda query: answer(query, [
                ("portal.example.com", DNS_CNAME, "a.example.net", 20),
            ]),
            lambda query: answer(query, [
                ("a.example.net", DNS_A, "93.184.216.34", 20),
            ]),
            lambda query: answer(query, [
                ("portal.example.com", DNS_CNAME, "b.example.net", 20),
            ]),
            lambda query: answer(query, [
                ("b.example.net", DNS_AAAA, "2606:2800:220:1:248:1893:25c8:1946", 20),
            ]),
        ])
        with self.assertRaisesRegex(PublicDNSResolverError, "conflicting aliases"):
            conflicting("portal.example.com")


    def test_upstream_servfail_and_timeout_are_counted_by_class(self):
        servfail = self.resolver([
            lambda query: answer(query, flags=0x8182),
            lambda query: answer(query, flags=0x8182),
        ])
        with self.assertRaises(TrustedResolverNegative) as raised:
            servfail("broken.example.com")
        self.assertEqual(raised.exception.rcode, 2)

        def slow(_query):
            raise TimeoutError("timed out")
        timeout = self.resolver([slow, slow])
        with self.assertRaises(TrustedResolverNegative):
            timeout("slow.example.com")
        self.assertEqual((servfail.counts["upstream_servfail"], servfail.counts["upstream_timeout"]),
                         (1, 0))
        self.assertEqual((timeout.counts["upstream_servfail"], timeout.counts["upstream_timeout"]),
                         (0, 1))


class ShortTTLTests(TestCase):
    """ADR 0026 amendment 2026-10-23: a mapping lives max(TTL, 5 s) up to 60 s."""

    def resolver(self, ttl, *, latency=0.0, start=100.99, family_ttl=None):
        self.now = [start]

        def respond(record_type, value):
            def reply(query):
                self.now[0] += latency
                return answer(query, [("portal.example.com", record_type, value,
                                       ttl if family_ttl is None or record_type == DNS_A
                                       else family_ttl)])
            return reply
        self.exchange = Exchange([respond(DNS_A, "93.184.216.34"),
                                  respond(DNS_AAAA, "2606:2800:220:1:248:1893:25c8:1946")])
        return PublicDNSResolver([("127.0.0.53", 53)], exchange=self.exchange,
                                 identifier_factory=lambda: 0x1234, clock=lambda: self.now[0])


    def test_a_cached_snapshot_never_maps_past_the_cap(self):
        resolver = self.resolver(300, start=10.0)
        self.assertEqual(resolver("portal.example.com")["ttl"], MAX_MAPPING_SECONDS)
        self.now[0] = 50.0
        self.assertEqual(resolver("portal.example.com")["ttl"], 20)
        self.now[0] = 65.0
        self.assertEqual(resolver("portal.example.com")["ttl"], MIN_MAPPING_SECONDS)
        self.assertEqual(len(self.exchange.calls), 2)
        # Four seconds before the cap the floor would pass it: a new answer is asked for.
        self.exchange.responses = [lambda query: answer(query, flags=0x8183)] * 2
        self.now[0] = 66.0
        with self.assertRaises(TrustedResolverNegative):
            resolver("portal.example.com")
        self.assertEqual(len(self.exchange.calls), 4)


class PublicDNSCacheTests(TestCase):

    def test_capacity_and_sixty_second_bound(self):
        now = [10.0]
        resolver = PublicDNSResolver([("1.1.1.1", 53)], clock=lambda: now[0], capacity=1)
        resolver._resolve = lambda host: {"schema": 1, "hostname": host, "aliases": [],
                                         "addresses": ["93.184.216.34"], "ttl": 300}
        self.assertEqual(resolver("example.com")["ttl"], 60)
        with self.assertRaises(TrustedResolverNegative):
            resolver("other.example.com")
        now[0] = 70
        self.assertEqual(resolver("other.example.com")["ttl"], 60)

    def test_a_slow_upstream_does_not_hold_other_lookups_and_one_snapshot_wins(self):
        import threading
        resolver = PublicDNSResolver([("1.1.1.1", 53)], clock=lambda: 10.0)
        entered, release = threading.Event(), threading.Event()
        answers = iter(["93.184.216.34", "93.184.216.35"])

        def resolve(host):
            if host == "slow.example.com":
                address = next(answers)
                entered.set()
                if address.endswith("34"):
                    release.wait(5)
            else:
                address = "192.0.2.1"
            return {"schema": 1, "hostname": host, "aliases": [], "addresses": [address], "ttl": 20}
        resolver._resolve = resolve
        results = []
        slow = threading.Thread(target=lambda: results.append(resolver("slow.example.com")))
        slow.start()
        self.assertTrue(entered.wait(5))
        # Another name resolves and caches while the slow question is in flight.
        fast = []
        other = threading.Thread(target=lambda: fast.append(resolver("fast.example.com")))
        other.start()
        other.join(2)
        self.assertFalse(other.is_alive(), "a slow upstream held the resolver lock")
        self.assertEqual(fast[0]["addresses"], ["192.0.2.1"])
        # A concurrent miss for the same name stores its snapshot first ...
        racing = resolver("slow.example.com")
        release.set()
        slow.join(5)
        # ... and the slower caller returns that snapshot, not its own answer.
        self.assertEqual(results[0]["addresses"], racing["addresses"])
        self.assertEqual(resolver("slow.example.com")["addresses"], racing["addresses"])
