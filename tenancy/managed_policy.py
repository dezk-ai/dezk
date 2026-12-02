"""Trusted Django adapter for the ADR 0012 policy resolver."""
from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from publication.models import TenantAuthority
from workspaces.firecracker import ProviderDenied
from workspaces.managed_policy_compiler import Dimension
from workspaces.managed_policy_rules import (
    MAX_RULES,
    Membership as ResolvedMembership,
    PolicyException,
    PolicyRule,
    RuleBundle,
    resolve,
)

from .models import (
    ManagedPolicyException,
    ManagedPolicyRule,
    Membership,
    PolicyProfile,
    PolicyTeamMembership,
)


def _dimension(value):
    if not isinstance(value, dict) or set(value) != {"name", "type", "value"}:
        raise ProviderDenied("Invalid Django policy dimension.")
    return Dimension(value["name"], value["type"], value["value"])


def _dimensions(value):
    if not isinstance(value, list) or not value or len(value) > 1024:
        raise ProviderDenied("Invalid Django policy dimension catalog.")
    result = tuple(_dimension(item) for item in value)
    if [item.name for item in result] != sorted({item.name for item in result}):
        raise ProviderDenied("Django policy dimensions must be unique and ordered.")
    return result


def with_extension_dimensions(dimensions):
    """The policy dimensions with the ones that an extension adds when it reads a profile (its node publication
    inputs). The open edition gives the stored dimensions unchanged."""
    from publication.node_authority import extension_inputs
    sources = extension_inputs()
    return dimensions if sources is None else sources.policy_dimensions(dimensions)


def _milliseconds(value):
    if value is None:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ProviderDenied("Django policy time must be timezone-aware.")
    return int(value.timestamp() * 1000)


def _uuid_tuple(value, label):
    if not isinstance(value, list) or value != sorted(set(value)):
        raise ProviderDenied(f"Django policy {label} must be unique and ordered.")
    try:
        result = tuple(str(UUID(item)) for item in value)
    except (TypeError, ValueError, AttributeError) as exc:
        raise ProviderDenied(f"Django policy {label} are invalid.") from exc
    if list(result) != value:
        raise ProviderDenied(f"Django policy {label} are not canonical UUIDs.")
    return result


def _bounded(queryset, label):
    rows = list(queryset[:MAX_RULES + 1])
    if len(rows) > MAX_RULES:
        raise ProviderDenied(f"Django policy {label} exceed their bound.")
    return rows


def _principal(subject):
    if type(subject) is not Membership:
        raise ProviderDenied("Trusted Django membership required.")
    principal = Membership.objects.select_related("organization").filter(
        pk=subject.pk,
        organization_id=subject.organization_id,
        status=Membership.Status.ACTIVE,
    ).first()
    if principal is None:
        raise ProviderDenied("Active Django membership required.")
    return principal


@transaction.atomic
def build_rule_bundle(subject, evaluation_time=None):
    """Build one closed bundle from a trusted tenant-scoped Membership principal."""
    principal = _principal(subject)
    evaluation_time = evaluation_time or timezone.now()
    if not isinstance(evaluation_time, datetime) or evaluation_time.tzinfo is None:
        raise ProviderDenied("Policy evaluation time must be timezone-aware.")
    authority = TenantAuthority.objects.select_for_update().filter(
        organization_id=principal.organization_id
    ).first()
    profile = PolicyProfile.objects.filter(
        organization_id=principal.organization_id
    ).order_by("-revision").first()
    if profile is None or authority is None or profile.revision > authority.current_revision:
        raise ProviderDenied("Complete Django policy authority is unavailable.")
    active = Q(expires_at__isnull=True) | Q(expires_at__gt=evaluation_time)
    memberships = _bounded(
        PolicyTeamMembership.objects.select_related("team", "subject").filter(
            active,
            subject_id=principal.pk,
            subject__organization_id=principal.organization_id,
            team__organization_id=principal.organization_id,
            team__active=True,
        ).order_by("team_id", "revision"),
        "memberships",
    )
    team_ids = [row.team_id for row in memberships]
    from .browser_automation import _with_operations
    # An extension may add the grants of its own group settings (``policy.grants``) and rewrite a stored rule that
    # one of its settings supersedes (``policy.rule``); the open edition has neither. A tree with extensions that
    # lacks one of these hooks refuses (N17-TB-6); it never resolves the wider stored rule.
    from workspaces.extensions import required_around, required_contribution
    extension_rules = tuple(required_contribution('policy.grants', principal=principal,
                                                  teams=[row.team for row in memberships],
                                                  authority_revision=authority.current_revision,
                                                  evaluation_time=evaluation_time))
    rule_features = required_contribution('policy.features', profile=profile)
    managed_rule_dimension = required_around('policy.rule', lambda rule, features: rule.dimension)
    # The one rule of each group setting row (tenancy.computer_features).
    from .computer_features import synthetic_grants as group_grants, without_ssh
    group_rules = group_grants(principal, [row.team for row in memberships], authority.current_revision)
    # ADR 0157 item 7: when the company controls turn off the switched features, none is granted; the envelope
    # loses their operations, so no team setting or rule adds one.
    from .company_control_guards import without_device_operations
    from .company_controls import settings_for
    envelope, defaults, ceiling = (with_extension_dimensions(value) for value in (
        profile.platform_envelope, profile.company_defaults, profile.team_delegation_ceiling))
    restricted = not settings_for(principal.organization_id)['member_devices']

    def rule_dimension(dimension):
        return without_device_operations([dimension])[0] if restricted else dimension
    if restricted:
        extension_rules, group_rules = (), ()
        envelope, defaults, ceiling = (without_device_operations(value) for value in (envelope, defaults, ceiling))
    else:
        # Owner, 2026-11-09: with the company's inbound-apps switch on, every member may run
        # private apps; a group's sharing setting decides only who else may open them (tenancy.inbound_apps).
        # The switch puts the capability in the envelope and the ceiling, so a company lock cannot exclude
        # it, and a group restriction still removes it. The stored profile, which says whether the switch
        # is on, does not change.
        from .computer_features import APPS_CAPABILITY, apps_enabled
        if apps_enabled(profile):
            defaults = _with_operations(defaults, lambda ops: ops | {APPS_CAPABILITY})
    rules = _bounded(
        ManagedPolicyRule.objects.select_related("actor").filter(
            active,
            organization_id=principal.organization_id,
        ).filter(
            Q(tier=ManagedPolicyRule.Tier.COMPANY_LOCK)
            | Q(tier=ManagedPolicyRule.Tier.USER, owner=principal.pk)
            | Q(tier=ManagedPolicyRule.Tier.TEAM, owner__in=team_ids)
        ).order_by("id"),
        "rules",
    )
    if len(rules) + len(extension_rules) + len(group_rules) > MAX_RULES:
        raise ProviderDenied("Django policy rules exceed their bound.")
    exceptions = _bounded(
        ManagedPolicyException.objects.select_related("actor", "subject").filter(
            active,
            organization_id=principal.organization_id,
            subject_id=principal.pk,
        ).order_by("id"),
        "exceptions",
    )
    for row in rules:
        if (row.actor.organization_id != principal.organization_id
                or row.revision > authority.current_revision):
            raise ProviderDenied("Django policy rule actor scope mismatch.")
    for row in exceptions:
        if (row.actor.organization_id != principal.organization_id
                or row.subject.organization_id != principal.organization_id
                or row.revision > authority.current_revision):
            raise ProviderDenied("Django policy exception scope mismatch.")
    if any(row.revision > authority.current_revision
           or row.team.revision > authority.current_revision for row in memberships):
        raise ProviderDenied("Django policy membership is ahead of authority.")
    now_ms = _milliseconds(evaluation_time)
    return RuleBundle(
        str(principal.organization_id),
        str(principal.organization.authority_epoch),
        str(principal.pk),
        authority.current_revision,
        now_ms,
        _dimensions(envelope),
        _dimensions(defaults),
        _dimensions(ceiling),
        tuple(ResolvedMembership(str(row.team_id), row.revision,
                                 _milliseconds(row.expires_at),
                                 _milliseconds(row.starts_at))
              for row in memberships),
        tuple(PolicyRule(
            str(row.id), str(row.organization_id),
            _dimension(rule_dimension(without_ssh(managed_rule_dimension(row, rule_features)))),
            row.operation, row.tier, str(row.owner), str(row.actor_id),
            row.actor_authority, _uuid_tuple(row.administered_teams, "team scopes"),
            row.revision,
            _milliseconds(row.starts_at), _milliseconds(row.expires_at),
            row.locked, row.reason,
        ) for row in rules) + extension_rules + group_rules,
        tuple(PolicyException(
            str(row.id), str(row.organization_id), str(row.subject_id),
            _dimension(row.dimension),
            _uuid_tuple(row.displaced_rule_ids, "displaced rule identifiers"),
            str(row.actor_id), row.actor_authority,
            _uuid_tuple(row.administered_teams, "team scopes"), row.revision,
            _milliseconds(row.starts_at), _milliseconds(row.expires_at),
            row.reason,
        ) for row in exceptions),
    )


def resolve_subject_policy(subject, evaluation_time=None):
    """Resolve policy from Django while preserving the caller's trusted principal."""
    return resolve(build_rule_bundle(subject, evaluation_time))
