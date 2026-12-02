"""Company and group automated-review authoring and subject resolution (ADR 0083).

These are application guards over desired state; node publication carries the
resolved modes to the run, and the model broker applies them per action class.
"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from publication.models import AuthorityRecord
from publication.services import reserve_authority_change
from workspaces.firecracker import ProviderDenied

from .groups import administrator
from workspaces.review_modes import REVIEW_CLASSES, REVIEW_MODES

from .models import Membership, Organization, ReviewPolicy, Team
from .review_model import current_review_model_selection, selected_review_endpoint

# Without a company baseline every class keeps the platform's required review,
# once a review model is selected (ADR 0083 amendment, 2026-10-02).
PLATFORM_DEFAULT = "required"
# Without a review model every configurable class is off, whatever the stored
# revisions say; the revisions are kept and apply again once one is selected.
NO_REVIEW_MODEL = "no-review-model"
# Advisory review asks the same independent reviewer and records its result without
# stopping the call (ADR 0083 amendment, 2026-09-25).
AUTHORED_MODES = REVIEW_MODES
STRICTNESS = {mode: rank for rank, mode in enumerate(REVIEW_MODES)}


def current_review_policy(organization, team=None):
    if not isinstance(organization, Organization) or (team is not None and not isinstance(team, Team)):
        raise ValidationError("A tenant is required.")
    return ReviewPolicy.objects.filter(organization=organization, team=team).order_by("-revision").first()


def _checked_modes(modes, *, company):
    if type(modes) is not dict:
        raise ValidationError("Choose a review mode for each action.")
    checked = {}
    for action_class, mode in modes.items():
        if action_class not in REVIEW_CLASSES or mode not in AUTHORED_MODES:
            raise ValidationError("Choose a review mode for each action.")
        checked[action_class] = mode
    if company and set(checked) != set(REVIEW_CLASSES):
        raise ValidationError("The company baseline sets every action.")
    return dict(sorted(checked.items()))


@transaction.atomic
def save_review_policy(member, *, modes, team=None, expected_revision=None):
    """Write one immutable review revision for the company, or one group, through the outbox."""
    member = administrator(member)
    Organization.objects.select_for_update().get(pk=member.organization_id)
    Membership.objects.select_for_update().get(pk=member.pk)
    member = administrator(member)
    if team is not None:
        try:
            team = Team.objects.select_for_update().get(
                pk=team.pk if isinstance(team, Team) else team,
                organization_id=member.organization_id, active=True)
        except (Team.DoesNotExist, ValueError, TypeError, ValidationError):
            raise ValidationError("Group unavailable.") from None
    current = current_review_policy(member.organization, team)
    if expected_revision != (None if current is None else current.revision):
        raise ValidationError("The review settings changed. Reload before saving.")
    checked = _checked_modes(modes, company=team is None)
    if any(mode != "off" for mode in checked.values()) and selected_review_endpoint(member.organization) is None:
        raise ValidationError("Choose a review model before setting advisory or required review.")
    if current is not None and current.modes == checked:
        return current
    if current is None and not checked:
        return None
    # A restriction record also for a relaxation: the runtime then refuses node
    # documents older than this change, so a lowered review cannot race a raised one.
    record = reserve_authority_change(
        organization_id=member.organization_id,
        kind=AuthorityRecord.Kind.RESTRICTION,
        payload={
            "schema": 1,
            "operation": "review-policy-update",
            "actor": str(member.pk),
            "group": None if team is None else str(team.pk),
            "previous_revision": None if current is None else current.revision,
            "modes": checked,
        },
    )
    return ReviewPolicy.objects.create(
        organization=member.organization, team=team, revision=record.revision,
        modes=checked, created_by=member)


# The source name of the review that restricting company controls require. An extension part may override it.
CONTROLS_SOURCE = "company-controls"


def _controls_source():
    from workspaces.extensions import provided
    found = provided("control_profiles")
    return CONTROLS_SOURCE if found is None else found.restriction.REVIEW_SOURCE


def effective_review(member, *, now=None, sources=None):
    """One subject's review mode per action class, with the source of each mode.

    Without a selected review model every configurable class is `off`.

    The strictest of the company baseline and every current group applies, so group
    order never matters and no group can lower a company or another group's requirement.
    """
    if not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE:
        raise ProviderDenied("Effective review settings are unavailable.")
    if sources is None:
        from .policy_sources import MemberPolicySources
        sources = MemberPolicySources(member, now or timezone.now())
    selection = sources.review_selection
    if selection is None or selection.endpoint_id is None:
        return {"modes": dict.fromkeys(REVIEW_CLASSES, "off"),
                "sources": dict.fromkeys(REVIEW_CLASSES, [NO_REVIEW_MODEL]),
                "revision": 0 if selection is None else selection.revision}
    company = sources.company_review
    base = ("company", company.modes) if company is not None else ("platform", dict.fromkeys(REVIEW_CLASSES, PLATFORM_DEFAULT))
    contributions = [base]
    revisions = [selection.revision] + ([] if company is None else [company.revision])
    groups = sources.review_policies(member)
    for team_id, policy in groups:
        if policy is not None:
            revisions.append(policy.revision)
            contributions.append((f"group:{team_id}", policy.modes))
    # ADR 0157 item 8: the reviewer option of the restricted company controls requires review of
    # every class; an unanswered review then holds and denies (ADR 0083).
    regulated = sources.regulated
    from .company_controls import row_controls
    if regulated is not None and row_controls(regulated)['automated_review']:
        revisions.append(regulated.revision)
        contributions.append((_controls_source(), dict.fromkeys(REVIEW_CLASSES, "required")))
    modes, sources = {}, {}
    for action_class in REVIEW_CLASSES:
        stated = [(source, values[action_class]) for source, values in contributions if action_class in values]
        if any(mode not in STRICTNESS for _, mode in stated) or not stated or stated[0][0] != base[0]:
            raise ProviderDenied("Effective review settings are unavailable.")
        modes[action_class] = max((mode for _, mode in stated), key=STRICTNESS.__getitem__)
        sources[action_class] = [source for source, mode in stated if mode == modes[action_class]]
    return {"modes": modes, "sources": sources, "revision": max(revisions, default=0)}
