"""Hostile tests for bounded generation-bound DNS wire handling."""

from pathlib import Path
import ipaddress
import json
import random
import struct
import tempfile
import unittest
from uuid import uuid4

from testing.hostname_state_test_support import SelectedHostnameStores
from .hostname_dns import (
    DNS_CLASS_IN,
    DNS_RCODE_FORMERR,
    DNS_RCODE_NXDOMAIN,
    DNS_RCODE_NOTIMP,
    DNS_RCODE_NOERROR,
    DNS_RCODE_REFUSED,
    DNS_RCODE_SERVFAIL,
    DNS_TYPE_A,
    DNS_TYPE_AAAA,
    DNSWireError,
    HostnameDNSHandler,
    MAX_DNS_MESSAGE_BYTES,
    TrustedResolverNegative,
    parse_dns_query,
)
from .hostname_mapping import HostnameMappingDenied, HostnameMappingStore
from .hostname_policy import compile_policy
from .hostname_policy_binding import HostnamePolicyBindingStore


NOW = 2_000_000_000


def rule(hostname):
    return {"hostname": hostname, "protocol": "https", "ports": [443],
            "starts_at": None, "expires_at": None}


def compiled(hostname="portal.example.com"):
    return compile_policy({
        "schema": 1,
        "mode": "defaults-plus-team",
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


def wire_name(hostname):
    return b"".join(bytes([len(label)]) + label.encode("ascii")
                    for label in hostname.split(".")) + b"\0"


def query(hostname="portal.example.com", *, query_type=DNS_TYPE_A,
          query_class=DNS_CLASS_IN, transaction_id=0x1234, flags=0x0100,
          counts=(1, 0, 0, 0), tail=b""):
    return (struct.pack("!HHHHHH", transaction_id, flags, *counts)
            + wire_name(hostname) + struct.pack("!HH", query_type, query_class) + tail)


def header(message):
    transaction_id, flags, questions, answers, authorities, additionals = struct.unpack(
        "!HHHHHH", message[:12])
    return {
        "transaction_id": transaction_id,
        "flags": flags,
        "rcode": flags & 0xF,
        "questions": questions,
        "answers": answers,
        "authorities": authorities,
        "additionals": additionals,
    }


def answer_record(message, request):
    offset = 12 + len(request) - 12
    name, record_type, record_class, ttl, length = struct.unpack(
        "!2sHHIH", message[offset:offset + 12])
    value = message[offset + 12:offset + 12 + length]
    return name, record_type, record_class, ttl, value


def negative_ttl(message, request):
    offset = len(request)
    return struct.unpack("!I", message[offset + 6:offset + 10])[0]


class HostnameDNSFixture(SelectedHostnameStores, unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.root.chmod(0o700)
        self.binding_store = HostnamePolicyBindingStore(
            self.root / "bindings.sqlite", initialize=True)
        self.addCleanup(self.binding_store.close)
        self.mapping_store = HostnameMappingStore(
            self.root / "mappings.sqlite", initialize=True, capacity=16)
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
        self.resolver_calls = []
        self.resolver_value = {
            "schema": 1,
            "hostname": "portal.example.com",
            "aliases": [],
            "addresses": ["8.8.8.8", "2606:4700:4700::1111"],
            "ttl": 300,
        }

    def resolver(self, hostname):
        self.resolver_calls.append(hostname)
        if isinstance(self.resolver_value, Exception):
            raise self.resolver_value
        return self.resolver_value

    @staticmethod
    def allocator(hostname, generation, window):
        return {
            "synthetic_ipv4": f"198.18.0.{generation}",
            "synthetic_ipv6": f"fd76:6167:656e:7400::{generation}",
        }

    def handler(self, **changes):
        values = {
            "policy": self.policy,
            "binding_store": self.binding_store,
            "mapping_store": self.mapping_store,
            "owner": self.owner,
            "generation": 1,
            "window": self.window,
            "protocol": "https",
            "port": 443,
            "resolver": self.resolver,
            "allocator": self.allocator,
        }
        values.update(changes)
        return HostnameDNSHandler(**values)


class HostnameDNSHandlerTests(HostnameDNSFixture):
    def test_a_and_aaaa_answers_are_synthetic_and_ttl_bounded(self):
        handler_instance = self.handler()
        for query_type, expected in (
                (DNS_TYPE_A, "198.18.0.1"),
                (DNS_TYPE_AAAA, "fd76:6167:656e:7400::1")):
            with self.subTest(query_type=query_type):
                request = query(query_type=query_type)
                response = handler_instance.handle_udp(request, now=NOW)
                details = header(response)
                self.assertEqual(details["transaction_id"], 0x1234)
                self.assertEqual(details["rcode"], DNS_RCODE_NOERROR)
                self.assertEqual((details["questions"], details["answers"]), (1, 1))
                self.assertEqual(details["flags"] & 0x8180, 0x8180)
                name, record_type, record_class, ttl, value = answer_record(response, request)
                self.assertEqual(name, b"\xc0\x0c")
                self.assertEqual((record_type, record_class, ttl),
                                 (query_type, DNS_CLASS_IN, 60))
                self.assertEqual(str(ipaddress.ip_address(value)), expected)
                self.assertLessEqual(len(response), MAX_DNS_MESSAGE_BYTES)


    def test_denied_hostname_never_reaches_the_trusted_resolver(self):
        refused = []
        handler_instance = self.handler(on_refused=refused.append)
        response = handler_instance.handle_udp(query("sibling.example.com"), now=NOW)
        self.assertEqual(header(response)["rcode"], DNS_RCODE_REFUSED)
        self.assertEqual(self.resolver_calls, [])
        # ADR 0228: only a policy refusal names its hostname, for the 400-day destination record.
        handler_instance.handle_udp(query(), now=NOW)
        self.assertEqual(refused, ["sibling.example.com"])

    def test_host_bound_dynamic_window_follows_only_the_current_binding(self):
        allocations = {}

        def allocate(_hostname, _generation, window):
            index = allocations.setdefault(window, len(allocations) + 1)
            return {
                "synthetic_ipv4": f"198.18.0.{index}",
                "synthetic_ipv6": f"fd76:6167:656e:7400::{index}",
            }

        handler_instance = self.handler(window=None, allocator=allocate)
        request = query()
        first = handler_instance.handle_udp(request, now=NOW)
        self.assertEqual(str(ipaddress.ip_address(answer_record(first, request)[4])),
                         "198.18.0.1")
        self.binding_store.close_window(
            owner=self.owner, generation=1, window=self.window)
        denied = handler_instance.handle_udp(request, now=NOW)
        self.assertEqual(header(denied)["rcode"], DNS_RCODE_REFUSED)
        replacement = str(uuid4())
        self.binding_store.install(
            self.policy,
            owner=self.owner,
            generation=1,
            window=replacement,
            window_expires_at=NOW + 120,
            now=NOW,
        )
        reopened = handler_instance.handle_udp(request, now=NOW)
        self.assertEqual(str(ipaddress.ip_address(answer_record(reopened, request)[4])),
                         "198.18.0.2")


    def test_resolver_negative_has_bounded_soa_ttl_and_no_mapping(self):
        self.resolver_value = TrustedResolverNegative(rcode=DNS_RCODE_NXDOMAIN, ttl=5)
        request = query()
        response = self.handler().handle_udp(request, now=NOW)
        details = header(response)
        self.assertEqual(details["rcode"], DNS_RCODE_NXDOMAIN)
        self.assertEqual((details["answers"], details["authorities"]), (0, 1))
        self.assertEqual(negative_ttl(response, request), 5)
        self.assertLessEqual(len(response), MAX_DNS_MESSAGE_BYTES)
        self.assertEqual(self.selected_sql(self.mapping_store,
            "SELECT count(*) FROM mappings").fetchone()[0], 0)
        with self.assertRaises(ValueError):
            TrustedResolverNegative(ttl=6)

    def test_resolver_failure_and_invalid_answer_fail_closed(self):
        for value in (
                RuntimeError("resolver unavailable"),
                {"schema": 1, "hostname": "portal.example.com", "aliases": [],
                 "addresses": ["127.0.0.1"], "ttl": 60}):
            with self.subTest(value=value):
                self.resolver_value = value
                response = self.handler().handle_udp(query(), now=NOW)
                self.assertEqual(header(response)["rcode"], DNS_RCODE_SERVFAIL)
        self.assertEqual(self.selected_sql(self.mapping_store,
            "SELECT count(*) FROM mappings").fetchone()[0], 0)


    def test_mismatched_resolver_name_poisons_the_queried_hostname(self):
        handler_instance = self.handler()
        self.assertEqual(
            header(handler_instance.handle_udp(query(), now=NOW))["rcode"],
            DNS_RCODE_NOERROR,
        )
        self.resolver_value = {
            **self.resolver_value,
            "hostname": "sibling.example.com",
        }
        denied = handler_instance.handle_udp(query(), now=NOW + 1)
        self.assertEqual(header(denied)["rcode"], DNS_RCODE_REFUSED)
        self.assertEqual(
            self.selected_sql(self.mapping_store, "SELECT state FROM mappings").fetchone()[0],
            "rebound",
        )

    def test_unsupported_types_and_classes_receive_not_implemented(self):
        for changes in ({"query_type": 5}, {"query_type": 255}, {"query_class": 3}):
            with self.subTest(changes=changes):
                request = query(**changes)
                with self.assertRaises(DNSWireError):
                    parse_dns_query(request)
                response = self.handler().handle_udp(request, now=NOW)
                details = header(response)
                self.assertEqual(details["rcode"], DNS_RCODE_NOTIMP)
                self.assertEqual(details["questions"], 1)
                self.assertLessEqual(len(response), MAX_DNS_MESSAGE_BYTES)
        self.assertEqual(self.resolver_calls, [])

    def test_malformed_compressed_multiple_and_extended_queries_are_rejected(self):
        base_header = struct.pack("!HHHHHH", 0x4321, 0x0100, 1, 0, 0, 0)
        cases = (
            b"",
            b"\x43\x21\x01",
            struct.pack("!HHHHHH", 0x4321, 0x0100, 0, 0, 0, 0),
            query(counts=(2, 0, 0, 0)),
            query(counts=(1, 1, 0, 0)),
            query(counts=(1, 0, 0, 1)),
            base_header + b"\xc0\x0c" + struct.pack("!HH", DNS_TYPE_A, DNS_CLASS_IN),
            base_header + bytes([64]) + b"a" * 64 + b"\0" + struct.pack(
                "!HH", DNS_TYPE_A, DNS_CLASS_IN),
            base_header + wire_name("Portal.example.com") + struct.pack(
                "!HH", DNS_TYPE_A, DNS_CLASS_IN),
            base_header + wire_name("bad_name.example.com") + struct.pack(
                "!HH", DNS_TYPE_A, DNS_CLASS_IN),
            base_header + wire_name("localhost") + struct.pack(
                "!HH", DNS_TYPE_A, DNS_CLASS_IN),
            query(tail=b"\0"),
            query(flags=0x0200),
            # Review: a wildcard, a NUL or non-ASCII byte in a label, and an overlong name.
            base_header + b"\x01*" + wire_name("example.com") + struct.pack("!HH", DNS_TYPE_A, DNS_CLASS_IN),
            base_header + b"\x08por\x00tal" + wire_name("example.com") + struct.pack("!HH", DNS_TYPE_A, DNS_CLASS_IN),
            base_header + b"\x06portal\x05ex\xe4mp" + wire_name("com") + struct.pack("!HH", DNS_TYPE_A, DNS_CLASS_IN),
            base_header + b"".join(b"\x3f" + b"a" * 63 for _ in range(4)) + wire_name("com")
            + struct.pack("!HH", DNS_TYPE_A, DNS_CLASS_IN),
            query() + b"x" * MAX_DNS_MESSAGE_BYTES,
        )
        for request in cases:
            with self.subTest(request=request[:24]):
                response = self.handler().handle_udp(request, now=NOW)
                self.assertEqual(header(response)["rcode"], DNS_RCODE_FORMERR)
                self.assertLessEqual(len(response), MAX_DNS_MESSAGE_BYTES)
        self.assertEqual(self.resolver_calls, [])

    def test_parser_accepts_only_immutable_canonical_single_questions(self):
        parsed = parse_dns_query(query(query_type=DNS_TYPE_AAAA))
        self.assertEqual(parsed["hostname"], "portal.example.com")
        self.assertEqual(parsed["type"], DNS_TYPE_AAAA)
        with self.assertRaises(DNSWireError):
            parse_dns_query(bytearray(query()))

    def test_tcp_requires_one_complete_bounded_frame(self):
        request = query()
        frame = struct.pack("!H", len(request)) + request
        response = self.handler().handle_tcp(frame, now=NOW)
        self.assertEqual(struct.unpack("!H", response[:2])[0], len(response) - 2)
        self.assertEqual(header(response[2:])["rcode"], DNS_RCODE_NOERROR)
        invalid = (
            b"",
            b"\0",
            struct.pack("!H", len(request) + 1) + request,
            struct.pack("!H", len(request)) + request + b"x",
            struct.pack("!H", MAX_DNS_MESSAGE_BYTES + 1)
            + b"x" * (MAX_DNS_MESSAGE_BYTES + 1),
        )
        for frame in invalid:
            with self.subTest(length=len(frame)), self.assertRaises(DNSWireError):
                self.handler().handle_tcp(frame, now=NOW)


if __name__ == "__main__":
    unittest.main()


class HostnameDNSObservationTests(HostnameDNSFixture):
    """ADR 0120 observe mode at the decision site: the candidate is evaluated
    after an allow and reported; it never changes an answer."""

    def setUp(self):
        super().setUp()
        self.observations = []
        self.candidate = compile_policy({
            "schema": 1, "mode": "defaults-plus-team", "policy_revision": 2, "platform_revision": 1,
            "evaluated_at": NOW, "expires_at": NOW + 300,
            "company_defaults": [rule("other.example.com")],
            "company_restrictions": [rule("portal.example.com")],
            "company_locks": [], "teams": [], "platform_denials": [], "mandatory_mediation": [],
        }, public_suffixes={"com"})

    def observing(self, **changes):
        values = {"observed": self.candidate,
                  "on_observation": lambda *item: self.observations.append(item)}
        values.update(changes)
        return self.handler(**values)


    def test_a_hostname_the_enforced_policy_denies_stays_denied_and_is_not_observed(self):
        response = self.observing().handle_udp(query("sibling.example.com"), now=NOW)
        self.assertEqual(header(response)["rcode"], DNS_RCODE_REFUSED)
        self.assertEqual(self.observations, [])
        self.assertEqual(self.resolver_calls, [])


    def test_a_raising_callback_or_a_corrupt_candidate_changes_nothing(self):
        def explode(*_item):
            raise RuntimeError("store down")
        handler_instance = self.observing(on_observation=explode)
        expected = self.handler().handle_udp(query(), now=NOW)
        self.assertEqual(handler_instance.handle_udp(query(), now=NOW), expected)
        self.assertEqual(handler_instance.observation_errors, 1)
        corrupt = self.observing(observed={"not": "a policy"})
        self.assertEqual(corrupt.handle_udp(query(), now=NOW), expected)
        self.assertEqual(corrupt.observation_errors, 1)
        self.assertEqual(self.observations, [])

    def test_without_a_candidate_nothing_is_observed(self):
        handler_instance = self.observing(observed=None)
        self.assertEqual(header(handler_instance.handle_udp(query(), now=NOW))["rcode"], DNS_RCODE_NOERROR)
        self.assertEqual(self.observations, [])
        with self.assertRaises(TypeError):
            self.handler(on_observation="not callable")
