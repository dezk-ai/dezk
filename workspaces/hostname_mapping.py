"""Synthetic hostname mapping metadata for the proposed ADR 0026 profile.

This application guard opens no socket and installs no DNS or packet authority.
A denied or private re-resolution poisons that route for its exact generation and window;
a live mapping answers every lookup inside its TTL, and an expired one is retired and
replaced under the same synthetic pair (ADR 0026 amendment, 2026-09-18).
Rebound rows retain synthetic addresses and consume capacity indefinitely; a retired row
releases its pair to the same route's replacement and consumes capacity as history.
The module also holds the DNS alias label check and the durable synthetic address
allocator of one generation.
"""

from __future__ import annotations

from .hostname_state import (
    HostnameOperation as Op,
    execute as _hostname_execute,
    begin as _hostname_begin,
    selected_store as _hostname_selected_store,
)

from copy import deepcopy
from hashlib import sha256
import ipaddress
import json
from pathlib import Path
import re
import threading
from uuid import UUID

from .hostname_policy import SCHEMA, HostnamePolicyError, decide, normalize_hostname
from .hostname_policy_binding import HostnamePolicyBindingError, binding_covers, create_binding
from .identifiers import is_hex_digest, validators


OBSERVATION_FIELDS = frozenset({"schema", "hostname", "aliases", "addresses", "ttl"})
MAPPING_FIELDS = frozenset({
    "schema",
    "owner",
    "generation",
    "window",
    "policy_digest",
    "binding_digest",
    "decision_digest",
    "hostname",
    "protocol",
    "port",
    "aliases",
    "synthetic_ipv4",
    "synthetic_ipv6",
    "upstream_addresses",
    "answer_digest",
    "observed_at",
    "ttl",
    "dns_expires_at",
    "window_expires_at",
    "policy_expires_at",
    "expires_at",
})
MAX_MAPPING_BYTES = 16 * 1024
MAX_ALIASES = 8
MAX_ADDRESSES = 32
MAX_DNS_TTL = 2**32 - 1
TTL_CEILING = 60
DEFAULT_SYNTHETIC_IPV4 = "198.18.0.0/15"
DEFAULT_SYNTHETIC_IPV6 = "fd76:6167:656e:7400::/56"


# DNS alias labels; these names never become policy destinations.

_ALIAS_LABEL = re.compile(r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\Z")


class DNSAliasError(ValueError):
    pass


def canonical_dns_alias(value):
    """Accept bounded ASCII DNS aliases, including CDN labels with underscores."""
    if not isinstance(value, str) or not value.isascii():
        raise DNSAliasError("Invalid DNS alias.")
    name = value.lower().removesuffix(".")
    labels = name.split(".")
    if (len(name) > 253 or len(labels) < 2
            or any(not _ALIAS_LABEL.fullmatch(label) for label in labels)):
        raise DNSAliasError("Invalid DNS alias.")
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return name
    raise DNSAliasError("A DNS alias cannot be an IP literal.")


class HostnameMappingError(ValueError):
    """Trusted resolver input or mapping state is invalid."""


class HostnameMappingDenied(HostnameMappingError):
    """No exact current synthetic hostname mapping is available."""


_canonical, _digest, _, _integer, _, _ = validators(
    HostnameMappingError, "Invalid hostname mapping encoding.", maximum=MAX_MAPPING_BYTES,
    oversized="Hostname mapping exceeds its size limit.", largest=2**63 - 1)


def _network(value, version):
    try:
        network = ipaddress.ip_network(value, strict=True)
    except (TypeError, ValueError) as exc:
        raise HostnameMappingError("Invalid synthetic address network.") from exc
    if network.version != version or network.is_global or network.num_addresses < 4:
        raise HostnameMappingError("Synthetic address network must be private and bounded.")
    return network


def _synthetic(value, network, label):
    try:
        address = ipaddress.ip_address(value)
    except (TypeError, ValueError) as exc:
        raise HostnameMappingError(f"Invalid {label}.") from exc
    if (address.version != network.version or address not in network
            or address == network.network_address
            or (address.version == 4 and address == network.broadcast_address)):
        raise HostnameMappingError(f"Invalid {label}.")
    return str(address)


def _upstream(value):
    try:
        address = ipaddress.ip_address(value)
    except (TypeError, ValueError) as exc:
        raise HostnameMappingError("Invalid resolver address.") from exc
    if address.version == 6 and (address.ipv4_mapped is not None
                                 or address.sixtofour is not None
                                 or address.teredo is not None):
        raise HostnameMappingError("Transition addresses are not public destinations.")
    if (not address.is_global or address.is_multicast or address.is_reserved
            or address.is_unspecified or address.is_loopback or address.is_link_local
            or address.is_private):
        raise HostnameMappingError("Private or special resolver address denied.")
    return str(address)


def checked_observation(value, hostname):
    """The checks of a trusted resolver observation that do not depend on its address set: its schema, its
    hostname, its CNAME chain, the bound of its address list and its TTL. Gives the aliases, the raw addresses and
    the TTL; the caller checks the address set (:func:`_observation`)."""
    if not isinstance(value, dict) or set(value) != OBSERVATION_FIELDS:
        raise HostnameMappingError("Invalid trusted resolver observation schema.")
    if value["schema"] != SCHEMA or type(value["schema"]) is not int:
        raise HostnameMappingError("Unsupported trusted resolver observation schema.")
    observed_hostname = normalize_hostname(value["hostname"])
    if observed_hostname.startswith("*.") or observed_hostname != hostname:
        raise HostnameMappingError("Resolver observation names another hostname.")
    aliases = value["aliases"]
    if not isinstance(aliases, (list, tuple)) or len(aliases) > MAX_ALIASES:
        raise HostnameMappingError("Invalid CNAME chain.")
    normalized_aliases = []
    seen = {hostname}
    for alias in aliases:
        try:
            normalized = canonical_dns_alias(alias)
        except DNSAliasError as exc:
            raise HostnameMappingError("Invalid CNAME chain.") from exc
        if normalized in seen:
            raise HostnameMappingError("CNAME loop or alias reuse denied.")
        seen.add(normalized)
        normalized_aliases.append(normalized)
    addresses = value["addresses"]
    if not isinstance(addresses, (list, tuple)) or len(addresses) > MAX_ADDRESSES:
        raise HostnameMappingError("Invalid resolver address set.")
    ttl = _integer(value["ttl"], "DNS TTL", minimum=1, maximum=MAX_DNS_TTL)
    return normalized_aliases, list(addresses), ttl


_observed = checked_observation


def normalized_observation(hostname, aliases, addresses, ttl):
    """The normalized observation of a mapping from checked parts."""
    return {
        "schema": SCHEMA,
        "hostname": hostname,
        "aliases": aliases,
        "addresses": addresses,
        "ttl": min(ttl, TTL_CEILING),
    }


_normalized_observation = normalized_observation


def _sorted_upstreams(addresses):
    """Each address as a public upstream (:func:`_upstream`), once, in version and address order."""
    return sorted({_upstream(address) for address in addresses},
                  key=lambda item: (ipaddress.ip_address(item).version, ipaddress.ip_address(item).packed))


def _observation(value, hostname):
    """A trusted resolver observation with at least one public upstream address, normalized. Any other address set
    refuses."""
    aliases, addresses, ttl = _observed(value, hostname)
    if not addresses:
        raise HostnameMappingError("Invalid resolver address set.")
    return _normalized_observation(hostname, aliases, _sorted_upstreams(addresses), ttl)


def mapping_authority(policy, binding_store, observation, *, owner, generation, window, protocol, port, now):
    """The current host authority of one mapping: the exact binding and an allow decision for the observed name.
    Gives ``(binding, decision, hostname, now)``; anything else refuses (``HostnameMappingDenied``)."""
    now = _integer(now, "mapping time")
    try:
        binding = binding_store.require(
            policy,
            owner=owner,
            generation=generation,
            window=window,
            now=now,
        )
        hostname = normalize_hostname(observation.get("hostname")
                                      if isinstance(observation, dict) else None)
        decision = decide(
            policy,
            hostname=hostname,
            protocol=protocol,
            port=port,
            at=now,
        )
    except (HostnamePolicyError, HostnamePolicyBindingError) as exc:
        raise HostnameMappingDenied("Hostname mapping authority unavailable.") from exc
    if decision["decision"] != "allow":
        raise HostnameMappingDenied("Hostname mapping authority unavailable.")
    return binding, decision, hostname, now


_mapping_authority = mapping_authority


def mapping_body(binding, decision, hostname, normalized, *, synthetic_ipv4, synthetic_ipv6, now,
                 synthetic_ipv4_network, synthetic_ipv6_network):
    """One mapping from its authority (:func:`_mapping_authority`) and a normalized observation."""
    ipv4_network = _network(synthetic_ipv4_network, 4)
    ipv6_network = _network(synthetic_ipv6_network, 6)
    synthetic_ipv4 = _synthetic(synthetic_ipv4, ipv4_network, "synthetic IPv4 address")
    synthetic_ipv6 = _synthetic(synthetic_ipv6, ipv6_network, "synthetic IPv6 address")
    dns_expires_at = now + normalized["ttl"]
    body = {
        "schema": SCHEMA,
        "owner": deepcopy(binding["owner"]),
        "generation": binding["generation"],
        "window": binding["window"],
        "policy_digest": binding["policy_digest"],
        "binding_digest": binding["binding_digest"],
        "decision_digest": _digest(decision),
        "hostname": hostname,
        "protocol": decision["protocol"],
        "port": decision["port"],
        "aliases": normalized["aliases"],
        "synthetic_ipv4": synthetic_ipv4,
        "synthetic_ipv6": synthetic_ipv6,
        "upstream_addresses": normalized["addresses"],
        "answer_digest": _digest(normalized),
        "observed_at": now,
        "ttl": normalized["ttl"],
        "dns_expires_at": dns_expires_at,
        "window_expires_at": binding["window_expires_at"],
        "policy_expires_at": binding["policy_expires_at"],
        "expires_at": min(dns_expires_at, binding["expires_at"]),
    }
    return {**body, "mapping_digest": _digest(body)}


_mapping_body = mapping_body


def create_mapping(policy, binding_store, observation, *, owner, generation, window,
                   protocol, port, synthetic_ipv4, synthetic_ipv6, now,
                   synthetic_ipv4_network=DEFAULT_SYNTHETIC_IPV4,
                   synthetic_ipv6_network=DEFAULT_SYNTHETIC_IPV6):
    """Create one mapping from current host authority and a trusted observation with a public upstream."""
    binding, decision, hostname, now = _mapping_authority(
        policy, binding_store, observation, owner=owner, generation=generation, window=window, protocol=protocol,
        port=port, now=now)
    return _mapping_body(binding, decision, hostname, _observation(observation, hostname),
                         synthetic_ipv4=synthetic_ipv4, synthetic_ipv6=synthetic_ipv6, now=now,
                         synthetic_ipv4_network=synthetic_ipv4_network, synthetic_ipv6_network=synthetic_ipv6_network)


def checked_mapping(value):
    if (not isinstance(value, dict)
            or set(value) != MAPPING_FIELDS | {"mapping_digest"}):
        raise HostnameMappingError("Invalid stored hostname mapping schema.")
    body = {field: deepcopy(value[field]) for field in MAPPING_FIELDS}
    if value["mapping_digest"] != _digest(body):
        raise HostnameMappingError("Stored hostname mapping digest mismatch.")
    if (body["expires_at"] != min(body["dns_expires_at"],
                                  body["window_expires_at"],
                                  body["policy_expires_at"])):
        raise HostnameMappingError("Stored hostname mapping expiry mismatch.")
    return body


_checked_mapping = checked_mapping


class HostnameMappingStore:
    """Store mappings without compaction, address reuse, or network authority."""

    def __init__(self, path, *, initialize=False, capacity=4096,
                 synthetic_ipv4_network=DEFAULT_SYNTHETIC_IPV4,
                 synthetic_ipv6_network=DEFAULT_SYNTHETIC_IPV6, records=None):
        if type(capacity) is not int or capacity < 1:
            raise HostnameMappingError("Invalid hostname mapping capacity.")
        self.path = Path(path)
        self.capacity = capacity
        self.synthetic_ipv4_network = _network(synthetic_ipv4_network, 4)
        self.synthetic_ipv6_network = _network(synthetic_ipv6_network, 6)
        self.lock = threading.RLock()
        if records is None:
            raise HostnameMappingError('Selected current hostname capability required.')
        if initialize:
            raise HostnameMappingError('Current hostname stores require explicit enrollment.')
        self.db = _hostname_selected_store(records, 'mapping', (capacity, str(self.synthetic_ipv4_network), str(self.synthetic_ipv6_network)), error=HostnameMappingError)

    def close(self):
        self.db.close()

    @staticmethod
    def _denied():
        return HostnameMappingDenied("Hostname mapping unavailable.")

    @staticmethod
    def _route(mapping):
        return _digest({field: mapping[field] for field in (
            "owner", "generation", "window", "policy_digest", "hostname", "protocol", "port"
        )})

    def _authority(self, policy, binding_store, mapping, now):
        try:
            binding = binding_store.require(
                policy,
                owner=mapping["owner"],
                generation=mapping["generation"],
                window=mapping["window"],
                now=now,
            )
        except HostnamePolicyBindingError as exc:
            raise self._denied() from exc
        try:
            admitted = create_binding(policy, owner=mapping["owner"], generation=mapping["generation"],
                window=mapping["window"], window_expires_at=mapping["window_expires_at"], now=now)
            if (admitted["binding_digest"] != mapping["binding_digest"]
                    or not binding_covers(binding, admitted)):
                raise self._denied()
        except HostnamePolicyBindingError as exc:
            raise self._denied() from exc
        decision = decide(
            policy,
            hostname=mapping["hostname"],
            protocol=mapping["protocol"],
            port=mapping["port"],
            at=now,
        )
        if decision["decision"] != "allow" or _digest(decision) != mapping["decision_digest"]:
            raise self._denied()

    def poison(self, policy, binding_store, *, owner, generation, window, hostname,
               protocol, port, now):
        """Make the exact current route unusable after an invalid fresh observation."""
        now = _integer(now, "mapping poison time")
        try:
            binding = binding_store.require(
                policy,
                owner=owner,
                generation=generation,
                window=window,
                now=now,
            )
            hostname = normalize_hostname(hostname)
            if hostname.startswith("*."):
                raise HostnamePolicyError("A route cannot name a wildcard hostname.")
            decision = decide(
                policy,
                hostname=hostname,
                protocol=protocol,
                port=port,
                at=now,
            )
        except (HostnamePolicyError, HostnamePolicyBindingError) as exc:
            raise self._denied() from exc
        if decision["decision"] != "allow":
            raise self._denied()
        route = _digest({
            "owner": deepcopy(binding["owner"]),
            "generation": binding["generation"],
            "window": binding["window"],
            "policy_digest": binding["policy_digest"],
            "hostname": hostname,
            "protocol": decision["protocol"],
            "port": decision["port"],
        })
        try:
            with self.lock, self.db:
                _hostname_begin(self.db)
                route_row = _hostname_execute(self.db, Op.MAPPING_POISON_ROUTES_MAPPING_DIGEST, (route,)).fetchone()
                if route_row is None:
                    return {"poisoned": 0, "duplicate": True}
                row = _hostname_execute(self.db, Op.MAPPING_POISON_MAPPINGS_BODY_STATE, route_row).fetchone()
                if row is None:
                    raise HostnameMappingError("Hostname route lost its mapping.")
                mapping = json.loads(row[0])
                body = _checked_mapping(mapping)
                if self._route(body) != route:
                    raise HostnameMappingError("Hostname route binding mismatch.")
                if row[1] == "rebound":
                    return {"poisoned": 0, "duplicate": True}
                if row[1] != "active":
                    return {"poisoned": 0, "duplicate": True}
                self._authority(policy, binding_store, body, now)
                _hostname_execute(self.db, Op.MAPPING_POISON_MAPPINGS_STATE_REBOUND, route_row)
                return {"poisoned": 1, "duplicate": False}
        except HostnameMappingError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnameMappingError("Hostname mapping poison failed.") from exc

    def observe(self, policy, binding_store, observation, *, owner, generation, window,
                protocol, port, synthetic_ipv4, synthetic_ipv6, now):
        """Persist one current trusted observation without extending an old mapping."""
        mapping = create_mapping(
            policy,
            binding_store,
            observation,
            owner=owner,
            generation=generation,
            window=window,
            protocol=protocol,
            port=port,
            synthetic_ipv4=synthetic_ipv4,
            synthetic_ipv6=synthetic_ipv6,
            now=now,
            synthetic_ipv4_network=str(self.synthetic_ipv4_network),
            synthetic_ipv6_network=str(self.synthetic_ipv6_network),
        )
        return self._insert(policy, binding_store, mapping, now)

    def _insert(self, policy, binding_store, mapping, now):
        """Persist one mapping (``create_mapping``) under the store's checks, or answer its live duplicate. Each
        upstream address is public, once and in order, whoever built the mapping; an empty set refuses."""
        upstreams = _checked_mapping(mapping)["upstream_addresses"]
        if (not isinstance(upstreams, list) or not upstreams or len(upstreams) > MAX_ADDRESSES
                or _sorted_upstreams(upstreams) != upstreams):
            raise HostnameMappingError("Invalid resolver address set.")
        return self._persist(policy, binding_store, mapping, now)

    def _persist(self, policy, binding_store, mapping, now):
        """Persist one mapping whose address set its caller checked (:meth:`_insert`), or answer its live
        duplicate."""
        body = _checked_mapping(mapping)
        route = self._route(body)
        encoded = _canonical(mapping).decode("ascii")
        try:
            with self.lock, self.db:
                _hostname_begin(self.db)
                workspace = body["owner"]["workspace"]
                workspace_row = _hostname_execute(self.db, Op.MAPPING_OBSERVE_WORKSPACES_TENANT_SUBJECT_GENERATION_HWM, (workspace,)).fetchone()
                if workspace_row is None:
                    _hostname_execute(self.db, Op.MAPPING_OBSERVE_WORKSPACES_INSERT, (workspace, body['owner']['tenant'], body['owner']['subject'], body['generation']))
                else:
                    if workspace_row[:2] != (body["owner"]["tenant"],
                                             body["owner"]["subject"]):
                        raise self._denied()
                    if body["generation"] < workspace_row[2]:
                        raise self._denied()
                    if body["generation"] > workspace_row[2]:
                        _hostname_execute(self.db, Op.MAPPING_OBSERVE_WORKSPACES_GENERATION_HWM, (body['generation'], workspace))
                        _hostname_execute(self.db, Op.MAPPING_OBSERVE_MAPPINGS_STATE_RETIRED, (workspace, body['generation']))
                prior_route = _hostname_execute(self.db, Op.MAPPING_POISON_ROUTES_MAPPING_DIGEST, (route,)).fetchone()
                if prior_route is not None:
                    row = _hostname_execute(self.db, Op.MAPPING_POISON_MAPPINGS_BODY_STATE, prior_route).fetchone()
                    if row is None:
                        raise HostnameMappingError("Hostname route lost its mapping.")
                    prior = json.loads(row[0])
                    prior_body = _checked_mapping(prior)
                    if row[1] == "rebound":
                        raise self._denied()
                    same_synthetic = (prior_body["synthetic_ipv4"] == body["synthetic_ipv4"]
                                      and prior_body["synthetic_ipv6"]
                                      == body["synthetic_ipv6"])
                    if row[1] == "active" and now < prior_body["expires_at"]:
                        if same_synthetic:
                            # The live mapping stands until it expires, whatever
                            # a lookup inside its TTL answers (ADR 0026 amendment,
                            # 2026-09-18): connections use its pinned upstream,
                            # so a changed public answer admits nothing new, and
                            # a CDN name that answers a different address on
                            # every lookup (Yahoo Finance) no longer poisons its
                            # own route. A denied or private answer never gets
                            # here: the checked body raised above and the
                            # caller poisons the route.
                            self._authority(policy, binding_store, prior_body, now)
                            return {**deepcopy(prior), "duplicate": True}
                        raise HostnameMappingError(
                            "Current route has another synthetic mapping.")
                    else:
                        # Expired: the row stays as history without the pair,
                        # which the same route's replacement takes over below.
                        _hostname_execute(self.db, Op.MAPPING_OBSERVE_MAPPINGS_STATE_RETIRED_SYNTHETIC_IPV4_NULL_SYNTHETIC_IPV6_NUL, prior_route)
                if _hostname_execute(self.db, Op.MAPPING_OBSERVE_MAPPINGS_COUNT, ()).fetchone()[0] >= self.capacity:
                    raise HostnameMappingDenied("Hostname mapping capacity unavailable.")
                # A route's expired mapping keeps its synthetic pair (the
                # allocator hands each route one stable pair), and its
                # replacement takes the pair over; only another route's row
                # makes the pair unavailable.
                if _hostname_execute(self.db, Op.MAPPING_OBSERVE_MAPPINGS_1, (body['synthetic_ipv4'], body['synthetic_ipv6'], route)).fetchone():
                    raise HostnameMappingError("Synthetic address is already bound.")
                self._authority(policy, binding_store, body, now)
                _hostname_execute(self.db, Op.MAPPING_OBSERVE_MAPPINGS_INSERT, (mapping['mapping_digest'], workspace, body['generation'], route, body['synthetic_ipv4'], body['synthetic_ipv6'], encoded))
                _hostname_execute(self.db, Op.MAPPING_OBSERVE_ROUTES_INSERT, (route, mapping['mapping_digest']))
            return {**deepcopy(mapping), "duplicate": False}
        except HostnameMappingError:
            raise
        except (json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnameMappingError("Hostname mapping write failed.") from exc

    def require(self, policy, binding_store, mapping_digest, *, owner, generation,
                window, now):
        """Return only an exact live mapping for current trusted host context."""
        if not is_hex_digest(mapping_digest):
            raise self._denied()
        now = _integer(now, "mapping decision time")
        try:
            try:
                binding_store.require(
                    policy,
                    owner=owner,
                    generation=generation,
                    window=window,
                    now=now,
                )
            except HostnamePolicyBindingError as exc:
                raise self._denied() from exc
            with self.lock:
                row = _hostname_execute(self.db, Op.MAPPING_POISON_MAPPINGS_BODY_STATE, (mapping_digest,)).fetchone()
                if row is None or row[1] != "active":
                    raise self._denied()
                mapping = json.loads(row[0])
                body = _checked_mapping(mapping)
                if (body["owner"] != owner or body["generation"] != generation
                        or body["window"] != window or now < body["observed_at"]
                        or now >= body["expires_at"]):
                    raise self._denied()
                self._authority(policy, binding_store, body, now)
                return deepcopy(mapping)
        except HostnameMappingError:
            raise
        except (HostnamePolicyError, json.JSONDecodeError, TypeError, KeyError) as exc:
            raise HostnameMappingError("Invalid durable hostname mapping.") from exc

    def route_identity(self, synthetic_destination):
        """Select an assigned route, including an expired mapping, never authority.

        No upstream address is returned. The generation service must validate
        the owner, policy, and original window before it refreshes this route.
        Poisoned and retired rows cannot select a route.
        """
        try:
            address = ipaddress.IPv4Address(synthetic_destination)
            if str(address) != synthetic_destination or address not in self.synthetic_ipv4_network:
                raise self._denied()
            with self.lock:
                row = _hostname_execute(self.db, Op.MAPPING_BY_ADDRESS_MAPPINGS_BODY, (synthetic_destination,)).fetchone()
            if row is None:
                raise self._denied()
            body = _checked_mapping(json.loads(row[0]))
            return {key: deepcopy(body[key]) for key in (
                "owner", "generation", "window", "policy_digest", "hostname",
                "protocol", "port", "synthetic_ipv4", "expires_at")}
        except (ValueError, TypeError) as exc:
            raise self._denied() from exc

    def admitting(self, synthetic_destination):
        """The window and policy digest of the live mapping holding a synthetic
        address, or None. Selection only (ADR 0121): it grants nothing, and
        ``resolve_synthetic`` still checks the mapping under that authority."""
        if not isinstance(synthetic_destination, str):
            return None
        try:
            address = ipaddress.ip_address(synthetic_destination)
            column = "synthetic_ipv4" if address.version == 4 else "synthetic_ipv6"
            with self.lock:
                row = _hostname_execute(self.db, (Op.MAPPING_BY_ADDRESS_MAPPINGS_BODY if column == 'synthetic_ipv4' else Op.MAPPING_BY_ADDRESS_MAPPINGS_BODY_IPV6), (synthetic_destination,)).fetchone()
            if row is None:
                return None
            body = _checked_mapping(json.loads(row[0]))
            return {"window": body["window"], "policy_digest": body["policy_digest"],
                    "generation": body["generation"]}
        except (HostnameMappingError, ValueError, TypeError, KeyError):
            return None

    def resolve_synthetic(self, policy, binding_store, synthetic_destination, *, owner,
                          generation, window, protocol, port, now):
        """Resolve one live synthetic address under exact trusted host context."""
        try:
            if not isinstance(synthetic_destination, str):
                raise self._denied()
            address = ipaddress.ip_address(synthetic_destination)
            if str(address) != synthetic_destination:
                raise self._denied()
            network = (self.synthetic_ipv4_network if address.version == 4
                       else self.synthetic_ipv6_network)
            if (address not in network or address == network.network_address
                    or (address.version == 4 and address == network.broadcast_address)):
                raise self._denied()
            if (not isinstance(protocol, str) or protocol not in {"http", "https"}
                    or type(port) is not int or not 1 <= port <= 65535):
                raise self._denied()
            with self.lock:
                column = "synthetic_ipv4" if address.version == 4 else "synthetic_ipv6"
                row = _hostname_execute(self.db, (Op.MAPPING_BY_ADDRESS_MAPPINGS_MAPPING_DIGEST_IPV4 if column == 'synthetic_ipv4' else Op.MAPPING_BY_ADDRESS_MAPPINGS_MAPPING_DIGEST_IPV6), (synthetic_destination,)).fetchone()
                if row is None:
                    raise self._denied()
                mapping = self.require(
                    policy,
                    binding_store,
                    row[0],
                    owner=owner,
                    generation=generation,
                    window=window,
                    now=now,
                )
                if mapping[column] != synthetic_destination:
                    raise self._denied()
                if (mapping["protocol"], mapping["port"]) != (protocol, port):
                    # ADR 0134 second slice: an https mapping's name may also carry plain
                    # http on 80, only when the policy admits that exact route now.
                    if ((mapping["protocol"], mapping["port"]) != ("https", 443)
                            or (protocol, port) != ("http", 80)
                            or decide(policy, hostname=mapping["hostname"], protocol="http", port=80,
                                      at=now)["decision"] != "allow"):
                        raise self._denied()
                return mapping
        except HostnameMappingDenied:
            raise
        except (HostnameMappingError, HostnamePolicyError, ValueError) as exc:
            raise self._denied() from exc


# Durable collision-free synthetic address allocation for one generation.

MAX_CAPACITY = 65536


class SyntheticAddressAllocationError(ValueError):
    """Synthetic address allocation is unavailable or conflicts."""


def _allocation_route(hostname, generation, window):
    try:
        hostname = normalize_hostname(hostname)
        if hostname.startswith("*") or type(generation) is not int or generation < 1:
            raise ValueError
        window = str(UUID(window))
    except (AttributeError, HostnamePolicyError, TypeError, ValueError) as exc:
        raise SyntheticAddressAllocationError("Invalid synthetic address route.") from exc
    body = {"hostname": hostname, "generation": generation, "window": window}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("ascii")
    return sha256(encoded).hexdigest()


class SyntheticAddressAllocator:
    """Allocate each route one stable address pair without reusing an ordinal."""

    def __init__(self, path, *, context_digest, initialize=False, capacity=4096,
                 ipv4_network=DEFAULT_SYNTHETIC_IPV4,
                 ipv6_network=DEFAULT_SYNTHETIC_IPV6, records=None):
        try:
            if (not is_hex_digest(context_digest)
                    or type(capacity) is not int or not 1 <= capacity <= MAX_CAPACITY):
                raise ValueError
            ipv4 = ipaddress.ip_network(ipv4_network, strict=True)
            ipv6 = ipaddress.ip_network(ipv6_network, strict=True)
            if (ipv4.version != 4 or ipv6.version != 6
                    or ipv4.num_addresses - 2 < capacity
                    or ipv6.num_addresses - 1 < capacity):
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise SyntheticAddressAllocationError(
                "Invalid synthetic address allocator configuration.") from exc
        self.path = Path(path)
        self.context_digest = context_digest
        self.capacity = capacity
        self.ipv4_network = ipv4
        self.ipv6_network = ipv6
        self.lock = threading.RLock()
        if records is None:
            raise SyntheticAddressAllocationError('Selected current hostname capability required.')
        if initialize:
            raise SyntheticAddressAllocationError('Current hostname stores require explicit enrollment.')
        self.db = _hostname_selected_store(records, 'allocator', (context_digest, capacity, str(ipv4), str(ipv6)), error=SyntheticAddressAllocationError)

    def close(self):
        self.db.close()

    def __call__(self, hostname, generation, window):
        route = _allocation_route(hostname, generation, window)
        with self.lock, self.db:
            _hostname_begin(self.db)
            row = _hostname_execute(self.db, Op.ALLOCATION_INSERT_ALLOCATIONS_IPV4_IPV6, (route,)).fetchone()
            if row is not None:
                return {"synthetic_ipv4": row[0], "synthetic_ipv6": row[1]}
            ordinal = _hostname_execute(self.db, Op.ALLOCATION_INSERT_ALLOCATIONS_COALESCE_MAX_ORDINAL_0_1, ()).fetchone()[0]
            if ordinal > self.capacity:
                raise SyntheticAddressAllocationError(
                    "Synthetic address capacity unavailable.")
            ipv4 = str(ipaddress.ip_address(
                int(self.ipv4_network.network_address) + ordinal))
            ipv6 = str(ipaddress.ip_address(
                int(self.ipv6_network.network_address) + ordinal))
            _hostname_execute(self.db, Op.ALLOCATION_INSERT_ALLOCATIONS_INSERT, (route, ordinal, ipv4, ipv6))
            return {"synthetic_ipv4": ipv4, "synthetic_ipv6": ipv6}
