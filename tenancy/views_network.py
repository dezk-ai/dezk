"""Company network policy, hostname rules, and observation views."""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from .models import Organization
from .hostname_policy import create_hostname_policy, current_hostname_policy, parse_hostname_lines, parse_team_grants
from .address_policy import merge_ipv4_tcp_rules, merge_team_ipv4_tcp_grants, parse_ipv4_tcp_rules, parse_team_ipv4_tcp_grants
from .capability_contract import Capability as C
from .view_session import _policy_team_rows, _served_mode_context, selected


def _parse_network_post(member, post):
    """The company editor's posted fields as `create_hostname_policy` keyword arguments.

    Address fields are posted all together or not at all; when absent, the
    saved address rules are carried forward unchanged. Raises ValidationError.
    """
    current = current_hostname_policy(member.organization)
    address_field_names = (
        "company_address_grants", "company_address_restrictions",
        "company_address_locks", "team_address_grants")
    address_field_count = sum(name in post for name in address_field_names)
    if address_field_count not in (0, len(address_field_names)):
        raise ValidationError("Address policy input is incomplete.")
    address_fields_posted = address_field_count == len(address_field_names)
    if address_fields_posted:
        address_grants = parse_ipv4_tcp_rules(
            post["company_address_grants"], "Company address grants")
        address_restrictions = parse_ipv4_tcp_rules(
            post["company_address_restrictions"], "Company address restrictions")
        address_locks = parse_ipv4_tcp_rules(
            post["company_address_locks"], "Company address locks")
        team_address_grants = parse_team_ipv4_tcp_grants(
            member.organization, post["team_address_grants"])
    else:
        address_grants = current.company_address_grants if current else []
        address_restrictions = current.company_address_restrictions if current else []
        address_locks = current.company_address_locks if current else []
        team_address_grants = current.team_address_grants if current else {}
    return dict(
        mode=post.get("mode", ""),
        company_defaults=parse_hostname_lines(post.get("company_defaults", "")),
        company_restrictions=parse_hostname_lines(post.get("company_restrictions", "")),
        company_locks=parse_hostname_lines(post.get("company_locks", "")),
        team_grants=parse_team_grants(post.get("team_grants", "{}")),
        company_address_grants=(merge_ipv4_tcp_rules(
            current.company_address_grants if current else [], address_grants,
            "Company address grants") if address_fields_posted else address_grants),
        company_address_restrictions=(merge_ipv4_tcp_rules(
            current.company_address_restrictions if current else [], address_restrictions,
            "Company address restrictions") if address_fields_posted else address_restrictions),
        company_address_locks=(merge_ipv4_tcp_rules(
            current.company_address_locks if current else [], address_locks,
            "Company address locks") if address_fields_posted else address_locks),
        team_address_grants=(merge_team_ipv4_tcp_grants(
            member.organization, current.team_address_grants if current else {},
            team_address_grants) if address_fields_posted else team_address_grants),
    )


def _check_base_revision(organization, post):
    """Refuse a company policy preview or save whose form started from an older revision."""
    if 'base_revision' not in post:
        return
    current = current_hostname_policy(organization)
    expected = '' if current is None else str(current.revision)
    if post.get('base_revision', '') != expected:
        raise ValidationError(
            'The network policy changed since you opened this form. '
            'Reload or discard changes to start from the latest revision.')


def _network_preview(member, post):
    """The ADR 0120 delta for a posted company or group network form.

    A post carrying `hostnames` is the group editor's form; any other post is
    the company editor's. Returns `(delta, membership)`.
    """
    from .group_views import network_candidate
    from .network_delta import candidate_document, policy_delta
    if 'hostnames' in post:
        candidate, membership = network_candidate(member, post)
        if candidate is None:
            from workspaces.hostname_policy import delta as compiled_delta
            return compiled_delta({}, {}, at=0), None
        return policy_delta(member.organization, candidate, membership=membership), membership
    candidate = candidate_document(member.organization, **_parse_network_post(member, post))
    return policy_delta(member.organization, candidate), None


@never_cache
@require_POST
@login_required
def network_policy_delta(request):
    """The delta a save of the posted form would produce, with its confirmation token.

    The editors post the form here before the save; the save path recomputes
    the delta and requires the token back. An application guard (ADR 0120).
    """
    member = selected(request)
    if member is None or not member.has_capability(C.NETWORK):
        raise Http404
    from .network_delta import confirm_token
    try:
        _check_base_revision(member.organization, request.POST)
        result, _ = _network_preview(member, request.POST)
    except ValidationError as exc:
        return JsonResponse({'error': '; '.join(exc.messages)}, status=400)
    return JsonResponse({'delta': result, 'confirm': confirm_token(result)})


@never_cache
@require_POST
@login_required
def hostname_policy_update(request):
    member = selected(request)
    if member is None or not member.has_capability(C.NETWORK):
        raise Http404
    from .network_delta import CONFIRM_NOTICE, candidate_document, confirmed, plain_summary, policy_delta, refusal_message
    try:
        with transaction.atomic():
            # The tenant lock `create_hostname_policy` takes, taken first so the
            # delta is compared with the policy the save will replace.
            organization = Organization.objects.select_for_update().get(pk=member.organization_id)
            _check_base_revision(organization, request.POST)
            fields = _parse_network_post(member, request.POST)
            result = policy_delta(organization, candidate_document(organization, **fields))
            if result['refused']:
                raise ValidationError(refusal_message(result))
            if not confirmed(request.POST.get('confirm', ''), result):
                raise ValidationError(CONFIRM_NOTICE)
            document = create_hostname_policy(member, **fields, delta_counts=result['counts'])
        request.session["network_notice"] = (
            f"Network rules saved: {plain_summary(document.delta_counts)}. Computers follow them within a few minutes.")
    except ValidationError as exc:
        request.session["network_notice"] = "; ".join(exc.messages)
    return redirect("home")


def _network_observation_action(request, action):
    """ADR 0120 observe mode: start, enforce, or withdraw the tenant's one
    observed candidate; the enforced policy is untouched until enforce."""
    from .network_observation import (
        candidate_from_post, current_observation, enforce_observation,
        start_observation, withdraw_observation,
    )
    member = selected(request)
    if member is None or not member.has_capability(C.NETWORK):
        raise Http404
    try:
        if action == 'start':
            current = current_hostname_policy(member.organization)
            row = start_observation(member, **candidate_from_post(member.organization, request.POST, current))
            request.session["network_notice"] = (
                f"Trial rules are running beside your current rules until "
                f"{timezone.localdate(row.expires_at).isoformat()}. Nothing is blocked by the trial; "
                "apply or cancel it below.")
        else:
            row = current_observation(member.organization)
            if row is None:
                raise ValidationError("No trial is running.")
            if action == 'enforce':
                row = enforce_observation(member, row)
                request.session["network_notice"] = (
                    "The trial rules are now your network rules. Computers follow them within a few minutes.")
            else:
                withdraw_observation(member, row)
                request.session["network_notice"] = "The trial was canceled. Your current rules are unchanged."
    except ValidationError as exc:
        request.session["network_notice"] = "; ".join(exc.messages)
    return redirect("home")


@never_cache
@require_POST
@login_required
def network_observation_start(request):
    return _network_observation_action(request, 'start')


@never_cache
@require_POST
@login_required
def network_observation_enforce(request):
    return _network_observation_action(request, 'enforce')


@never_cache
@require_POST
@login_required
def network_observation_withdraw(request):
    return _network_observation_action(request, 'withdraw')


@never_cache
@require_GET
@login_required
def network_observation_report(request):
    """ADR 0120 observe mode: the node's bounded report of admitted flows the
    observed candidate would deny. `rows` is empty with `unavailable` when
    the deployment names no observation service or it did not answer."""
    from .network_observation import current_observation, fetch_report
    member = selected(request)
    if member is None or not member.has_capability(C.NETWORK):
        raise Http404
    row = current_observation(member.organization)
    if row is None:
        return JsonResponse({'error': 'No candidate is being observed.'}, status=404)
    report = fetch_report(row)
    return JsonResponse({'candidate_digest': row.candidate_digest, 'observed_revision': row.base_revision + 1,
                         'since': timezone.localtime(row.started_at).isoformat(), **report})


def network_panel_snapshot(member):
    """The Network panel's snapshot for `member`, as the home page embeds it."""
    from .network_view import network_snapshot
    return network_snapshot({
        'company_tabs': ['network'], 'selected': member,
        'hostname_policy': current_hostname_policy(member.organization),
        **_served_mode_context(),
        'policy_team_rows': _policy_team_rows(member)})
