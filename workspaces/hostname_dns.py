"""Bounded DNS for the ADR 0026 hostname egress application guard.

The module has three parts.
The wire part parses guest questions and builds bounded answers; it opens no socket.
The public resolver asks only host-selected recursive resolvers.
The generation authority answers DNS for one generation from current policy,
window, mapping and allocation stores that trusted host code selects.
No part reads authority from a guest message or creates a guest route, gateway,
connection or packet authority.
These are application guards, not network boundaries.
"""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import ipaddress
import math
import os
from pathlib import Path
import secrets
import socket
import stat
import struct
import threading
import time

from .firecracker import ProviderDenied
from .hostname_egress_generation_policy import GenerationHostnamePolicyStore
from .hostname_egress_runtime import checked_context
from .hostname_mapping import (
    DNSAliasError,
    HostnameMappingDenied,
    HostnameMappingError,
    HostnameMappingStore,
    SyntheticAddressAllocationError,
    SyntheticAddressAllocator,
    canonical_dns_alias,
)
from .hostname_policy import HostnamePolicyError, decide, normalize_hostname
from .hostname_policy_binding import HostnamePolicyBindingError, HostnamePolicyBindingStore
# The resolver endpoint rule stays in a leaf module that the launcher composition
# imports without this module's dependencies; it is re-exported here.
from .hostname_resolver_endpoint import (  # noqa: F401
    PublicDNSResolverError, checked_resolver_endpoint, parse_resolver_endpoint)
from .hostname_window_contract import HostnameWindowError
from .network_observation_selection import open_observation_store
from .network_observation import BatchedObservations
from .hostname_state import memory_records
from .observed_policy import ObservedPolicyLoader


DNS_CLASS_IN = 1
DNS_TYPE_A = 1
DNS_TYPE_CNAME = 5
DNS_TYPE_SOA = 6
DNS_TYPE_AAAA = 28
DNS_RCODE_NOERROR = 0
DNS_RCODE_FORMERR = 1
DNS_RCODE_SERVFAIL = 2
DNS_RCODE_NXDOMAIN = 3
DNS_RCODE_NOTIMP = 4
DNS_RCODE_REFUSED = 5
MAX_DNS_MESSAGE_BYTES = 512
MAX_NEGATIVE_TTL = 5
# One saturating bound for every outcome count; never a hostname.
COUNT_BOUND = 2 ** 31 - 1
_QUERY_ALLOWED_FLAGS = 0x0100
_RESPONSE_FLAGS = 0x8080


class DNSWireError(ValueError):
    """The guest DNS message is malformed or outside the bounded profile."""

    def __init__(self, message, *, transaction_id=0, request_flags=0, question=None,
                 rcode=DNS_RCODE_FORMERR):
        super().__init__(message)
        self.transaction_id = transaction_id
        self.request_flags = request_flags
        self.question = question
        self.rcode = rcode


class TrustedResolverNegative(Exception):
    """A trusted resolver reports a bounded negative outcome."""

    def __init__(self, *, rcode=DNS_RCODE_NXDOMAIN, ttl=MAX_NEGATIVE_TTL):
        if (type(rcode) is not int or rcode not in (
                DNS_RCODE_SERVFAIL, DNS_RCODE_NXDOMAIN, DNS_RCODE_REFUSED)):
            raise ValueError("Invalid trusted resolver negative code.")
        if type(ttl) is not int or not 0 <= ttl <= MAX_NEGATIVE_TTL:
            raise ValueError("Invalid trusted resolver negative TTL.")
        super().__init__("Trusted resolver returned a negative response.")
        self.rcode = rcode
        self.ttl = ttl


def _identity_from(message):
    transaction_id = struct.unpack("!H", message[:2])[0] if len(message) >= 2 else 0
    flags = struct.unpack("!H", message[2:4])[0] if len(message) >= 4 else 0
    return transaction_id, flags


def _wire_name(message, offset):
    labels = []
    start = offset
    while True:
        if offset >= len(message):
            raise DNSWireError("Truncated DNS question name.")
        length = message[offset]
        offset += 1
        if length == 0:
            break
        if length & 0xC0:
            raise DNSWireError("Compressed DNS questions are not accepted.")
        if length > 63 or offset + length > len(message):
            raise DNSWireError("Invalid DNS question label.")
        label = message[offset:offset + length]
        offset += length
        try:
            decoded = label.decode("ascii")
        except UnicodeDecodeError as exc:
            raise DNSWireError("DNS question labels must be A-labels.") from exc
        if not decoded or decoded != decoded.lower():
            raise DNSWireError("DNS question is not canonical.")
        labels.append(decoded)
    if not labels or offset - start > 255:
        raise DNSWireError("Invalid DNS question name.")
    hostname = ".".join(labels)
    try:
        canonical = normalize_hostname(hostname)
    except HostnamePolicyError as exc:
        raise DNSWireError("Invalid canonical DNS hostname.") from exc
    if canonical != hostname or canonical.startswith("*."):
        raise DNSWireError("DNS question is not canonical.")
    return hostname, offset


def parse_dns_query(message):
    """Parse one exact uncompressed canonical IN A or AAAA question."""
    if not isinstance(message, bytes):
        raise DNSWireError("DNS messages must be immutable bytes.")
    transaction_id, request_flags = _identity_from(message)
    try:
        if not 12 <= len(message) <= MAX_DNS_MESSAGE_BYTES:
            raise DNSWireError("DNS message size is outside the bounded profile.")
        transaction_id, request_flags, questions, answers, authorities, additionals = (
            struct.unpack("!HHHHHH", message[:12]))
        if request_flags & ~_QUERY_ALLOWED_FLAGS:
            raise DNSWireError("Unsupported DNS query flags.")
        if questions != 1 or answers or authorities or additionals:
            raise DNSWireError("DNS request must contain exactly one bare question.")
        hostname, offset = _wire_name(message, 12)
        if offset + 4 != len(message):
            raise DNSWireError("DNS request has trailing or truncated fields.")
        query_type, query_class = struct.unpack("!HH", message[offset:offset + 4])
        question = message[12:]
        if query_class != DNS_CLASS_IN or query_type not in (DNS_TYPE_A, DNS_TYPE_AAAA):
            raise DNSWireError(
                "Unsupported DNS question type or class.",
                transaction_id=transaction_id,
                request_flags=request_flags,
                question=question,
                rcode=DNS_RCODE_NOTIMP,
            )
        return {
            "transaction_id": transaction_id,
            "request_flags": request_flags,
            "hostname": hostname,
            "type": query_type,
            "class": query_class,
            "question": question,
        }
    except DNSWireError as exc:
        if exc.transaction_id == 0 and exc.request_flags == 0 and exc.question is None:
            exc.transaction_id = transaction_id
            exc.request_flags = request_flags
        raise


def _flags(request_flags, rcode):
    return _RESPONSE_FLAGS | (request_flags & _QUERY_ALLOWED_FLAGS) | rcode


def _negative_response(transaction_id, request_flags, rcode, *, question=None,
                       ttl=MAX_NEGATIVE_TTL):
    ttl = min(max(ttl if type(ttl) is int else 0, 0), MAX_NEGATIVE_TTL)
    question_count = 1 if question is not None else 0
    authority_count = question_count
    header = struct.pack(
        "!HHHHHH",
        transaction_id,
        _flags(request_flags, rcode),
        question_count,
        0,
        authority_count,
        0,
    )
    if question is None:
        return header
    soa_data = b"\0\0" + struct.pack("!IIIII", 0, 0, 0, 0, ttl)
    soa = (b"\xc0\x0c" + struct.pack(
        "!HHIH", DNS_TYPE_SOA, DNS_CLASS_IN, ttl, len(soa_data)) + soa_data)
    response = header + question + soa
    if len(response) > MAX_DNS_MESSAGE_BYTES:
        return struct.pack(
            "!HHHHHH", transaction_id, _flags(request_flags, rcode), 0, 0, 0, 0)
    return response


def _positive_response(query, mapping, now):
    remaining = mapping["expires_at"] - now
    ttl = min(mapping["ttl"], remaining, 60)
    if type(ttl) is not int or ttl < 1:
        raise HostnameMappingDenied("Hostname mapping unavailable.")
    address = (mapping["synthetic_ipv4"] if query["type"] == DNS_TYPE_A
               else mapping["synthetic_ipv6"])
    packed = ipaddress.ip_address(address).packed
    expected = 4 if query["type"] == DNS_TYPE_A else 16
    if len(packed) != expected:
        raise HostnameMappingError("Synthetic DNS answer has the wrong address family.")
    header = struct.pack(
        "!HHHHHH",
        query["transaction_id"],
        _flags(query["request_flags"], DNS_RCODE_NOERROR),
        1,
        1,
        0,
        0,
    )
    answer = (b"\xc0\x0c" + struct.pack(
        "!HHIH", query["type"], DNS_CLASS_IN, ttl, len(packed)) + packed)
    response = header + query["question"] + answer
    if len(response) > MAX_DNS_MESSAGE_BYTES:
        raise DNSWireError("Synthetic DNS response exceeds its size limit.")
    return response


def refused_dns_response(message):
    """Return a bounded refusal without granting resolver or mapping authority."""
    try:
        query = parse_dns_query(message)
    except DNSWireError as exc:
        return _negative_response(
            exc.transaction_id,
            exc.request_flags,
            exc.rcode,
            question=exc.question,
        )
    return _negative_response(
        query["transaction_id"],
        query["request_flags"],
        DNS_RCODE_REFUSED,
        question=query["question"],
    )


# "unsupported" is a well-formed question of a type the guard does not answer,
# such as Chrome's HTTPS (65) or SVCB (64) record queries; it still gets NOTIMP.
DNS_OUTCOMES = ("answered", "negative", "denied", "unavailable", "failed", "malformed",
                "unsupported")


class HostnameDNSHandler:
    """Answer bounded DNS messages under one host-bound generation context."""

    def __init__(self, *, policy, binding_store, mapping_store, owner, generation,
                 window, protocol, port, resolver, allocator, on_mapping=None,
                 before_decision=None, on_outcome=None, observed=None,
                 on_observation=None, observe=None, on_refused=None):
        if (not callable(resolver) or not callable(allocator)
                or observe is not None and not callable(observe)
                or on_mapping is not None and not callable(on_mapping)
                or before_decision is not None and not callable(before_decision)
                or on_outcome is not None and not callable(on_outcome)
                or on_refused is not None and not callable(on_refused)
                or on_observation is not None and not callable(on_observation)):
            raise TypeError("Trusted DNS resolver and allocator must be callable.")
        self.policy = deepcopy(policy)
        self.binding_store = binding_store
        self.mapping_store = mapping_store
        self.owner = deepcopy(owner)
        self.generation = generation
        self.window = window
        self.protocol = protocol
        self.port = port
        self.resolver = resolver
        self.allocator = allocator
        # The observation of an allowed name and the mapping store that maps it,
        # ``observe(hostname, protocol=, port=, resolver=, store=)``, that a route part gives; None resolves the name
        # and maps it in ``mapping_store``.
        self.observe = observe
        self.on_mapping = on_mapping
        self.before_decision = before_decision
        self.on_outcome = on_outcome
        # Told the hostname of each question that policy refused, for a destination
        # meter; the outcome counts stay nameless.
        self.on_refused = on_refused
        # ADR 0120 observe mode: the compiled candidate, evaluated after an
        # allow only to report what it would deny. It never changes an answer.
        self.observed = observed
        self.on_observation = on_observation
        self.observation_errors = 0

    def _observe(self, hostname, now):
        """Report an admitted hostname the observed candidate would deny.

        Every failure here is counted and swallowed: the enforced decision
        already stands, and observation can never turn an answer into a
        refusal or a refusal into an answer."""
        if self.observed is None or self.on_observation is None:
            return
        try:
            candidate = decide(
                self.observed,
                hostname=hostname,
                protocol=self.protocol,
                port=self.port,
                at=now,
            )
            if candidate["decision"] != "allow":
                self.on_observation("hostname", hostname, candidate["reason"])
        except Exception:
            self.observation_errors += 1

    def _outcome(self, name):
        """Name one of DNS_OUTCOMES for the question just answered; never the hostname."""
        if self.on_outcome is not None:
            self.on_outcome(name)

    def _mapping(self, query, now):
        try:
            window = self.window
            if window is None:
                binding = self.binding_store.current(
                    self.policy,
                    owner=self.owner,
                    generation=self.generation,
                    now=now,
                )
                window = binding["window"]
            else:
                self.binding_store.require(
                    self.policy,
                    owner=self.owner,
                    generation=self.generation,
                    window=window,
                    now=now,
                )
            decision = decide(
                self.policy,
                hostname=query["hostname"],
                protocol=self.protocol,
                port=self.port,
                at=now,
            )
        except (HostnamePolicyError, HostnamePolicyBindingError) as exc:
            denied = HostnameMappingDenied("DNS authority unavailable.")
            denied.outcome = "unavailable"
            raise denied from exc
        if self.before_decision is not None:
            self.before_decision(query["hostname"], window=window, now=now)
        if decision["decision"] != "allow":
            if self.on_refused is not None:
                self.on_refused(query["hostname"])
            denied = HostnameMappingDenied("DNS authority unavailable.")
            denied.outcome = "denied"
            raise denied
        self._observe(query["hostname"], now)
        observation, store = ((self.resolver(query["hostname"]), self.mapping_store) if self.observe is None else
                              self.observe(query["hostname"], protocol=self.protocol, port=self.port,
                                           resolver=self.resolver, store=self.mapping_store))
        allocation = self.allocator(
            query["hostname"], self.generation, window)
        if not isinstance(allocation, dict) or set(allocation) != {
                "synthetic_ipv4", "synthetic_ipv6"}:
            raise HostnameMappingError("Invalid trusted synthetic address allocation.")
        try:
            mapping = store.observe(
                self.policy,
                self.binding_store,
                observation,
                owner=self.owner,
                generation=self.generation,
                window=window,
                protocol=self.protocol,
                port=self.port,
                synthetic_ipv4=allocation["synthetic_ipv4"],
                synthetic_ipv6=allocation["synthetic_ipv6"],
                now=now,
            )
            if self.on_mapping is not None:
                self.on_mapping(deepcopy(mapping), now=now)
            return mapping
        except HostnameMappingError:
            self.mapping_store.poison(
                self.policy,
                self.binding_store,
                owner=self.owner,
                generation=self.generation,
                window=window,
                hostname=query["hostname"],
                protocol=self.protocol,
                port=self.port,
                now=now,
            )
            raise

    def resolve_mapping(self, hostname, *, now):
        """Resolve a host-selected name with normal policy and audit checks."""
        return self._mapping({"hostname": hostname}, now)

    def handle_udp(self, message, *, now):
        """Return one bounded UDP DNS response without reading authority from the request."""
        try:
            query = parse_dns_query(message)
        except DNSWireError as exc:
            self._outcome("unsupported" if exc.rcode == DNS_RCODE_NOTIMP else "malformed")
            return _negative_response(
                exc.transaction_id,
                exc.request_flags,
                exc.rcode,
                question=exc.question,
            )
        try:
            mapping = self._mapping(query, now)
            self._outcome("answered")
            return _positive_response(query, mapping, now)
        except TrustedResolverNegative as exc:
            self._outcome("negative")
            return _negative_response(
                query["transaction_id"], query["request_flags"], exc.rcode,
                question=query["question"], ttl=exc.ttl)
        except HostnameMappingDenied as exc:
            self._outcome(getattr(exc, "outcome", "unavailable"))
            return _negative_response(
                query["transaction_id"], query["request_flags"], DNS_RCODE_REFUSED,
                question=query["question"])
        except Exception:
            self._outcome("failed")
            return _negative_response(
                query["transaction_id"], query["request_flags"], DNS_RCODE_SERVFAIL,
                question=query["question"])

    def handle_tcp(self, frame, *, now):
        """Handle one complete length-prefixed TCP DNS frame."""
        if not isinstance(frame, bytes) or len(frame) < 2:
            raise DNSWireError("Invalid TCP DNS frame.")
        declared = struct.unpack("!H", frame[:2])[0]
        if declared != len(frame) - 2 or declared > MAX_DNS_MESSAGE_BYTES:
            raise DNSWireError("Invalid TCP DNS frame length.")
        response = self.handle_udp(frame[2:], now=now)
        return struct.pack("!H", len(response)) + response


# Public resolver: bounded host-side recursion through trusted resolvers.

MAX_ALIASES = 8
MAX_MESSAGE_BYTES = 4096
MAX_RECORDS = 64
# ADR 0026 amendment 2026-10-23: a guest mapping lives max(authoritative TTL,
# MIN_MAPPING_SECONDS) up to MAX_MAPPING_SECONDS. An answer with TTL 0 or 1
# was a SERVFAIL before, so a name such as news.ycombinator.com never resolved.
MIN_MAPPING_SECONDS = 5
MAX_MAPPING_SECONDS = 60
# Resolution outcome classes the resolver counts; never a hostname.
RESOLVER_COUNTS = ("upstream_nxdomain", "upstream_servfail", "upstream_timeout",
                   "upstream_error", "upstream_invalid", "ttl_floor_applied")


def _canonical_name(value):
    try:
        if not isinstance(value, str):
            raise HostnamePolicyError("Hostname must be text.")
        result = normalize_hostname(value.lower().rstrip("."))
    except HostnamePolicyError as exc:
        raise PublicDNSResolverError("Resolver returned an invalid hostname.") from exc
    if result.startswith("*."):
        raise PublicDNSResolverError("Resolver returned an invalid hostname.")
    return result


def _encoded_name(name):
    encoded = bytearray()
    for label in name.split("."):
        raw = label.encode("ascii")
        if not raw or len(raw) > 63:
            raise PublicDNSResolverError("Invalid DNS query hostname.")
        encoded.append(len(raw))
        encoded.extend(raw)
    encoded.append(0)
    if len(encoded) > 255:
        raise PublicDNSResolverError("Invalid DNS query hostname.")
    return bytes(encoded)


def _name(message, offset, *, trail=None, depth=0):
    if depth > 16:
        raise PublicDNSResolverError("DNS compression depth exceeds its bound.")
    labels = []
    consumed = offset
    jumped = False
    visited = set() if trail is None else set(trail)
    while True:
        if offset >= len(message):
            raise PublicDNSResolverError("DNS name is truncated.")
        length = message[offset]
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(message):
                raise PublicDNSResolverError("DNS compression pointer is truncated.")
            pointer = ((length & 0x3F) << 8) | message[offset + 1]
            if pointer >= len(message) or pointer in visited:
                raise PublicDNSResolverError("DNS compression pointer is invalid.")
            visited.add(pointer)
            suffix, _unused = _name(
                message, pointer, trail=visited, depth=depth + 1)
            labels.extend(suffix.split("."))
            if not jumped:
                consumed = offset + 2
            jumped = True
            break
        if length & 0xC0:
            raise PublicDNSResolverError("DNS label encoding is invalid.")
        offset += 1
        if length == 0:
            if not jumped:
                consumed = offset
            break
        if length > 63 or offset + length > len(message):
            raise PublicDNSResolverError("DNS label is invalid.")
        try:
            labels.append(message[offset:offset + length].decode("ascii"))
        except UnicodeDecodeError as exc:
            raise PublicDNSResolverError("DNS label is not an A-label.") from exc
        offset += length
        if sum(len(label) + 1 for label in labels) > 255:
            raise PublicDNSResolverError("DNS name exceeds its bound.")
    if not labels:
        raise PublicDNSResolverError("DNS root name is not a hostname.")
    # A compression pointer can refer to only a suffix (for example "org").
    # Validate the complete DNS name, without treating an alias as a policy host.
    if sum(len(label) + 1 for label in labels) + 1 > 255:
        raise PublicDNSResolverError("DNS name exceeds its bound.")
    name = ".".join(labels)
    if depth:
        return name, consumed
    try:
        return canonical_dns_alias(name), consumed
    except DNSAliasError as exc:
        raise PublicDNSResolverError("Resolver returned an invalid DNS name.") from exc


def _query(identifier, hostname, record_type):
    return (struct.pack("!HHHHHH", identifier, 0x0100, 1, 0, 0, 0)
            + _encoded_name(hostname) + struct.pack("!HH", record_type, DNS_CLASS_IN))


def _read_exact(connection, size):
    result = bytearray()
    while len(result) < size:
        part = connection.recv(size - len(result))
        if not part:
            raise PublicDNSResolverError("DNS TCP response is incomplete.")
        result.extend(part)
    return bytes(result)


def socket_exchange(endpoint, message, *, tcp, timeout):
    """Exchange one bounded DNS message with one trusted numeric resolver."""
    family = socket.AF_INET6 if ":" in endpoint[0] else socket.AF_INET
    kind = socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM
    with socket.socket(family, kind) as connection:
        connection.settimeout(timeout)
        if tcp:
            connection.connect(endpoint)
            connection.sendall(struct.pack("!H", len(message)) + message)
            size = struct.unpack("!H", _read_exact(connection, 2))[0]
            if not 12 <= size <= MAX_MESSAGE_BYTES:
                raise PublicDNSResolverError("DNS TCP response size is invalid.")
            return _read_exact(connection, size)
        connection.connect(endpoint)
        connection.send(message)
        response = connection.recv(MAX_MESSAGE_BYTES + 1)
        if len(response) > MAX_MESSAGE_BYTES:
            raise PublicDNSResolverError("DNS UDP response exceeds its bound.")
        return response


def _negative(reason, *, rcode=3, ttl=5):
    """A bounded negative outcome that names its count class, never a hostname."""
    negative = TrustedResolverNegative(rcode=rcode, ttl=ttl)
    negative.reason = reason
    return negative


def _response(message, *, identifier, hostname, record_type):
    if not isinstance(message, bytes) or not 12 <= len(message) <= MAX_MESSAGE_BYTES:
        raise PublicDNSResolverError("Invalid DNS response size.")
    response_id, flags, questions, answers, authorities, additionals = struct.unpack(
        "!HHHHHH", message[:12])
    if (response_id != identifier or flags & 0x8000 == 0 or flags & 0x7800
            or questions != 1 or answers + authorities + additionals > MAX_RECORDS):
        raise PublicDNSResolverError("DNS response identity is invalid.")
    if flags & 0x0200:
        return {"truncated": True}
    rcode = flags & 0x000F
    if rcode == 3:
        raise _negative("upstream_nxdomain", ttl=5)
    if rcode != 0:
        raise _negative("upstream_servfail", rcode=2, ttl=1)
    question_name, offset = _name(message, 12)
    if offset + 4 > len(message):
        raise PublicDNSResolverError("DNS question is truncated.")
    question_type, question_class = struct.unpack("!HH", message[offset:offset + 4])
    offset += 4
    if (question_name != hostname or question_type != record_type
            or question_class != DNS_CLASS_IN):
        raise PublicDNSResolverError("DNS response question conflicts.")
    records = []
    for index in range(answers + authorities + additionals):
        name, offset = _name(message, offset)
        if offset + 10 > len(message):
            raise PublicDNSResolverError("DNS resource record is truncated.")
        kind, record_class, ttl, size = struct.unpack("!HHIH", message[offset:offset + 10])
        offset += 10
        end = offset + size
        if end > len(message):
            raise PublicDNSResolverError("DNS resource data is truncated.")
        if index < answers and record_class == DNS_CLASS_IN and kind in {DNS_TYPE_A, DNS_TYPE_AAAA, DNS_TYPE_CNAME}:
            if ttl > 2**31 - 1:
                raise PublicDNSResolverError("DNS TTL exceeds its bound.")
            if kind == DNS_TYPE_CNAME:
                value, consumed = _name(message, offset)
                if consumed != end:
                    raise PublicDNSResolverError("DNS alias data size is invalid.")
            else:
                expected = 4 if kind == DNS_TYPE_A else 16
                if size != expected:
                    raise PublicDNSResolverError("DNS address size is invalid.")
                value = str(ipaddress.ip_address(message[offset:end]))
            records.append((name, kind, value, ttl))
        offset = end
    if offset != len(message):
        raise PublicDNSResolverError("DNS response has trailing bytes.")
    return {"truncated": False, "records": records}


def _live(entry, now):
    return entry[0] <= now and entry[1] - now >= 1


class PublicDNSResolver:
    """Resolve one canonical public hostname through bounded trusted recursion."""

    def __init__(self, endpoints, *, exchange=socket_exchange, timeout=1.0,
                 identifier_factory=None, clock=time.monotonic, capacity=4096):
        if (not isinstance(endpoints, (list, tuple)) or not endpoints
                or len(endpoints) > 3 or not callable(exchange)
                or type(timeout) not in (int, float) or isinstance(timeout, bool)
                or not 0.05 <= timeout <= 5):
            raise PublicDNSResolverError("Invalid public DNS resolver configuration.")
        if not callable(clock) or type(capacity) is not int or not 1 <= capacity <= 65536:
            raise PublicDNSResolverError("Invalid DNS cache configuration.")
        self.clock, self.capacity = clock, capacity
        self.cache = {}
        self._counts = dict.fromkeys(RESOLVER_COUNTS, 0)
        self.lock = threading.RLock()
        self.endpoints = tuple(checked_resolver_endpoint(value) for value in endpoints)
        self.exchange = exchange
        self.timeout = float(timeout)
        self.identifier_factory = identifier_factory or (lambda: secrets.randbelow(65536))
        if not callable(self.identifier_factory):
            raise PublicDNSResolverError("Invalid DNS identifier source.")

    @property
    def counts(self):
        """Negative and short-TTL resolution outcomes by class; no hostnames."""
        with self.lock:
            return dict(self._counts)

    def _count(self, name):
        with self.lock:
            self._counts[name] = min(self._counts[name] + 1, COUNT_BOUND)

    def _ask(self, hostname, record_type):
        last_error = None
        for endpoint in self.endpoints:
            try:
                identifier = self.identifier_factory()
                if type(identifier) is not int or not 0 <= identifier <= 65535:
                    raise PublicDNSResolverError("Invalid DNS transaction identifier.")
                message = _query(identifier, hostname, record_type)
                response = _response(
                    self.exchange(
                        endpoint, message, tcp=False, timeout=self.timeout),
                    identifier=identifier, hostname=hostname, record_type=record_type)
                if response["truncated"]:
                    response = _response(
                        self.exchange(
                            endpoint, message, tcp=True, timeout=self.timeout),
                        identifier=identifier, hostname=hostname, record_type=record_type)
                return response["records"]
            except TrustedResolverNegative:
                raise
            except (OSError, TimeoutError, PublicDNSResolverError) as exc:
                last_error = exc
        reason = ("upstream_timeout" if isinstance(last_error, TimeoutError)
                  else "upstream_error")
        raise _negative(reason, rcode=2, ttl=1) from last_error

    def _family(self, hostname, record_type):
        current = hostname
        aliases = []
        ttl = None
        for _step in range(MAX_ALIASES + 1):
            records = self._ask(current, record_type)
            matching = [record for record in records if record[0] == current]
            addresses = [record for record in matching if record[1] == record_type]
            cnames = [record for record in matching if record[1] == DNS_TYPE_CNAME]
            if addresses:
                if cnames:
                    raise PublicDNSResolverError("DNS answer mixes address and alias authority.")
                # An authoritative TTL of 0 or 1 is valid; __call__ applies
                # the mapping floor after resolution (ADR 0026, 2026-10-23).
                ttl_values = [record[3] for record in addresses]
                ttl = min(ttl_values) if ttl is None else min(ttl, *ttl_values)
                return aliases, [record[2] for record in addresses], ttl
            targets = {record[2] for record in cnames}
            if len(targets) != 1:
                raise _negative("upstream_nxdomain", ttl=5)
            alias_ttl = min(record[3] for record in cnames)
            current = targets.pop()
            if current == hostname or current in aliases:
                raise PublicDNSResolverError("DNS alias loop denied.")
            aliases.append(current)
            ttl = alias_ttl if ttl is None else min(ttl, alias_ttl)
        raise PublicDNSResolverError("DNS alias chain exceeds its bound.")

    def _now(self):
        now = self.clock()
        if type(now) not in (int, float) or not math.isfinite(now) or now < 0:
            raise PublicDNSResolverError("Invalid DNS cache clock.")
        return now

    def _cached(self, hostname, now):
        """The live snapshot for ``hostname``, under ``self.lock``.

        A mapping made from it lives at least MIN_MAPPING_SECONDS and never
        past MAX_MAPPING_SECONDS after the answer was resolved; a snapshot
        that cannot give both is not reused."""
        entry = self.cache.get(hostname)
        if entry is None or not _live(entry, now):
            return None
        created, expires, observation = entry
        ttl = max(math.floor(expires - now), MIN_MAPPING_SECONDS)
        if now + ttl > created + MAX_MAPPING_SECONDS:
            return None
        return {**deepcopy(observation), "ttl": ttl}

    def __call__(self, hostname):
        hostname = _canonical_name(hostname)
        # A and AAAA questions share one bounded answer snapshot. Repeating
        # recursion inside its TTL can mistake normal DNS rotation for rebinding.
        with self.lock:
            now = self._now()
            hit = self._cached(hostname, now)
            if hit is not None:
                return hit
            self.cache = {name: entry for name, entry in self.cache.items()
                          if _live(entry, now)}
            if len(self.cache) >= self.capacity:
                raise TrustedResolverNegative(rcode=2, ttl=1)
        # Upstream questions run outside the lock: one slow name no longer
        # holds every other lookup, cache hits included.
        try:
            observation = self._resolve(hostname)
        except TrustedResolverNegative as exc:
            self._count(getattr(exc, "reason", "upstream_error"))
            raise
        except PublicDNSResolverError:
            self._count("upstream_invalid")
            raise
        with self.lock:
            # The lifetime starts when the answer is in hand, not when the
            # question left: upstream latency no longer uses up a short TTL.
            now = self._now()
            # A concurrent miss for the same name may have stored its snapshot
            # first; every caller inside the TTL gets that one snapshot.
            hit = self._cached(hostname, now)
            if hit is not None:
                return hit
            if len(self.cache) >= self.capacity:
                raise TrustedResolverNegative(rcode=2, ttl=1)
            ttl = observation["ttl"]
            if ttl < MIN_MAPPING_SECONDS:
                self._count("ttl_floor_applied")
            ttl = min(max(ttl, MIN_MAPPING_SECONDS), MAX_MAPPING_SECONDS)
            observation = {**observation, "ttl": ttl}
            self.cache[hostname] = (now, now + ttl, deepcopy(observation))
            return observation

    def _resolve(self, hostname):
        results = []
        negatives = []
        for record_type in (DNS_TYPE_A, DNS_TYPE_AAAA):
            try:
                results.append(self._family(hostname, record_type))
            except TrustedResolverNegative as exc:
                negatives.append(exc)
        if not results:
            raise negatives[0] if negatives else TrustedResolverNegative(rcode=2, ttl=1)
        chains = {tuple(result[0]) for result in results}
        if len(chains) != 1:
            raise PublicDNSResolverError("DNS address families returned conflicting aliases.")
        aliases = list(chains.pop())
        addresses = sorted(
            {address for _aliases, family, _ttl in results for address in family},
            key=lambda value: (ipaddress.ip_address(value).version,
                               ipaddress.ip_address(value).packed),
        )
        return {
            "schema": 1,
            "hostname": hostname,
            "aliases": aliases,
            "addresses": addresses,
            "ttl": min(result[2] for result in results),
        }


# Generation authority: one generation's DNS from current host-selected stores.

CONFIGURATION_FIELDS = frozenset({
    "schema",
    "context",
    "generation_policy_store",
    "binding_store",
    "window_audit_store",
    "state_root",
    "resolver_endpoints",
    "mapping_capacity",
})
# ADR 0120 observe mode: the node store the generation reports to; absent, the
# generation evaluates no candidate.
OPTIONAL_CONFIGURATION_FIELDS = frozenset({"observation_store", "observation_profile_fd"})

# One count per question and per outcome class, and the second of the last
# question and the last outcome; saturating, so a generation's record stays
# one small document however long it lives.
QUESTION_OUTCOMES = DNS_OUTCOMES + ("errored",)
OBSERVATION_COUNTS = ("observed", "observation_errors")


class GenerationDNSAuthority:
    """Answer DNS only from current authority selected outside guest messages."""

    # A destination meter (`connection(hostname, path, denied=...)` and `(hostname, path, outbound, inbound)`) that
    # an extension gives the closed service, or None.
    destinations = None

    def __init__(self, configuration, *, clock=time.time, resolver=None,
                 on_mapping=None, records_factory=None):
        try:
            if (not isinstance(configuration, dict)
                    or set(configuration) - OPTIONAL_CONFIGURATION_FIELDS != CONFIGURATION_FIELDS
                    or ('observation_profile_fd' in configuration and
                        ('observation_store' not in configuration or type(configuration['observation_profile_fd']) is not int
                         or configuration['observation_profile_fd'] < 3))
                    or configuration["schema"] != 1
                    or type(configuration["mapping_capacity"]) is not int
                    or not 1 <= configuration["mapping_capacity"] <= 65536
                    or not callable(clock)
                    or on_mapping is not None and not callable(on_mapping)):
                raise ProviderDenied("Hostname DNS configuration is invalid.")
            context = checked_context(configuration["context"], "Hostname DNS configuration is invalid.")
            policy_path = Path(configuration["generation_policy_store"])
            binding_path = Path(configuration["binding_store"])
            audit_path = Path(configuration["window_audit_store"])
            state_root = Path(configuration["state_root"])
            if any(not path.is_absolute() for path in (
                    policy_path, binding_path, audit_path, state_root)):
                raise ProviderDenied("Hostname DNS configuration is invalid.")
            root_info = state_root.lstat()
            if (not stat.S_ISDIR(root_info.st_mode)
                    or root_info.st_uid != os.geteuid()
                    or stat.S_IMODE(root_info.st_mode) != 0o700):
                raise ProviderDenied("Private hostname DNS state root required.")
            self._select(records_factory, context)
            self.context = context
            self.clock = clock
            self._refresh_registry_lock = threading.Lock()
            self._refresh_routes = {}
            self._refresh_capacity = configuration["mapping_capacity"]
            self.on_mapping = on_mapping
            self._counts = {"questions": 0, **{name: 0 for name in QUESTION_OUTCOMES},
                            **{name: 0 for name in OBSERVATION_COUNTS},
                            "last_question_at": None, "last_outcome_at": None}
            self.observed = ObservedPolicyLoader(state_root)
            self.observations = None
            self.policies = self._policy_store(policy_path)
            try:
                if "observation_store" in configuration:
                    store_path = Path(configuration["observation_store"])
                    if not store_path.is_absolute():
                        raise ProviderDenied("Hostname DNS configuration is invalid.")
                    # Counted in memory, written every few seconds.
                    self.observations = BatchedObservations(self._observation_store(store_path, configuration))
                self.bindings, self.audit = self._window_stores(binding_path, audit_path)
                mapping_path = state_root / "mappings.sqlite3"
                allocation_path = state_root / "allocations.sqlite3"
                self.mappings = HostnameMappingStore(
                    mapping_path,
                    capacity=configuration["mapping_capacity"],
                    # ADR 0026 amendment of 2026-11-12, item 4: this child alone uses its mappings.
                    records=memory_records(self.generation_records('mapping'),'mapping'),
                )
                self.allocator = SyntheticAddressAllocator(
                    allocation_path,
                    context_digest=context["context_digest"],
                    capacity=configuration["mapping_capacity"],
                    records=memory_records(self.generation_records('allocator'),'allocator'),
                )
            except BaseException:
                self.close()
                raise
            try:
                self.resolver = resolver or PublicDNSResolver(
                    configuration["resolver_endpoints"])
                if not callable(self.resolver):
                    raise ProviderDenied("Hostname DNS resolver is unavailable.")
                # The observation hook of the route part of the egress path; the open edition has none.
                from .hostname_passthrough import egress_routes
                routes = egress_routes()
                self.observe = None if routes is None else routes.observer(self.context["owner"])
            except BaseException:
                self.close()
                raise
        except ProviderDenied:
            raise
        except (HostnameMappingError, HostnamePolicyBindingError,
                HostnameWindowError,
                PublicDNSResolverError, SyntheticAddressAllocationError,
                KeyError, OSError, TypeError) as exc:
            raise ProviderDenied("Hostname DNS configuration is invalid.") from exc

    def _select(self, records_factory, context):
        """This child's selected hostname records (issue 461); a subclass can select another source of its stores."""
        if records_factory is None:
            raise ProviderDenied("Selected current hostname capability required.")
        self.hostname_records = records_factory
        self.hostname_enrollment = records_factory.recent_enrollment(context)

    def _policy_store(self, path):
        return GenerationHostnamePolicyStore(path, records=self.hostname_records.world_records('policy'))

    def _observation_store(self, path, configuration):
        return open_observation_store(path, configuration.get('observation_profile_fd'))

    def _window_stores(self, binding_path, audit_path):
        """The binding store and the window audit store of this child."""
        return (HostnamePolicyBindingStore(binding_path, records=self.hostname_records.world_records('bindings')),
                self.hostname_records.open_window_store(audit_path))

    def generation_records(self, kind):
        """The durable side of this generation's memory records of `kind` (ADR 0026 amendment of 2026-11-12);
        the gateway of the same child asks for its own kinds here."""
        return self.hostname_records.generation_records(self.hostname_enrollment, self.context, kind)

    def close(self):
        for name in ("allocator", "mappings", "audit", "bindings", "policies", "observations"):
            value = getattr(self, name, None)
            if value is not None:
                try:
                    value.close()
                finally:
                    setattr(self, name, None)

    def _now(self):
        value = self.clock()
        if (type(value) not in (int, float) or isinstance(value, bool)
                or not math.isfinite(value) or value < 0):
            raise ProviderDenied("Hostname DNS clock is invalid.")
        return math.floor(value)

    @property
    def counts(self):
        """Questions received and outcomes by class for this generation; no hostnames.

        A resolver that counts its own outcome classes adds them under "resolver"."""
        counts = dict(self._counts)
        resolver = getattr(getattr(self, "resolver", None), "counts", None)
        if isinstance(resolver, dict):
            counts["resolver"] = dict(resolver)
        return counts

    def _count(self, name, now):
        self._counts[name] = min(self._counts[name] + 1, COUNT_BOUND)
        if name not in OBSERVATION_COUNTS:
            self._counts["last_question_at" if name == "questions" else "last_outcome_at"] = now

    def _observation(self, candidate, now):
        """The handler's observation callback: one node store row per admitted
        hostname the candidate denies. A store failure is counted, never raised."""
        if candidate is None or self.observations is None:
            return None

        def record(kind, destination, reason):
            try:
                self.observations.record(
                    tenant=self.context["owner"]["tenant"],
                    subject=self.context["owner"]["subject"],
                    policy_revision=candidate["policy_revision"],
                    policy_digest=candidate["digest"],
                    kind=kind,
                    destination=destination,
                    reason=reason,
                    now=now,
                )
                self._count("observed", now)
            except Exception:
                self._count("observation_errors", now)
        return record

    def _pair(self, now):
        """The generation's current policy and window, read consistently.

        ADR 0121: a pure widening replaces the policy and then the window in
        two stores. A read between the two writes sees a mismatch, which is
        retried briefly and otherwise refused; it never mixes the two."""
        for attempt in range(3):
            policy = self.policies.require(self.context, now=now)
            try:
                return policy, self.bindings.current(
                    policy,
                    owner=self.context["owner"],
                    generation=self.context["generation"],
                    now=now,
                )
            except HostnamePolicyBindingError:
                if attempt == 2:
                    raise
                time.sleep(0.005)

    def admitted(self, synthetic_destination, now):
        """The policy and window that admitted the live mapping holding a
        synthetic address: the current pair, or a predecessor the generation
        kept when it adopted a pure widening (ADR 0121). A mapping a fenced
        or replaced window issued is refused by the checks that follow."""
        policy, binding = self._pair(now)
        admitting = self.mappings.admitting(synthetic_destination)
        if (admitting is None or admitting["generation"] != self.context["generation"]
                or (admitting["window"], admitting["policy_digest"])
                == (binding["window"], policy["digest"])):
            return policy, binding
        prior = self.policies.superseded(self.context, admitting["policy_digest"], now=now)
        return prior, self.bindings.require(
            prior,
            owner=self.context["owner"],
            generation=self.context["generation"],
            window=admitting["window"],
            now=now,
        )

    def _handler(self, now, *, admitted=None):
        if admitted is not None:
            policy, binding = admitted
            window = binding["window"]
        else:
            try:
                policy, binding = self._pair(now)
                window = binding["window"]
            except HostnamePolicyBindingError:
                # No current window: the handler answers it as unavailable.
                policy, window = self.policies.require(self.context, now=now), None
        return self._bound_handler(now, policy, window)

    def _bound_handler(self, now, policy, window):
        candidate = self.observed.current() if self.observations is not None else None

        def before_decision(_hostname, *, window, now):
            self.audit.consume(
                policy,
                owner=self.context["owner"],
                generation=self.context["generation"],
                window=window,
                kind="dns",
                now=now,
            )

        return HostnameDNSHandler(
            policy=policy,
            binding_store=self.bindings,
            mapping_store=self.mappings,
            owner=self.context["owner"],
            generation=self.context["generation"],
            window=window,
            protocol="https",
            port=443,
            resolver=self.resolver,
            allocator=self.allocator,
            on_mapping=self.on_mapping,
            before_decision=before_decision,
            on_outcome=lambda name: self._count(name, now),
            observed=candidate,
            on_observation=self._observation(candidate, now),
            observe=self.observe,
            on_refused=None if self.destinations is None else (
                lambda hostname: self.destinations.connection(hostname, "hostname", denied=True)),
        )

    @contextmanager
    def _refresh_route(self, destination):
        # Count holders and waiters so the last departing caller can remove
        # the lock without letting a new caller bypass an existing waiter.
        with self._refresh_registry_lock:
            entry = self._refresh_routes.get(destination)
            if entry is None:
                if len(self._refresh_routes) >= self._refresh_capacity:
                    raise ProviderDenied("Cached route refresh capacity is full.")
                entry = [threading.Lock(), 0]
                self._refresh_routes[destination] = entry
            entry[1] += 1
        acquired = False
        try:
            acquired = entry[0].acquire(timeout=2)
            if not acquired:
                raise ProviderDenied("Cached route refresh is busy.")
            yield
        finally:
            if acquired:
                entry[0].release()
            with self._refresh_registry_lock:
                entry[1] -= 1
                if entry[1] == 0:
                    del self._refresh_routes[destination]

    def revalidate(self, synthetic_destination, *, protocol="https", port=443):
        """ADR 0177: fresh DNS for an assigned expired route, without a dial."""
        if (protocol, port) != ("https", 443):
            raise ProviderDenied("Cached route recovery requires HTTPS port 443.")
        try:
            # Validate before allocating a lock, then select again after waiting.
            self.mappings.route_identity(synthetic_destination)
            with self._refresh_route(synthetic_destination):
                now = self._now()
                route = self.mappings.route_identity(synthetic_destination)
                if (route["owner"] != self.context["owner"]
                        or route["generation"] != self.context["generation"]
                        or (route["protocol"], route["port"]) != (protocol, port)):
                    raise ProviderDenied("Cached route identity conflicts.")
                policy, binding = self.admitted(synthetic_destination, now)
                if (route["window"], route["policy_digest"]) != (binding["window"], policy["digest"]):
                    raise ProviderDenied("Cached route authority conflicts.")
                if now >= route["expires_at"]:
                    mapping = self._handler(now, admitted=(policy, binding)).resolve_mapping(
                        route["hostname"], now=now)
                    if mapping["synthetic_ipv4"] != synthetic_destination:
                        raise ProviderDenied("Cached route allocation conflicts.")
                # Resolution may wait or race a fence. Do not reuse its initial time.
                now = self._now()
                checked_policy, checked_binding = self.admitted(synthetic_destination, now)
                if (checked_policy["digest"], checked_binding["window"]) != (
                        policy["digest"], binding["window"]):
                    raise ProviderDenied("Cached route authority changed.")
                self.mappings.resolve_synthetic(
                    checked_policy, self.bindings, synthetic_destination,
                    owner=self.context["owner"], generation=self.context["generation"],
                    window=binding["window"], protocol=protocol, port=port, now=now)
                return checked_policy, checked_binding
        except Exception as exc:
            if isinstance(exc, ProviderDenied):
                raise
            raise ProviderDenied("Cached hostname route is unavailable.") from exc

    def current(self):
        """Return current policy and window from the exact generation stores."""
        now = self._now()
        policy, binding = self._pair(now)
        return now, policy, binding

    def _errored(self):
        try:
            now = self._now()
        except Exception:
            now = self._counts["last_question_at"]
        self._count("errored", now)

    def _wire_refusal(self, message, now):
        """The answer to a question that no authority answers, or None.

        A malformed question, or a type other than A or AAAA such as Chrome's
        HTTPS (65), gets its fixed refusal before any current-authority read
. Those reads take a hostname-state slot each, and this service
        answers its questions one at a time."""
        try:
            parse_dns_query(message)
        except DNSWireError as exc:
            self._count("unsupported" if exc.rcode == DNS_RCODE_NOTIMP else "malformed", now)
            return _negative_response(
                exc.transaction_id, exc.request_flags, exc.rcode, question=exc.question)
        return None

    def handle_udp(self, message):
        try:
            now = self._now()
            self._count("questions", now)
            refused = self._wire_refusal(message, now)
            if refused is not None:
                return refused
            return self._handler(now).handle_udp(message, now=now)
        except Exception:
            self._errored()
            return refused_dns_response(message)

    def handle_tcp(self, frame):
        try:
            now = self._now()
            self._count("questions", now)
            if (isinstance(frame, bytes) and len(frame) >= 2
                    and int.from_bytes(frame[:2], "big") == len(frame) - 2 <= MAX_DNS_MESSAGE_BYTES):
                refused = self._wire_refusal(frame[2:], now)
                if refused is not None:
                    return len(refused).to_bytes(2, "big") + refused
            return self._handler(now).handle_tcp(frame, now=now)
        except Exception:
            self._errored()
            if not isinstance(frame, bytes) or len(frame) < 2:
                raise
            message = frame[2:]
            response = refused_dns_response(message)
            return len(response).to_bytes(2, "big") + response
