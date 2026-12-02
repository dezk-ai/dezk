"""Tenant hostname policy authoring for the control-plane editor."""
import json
from datetime import UTC, datetime
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction

from workspaces.hostname_policy import HostnamePolicyError, _validate_wildcard, normalize_hostname
from workspaces.public_suffixes import public_suffixes

from .models import (
    HostnamePolicyDocument,
    Membership,
    Organization,
    Team,
)
from .teams import memberships_in_force


MAX_HOSTNAMES = 512
MAX_TEAM_GRANTS = 128


def _hostnames(value, label, *, canonical=True):
    if not isinstance(value, list) or len(value) > MAX_HOSTNAMES:
        raise ValidationError(f"{label} must be a bounded hostname list.")
    try:
        names = [normalize_hostname(item) for item in value]
    except HostnamePolicyError as exc:
        raise ValidationError(f"{label} contains an invalid hostname.") from exc
    # A wildcard (*.example.com) covers every name below a registrable name,
    # never the name itself, and never a public suffix (*.com, *.co.uk): the
    # same check the generation compiler applies, made here so an operator
    # sees the refusal on the page rather than at a guest's boot.
    for name in names:
        try:
            _validate_wildcard(name, public_suffixes())
        except HostnamePolicyError as exc:
            raise ValidationError(f"{label}: a wildcard must sit below a registrable name, not a public suffix.") from exc
    normalized = sorted(set(names))
    if canonical and names != normalized:
        raise ValidationError(f"{label} must be sorted and contain no duplicates.")
    return normalized


def _team_grants(organization, value, *, canonical=True):
    if not isinstance(value, dict) or len(value) > MAX_TEAM_GRANTS:
        raise ValidationError("Team grants must be a bounded object.")
    normalized = {}
    for key, hostnames in value.items():
        try:
            team = str(UUID(key))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValidationError("Team grants contain an invalid team identifier.") from exc
        normalized[team] = _hostnames(
            hostnames, "Team grants", canonical=canonical)
    if canonical and (list(value) != sorted(normalized) or set(value) != set(normalized)):
        raise ValidationError("Team grants must use canonical sorted team identifiers.")
    existing = set(Team.objects.filter(
        organization=organization, active=True, pk__in=normalized).values_list("pk", flat=True))
    if {str(item) for item in existing} != set(normalized):
        raise ValidationError("Team grants name an unavailable team.")
    return {key: normalized[key] for key in sorted(normalized)}


def parse_hostname_lines(value):
    if not isinstance(value, str) or len(value.encode("utf-8")) > 64 * 1024:
        raise ValidationError("Hostname input is too large.")
    return sorted(set(line.strip() for line in value.splitlines() if line.strip()))


def parse_team_grants(value):
    if not isinstance(value, str) or len(value.encode("utf-8")) > 128 * 1024:
        raise ValidationError("Team grant input is too large.")
    try:
        parsed = json.loads(value or "{}")
    except json.JSONDecodeError as exc:
        raise ValidationError("Team grants must be valid JSON.") from exc
    return parsed


def current_hostname_policy(organization):
    if not isinstance(organization, Organization):
        raise ValidationError("A tenant is required.")
    return organization.hostname_policy_documents.order_by("-revision").first()


def served_modes():
    """The hostname egress modes this deployment serves, or None for any.
    A node-authority launcher serves every mode, each company in its own
    (ADR 0026 amendment, 2026-10-13); an older launcher serves one."""
    if settings.HOSTNAME_EGRESS_SERVED_MODES:
        return frozenset(settings.HOSTNAME_EGRESS_SERVED_MODES)
    if settings.HOSTNAME_EGRESS_SERVED_MODE:
        return frozenset({settings.HOSTNAME_EGRESS_SERVED_MODE})
    return None


def require_saved_policy_mode(organization, mode):
    """The launch mode must be the tenant's saved policy mode, or there must be
    no saved policy yet. A launch in another mode is refused here, before any
    guest exists: the policy source refuses every generation whose mode is not
    the document's, so each boot would fail after the running demo was already
    replaced (2026-09-17, allow-all over a saved defaults-plus-team). Changing
    the mode is the network administrator's action on the page, not the
    launcher's. Returns the saved document, or None when there is none."""
    from workspaces.firecracker import ProviderDenied
    from workspaces.hostname_egress_runtime import launch_mode
    mode = launch_mode(mode)
    document = current_hostname_policy(organization)
    if document is not None and document.mode != mode:
        raise ProviderDenied(
            f"Saved hostname policy mode {document.mode} (revision {document.revision}) conflicts with "
            f"launch mode {mode}; launch with the saved mode or change the policy on the page first.")
    return document


def generation_policy_source(document, subject, *, evaluated_at, expires_at,
                             platform_revision, platform_denials=(),
                             mandatory_mediation=(), platform_address_denials=(),
                             mandatory_address_mediation=()):
    """Export one current control-plane document into the closed ADR 0026 source."""
    if (not isinstance(document, HostnamePolicyDocument)
            or not isinstance(subject, Membership)
            or subject.organization_id != document.organization_id
            or subject.status != Membership.Status.ACTIVE
            or type(evaluated_at) is not int or type(expires_at) is not int
            or type(platform_revision) is not int
            or not 0 <= evaluated_at < expires_at
            or platform_revision < 1):
        raise ValidationError("Hostname policy generation input is invalid.")
    at = datetime.fromtimestamp(evaluated_at, tz=UTC)
    applicable = set()
    if document.team_grants or document.team_address_grants:
        applicable = {str(value) for value in memberships_in_force(
            at, subject=subject, team__organization_id=document.organization_id,
        ).values_list("team_id", flat=True)}
    return policy_source_for_teams(
        document, applicable, evaluated_at=evaluated_at, expires_at=expires_at,
        platform_revision=platform_revision, platform_denials=platform_denials,
        mandatory_mediation=mandatory_mediation,
        platform_address_denials=platform_address_denials,
        mandatory_address_mediation=mandatory_address_mediation)


def policy_source_for_teams(document, applicable, *, evaluated_at, expires_at,
                            platform_revision, platform_denials=(),
                            mandatory_mediation=(), platform_address_denials=(),
                            mandatory_address_mediation=()):
    """The ADR 0026 source for one document and one set of applicable team ids.

    `generation_policy_source` derives the set from a subject's memberships; the
    revision delta (ADR 0120) passes each distinct set once so compilation runs
    per group set rather than per subject. The document may be unsaved.
    """
    if (not isinstance(document, HostnamePolicyDocument)
            or not isinstance(applicable, (set, frozenset))
            or any(not isinstance(team, str) for team in applicable)
            or type(evaluated_at) is not int or type(expires_at) is not int
            or type(platform_revision) is not int
            or not 0 <= evaluated_at < expires_at
            or platform_revision < 1):
        raise ValidationError("Hostname policy generation input is invalid.")
    rule = lambda hostname: {  # noqa: E731
        "hostname": hostname,
        "protocol": "https",
        "ports": [443],
        "starts_at": None,
        "expires_at": None,
    }
    address_rule = lambda item: {  # noqa: E731
        **item, "starts_at": None, "expires_at": None,
    }
    return {
        "schema": 1,
        "mode": document.mode,
        "policy_revision": document.revision,
        "platform_revision": platform_revision,
        "evaluated_at": evaluated_at,
        "expires_at": expires_at,
        "company_defaults": [rule(name) for name in document.company_defaults],
        "company_restrictions": [rule(name) for name in document.company_restrictions],
        "company_locks": [rule(name) for name in document.company_locks],
        "teams": [{
            "team": team,
            "grants": [rule(name) for name in hostnames],
            "restrictions": [],
        } for team, hostnames in document.team_grants.items() if team in applicable],
        "platform_denials": list(platform_denials),
        "mandatory_mediation": list(mandatory_mediation),
        "company_address_grants": [address_rule(item) for item in document.company_address_grants],
        "company_address_restrictions": [address_rule(item) for item in document.company_address_restrictions],
        "company_address_locks": [address_rule(item) for item in document.company_address_locks],
        "team_address_grants": {
            team: [address_rule(item) for item in rules]
            for team, rules in document.team_address_grants.items() if team in applicable
        },
        "platform_address_denials": list(platform_address_denials),
        "mandatory_address_mediation": list(mandatory_address_mediation),
    }


@transaction.atomic
def create_hostname_policy(actor, *, mode, company_defaults,
                           company_restrictions, company_locks, team_grants,
                           company_address_grants=None,
                           company_address_restrictions=None,
                           company_address_locks=None,
                           team_address_grants=None, delta_counts=None):
    """Save one new immutable revision for the actor's tenant.

    `delta_counts` are the ADR 0120 revision delta counts the caller computed
    for this candidate (`tenancy.network_delta.policy_delta`); they are stored
    on the revision. A count of
    `platform-adjacent` findings above zero refuses the save here, so every
    caller is bounded by the same application guard (ADR 0089).
    """
    if (not isinstance(actor, Membership) or actor.status != Membership.Status.ACTIVE
            or not actor.has_any_role({
                Membership.Role.NETWORK_ADMIN,
                Membership.Role.SECURITY_ADMIN,
            })):
        raise ValidationError("Hostname policy authoring is unavailable.")
    organization = Organization.objects.select_for_update().get(pk=actor.organization_id)
    if mode not in HostnamePolicyDocument.Mode.values:
        raise ValidationError("Unknown hostname egress mode.")
    # ADR 0157 item 2: while a restricting revision of the company controls is in force, egress stays
    # deny-by-default.
    from .company_control_guards import DENY_BY_DEFAULT_MODES, restricting
    from .company_controls import row_controls
    legacy = restricting(organization.pk)
    legacy_lock = legacy is not None and legacy.controls is None
    if mode not in DENY_BY_DEFAULT_MODES and legacy_lock:
        from .edition_text import text
        raise ValidationError(text('network.restricted_default'))
    # ADR 0157 item 3: no grant reaches a known public package index while the profile restricts.
    from .company_control_guards import package_index_hosts
    found = package_index_hosts(company_defaults, team_grants) if not row_controls(legacy)['package_installation'] else []
    if found:
        raise ValidationError("Company security settings: package installation is off; remove "
                              + ", ".join(found[:5]) + ".")
    served = served_modes()
    if served is not None and mode not in served:
        # A single-mode runtime compiles a policy only in the mode it was launched
        # with (ADR 0026); a document in another mode stops every generation of
        # the tenant booting. Refused here, on the page, instead.
        raise ValidationError(
            "This default rule isn't available for your company, and saving it would stop every agent from "
            "starting. Change the allow and deny rules instead, or ask whoever runs Dezk for your company.")
    counts = _delta_counts(delta_counts)
    if counts.get("platform-adjacent", 0) > 0:
        raise ValidationError(
            "One of these address ranges overlaps addresses the platform itself uses, so it can't be "
            "allowed. Use a narrower range.")
    current = current_hostname_policy(organization)
    from .address_policy import _address_rules, _team_address_grants
    document = HostnamePolicyDocument(
        organization=organization,
        revision=1 if current is None else current.revision + 1,
        mode=mode,
        company_defaults=_hostnames(
            company_defaults, "Company defaults", canonical=False),
        company_restrictions=_hostnames(
            company_restrictions, "Company restrictions", canonical=False),
        company_locks=_hostnames(
            company_locks, "Company locks", canonical=False),
        team_grants=_team_grants(organization, team_grants, canonical=False),
        company_address_grants=_address_rules(
            company_address_grants or [], "Company address grants", canonical=False),
        company_address_restrictions=_address_rules(
            company_address_restrictions or [], "Company address restrictions", canonical=False),
        company_address_locks=_address_rules(
            company_address_locks or [], "Company address locks", canonical=False),
        team_address_grants=_team_address_grants(
            organization, team_address_grants or {}, canonical=False),
        created_by=actor,
        delta_counts=counts,
    )
    document.save()
    return document


MAX_DELTA_COUNT = 9999


def _delta_counts(value):
    """The stored delta counts: a map from finding class to a bounded count."""
    from workspaces.hostname_policy import FINDING_CLASSES
    if value is None:
        return {}
    if type(value) is not dict or set(value) - set(FINDING_CLASSES):
        raise ValidationError("Delta counts name an unknown finding class.")
    for count in value.values():
        if type(count) is not int or not 0 <= count <= MAX_DELTA_COUNT:
            raise ValidationError("Delta counts must be bounded non-negative integers.")
    return {cls: value[cls] for cls in FINDING_CLASSES if cls in value}
