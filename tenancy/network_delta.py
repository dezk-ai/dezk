"""Network policy revision delta for the company and group editors (ADR 0120).

A save of a company or group network policy first compiles the current and
the candidate documents per subject, exactly as the publisher compiles them,
and compares the two with `workspaces.hostname_policy.delta`. The result
is shown to the administrator before the save, its counts are stored on the
revision, and a
`platform-adjacent` finding refuses the save (ADR 0089). Everything here is an
application guard: it informs a human and bounds the authoring path; the host's
packet filter and hostname gateway remain the enforcement boundaries.
"""
import hashlib
import hmac
import ipaddress
from datetime import UTC, datetime
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

from workspaces.service_rpc import canonical
from workspaces.errors import ProviderDenied
from workspaces.hostname_egress_generation_policy import compile_hostname_policy
from workspaces.hostname_policy import MAX_TIMESTAMP, HostnamePolicyError, normalize_hostname
from workspaces.hostname_policy import (
    FINDING_CLASSES, MAX_CREDENTIALED, MAX_SUBJECTS, SCHEMA, summary_text,
)
from workspaces.hostname_policy import delta as compiled_delta
from workspaces.network_platform_ranges import platform_address_rules, platform_hostname_rules, platform_ranges

from .address_policy import _address_rules, _team_address_grants
from .hostname_policy import (
    _hostnames, _team_grants, current_hostname_policy, policy_source_for_teams,
)
from .models import HostnamePolicyDocument, Membership, Organization
from .teams import memberships_in_force

CONFIRM_CHARS = 32
PLATFORM_REVISION = 1
CONFIRM_NOTICE = "Review the network change and confirm."
COMPARE_FAILED = "The network change could not be compared with the current policy."


def candidate_document(organization, *, mode, company_defaults, company_restrictions,
                       company_locks, team_grants, company_address_grants=None,
                       company_address_restrictions=None, company_address_locks=None,
                       team_address_grants=None, provisional_teams=()):
    """An unsaved document carrying the cleaned candidate fields.

    The cleaners are the ones `create_hostname_policy` applies, so the candidate
    compiles to what the save would publish. `provisional_teams` names team
    identifiers that do not exist yet (a group being created); their grants are
    carried without the existence check the save applies later.
    """
    if not isinstance(organization, Organization):
        raise ValidationError("A tenant is required.")
    if mode not in HostnamePolicyDocument.Mode.values:
        raise ValidationError("Unknown hostname egress mode.")
    provisional = {str(team) for team in provisional_teams}
    if not isinstance(team_grants, dict):
        raise ValidationError("Team grants must be a bounded object.")
    provisional_grants = {team: hosts for team, hosts in team_grants.items() if team in provisional}
    existing_grants = {team: hosts for team, hosts in team_grants.items() if team not in provisional}
    grants = _team_grants(organization, existing_grants, canonical=False)
    for team, hosts in provisional_grants.items():
        grants[team] = _hostnames(hosts, "Team grants", canonical=False)
    current = current_hostname_policy(organization)
    return HostnamePolicyDocument(
        organization=organization,
        revision=1 if current is None else current.revision + 1,
        mode=mode,
        company_defaults=_hostnames(company_defaults, "Company defaults", canonical=False),
        company_restrictions=_hostnames(company_restrictions, "Company restrictions", canonical=False),
        company_locks=_hostnames(company_locks, "Company locks", canonical=False),
        team_grants={team: grants[team] for team in sorted(grants)},
        company_address_grants=_address_rules(
            company_address_grants or [], "Company address grants", canonical=False),
        company_address_restrictions=_address_rules(
            company_address_restrictions or [], "Company address restrictions", canonical=False),
        company_address_locks=_address_rules(
            company_address_locks or [], "Company address locks", canonical=False),
        team_address_grants=_team_address_grants(
            organization, team_address_grants or {}, canonical=False),
    )


def _subject_teams(organization, at, membership):
    """Map every active subject to the set of active team ids it belongs to.

    `membership` optionally replaces the stored membership of named teams with
    the given subject sets, so a group save's posted membership is compared as
    it will be saved. One query over the memberships; no per-subject query.
    """
    now = datetime.fromtimestamp(at, tz=UTC)
    subjects = [str(value) for value in Membership.objects.filter(
        organization=organization, status=Membership.Status.ACTIVE,
    ).order_by("pk").values_list("pk", flat=True)[:MAX_SUBJECTS + 1]]
    if len(subjects) > MAX_SUBJECTS:
        raise ValidationError("The network change compares more subjects than the editor supports.")
    teams = {subject: set() for subject in subjects}
    overridden = {str(team): {str(subject) for subject in members}
                  for team, members in (membership or {}).items()}
    rows = memberships_in_force(
        now, team__organization=organization,
        subject__organization=organization, subject__status=Membership.Status.ACTIVE,
    ).values_list("subject_id", "team_id")
    for subject, team in rows:
        subject, team = str(subject), str(team)
        if team not in overridden and subject in teams:
            teams[subject].add(team)
    for team, members in overridden.items():
        for subject in members:
            if subject in teams:
                teams[subject].add(team)
    return teams


def compiled_by_subject(document, organization, at, *, membership=None):
    """Compile `document` once per distinct team set and map every subject to its policy.

    `document` may be None (no policy: every subject maps to None) or an unsaved
    candidate. The compile matches the publisher's: the same source shape, the
    deployment's platform ranges as address denials, and the subject's active
    team set selecting its grants.
    """
    if not isinstance(organization, Organization):
        raise ValidationError("A tenant is required.")
    if document is not None and not isinstance(document, HostnamePolicyDocument):
        raise ValidationError("Hostname policy generation input is invalid.")
    if type(at) is not int or not 0 <= at < MAX_TIMESTAMP:
        raise ValidationError("Hostname policy generation input is invalid.")
    teams = _subject_teams(organization, at, membership)
    if document is None:
        return {subject: None for subject in teams}
    try:
        platform_denials = platform_hostname_rules(settings.PLATFORM_DENIALS)
        mandatory_mediation = platform_hostname_rules(settings.MANDATORY_MEDIATION)
        denials = platform_address_rules(platform_ranges(tuple(settings.NETWORK_PLATFORM_RANGES)))
        mandatory_address_mediation = platform_address_rules(settings.MANDATORY_ADDRESS_MEDIATION)
    except HostnamePolicyError as exc:
        raise ValidationError("Platform network policy configuration is invalid.") from exc
    compiled = {}
    result = {}
    for subject, applicable in teams.items():
        key = frozenset(applicable)
        if key not in compiled:
            source = policy_source_for_teams(
                document, key, evaluated_at=at, expires_at=MAX_TIMESTAMP,
                platform_revision=PLATFORM_REVISION,
                platform_denials=platform_denials,
                mandatory_mediation=mandatory_mediation,
                platform_address_denials=denials,
                mandatory_address_mediation=mandatory_address_mediation)
            try:
                compiled[key] = compile_hostname_policy(source)
            except ProviderDenied as exc:
                raise ValidationError("The network change does not compile.") from exc
        result[subject] = compiled[key]
    return result


def _host_or_address(value):
    """Split one URL or origin into (hostname, None) or (None, address)."""
    if not isinstance(value, str) or not value.strip():
        return None, None
    try:
        hostname = urlsplit(value.strip()).hostname
    except ValueError:
        return None, None
    if not hostname:
        return None, None
    try:
        return None, str(ipaddress.ip_address(hostname))
    except ValueError:
        pass
    try:
        return normalize_hostname(hostname), None
    except HostnamePolicyError:
        return None, None


def _addresses(values):
    found = []
    if not isinstance(values, (list, tuple)):
        return found
    for value in values:
        try:
            found.append(str(ipaddress.ip_address(str(value).strip())))
        except ValueError:
            continue
    return found


def credentialed_reach(organization):
    """The hosts and addresses the platform calls with custody credentials.

    Registered model endpoints, catalog connectors (origin host and pinned
    addresses). Returns
    `(hostnames, addresses)`, each sorted and bounded; a guest admission naming
    one of them is a `credentialed-reach` finding.
    """
    from .connector_endpoints import current_connectors
    from .model_endpoints import current_model_endpoints
    hosts, addresses = set(), set()

    def take(value):
        host, address = _host_or_address(value)
        if host:
            hosts.add(host)
        if address:
            addresses.add(address)

    for endpoint in current_model_endpoints(organization):
        take(endpoint.base_url)
    for connector in current_connectors(organization):
        take(connector.origin)
        addresses.update(_addresses(connector.addresses))
    return (tuple(sorted(hosts))[:MAX_CREDENTIALED],
            tuple(sorted(addresses, key=lambda item: (ipaddress.ip_address(item).version, item)))[:MAX_CREDENTIALED])


def policy_delta(organization, candidate, *, at=None, membership=None):
    """The ADR 0120 delta between the tenant's current policy and `candidate`.

    `candidate` is an unsaved document from `candidate_document`, or None for a
    policy removal. `at` is the evaluation time in seconds (now by default).
    `membership` is the group editor's posted membership override, see
    `compiled_by_subject`. Returns the closed delta result; raises
    ValidationError when the two sides cannot be compiled or compared.
    """
    if not isinstance(organization, Organization):
        raise ValidationError("A tenant is required.")
    if at is None:
        at = int(timezone.now().timestamp())
    current = current_hostname_policy(organization)
    before = compiled_by_subject(current, organization, at, membership=membership)
    after = compiled_by_subject(candidate, organization, at, membership=membership)
    hosts, addresses = credentialed_reach(organization)
    try:
        return compiled_delta(before, after, at=at, credentialed_hosts=hosts,
                              credentialed_addresses=addresses,
                              platform_ranges=tuple(settings.NETWORK_PLATFORM_RANGES))
    except HostnamePolicyError as exc:
        raise ValidationError(COMPARE_FAILED) from exc


def revision_counts(organization, fields, *, at=None):
    """The delta counts to store when `fields` are saved as the next revision.

    For a save no administrator previews: observation enforcement and the
    system writes (a new company's first policy, the operator mode step). The delta
    is the one the editors compute, against the tenant's current policy, and a
    `platform-adjacent` finding refuses the save with the editors' message.
    The caller holds the tenant lock so the comparison is with the policy the
    save replaces.
    """
    result = policy_delta(organization, candidate_document(organization, **fields), at=at)
    if result["refused"]:
        raise ValidationError(refusal_message(result))
    return result["counts"]


def confirm_token(result):
    """The short digest an administrator's confirmation must echo back.

    It covers the findings, so a confirmation for one delta never confirms a
    different one after the policy or the form changed underneath.
    """
    if not isinstance(result, dict) or result.get("schema") != SCHEMA:
        raise ValidationError(COMPARE_FAILED)
    return hashlib.sha256(canonical(result["findings"]).encode("ascii")).hexdigest()[:CONFIRM_CHARS]


def confirmed(token, result):
    """True when `token` is the confirmation for `result`."""
    if not isinstance(token, str) or len(token) != CONFIRM_CHARS:
        return False
    return hmac.compare_digest(token, confirm_token(result))


def refusal_message(result):
    """The message refusing a delta with a `platform-adjacent` finding, naming the range."""
    ranges = sorted({item["value"] for item in result.get("findings", ())
                     if item.get("class") == "platform-adjacent"})
    if ranges:
        return (f"{', '.join(ranges[:4])} overlaps addresses the platform itself uses, so it can't be "
                "allowed. Use a narrower range.")
    return "One of these address ranges overlaps addresses the platform itself uses, so it can't be allowed. Use a narrower range."


PLAIN_CLASSES = {
    "mode-widened": "the default rule allows more",
    "new-hostname": "{n} new site{s} allowed",
    "new-address": "{n} new IP range{s} allowed",
    "private-reach": "{n} private address range{s} reachable",
    "platform-adjacent": "{n} range{s} refused because the platform uses {it}",
    "credentialed-reach": "{n} service{s} the platform signs in to {is_are} now reachable",
    "restriction": "{n} rule{s} removed",
}


def plain_summary(counts):
    """The stored delta counts in words for a saved-policy notice; counts_summary stays the short form."""
    parts = []
    for cls, text in PLAIN_CLASSES.items():
        n = counts.get(cls, 0) if type(counts) is dict else 0
        if type(n) is int and n > 0:
            parts.append(text.format(n=n, s="" if n == 1 else "s", it="it" if n == 1 else "them",
                                     is_are="is" if n == 1 else "are"))
    return "; ".join(parts) if parts else "no change in what computers can reach"


def counts_summary(counts):
    """The bounded summary line for stored delta counts."""
    if type(counts) is not dict:
        counts = {}
    full = {cls: counts.get(cls, 0) if type(counts.get(cls, 0)) is int else 0 for cls in FINDING_CLASSES}
    return summary_text({"schema": SCHEMA, "findings": [], "counts": full,
                         "refused": full["platform-adjacent"] > 0, "truncated": False})
