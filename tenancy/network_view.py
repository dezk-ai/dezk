"""Role-scoped saved network policy for the React editor."""
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone
from .models import EgressAccessRequest, Membership, Team
from .address_policy import editable_ipv4_tcp_rules
from .people import display_name

# ADR 0120 egress access requests shown to the approver: the pending list is
# bounded, and the per-request revision delta (two compiles each) is computed
# for the newest few only; the rest carry `delta: null` until they are reached.
EGRESS_LIST_LIMIT = 100
EGRESS_DELTA_LIMIT = 20


def network_snapshot(context):
    if 'network' not in context['company_tabs']:
        return None
    from .bootstrap_view import extended
    member, policy = context['selected'], context['hostname_policy']
    can_edit = member.has_any_role((Membership.Role.SECURITY_ADMIN, Membership.Role.NETWORK_ADMIN))
    if not can_edit:
        policy = None
    # docs/editions.md: an extension adds the entries of its own network client setup (the part 'network' of
    # tenancy.bootstrap_view.extended); the open page has the saved policy only.
    return extended('network', dict(
                can_edit_policy=can_edit, action=reverse('hostname-policy-update'),
                preview=reverse('network-policy-preview'),
                revision=policy.revision if policy else None,
                saved_at=timezone.localtime(policy.created_at).isoformat() if policy else '',
                mode=policy.mode if policy else 'none',
                served_mode=context['egress_served_mode'],
                # ADR 0026 amendment 2026-10-13: every mode this deployment serves; [] means any.
                served_modes=context.get('egress_served_modes', []),
                company_defaults=list(policy.company_defaults) if policy else [],
                company_restrictions=list(policy.company_restrictions) if policy else [],
                company_locks=list(policy.company_locks) if policy else [],
                team_grants=dict(policy.team_grants) if policy else {},
                company_address_grants=editable_ipv4_tcp_rules(
                    policy.company_address_grants) if policy else [],
                company_address_restrictions=editable_ipv4_tcp_rules(
                    policy.company_address_restrictions) if policy else [],
                company_address_locks=editable_ipv4_tcp_rules(
                    policy.company_address_locks) if policy else [],
                team_address_grants={team: editable_ipv4_tcp_rules(rules)
                                     for team, rules in policy.team_address_grants.items()
                                     if editable_ipv4_tcp_rules(rules)} if policy else {},
                teams=[dict(id=str(team.pk), name=team.name) for team in Team.objects.filter(
                    organization_id=member.organization_id, active=True).order_by('name')],
                retired_teams=retired_policy_teams(policy) if policy else [],
                groups=context['policy_team_rows'] if can_edit else [],
                observe_action=reverse('network-observation-start') if can_edit else '',
                observation=observation_snapshot(member.organization) if can_edit else None,
                egress_action=reverse('egress-request-decide') if can_edit else '',
                egress_requests=egress_request_rows(member.organization, policy) if can_edit else []), context)


_display = display_name


def retired_policy_teams(document):
    """Removed groups the saved policy still grants to; those grants apply to no one."""
    referenced = set(document.team_grants) | set(document.team_address_grants)
    return sorted(str(pk) for pk in Team.objects.filter(
        organization_id=document.organization_id, active=False, pk__in=referenced).values_list('pk', flat=True))


def egress_request_rows(organization, document, now=None):
    """The tenant's pending egress access requests for the approver (ADR 0120).

    Each row carries what the decision needs: the requester, the groups that
    may receive the grant, the exact grant entry, the company ceiling refusal
    if any, whether the policy changed since the request, and the revision
    delta the approval would produce. The reason is untrusted bot text and is
    carried as plain text only.
    """
    from .connector_endpoints import active_team_ids
    from .egress_requests import ceiling_refusal, grant_delta, grant_preview
    now = timezone.now() if now is None else now
    teams = {str(team.pk): team.name for team in Team.objects.filter(organization=organization, active=True)}
    pending = EgressAccessRequest.objects.filter(
        organization=organization, state=EgressAccessRequest.State.PENDING, expires_at__gt=now,
    ).select_related('subject__user').order_by('-created_at', 'id')[:EGRESS_LIST_LIMIT]
    rows = []
    for index, row in enumerate(pending):
        active = set(active_team_ids(row.subject, now))
        candidates = sorted((item for item in row.candidate_teams if item in active and item in teams),
                            key=lambda item: (teams[item], item))
        team = str(row.team_id) if row.team_id and str(row.team_id) in candidates else None
        if team is None and len(candidates) == 1:
            team = candidates[0]
        preview_team = team or (candidates[0] if candidates else None)
        refusal = ceiling_refusal(row, document)
        delta = None
        if index < EGRESS_DELTA_LIMIT and preview_team is not None and refusal is None:
            try:
                delta = grant_delta(organization, document, row, preview_team)
            except ValidationError:
                delta = None
        rows.append(dict(
            id=str(row.pk),
            subject=dict(id=str(row.subject_id), name=_display(row.subject.user)),
            team=team,
            candidate_teams=[dict(id=item, name=teams[item]) for item in candidates],
            kind=str(row.kind), destination=row.destination, rule=dict(row.rule), reason=str(row.reason),
            created_at=timezone.localtime(row.created_at).isoformat(),
            expires_at=timezone.localtime(row.expires_at).isoformat(),
            policy_revision=row.policy_revision,
            stale=document is None or row.policy_revision != document.revision,
            ceiling_refusal=refusal,
            grant_preview=grant_preview(row, preview_team) if preview_team else None,
            delta_team=preview_team,
            delta=delta))
    return rows


def observation_snapshot(organization):
    """ADR 0120 observe mode: the tenant's one observed candidate, or None."""
    from .network_observation import current_observation
    row = current_observation(organization)
    if row is None:
        return None
    return dict(state=row.state,
                started_at=timezone.localtime(row.started_at).isoformat(),
                expires_at=timezone.localtime(row.expires_at).isoformat(),
                base_revision=row.base_revision,
                # The compiled candidate the host receives carries this as its policy_revision.
                observed_revision=row.base_revision + 1,
                delta_counts=dict(row.delta_counts),
                candidate_digest=row.candidate_digest,
                observe_url=reverse('network-observation-start'),
                enforce_url=reverse('network-observation-enforce'),
                withdraw_url=reverse('network-observation-withdraw'),
                report_url=reverse('network-observation-report'))
