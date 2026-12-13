"""Deterministic hostname-policy compiler application guard, and the policy revision delta.

This module creates no DNS, gateway, connection-tracking, or packet boundary.

The delta (ADR 0120) compares, per subject, the current compiled policy document with a
candidate compiled document and reports a closed list of findings. It is an
application guard that informs a human before a save and is never a boundary.
A `platform-adjacent` finding marks the result refused, as ADR 0089 requires.
Hostname findings come from the compiler's own `decide` on a probe set built
from every hostname in both documents and every credentialed host. Address
findings come from set comparison of the documents' address rules by CIDR
containment, transport, and port interval. Pure, Django-free, stdlib only.
"""

from __future__ import annotations

from copy import deepcopy
import ipaddress
import re
import unicodedata

from .identifiers import MAX_TIMESTAMP as MAX_TIMESTAMP, validators


SCHEMA = 1  # The record schema of the hostname policy and of the egress stores.
MODES = frozenset({"none", "allow-all", "defaults-plus-team", "team-only"})
PROTOCOLS = frozenset({"http", "https"})
SOURCE_FIELDS = frozenset({
    "schema",
    "mode",
    "policy_revision",
    "platform_revision",
    "evaluated_at",
    "expires_at",
    "company_defaults",
    "company_restrictions",
    "company_locks",
    "teams",
    "platform_denials",
    "mandatory_mediation",
})
ADDRESS_SOURCE_FIELDS = frozenset({
    "company_address_grants",
    "company_address_restrictions",
    "company_address_locks",
    "team_address_grants",
    "platform_address_denials",
    "mandatory_address_mediation",
})
TEAM_FIELDS = frozenset({"team", "grants", "restrictions"})
RULE_FIELDS = frozenset({"hostname", "protocol", "ports", "starts_at", "expires_at"})
ADDRESS_RULE_FIELDS = frozenset({
    "cidr", "protocol", "port_start", "port_end", "starts_at", "expires_at",
})
DOCUMENT_FIELDS = frozenset({
    "schema",
    "mode",
    "policy_revision",
    "platform_revision",
    "evaluated_at",
    "expires_at",
    "public_suffix_digest",
    "allows",
    "restrictions",
    "locks",
    "platform_denials",
    "mandatory_mediation",
    "address_allows",
    "address_restrictions",
    "address_locks",
    "address_platform_denials",
    "mandatory_address_mediation",
    "digest",
})
ADDRESS_DOCUMENT_FIELDS = frozenset({
    "address_allows",
    "address_restrictions",
    "address_locks",
    "address_platform_denials",
    "mandatory_address_mediation",
})
LEGACY_DOCUMENT_FIELDS = DOCUMENT_FIELDS - ADDRESS_DOCUMENT_FIELDS
MAX_SOURCE_BYTES = 256 * 1024
MAX_TEAMS = 128
MAX_RULES = 512
MAX_PORTS = 32
MAX_NAME_BYTES = 253
MAX_IDENTIFIER_BYTES = 128
_ASCII_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


class HostnamePolicyError(ValueError):
    """The host-owned hostname policy is invalid or cannot be evaluated."""


_canonical, _digest, _, _bounded_integer, _, _ = validators(HostnamePolicyError, "Hostname policy is not canonical JSON.")


def _alabel(name, *, require_dotted=True):
    if not isinstance(name, str) or not name:
        raise HostnamePolicyError("Invalid hostname.")
    if name.endswith("."):
        name = name[:-1]
    if not name or name.endswith(".") or "*" in name:
        raise HostnamePolicyError("Invalid hostname.")
    normalized = unicodedata.normalize("NFC", name)
    if normalized != name or any(character in normalized for character in "\u3002\uff0e\uff61"):
        raise HostnamePolicyError("Ambiguous hostname Unicode is not permitted.")
    lowered = normalized.lower()
    try:
        encoded = lowered.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise HostnamePolicyError("Invalid IDNA hostname.") from exc
    if not lowered.isascii():
        try:
            decoded = encoded.encode("ascii").decode("idna").lower()
        except UnicodeError as exc:
            raise HostnamePolicyError("Invalid IDNA hostname.") from exc
        if unicodedata.normalize("NFC", decoded) != lowered:
            raise HostnamePolicyError("Ambiguous IDNA mapping is not permitted.")
    labels = encoded.split(".")
    if (len(encoded.encode("ascii")) > MAX_NAME_BYTES
            or (require_dotted and len(labels) < 2)
            or any(not _ASCII_LABEL.fullmatch(label) for label in labels)):
        raise HostnamePolicyError("Invalid hostname labels.")
    for label in labels:
        if label.startswith("xn--"):
            try:
                if label.encode("ascii").decode("idna").encode("idna").decode("ascii").lower() != label:
                    raise HostnamePolicyError("Invalid IDNA A-label.")
            except UnicodeError as exc:
                raise HostnamePolicyError("Invalid IDNA A-label.") from exc
    try:
        ipaddress.ip_address(encoded)
    except ValueError:
        return encoded
    raise HostnamePolicyError("IP literals are not hostname rules.")


def normalize_hostname(value):
    """Return one canonical exact hostname or wildcard pattern."""
    if not isinstance(value, str):
        raise HostnamePolicyError("Invalid hostname rule.")
    wildcard = value.startswith("*.")
    if "*" in value and not wildcard:
        raise HostnamePolicyError("Invalid wildcard hostname rule.")
    hostname = _alabel(value[2:] if wildcard else value)
    return f"*.{hostname}" if wildcard else hostname


# Normalized suffix sets by their exact input. Each compile normalized the
# whole list again, about half a second of IDNA work per policy, and the home
# page compiled one policy per team set on every load. Only valid results are
# kept; a refusal is recomputed each time.
_SUFFIX_CACHE = {}


def _public_suffixes(values):
    if not isinstance(values, (list, tuple, set, frozenset)) or len(values) > 20000:
        raise HostnamePolicyError("Invalid public suffix set.")
    try:
        key = frozenset(values)
    except TypeError:
        raise HostnamePolicyError("Public suffix entries must be exact.") from None
    cached = _SUFFIX_CACHE.get(key)
    if cached is not None:
        return cached
    suffixes = set()
    for value in values:
        if not isinstance(value, str) or "*" in value:
            raise HostnamePolicyError("Public suffix entries must be exact.")
        suffix = _alabel(value, require_dotted=False)
        suffixes.add(suffix)
    result = tuple(sorted(suffixes))
    if len(_SUFFIX_CACHE) >= 4:
        _SUFFIX_CACHE.clear()
    _SUFFIX_CACHE[key] = result
    return result


def _validate_wildcard(pattern, public_suffixes):
    if not pattern.startswith("*."):
        return
    suffix = pattern[2:]
    matches = tuple(item for item in public_suffixes
                    if suffix == item or suffix.endswith("." + item))
    if not matches or suffix in matches:
        raise HostnamePolicyError("Wildcard must be below a known public suffix.")


def _time(value, label, *, optional=False):
    if optional and value is None:
        return None
    return _bounded_integer(value, label)


def _rule(value, policy_expiry, public_suffixes, *, validate_public_suffix=True):
    if not isinstance(value, dict) or set(value) != RULE_FIELDS:
        raise HostnamePolicyError("Invalid hostname rule schema.")
    hostname = normalize_hostname(value["hostname"])
    if validate_public_suffix:
        _validate_wildcard(hostname, public_suffixes)
    protocol = value["protocol"]
    if not isinstance(protocol, str) or protocol not in PROTOCOLS:
        raise HostnamePolicyError("Invalid hostname protocol.")
    ports = value["ports"]
    if not isinstance(ports, (list, tuple)) or not ports or len(ports) > MAX_PORTS:
        raise HostnamePolicyError("Invalid hostname ports.")
    normalized_ports = set()
    for port in ports:
        if type(port) is not int or not 1 <= port <= 65535:
            raise HostnamePolicyError("Invalid hostname port.")
        normalized_ports.add(port)
    starts_at = _time(value["starts_at"], "hostname rule start", optional=True)
    expires_at = _time(value["expires_at"], "hostname rule expiry", optional=True)
    if starts_at is not None and expires_at is not None and starts_at >= expires_at:
        raise HostnamePolicyError("Hostname rule has an empty validity interval.")
    if expires_at is not None and expires_at > policy_expiry:
        raise HostnamePolicyError("Hostname rule outlives its policy.")
    return {
        "hostname": hostname,
        "protocol": protocol,
        "ports": sorted(normalized_ports),
        "starts_at": starts_at,
        "expires_at": expires_at,
    }


def _rules(values, policy_expiry, public_suffixes, *, validate_public_suffix=True):
    if not isinstance(values, (list, tuple)) or len(values) > MAX_RULES:
        raise HostnamePolicyError("Invalid hostname rule list.")
    normalized = {
        _canonical(rule): rule
        for rule in (_rule(value, policy_expiry, public_suffixes,
                          validate_public_suffix=validate_public_suffix) for value in values)
    }
    return [normalized[key] for key in sorted(normalized)]


def _address_rule(value, policy_expiry):
    if not isinstance(value, dict) or set(value) != ADDRESS_RULE_FIELDS:
        raise HostnamePolicyError("Invalid address rule schema.")
    try:
        network = ipaddress.ip_network(value["cidr"], strict=True)
    except (TypeError, ValueError):
        raise HostnamePolicyError("Invalid canonical address range.") from None
    protocol = value["protocol"]
    if protocol not in ("tcp", "udp"):
        raise HostnamePolicyError("Invalid address protocol.")
    start, end = value["port_start"], value["port_end"]
    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= 65535:
        raise HostnamePolicyError("Invalid address port interval.")
    starts_at = _time(value["starts_at"], "address rule start", optional=True)
    expires_at = _time(value["expires_at"], "address rule expiry", optional=True)
    if starts_at is not None and expires_at is not None and starts_at >= expires_at:
        raise HostnamePolicyError("Address rule has an empty validity interval.")
    if expires_at is not None and expires_at > policy_expiry:
        raise HostnamePolicyError("Address rule outlives its policy.")
    return {"cidr": str(network), "protocol": protocol,
            "port_start": start, "port_end": end,
            "starts_at": starts_at, "expires_at": expires_at}


def _address_rules(values, policy_expiry):
    if not isinstance(values, (list, tuple)) or len(values) > MAX_RULES:
        raise HostnamePolicyError("Invalid address rule list.")
    normalized = {_canonical(rule): rule for rule in
                  (_address_rule(value, policy_expiry) for value in values)}
    return [normalized[key] for key in sorted(normalized)]


def _identifier(value):
    if (not isinstance(value, str) or not value
            or len(value.encode("utf-8")) > MAX_IDENTIFIER_BYTES):
        raise HostnamePolicyError("Invalid team identifier.")
    return value


def _active(rule, evaluated_at):
    return ((rule["starts_at"] is None or rule["starts_at"] <= evaluated_at)
            and (rule["expires_at"] is None or evaluated_at < rule["expires_at"]))


def _effective_rules(rules, evaluated_at):
    unique = {_canonical(rule): rule for rule in rules if _active(rule, evaluated_at)}
    return [unique[key] for key in sorted(unique)]


def _next_boundary(source_rules, evaluated_at, policy_expiry):
    candidates = [policy_expiry]
    for rule in source_rules:
        candidates.extend(value for value in (rule["starts_at"], rule["expires_at"])
                          if value is not None and value > evaluated_at)
    return min(candidates)


def compile_policy(source, *, public_suffixes):
    """Compile trusted company and team inputs into a deterministic policy document."""
    if (not isinstance(source, dict)
            or not SOURCE_FIELDS <= set(source)
            or set(source) - SOURCE_FIELDS - ADDRESS_SOURCE_FIELDS):
        raise HostnamePolicyError("Invalid hostname policy schema.")
    if len(_canonical(source)) > MAX_SOURCE_BYTES:
        raise HostnamePolicyError("Hostname policy exceeds its size limit.")
    if source["schema"] != SCHEMA or type(source["schema"]) is not int:
        raise HostnamePolicyError("Unsupported hostname policy schema.")
    mode = source["mode"]
    if not isinstance(mode, str) or mode not in MODES:
        raise HostnamePolicyError("Invalid hostname policy mode.")
    policy_revision = _bounded_integer(source["policy_revision"], "policy revision", minimum=1)
    platform_revision = _bounded_integer(source["platform_revision"], "platform revision", minimum=1)
    evaluated_at = _bounded_integer(source["evaluated_at"], "evaluation time")
    source_expiry = _bounded_integer(source["expires_at"], "policy expiry")
    if source_expiry <= evaluated_at:
        raise HostnamePolicyError("Hostname policy is expired.")

    suffixes = _public_suffixes(public_suffixes)
    company_defaults = _rules(source["company_defaults"], source_expiry, suffixes)
    company_restrictions = _rules(source["company_restrictions"], source_expiry, suffixes)
    company_locks = _rules(source["company_locks"], source_expiry, suffixes)
    platform_denials = _rules(source["platform_denials"], source_expiry, suffixes)
    mandatory_mediation = _rules(source["mandatory_mediation"], source_expiry, suffixes)
    company_address_grants = _address_rules(source.get("company_address_grants", []), source_expiry)
    company_address_restrictions = _address_rules(source.get("company_address_restrictions", []), source_expiry)
    company_address_locks = _address_rules(source.get("company_address_locks", []), source_expiry)
    platform_address_denials = _address_rules(source.get("platform_address_denials", []), source_expiry)
    mandatory_address_mediation = _address_rules(source.get("mandatory_address_mediation", []), source_expiry)
    team_address_source = source.get("team_address_grants", {})
    if not isinstance(team_address_source, dict) or len(team_address_source) > MAX_TEAMS:
        raise HostnamePolicyError("Invalid team address grants.")
    team_address_grants = []
    for team, rules in team_address_source.items():
        _identifier(team)
        team_address_grants.extend(_address_rules(rules, source_expiry))

    teams = source["teams"]
    if not isinstance(teams, (list, tuple)) or len(teams) > MAX_TEAMS:
        raise HostnamePolicyError("Invalid hostname policy teams.")
    normalized_teams = []
    identifiers = set()
    for value in teams:
        if not isinstance(value, dict) or set(value) != TEAM_FIELDS:
            raise HostnamePolicyError("Invalid hostname team schema.")
        identifier = _identifier(value["team"])
        if identifier in identifiers:
            raise HostnamePolicyError("Duplicate hostname policy team.")
        identifiers.add(identifier)
        normalized_teams.append({
            "team": identifier,
            "grants": _rules(value["grants"], source_expiry, suffixes),
            "restrictions": _rules(value["restrictions"], source_expiry, suffixes),
        })
    normalized_teams.sort(key=lambda value: value["team"])

    team_grants = [rule for team in normalized_teams for rule in team["grants"]]
    team_restrictions = [rule for team in normalized_teams for rule in team["restrictions"]]
    if mode == "none":
        allow_source = []
    elif mode == "allow-all":
        allow_source = []
    elif mode == "defaults-plus-team":
        allow_source = company_defaults + team_grants
    else:
        allow_source = team_grants
    all_rules = (company_defaults + company_restrictions + company_locks
                 + platform_denials + mandatory_mediation + team_grants + team_restrictions)
    all_address_rules = (company_address_grants + company_address_restrictions
                         + company_address_locks + platform_address_denials
                         + mandatory_address_mediation + team_address_grants)
    body = {
        "schema": SCHEMA,
        "mode": mode,
        "policy_revision": policy_revision,
        "platform_revision": platform_revision,
        "evaluated_at": evaluated_at,
        "expires_at": _next_boundary(all_rules + all_address_rules, evaluated_at, source_expiry),
        "public_suffix_digest": _digest(list(suffixes)),
        "allows": _effective_rules(allow_source, evaluated_at),
        "restrictions": _effective_rules(company_restrictions + team_restrictions, evaluated_at),
        "locks": _effective_rules(company_locks, evaluated_at),
        "platform_denials": _effective_rules(platform_denials, evaluated_at),
        "mandatory_mediation": _effective_rules(mandatory_mediation, evaluated_at),
        "address_allows": _effective_rules(
            company_address_grants + team_address_grants, evaluated_at),
        "address_restrictions": _effective_rules(
            company_address_restrictions, evaluated_at),
        "address_locks": _effective_rules(company_address_locks, evaluated_at),
        "address_platform_denials": _effective_rules(
            platform_address_denials, evaluated_at),
        "mandatory_address_mediation": _effective_rules(
            mandatory_address_mediation, evaluated_at),
    }
    return {**body, "digest": _digest(body)}


def _document_body(document, fields):
    body = {key: deepcopy(document[key]) for key in fields if key != "digest"}
    digest = document["digest"]
    if (not isinstance(digest, str) or len(digest) != 64
            or digest != _digest(body)):
        raise HostnamePolicyError("Compiled hostname policy digest mismatch.")
    return body


def _normalized_document(document):
    """Validate a current document or narrow, fail-closed pre-address policy."""
    if not isinstance(document, dict):
        raise HostnamePolicyError("Invalid compiled hostname policy.")
    fields = set(document)
    if fields == DOCUMENT_FIELDS:
        body = _document_body(document, DOCUMENT_FIELDS)
    elif fields == LEGACY_DOCUMENT_FIELDS:
        body = _document_body(document, LEGACY_DOCUMENT_FIELDS)
        body.update({field: [] for field in ADDRESS_DOCUMENT_FIELDS})
    else:
        raise HostnamePolicyError("Invalid compiled hostname policy.")
    return {**body, "digest": _digest(body)}


def _checked_document(document):
    normalized = _normalized_document(document)
    body = {key: deepcopy(normalized[key]) for key in DOCUMENT_FIELDS if key != "digest"}
    return body


def _matches(rule, hostname, protocol, port, at):
    pattern = rule["hostname"]
    name_matches = (hostname == pattern if not pattern.startswith("*.")
                    else hostname.endswith(pattern[1:]) and hostname != pattern[2:])
    return (name_matches and protocol == rule["protocol"] and port in rule["ports"]
            and (rule["starts_at"] is None or rule["starts_at"] <= at)
            and (rule["expires_at"] is None or at < rule["expires_at"]))


def decide(document, *, hostname, protocol, port, at):
    """Return a closed application-guard decision for one exact public route."""
    body = _checked_document(document)
    at = _bounded_integer(at, "decision time")
    canonical_hostname = normalize_hostname(hostname)
    if canonical_hostname.startswith("*."):
        raise HostnamePolicyError("A route cannot name a wildcard hostname.")
    if not isinstance(protocol, str) or protocol not in PROTOCOLS:
        raise HostnamePolicyError("Invalid route protocol.")
    if type(port) is not int or not 1 <= port <= 65535:
        raise HostnamePolicyError("Invalid route port.")
    common = {
        "schema": SCHEMA,
        "policy_digest": _digest(body),
        "hostname": canonical_hostname,
        "protocol": protocol,
        "port": port,
    }
    if at < body["evaluated_at"]:
        return {**common, "decision": "deny", "reason": "policy-not-yet-valid"}
    if at >= body["expires_at"]:
        return {**common, "decision": "deny", "reason": "policy-expired"}
    categories = (
        ("platform_denials", "platform-denied"),
        ("locks", "company-locked"),
        ("mandatory_mediation", "mandatory-mediated"),
        ("restrictions", "restricted"),
    )
    for field, reason in categories:
        if any(_matches(rule, canonical_hostname, protocol, port, at)
               for rule in body[field]):
            return {**common, "decision": "deny", "reason": reason}
    if body["mode"] == "none":
        return {**common, "decision": "deny", "reason": "mode-none"}
    if body["mode"] != "allow-all" and not any(
            _matches(rule, canonical_hostname, protocol, port, at)
            for rule in body["allows"]):
        return {**common, "decision": "deny", "reason": "not-granted"}
    return {**common, "decision": "allow", "reason": "allowed"}


def _address_matches(rule, address, protocol, port, at):
    network = ipaddress.ip_network(rule["cidr"], strict=True)
    return (address.version == network.version and address in network
            and protocol == rule["protocol"]
            and rule["port_start"] <= port <= rule["port_end"]
            and (rule["starts_at"] is None or rule["starts_at"] <= at)
            and (rule["expires_at"] is None or at < rule["expires_at"]))


def intrinsic_platform_address_denied(address):
    """Deny address classes that can never be delegated by tenant policy."""
    try:
        destination = ipaddress.ip_address(address)
    except (TypeError, ValueError):
        raise HostnamePolicyError("Invalid route address.") from None
    if str(destination) != address:
        raise HostnamePolicyError("Route address must be canonical.")
    return (destination.is_loopback or destination.is_link_local
            or destination.is_multicast or destination.is_unspecified
            or destination.is_reserved)


def decide_address(document, *, address, protocol, port, at):
    """Return a closed decision for one literal destination address."""
    body = _checked_document(document)
    at = _bounded_integer(at, "decision time")
    try:
        destination = ipaddress.ip_address(address)
    except (TypeError, ValueError):
        raise HostnamePolicyError("Invalid route address.") from None
    if str(destination) != address:
        raise HostnamePolicyError("Route address must be canonical.")
    if protocol not in ("tcp", "udp"):
        raise HostnamePolicyError("Invalid route protocol.")
    if type(port) is not int or not 1 <= port <= 65535:
        raise HostnamePolicyError("Invalid route port.")
    common = {
        "schema": SCHEMA,
        "policy_digest": _digest(body),
        "address": address,
        "address_class": (
            "special" if intrinsic_platform_address_denied(address)
            else "private" if destination.is_private
            else "public"
        ),
        "protocol": protocol,
        "port": port,
        "rule": None,
    }
    if intrinsic_platform_address_denied(address):
        return {**common, "decision": "deny", "reason": "platform-denied"}
    if at < body["evaluated_at"]:
        return {**common, "decision": "deny", "reason": "policy-not-yet-valid"}
    if at >= body["expires_at"]:
        return {**common, "decision": "deny", "reason": "policy-expired"}
    categories = (
        ("address_platform_denials", "platform-denied"),
        ("address_locks", "company-locked"),
        ("mandatory_address_mediation", "mandatory-mediated"),
        ("address_restrictions", "restricted"),
    )
    for field, reason in categories:
        match = next((
            rule for rule in body[field]
            if _address_matches(rule, destination, protocol, port, at)
        ), None)
        if match is not None:
            return {
                **common,
                "decision": "deny",
                "reason": reason,
                "rule": deepcopy(match),
            }
    match = next((
        rule for rule in body["address_allows"]
        if _address_matches(rule, destination, protocol, port, at)
    ), None)
    if match is None:
        return {**common, "decision": "deny", "reason": "not-granted"}
    return {
        **common,
        "decision": "allow",
        "reason": "allowed",
        "rule": deepcopy(match),
    }


def decide_address_denial(document, *, address, protocol, port, at):
    """Return a denial that constrains hostname upstreams, or None.

    A missing address allow does not deny a hostname-authorized flow.
    """
    decision = decide_address(
        document, address=address, protocol=protocol, port=port, at=at)
    return None if decision["reason"] in {"allowed", "not-granted"} else decision


FINDING_CLASSES = (
    "mode-widened",
    "new-hostname",
    "new-address",
    "private-reach",
    "platform-adjacent",
    "credentialed-reach",
    "restriction",
)
WIDENING_CLASSES = frozenset({"mode-widened", "new-hostname", "new-address"})
MODE_RANK = {"none": 0, "team-only": 1, "defaults-plus-team": 2, "allow-all": 3}
KINDS = ("mode", "hostname", "address")
MAX_FINDINGS = 2000
MAX_SUBJECTS = 4096
MAX_PROBES = 16384
MAX_CREDENTIALED = 1024
MAX_SUMMARY_CHARS = 150
PROBE_LABEL = "probe"
HOSTNAME_RULE_FIELDS = ("allows", "restrictions", "locks", "platform_denials",
                        "mandatory_mediation")
ADDRESS_DENIAL_FIELDS = ("address_platform_denials", "address_locks",
                         "mandatory_address_mediation", "address_restrictions")
_EMPTY_BODY = {
    "mode": "none",
    "allows": [], "restrictions": [], "locks": [], "platform_denials": [],
    "mandatory_mediation": [],
    "address_allows": [], "address_restrictions": [], "address_locks": [],
    "address_platform_denials": [], "mandatory_address_mediation": [],
}


# --- input validation ---------------------------------------------------------

def _subject_documents(value, label):
    if not isinstance(value, dict) or len(value) > MAX_SUBJECTS:
        raise HostnamePolicyError(f"Invalid {label} subject policies.")
    checked = {}
    for subject, document in value.items():
        if (not isinstance(subject, str) or not subject
                or len(subject.encode("utf-8")) > MAX_IDENTIFIER_BYTES):
            raise HostnamePolicyError("Invalid delta subject identifier.")
        if document is None:
            checked[subject] = None
        else:
            checked[subject] = (document, _checked_document(document))
    return checked


def _window_checked(body, at):
    if not body["evaluated_at"] <= at < body["expires_at"]:
        raise HostnamePolicyError("Delta time is outside a policy validity window.")


def _credentialed_hosts(values):
    if isinstance(values, str) or not isinstance(values, (list, tuple, set, frozenset)):
        raise HostnamePolicyError("Invalid credentialed host list.")
    if len(values) > MAX_CREDENTIALED:
        raise HostnamePolicyError("Too many credentialed hosts.")
    hosts = set()
    for value in values:
        hostname = normalize_hostname(value)
        if hostname.startswith("*."):
            raise HostnamePolicyError("A credentialed host is never a wildcard.")
        hosts.add(hostname)
    return frozenset(hosts)


def _credentialed_networks(values):
    if isinstance(values, str) or not isinstance(values, (list, tuple, set, frozenset)):
        raise HostnamePolicyError("Invalid credentialed address list.")
    if len(values) > MAX_CREDENTIALED:
        raise HostnamePolicyError("Too many credentialed addresses.")
    networks = set()
    for value in values:
        if not isinstance(value, str) or not value or len(value) > 64:
            raise HostnamePolicyError("Invalid credentialed address.")
        try:
            network = ipaddress.ip_network(value, strict=True)
        except ValueError:
            raise HostnamePolicyError("Invalid credentialed address.") from None
        if str(network) != value and str(network.network_address) != value:
            raise HostnamePolicyError("Credentialed address must be canonical.")
        networks.add(network)
    return tuple(sorted(networks, key=lambda item: (item.version, item)))


def _platform_networks(values):
    # network_platform_ranges imports this module, so the import waits for the call.
    from .network_platform_ranges import platform_ranges as _platform_range_list
    return tuple(ipaddress.ip_network(item, strict=True)
                 for item in _platform_range_list(tuple(values)))


# --- address rule helpers -------------------------------------------------------

def _active_rules(body, field, at):
    return [rule for rule in body[field] if _active(rule, at)]


def _network_of(rule):
    return ipaddress.ip_network(rule["cidr"], strict=True)


def _covers(outer, inner):
    """True when `outer` admits or denies everything `inner` names."""
    if outer["protocol"] != inner["protocol"]:
        return False
    if not outer["port_start"] <= inner["port_start"] or not inner["port_end"] <= outer["port_end"]:
        return False
    outer_network, inner_network = _network_of(outer), _network_of(inner)
    return (outer_network.version == inner_network.version
            and inner_network.subnet_of(outer_network))


def _overlaps(left, right):
    if left["protocol"] != right["protocol"]:
        return False
    if left["port_end"] < right["port_start"] or right["port_end"] < left["port_start"]:
        return False
    left_network, right_network = _network_of(left), _network_of(right)
    return (left_network.version == right_network.version
            and left_network.overlaps(right_network))


def _networks_overlap(network, networks):
    return any(network.version == other.version and network.overlaps(other)
               for other in networks)


def _rule_key(rule):
    return (rule["cidr"], rule["protocol"], rule["port_start"], rule["port_end"])


def _rule_text(rule):
    return f"{rule['cidr']} {rule['protocol']} {rule['port_start']}-{rule['port_end']}"


def _effective_allows(body, at):
    """Active allows not wholly covered by one active denial of the same document."""
    denials = [rule for field in ADDRESS_DENIAL_FIELDS for rule in _active_rules(body, field, at)]
    return [rule for rule in _active_rules(body, "address_allows", at)
            if not any(_covers(denial, rule) for denial in denials)]


def _platform_adjacent(network, platform_networks):
    if _networks_overlap(network, platform_networks):
        return True
    return (intrinsic_platform_address_denied(str(network.network_address))
            or intrinsic_platform_address_denied(str(network.broadcast_address)))


# --- hostname probe helpers -----------------------------------------------------

def _probe_names(body):
    """Map probe hostname to its reported label for every hostname rule in a document."""
    names = {}
    for field in HOSTNAME_RULE_FIELDS:
        for rule in body[field]:
            pattern = rule["hostname"]
            if pattern.startswith("*."):
                base = pattern[2:]
                names.setdefault(base, base)
                names[f"{PROBE_LABEL}.{base}"] = pattern
            else:
                names[pattern] = pattern
    return names


def _routes(body):
    routes = set()
    for field in HOSTNAME_RULE_FIELDS:
        for rule in body[field]:
            for port in rule["ports"]:
                routes.add((rule["protocol"], port))
    return routes


def _hostname_decision(document, hostname, protocol, port, at):
    if document is None:
        return "deny", "no-policy"
    result = decide(document, hostname=hostname, protocol=protocol, port=port, at=at)
    return result["decision"], result["reason"]


# --- per-subject comparison -----------------------------------------------------

def _finding(cls, subject, kind, value, detail):
    return {"class": cls, "subject": subject, "kind": kind,
            "value": value, "detail": detail}


def _subject_findings(subject, current, candidate, *, at, hosts, host_networks,
                      platform_networks):
    findings = []
    current_document, current_body = (None, _EMPTY_BODY) if current is None else current
    candidate_document, candidate_body = (None, _EMPTY_BODY) if candidate is None else candidate
    current_mode, candidate_mode = current_body["mode"], candidate_body["mode"]

    # Mode.
    upgrade_to_allow_all = candidate_mode == "allow-all" and current_mode != "allow-all"
    if MODE_RANK[candidate_mode] > MODE_RANK[current_mode]:
        findings.append(_finding(
            "mode-widened", subject, "mode", f"{current_mode}->{candidate_mode}",
            "current policy absent" if current is None else "hostname mode widened"))
    elif MODE_RANK[candidate_mode] < MODE_RANK[current_mode]:
        findings.append(_finding(
            "restriction", subject, "mode", f"{current_mode}->{candidate_mode}",
            "candidate policy absent" if candidate is None else "hostname mode narrowed"))

    # Hostname probes through the compiler's own decision.
    names = {}
    names.update(_probe_names(current_body))
    names.update(_probe_names(candidate_body))
    rule_probes = set(names)
    for host in hosts:
        names.setdefault(host, host)
    routes = {("https", 443)} | _routes(current_body) | _routes(candidate_body)
    if len(names) * len(routes) > MAX_PROBES:
        raise HostnamePolicyError("Delta probe set exceeds its bound.")
    for hostname in sorted(names):
        label = names[hostname]
        for protocol, port in sorted(routes):
            before, before_reason = _hostname_decision(current_document, hostname, protocol, port, at)
            after, after_reason = _hostname_decision(candidate_document, hostname, protocol, port, at)
            if before == after:
                continue
            detail = f"{protocol} {port} {before_reason}->{after_reason}"
            if after == "allow":
                if not upgrade_to_allow_all and hostname in rule_probes:
                    findings.append(_finding("new-hostname", subject, "hostname", label, detail))
                if hostname in hosts:
                    findings.append(_finding(
                        "credentialed-reach", subject, "hostname", hostname, detail))
            else:
                findings.append(_finding("restriction", subject, "hostname", label, detail))

    # Address allows by coverage.
    current_allows = _effective_allows(current_body, at)
    candidate_allows = _effective_allows(candidate_body, at)
    new_allows = [rule for rule in candidate_allows
                  if not any(_covers(existing, rule) for existing in current_allows)]
    removed_allows = [rule for rule in current_allows
                      if not any(_covers(existing, rule) for existing in candidate_allows)]
    stable_allows = [rule for rule in current_allows
                     if any(_covers(existing, rule) for existing in candidate_allows)]
    for rule in new_allows:
        detail = f"{rule['protocol']} {rule['port_start']}-{rule['port_end']} admitted"
        findings.append(_finding("new-address", subject, "address", rule["cidr"], detail))
        _address_reach(findings, subject, rule, detail, host_networks)
    for rule in removed_allows:
        findings.append(_finding(
            "restriction", subject, "address", rule["cidr"],
            f"{rule['protocol']} {rule['port_start']}-{rule['port_end']} allow removed"))

    # Address denials added or removed against allows that stay admitted.
    current_denials = {_rule_key(rule): rule for field in ADDRESS_DENIAL_FIELDS
                       for rule in _active_rules(current_body, field, at)}
    candidate_denials = {_rule_key(rule): rule for field in ADDRESS_DENIAL_FIELDS
                         for rule in _active_rules(candidate_body, field, at)}
    for key in sorted(set(candidate_denials) - set(current_denials)):
        denial = candidate_denials[key]
        for allow in stable_allows:
            if _overlaps(denial, allow):
                findings.append(_finding(
                    "restriction", subject, "address", denial["cidr"],
                    f"{denial['protocol']} {denial['port_start']}-{denial['port_end']} "
                    f"denial overlaps allowed {_rule_text(allow)}"))
    for key in sorted(set(current_denials) - set(candidate_denials)):
        denial = current_denials[key]
        for allow in stable_allows:
            if _overlaps(denial, allow):
                findings.append(_finding(
                    "new-address", subject, "address", denial["cidr"],
                    f"{denial['protocol']} {denial['port_start']}-{denial['port_end']} "
                    f"denial removed from allowed {_rule_text(allow)}"))
                _address_reach(findings, subject, denial,
                               f"denial removed from allowed {_rule_text(allow)}", host_networks)

    # Every candidate allow overlapping a platform range refuses the save (ADR 0089).
    for rule in _active_rules(candidate_body, "address_allows", at):
        network = _network_of(rule)
        if _platform_adjacent(network, platform_networks):
            findings.append(_finding(
                "platform-adjacent", subject, "address", rule["cidr"],
                f"{rule['protocol']} {rule['port_start']}-{rule['port_end']} "
                "overlaps a platform range"))
    return findings


def _address_reach(findings, subject, rule, detail, host_networks):
    # Private follows the compiler's `address_class`, so documentation and
    # carrier ranges count as private reach as they do in the flow record.
    network = _network_of(rule)
    if network.is_private or network.is_link_local:
        findings.append(_finding("private-reach", subject, "address", rule["cidr"], detail))
    for credentialed in host_networks:
        if network.version == credentialed.version and network.overlaps(credentialed):
            findings.append(_finding(
                "credentialed-reach", subject, "address", rule["cidr"],
                f"{detail}; reaches {credentialed}"))


# --- public interface -----------------------------------------------------------

def delta(current, candidate, *, at, credentialed_hosts=(), credentialed_addresses=(),
          platform_ranges=()):
    """Compare current and candidate compiled policies per subject.

    `current` and `candidate` map subject identifier to a compiled document or
    None (no policy, which admits nothing). `at` is the evaluation time and must
    lie inside every document's validity window. `platform_ranges` are configured
    CIDRs; the intrinsic ranges always apply. Returns a closed result whose
    `counts` are complete even when `findings` is truncated at `MAX_FINDINGS`.
    Raises `HostnamePolicyError` on any invalid input.
    """
    current = _subject_documents(current, "current")
    candidate = _subject_documents(candidate, "candidate")
    at = _bounded_integer(at, "delta time")
    for value in (*current.values(), *candidate.values()):
        if value is not None:
            _window_checked(value[1], at)
    hosts = _credentialed_hosts(credentialed_hosts)
    host_networks = _credentialed_networks(credentialed_addresses)
    platform_networks = _platform_networks(platform_ranges)

    findings = []
    for subject in sorted(set(current) | set(candidate)):
        findings.extend(_subject_findings(
            subject, current.get(subject), candidate.get(subject), at=at,
            hosts=hosts, host_networks=host_networks, platform_networks=platform_networks))
    order = {cls: index for index, cls in enumerate(FINDING_CLASSES)}
    kinds = {kind: index for index, kind in enumerate(KINDS)}
    findings.sort(key=lambda item: (order[item["class"]], item["subject"], kinds[item["kind"]],
                                    item["value"], item["detail"]))
    counts = {cls: 0 for cls in FINDING_CLASSES}
    for item in findings:
        counts[item["class"]] += 1
    truncated = len(findings) > MAX_FINDINGS
    return {
        "schema": SCHEMA,
        "findings": findings[:MAX_FINDINGS],
        "counts": counts,
        "refused": counts["platform-adjacent"] > 0,
        "truncated": truncated,
    }


def _checked_result(result):
    if (not isinstance(result, dict) or result.get("schema") != SCHEMA
            or not isinstance(result.get("counts"), dict)
            or set(result["counts"]) != set(FINDING_CLASSES)
            or any(type(value) is not int or value < 0 for value in result["counts"].values())
            or type(result.get("refused")) is not bool
            or type(result.get("truncated")) is not bool):
        raise HostnamePolicyError("Invalid delta result.")
    return result


def widens(result):
    """True when the candidate admits anything the current policy did not."""
    counts = _checked_result(result)["counts"]
    return any(counts[cls] > 0 for cls in WIDENING_CLASSES)


def summary_text(result):
    """One bounded line of class counts for an audit target or a notice."""
    result = _checked_result(result)
    parts = [f"{cls}={result['counts'][cls]}" for cls in FINDING_CLASSES
             if result["counts"][cls]]
    text = "delta " + (" ".join(parts) if parts else "none")
    if result["refused"]:
        text += " refused"
    return text[:MAX_SUMMARY_CHARS]
