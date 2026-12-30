"""Deployment-named platform address ranges compiled into every subject policy (ADR 0089, ADR 0120).

The intrinsic ranges below always apply; a deployment adds management, metadata,
and platform-service ranges through the `NETWORK_PLATFORM_RANGES` setting.
This module is an application guard: it names ranges for the compiler and the
revision delta. The packet-filter denial of those ranges is the host's boundary.
Pure and Django-free.
"""

from __future__ import annotations

import ipaddress

from .hostname_policy import HostnamePolicyError, normalize_hostname


INTRINSIC_PLATFORM_RANGES = ("169.254.0.0/16", "127.0.0.0/8", "::1/128", "fe80::/10")
MAX_PLATFORM_RANGES = 256
PROTOCOLS = ("tcp", "udp")


def _network(value):
    if not isinstance(value, str) or not value or len(value) > 64:
        raise HostnamePolicyError("Invalid platform address range.")
    try:
        network = ipaddress.ip_network(value, strict=True)
    except ValueError:
        raise HostnamePolicyError("Invalid platform address range.") from None
    if str(network) != value:
        raise HostnamePolicyError("Platform address range must be canonical.")
    return network


def platform_ranges(configured=()):
    """Return the intrinsic ranges plus the configured ones, validated and deduplicated.

    Every entry is a strict canonical CIDR string. The intrinsic ranges come first
    in their declared order; configured ranges follow in their given order, and
    duplicates keep their first position. Raises `HostnamePolicyError` on a
    malformed, non-canonical, or oversized configuration.
    """
    if isinstance(configured, str) or not isinstance(configured, (list, tuple)):
        raise HostnamePolicyError("Invalid platform address range list.")
    if len(configured) > MAX_PLATFORM_RANGES:
        raise HostnamePolicyError("Too many platform address ranges.")
    ranges = []
    for value in (*INTRINSIC_PLATFORM_RANGES, *configured):
        text = str(_network(value))
        if text not in ranges:
            ranges.append(text)
    return tuple(ranges)


def platform_address_rules(ranges):
    """Return compiler address rules denying every range on tcp and udp, all ports.

    The rules are in the `platform_address_denials` source shape of
    `workspaces.hostname_policy.compile_policy`, with no validity window, so the
    compiled `address_platform_denials` list carries them for the whole policy.
    IPv6 ranges are included: the compiler matches each family by its own version.
    """
    if isinstance(ranges, str) or not isinstance(ranges, (list, tuple)):
        raise HostnamePolicyError("Invalid platform address range list.")
    if len(ranges) > MAX_PLATFORM_RANGES + len(INTRINSIC_PLATFORM_RANGES):
        raise HostnamePolicyError("Too many platform address ranges.")
    rules = []
    for value in ranges:
        cidr = str(_network(value))
        for protocol in PROTOCOLS:
            rules.append({
                "cidr": cidr,
                "protocol": protocol,
                "port_start": 1,
                "port_end": 65535,
                "starts_at": None,
                "expires_at": None,
            })
    return rules


def platform_hostname_rules(patterns=()):
    """Return compiler hostname rules for every pattern on https/443 and http/80.

    The rules are in the `platform_denials` / `mandatory_mediation` source shape
    of `workspaces.hostname_policy.compile_policy`, with no validity window.
    Raises `HostnamePolicyError` on an invalid pattern list, oversized list, or
    invalid hostname pattern.
    """
    if isinstance(patterns, str) or not isinstance(patterns, (list, tuple)):
        raise HostnamePolicyError("Invalid platform hostname pattern list.")
    if len(patterns) > MAX_PLATFORM_RANGES:
        raise HostnamePolicyError("Too many platform hostname patterns.")
    rules = []
    seen = set()
    for value in patterns:
        hostname = normalize_hostname(value)
        if hostname in seen:
            continue
        seen.add(hostname)
        for protocol, port in (("https", 443), ("http", 80)):
            rules.append({
                "hostname": hostname,
                "protocol": protocol,
                "ports": [port],
                "starts_at": None,
                "expires_at": None,
            })
    return rules
