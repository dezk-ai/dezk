"""Canonical saved address, protocol, and port rules for ADR 0089."""
import ipaddress
import json
from uuid import UUID

from django.core.exceptions import ValidationError

from .models import Team

MAX_ADDRESS_RULES = 512
MAX_TEAM_ADDRESS_GRANTS = 128
PROTOCOLS = frozenset({"tcp", "udp"})
FIELDS = frozenset({"cidr", "protocol", "port_start", "port_end"})


def _address_rule(value):
    if type(value) is not dict or set(value) != FIELDS:
        raise ValidationError("Address rules require a CIDR, protocol, and port interval.")
    try:
        network = ipaddress.ip_network(value["cidr"], strict=True)
    except (TypeError, ValueError):
        raise ValidationError("Address rules require a canonical IPv4 or IPv6 CIDR.") from None
    protocol = value["protocol"]
    start, end = value["port_start"], value["port_end"]
    if protocol not in PROTOCOLS:
        raise ValidationError("Address rules support TCP or UDP.")
    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= 65535:
        raise ValidationError("Address rule ports must form an inclusive interval from 1 through 65535.")
    return {"cidr": str(network), "protocol": protocol,
            "port_start": start, "port_end": end}


def _address_rules(value, label, *, canonical=True):
    if type(value) is not list or len(value) > MAX_ADDRESS_RULES:
        raise ValidationError(f"{label} must be a bounded address-rule list.")
    normalized = {_key(rule): rule for rule in (_address_rule(item) for item in value)}
    result = [normalized[key] for key in sorted(normalized)]
    if canonical and value != result:
        raise ValidationError(f"{label} must be canonical, sorted, and contain no duplicates.")
    return result


def _key(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _team_address_grants(organization, value, *, canonical=True):
    if type(value) is not dict or len(value) > MAX_TEAM_ADDRESS_GRANTS:
        raise ValidationError("Team address grants must be a bounded object.")
    normalized = {}
    for key, rules in value.items():
        try:
            team = str(UUID(key))
        except (ValueError, TypeError, AttributeError):
            raise ValidationError("Team address grants contain an invalid group identifier.") from None
        normalized[team] = _address_rules(rules, "Team address grants", canonical=canonical)
    existing = {str(value) for value in Team.objects.filter(
        organization=organization, active=True, pk__in=normalized
    ).values_list("pk", flat=True)}
    if existing != set(normalized):
        raise ValidationError("Team address grants name an unavailable group.")
    result = {key: normalized[key] for key in sorted(normalized)}
    if canonical and value != result:
        raise ValidationError("Team address grants must use canonical sorted group identifiers.")
    return result


def parse_address_rules(value):
    if not isinstance(value, str) or len(value.encode("utf-8")) > 128 * 1024:
        raise ValidationError("Address rule input is too large.")
    try:
        parsed = json.loads(value or "[]")
    except json.JSONDecodeError:
        raise ValidationError("Address rules must be valid JSON.") from None
    return parsed


def parse_team_address_grants(value):
    if not isinstance(value, str) or len(value.encode("utf-8")) > 256 * 1024:
        raise ValidationError("Team address grant input is too large.")
    try:
        parsed = json.loads(value or "{}")
    except json.JSONDecodeError:
        raise ValidationError("Team address grants must be valid JSON.") from None
    return parsed


def _is_ipv4_tcp(rule):
    return rule["protocol"] == "tcp" and ipaddress.ip_network(rule["cidr"]).version == 4


def editable_ipv4_tcp_rules(value):
    """Return the address rules the current editor and runtime can exercise."""
    return [dict(rule) for rule in value if _is_ipv4_tcp(rule)]


def parse_ipv4_tcp_rules(value, label):
    rules = _address_rules(parse_address_rules(value), label, canonical=False)
    if any(not _is_ipv4_tcp(rule) for rule in rules):
        raise ValidationError(f"{label} currently supports IPv4 TCP only.")
    return rules


def parse_team_ipv4_tcp_grants(organization, value):
    grants = _team_address_grants(
        organization, parse_team_address_grants(value), canonical=False)
    if any(not _is_ipv4_tcp(rule) for rules in grants.values() for rule in rules):
        raise ValidationError("Group address grants currently support IPv4 TCP only.")
    return grants


def merge_ipv4_tcp_rules(current, edited, label):
    """Replace editable rules while retaining saved future-protocol rules."""
    retained = [dict(rule) for rule in current if not _is_ipv4_tcp(rule)]
    return _address_rules(retained + edited, label, canonical=False)


def merge_team_ipv4_tcp_grants(organization, current, edited):
    merged = {}
    for team in set(current) | set(edited):
        retained = [dict(rule) for rule in current.get(team, []) if not _is_ipv4_tcp(rule)]
        rules = retained + list(edited.get(team, []))
        if rules:
            merged[team] = rules
    return _team_address_grants(organization, merged, canonical=False)
