"""Observe mode for a candidate network restriction (ADR 0120).

A network administrator starts an observation of a candidate restriction. The
enforced policy stays in force; the publisher carries the compiled candidate
beside it so the node host can report which admitted flows the candidate
would deny. A candidate that widens policy, overlaps a platform range, or has
no enforced policy to narrow is refused here, before any row exists. The
observation ends on enforcement, withdrawal, or after fourteen days, and the
bounded report the node served is frozen onto the ended row.

Everything in this module is an application guard, never a boundary.
"""
from datetime import timedelta
from hashlib import sha256

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from workspaces.service_rpc import canonical
from workspaces.errors import ProviderDenied
from workspaces.hostname_policy import widens
from workspaces.network_observation import MAX_REPORT_ROWS, NetworkObservationClient

from .address_policy import _address_rules, _team_address_grants
from .hostname_policy import (
    _hostnames, _team_grants, create_hostname_policy, current_hostname_policy,
)
from .models import HostnamePolicyDocument, Membership, NetworkPolicyObservation, Organization


OBSERVATION_DAYS = 14
# The rows frozen onto an ended observation; the live report serves up to MAX_REPORT_ROWS.
FROZEN_REPORT_ROWS = 200
REPORT_FIELDS = ("subject", "kind", "destination", "reason", "count", "first_seen", "last_seen")
CANDIDATE_FIELDS = NetworkPolicyObservation.CANDIDATE_FIELDS
AUTHORING_ROLES = frozenset({Membership.Role.NETWORK_ADMIN, Membership.Role.SECURITY_ADMIN})


def _actor_checked(actor):
    if (not isinstance(actor, Membership) or actor.status != Membership.Status.ACTIVE
            or not actor.has_any_role(AUTHORING_ROLES)):
        raise ValidationError("Hostname policy authoring is unavailable.")
    return actor


def candidate_document(organization, *, revision=1, mode, company_defaults, company_restrictions,
                       company_locks, team_grants, company_address_grants=None,
                       company_address_restrictions=None, company_address_locks=None,
                       team_address_grants=None):
    """An unsaved, canonical `HostnamePolicyDocument` for the nine policy fields.

    `revision` is the revision the candidate would take if enforced; the
    compiler needs a positive one and the compiled candidate carries it."""
    if mode not in HostnamePolicyDocument.Mode.values:
        raise ValidationError("Unknown hostname egress mode.")
    from .hostname_policy import served_modes
    served = served_modes()
    if served is not None and mode not in served:
        raise ValidationError(
            "This default rule isn't available for your company, so a trial with it could never be applied. "
            "Change the allow and deny rules instead, or ask whoever runs Dezk for your company.")
    return HostnamePolicyDocument(
        organization=organization,
        revision=revision,
        mode=mode,
        company_defaults=_hostnames(company_defaults, "Company defaults", canonical=False),
        company_restrictions=_hostnames(company_restrictions, "Company restrictions", canonical=False),
        company_locks=_hostnames(company_locks, "Company locks", canonical=False),
        team_grants=_team_grants(organization, team_grants, canonical=False),
        company_address_grants=_address_rules(
            company_address_grants or [], "Company address grants", canonical=False),
        company_address_restrictions=_address_rules(
            company_address_restrictions or [], "Company address restrictions", canonical=False),
        company_address_locks=_address_rules(
            company_address_locks or [], "Company address locks", canonical=False),
        team_address_grants=_team_address_grants(
            organization, team_address_grants or {}, canonical=False),
    )


def candidate_fields(document):
    """The nine policy fields of a document, as a candidate value."""
    return {name: getattr(document, name) for name in CANDIDATE_FIELDS}


def candidate_digest(candidate):
    return sha256(canonical(candidate).encode("ascii")).hexdigest()


def observation_delta(organization, candidate, *, at):
    """The ADR 0120 delta from the enforced policy to an unsaved candidate,
    through the editors' `policy_delta` so both surfaces compare alike."""
    from .network_delta import policy_delta
    return policy_delta(organization, candidate, at=at)


def report_client():
    """The node's observation report client, or None when the deployment names none."""
    path = settings.NETWORK_OBSERVATION_SOCKET
    uid = settings.NETWORK_OBSERVATION_UID
    if not path or type(uid) is not int or uid < 0:
        return None
    return NetworkObservationClient(path, uid)


def _checked_rows(rows, limit):
    checked = []
    for row in rows[:limit] if isinstance(rows, list) else ():
        if (type(row) is not dict or set(row) != set(REPORT_FIELDS)
                or any(type(row[key]) is not str for key in ("subject", "kind", "destination", "reason"))
                or any(type(row[key]) is not int for key in ("count", "first_seen", "last_seen"))):
            raise ProviderDenied("Observation report row is invalid.")
        checked.append({key: row[key] for key in REPORT_FIELDS})
    return checked


def fetch_report(observation, *, limit=MAX_REPORT_ROWS):
    """The node's bounded report for an observation: what the candidate would
    have denied since it started. `configured` is False when the deployment
    names no service; `unavailable` is True when the service did not answer."""
    empty = {"rows": [], "overflow": 0, "rows_total": 0}
    client = report_client()
    if client is None:
        return {**empty, "configured": False, "unavailable": True}
    try:
        reply = client.report(str(observation.organization_id),
                              policy_revision=observation.base_revision + 1,
                              since=int(observation.started_at.timestamp()))
        if (type(reply) is not dict or set(reply) != {"rows", "overflow", "rows_total"}
                or type(reply["overflow"]) is not int or type(reply["rows_total"]) is not int):
            raise ProviderDenied("Observation report is invalid.")
        rows = _checked_rows(reply["rows"], limit)
    except ProviderDenied:
        return {**empty, "configured": True, "unavailable": True}
    return {"rows": rows, "overflow": reply["overflow"], "rows_total": reply["rows_total"],
            "configured": True, "unavailable": False}


def frozen_report(observation, *, now):
    """The report copied onto the ended row: at most FROZEN_REPORT_ROWS rows,
    or the unavailability, with the time it was taken."""
    report = fetch_report(observation, limit=FROZEN_REPORT_ROWS)
    return {"schema": 1, "taken_at": now.isoformat(), **report}


@transaction.atomic
def start_observation(actor, *, now=None, **fields):
    """Start observing a candidate restriction; refuses a widening candidate."""
    _actor_checked(actor)
    now = now or timezone.now()
    organization = Organization.objects.select_for_update().get(pk=actor.organization_id)
    expire_observations(organization, now=now)
    current = current_hostname_policy(organization)
    if current is None:
        raise ValidationError("Save a network policy before observing a candidate.")
    if NetworkPolicyObservation.objects.filter(
            organization=organization, state=NetworkPolicyObservation.State.OBSERVING).exists():
        raise ValidationError("A candidate is already being observed; enforce or withdraw it first.")
    document = candidate_document(organization, revision=current.revision + 1, **fields)
    result = observation_delta(organization, document, at=int(now.timestamp()))
    if result["refused"]:
        raise ValidationError("A candidate that overlaps a platform range cannot be observed.")
    if widens(result):
        raise ValidationError("A candidate that widens policy cannot be observed.")
    candidate = candidate_fields(document)
    row = NetworkPolicyObservation(
        organization=organization,
        candidate=candidate,
        candidate_digest=candidate_digest(candidate),
        base_revision=current.revision,
        delta_counts=result["counts"],
        started_by=actor,
        started_at=now,
        expires_at=now + timedelta(days=OBSERVATION_DAYS),
    )
    try:
        row.save()
    except IntegrityError as exc:
        raise ValidationError("A candidate is already being observed; enforce or withdraw it first.") from exc
    return row


def _observing(actor, observation, now):
    _actor_checked(actor)
    if (not isinstance(observation, NetworkPolicyObservation)
            or str(observation.organization_id) != str(actor.organization_id)):
        raise ValidationError("No candidate is being observed.")
    row = NetworkPolicyObservation.objects.select_for_update().get(pk=observation.pk)
    if row.state != NetworkPolicyObservation.State.OBSERVING:
        raise ValidationError("The observation already ended.")
    if now >= row.expires_at:
        _end(row, NetworkPolicyObservation.State.EXPIRED, now=now)
        raise ValidationError("The observation expired.")
    return row


def _end(row, state, *, now, actor=None, revision=None):
    # The report is taken before the row ends: the node serves it for the
    # observed revision while the observation stands, and the frozen copy is
    # what the ended row keeps. An unreachable service freezes that fact.
    row.report = frozen_report(row, now=now)
    row.state = state
    row.ended_at = now
    row.ended_by = actor
    row.enforced_revision = revision
    row.save()
    return row


@transaction.atomic
def enforce_observation(actor, observation, *, now=None):
    """Save the observed candidate as the next policy revision and end the row."""
    from .network_delta import revision_counts
    now = now or timezone.now()
    row = _observing(actor, observation, now)
    # The tenant lock `create_hostname_policy` takes, taken first so the delta
    # is compared with the policy the enforcement replaces.
    organization = Organization.objects.select_for_update().get(pk=row.organization_id)
    current = current_hostname_policy(organization)
    if current is None or current.revision != row.base_revision:
        raise ValidationError(
            "The enforced policy changed since observation started; withdraw and observe again.")
    # Recomputed at enforce time, not copied from the row: subjects and team
    # membership may have changed since the observation started (ADR 0120).
    counts = revision_counts(organization, row.candidate, at=int(now.timestamp()))
    document = create_hostname_policy(actor, **row.candidate, delta_counts=counts)
    return _end(row, NetworkPolicyObservation.State.ENFORCED, now=now, actor=actor, revision=document)


@transaction.atomic
def withdraw_observation(actor, observation, *, now=None):
    now = now or timezone.now()
    row = _observing(actor, observation, now)
    return _end(row, NetworkPolicyObservation.State.WITHDRAWN, now=now, actor=actor)


def expire_observations(organization=None, *, now=None):
    """End every observation past its fourteenth day; returns how many ended."""
    now = now or timezone.now()
    rows = NetworkPolicyObservation.objects.filter(
        state=NetworkPolicyObservation.State.OBSERVING, expires_at__lte=now)
    if organization is not None:
        rows = rows.filter(organization=organization)
    ended = 0
    for row in rows.order_by("started_at"):
        _end(row, NetworkPolicyObservation.State.EXPIRED, now=now)
        ended += 1
    return ended


def current_observation(organization, *, now=None):
    """The tenant's observing candidate, after lazily expiring an old one."""
    if not isinstance(organization, Organization):
        raise ValidationError("A tenant is required.")
    now = now or timezone.now()
    expire_observations(organization, now=now)
    return NetworkPolicyObservation.objects.filter(
        organization=organization, state=NetworkPolicyObservation.State.OBSERVING).first()


def candidate_from_post(organization, post, current):
    """The candidate fields the network form posts, parsed as the save view
    parses them: hostname lists as lines, address rules as JSON, and address
    fields left out keep the enforced document's rules."""
    from .address_policy import (
        merge_ipv4_tcp_rules, merge_team_ipv4_tcp_grants, parse_ipv4_tcp_rules,
        parse_team_ipv4_tcp_grants,
    )
    from .hostname_policy import parse_hostname_lines, parse_team_grants
    address_names = ("company_address_grants", "company_address_restrictions",
                     "company_address_locks", "team_address_grants")
    posted = sum(name in post for name in address_names)
    if posted not in (0, len(address_names)):
        raise ValidationError("Address policy input is incomplete.")
    fields = {
        "mode": post.get("mode", ""),
        "company_defaults": parse_hostname_lines(post.get("company_defaults", "")),
        "company_restrictions": parse_hostname_lines(post.get("company_restrictions", "")),
        "company_locks": parse_hostname_lines(post.get("company_locks", "")),
        "team_grants": parse_team_grants(post.get("team_grants", "{}")),
    }
    if posted:
        labels = ("Company address grants", "Company address restrictions", "Company address locks")
        for name, label in zip(address_names[:3], labels, strict=True):
            fields[name] = merge_ipv4_tcp_rules(
                getattr(current, name) if current else [], parse_ipv4_tcp_rules(post[name], label), label)
        fields["team_address_grants"] = merge_team_ipv4_tcp_grants(
            organization, current.team_address_grants if current else {},
            parse_team_ipv4_tcp_grants(organization, post["team_address_grants"]))
    else:
        for name in address_names:
            fields[name] = getattr(current, name) if current else ([] if name != "team_address_grants" else {})
    return fields
