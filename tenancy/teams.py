"""Policy-team queries the control plane shares.

One definition of "a membership in force" and of how a team audience is named,
so the hostname policy, the connector and skill audiences, the review and model
policies and the pages cannot drift apart.
"""
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from .models import Membership, PolicyTeamMembership, Team

RETIRED_TEAM = 'a retired team'


def memberships_in_force(at=None, **filters):
    """Memberships started by `at`, not yet expired, in an active team."""
    at = timezone.now() if at is None else at
    return PolicyTeamMembership.objects.filter(team__active=True, starts_at__lte=at, **filters).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=at))


def subject_memberships_in_force(subject, at=None):
    """The subject's memberships in force, only in teams of its own organisation."""
    return memberships_in_force(at, subject=subject, team__organization_id=subject.organization_id)


def active_team_ids(subject, at=None):
    """The ids (strings) of the active policy teams the subject belongs to now."""
    if not isinstance(subject, Membership):
        return []
    return sorted({str(value) for value in subject_memberships_in_force(subject, at).values_list('team_id', flat=True)})


def audience_admits(audience, team_ids):
    """Whether an audience includes a member of these active policy teams:
    'everyone', or a group list that shares a team with them. The one rule the
    connector, plugin, and skill offers and the administrative access reads use."""
    if audience == 'everyone':
        return True
    if not isinstance(audience, (list, tuple)):
        return False
    return bool({str(value) for value in audience} & {str(value) for value in team_ids})


def removed_group_label(team_id):
    """How a setting names a group that was removed: it applies to no one."""
    return f'Removed group {str(team_id)[:8]} (applies to no one)'


def team_names(organization_id, team_ids):
    """The names of an audience's teams in order; a team gone from the
    organisation reads as a retired team, never as another tenant's name,
    and a removed group of this organisation says that it applies to no one."""
    ids = [UUID(str(value)) for value in team_ids]
    rows = Team.objects.filter(organization_id=organization_id, pk__in=ids).values_list('pk', 'name', 'active')
    names = {pk: name if active else removed_group_label(pk) for pk, name, active in rows}
    return [names.get(value, RETIRED_TEAM) for value in ids]


def audience_team_ids(organization_id, audience, *, carried=(), limit=64):
    """The sorted ids of a group audience: this organisation's active groups,
    plus removed groups only when the previous revision already named them.

    A carried removed group matches no member, so keeping it never widens
    access; it lets an unrelated change (enable, disable, publish) save
    without first editing the audience (ADR 0083, 2026-10-12)."""
    if not isinstance(audience, list) or not audience or len(audience) > limit:
        raise ValidationError('Choose everyone or at least one team.')
    try:
        ids = {UUID(value) for value in audience}
    except (TypeError, ValueError, AttributeError):
        raise ValidationError('Choose everyone or at least one team.') from None
    if len(ids) != len(audience):
        raise ValidationError('Choose everyone or at least one team.')
    rows = dict(Team.objects.filter(organization_id=organization_id, pk__in=ids).values_list('pk', 'active'))
    kept = set()
    for value in carried if isinstance(carried, (list, tuple, set)) else ():
        try:
            kept.add(UUID(str(value)))
        except (TypeError, ValueError, AttributeError):
            continue
    for value in ids:
        if value not in rows:
            raise ValidationError('Choose active teams of this company only.')
        if not rows[value] and value not in kept:
            raise ValidationError('A removed group cannot be added to an audience. Choose current groups only.')
    return sorted(str(value) for value in ids)


def carried_audience(model, record, key):
    """The audience of the revision `record` follows (or of the stored row
    itself on a re-save), or an empty tuple."""
    rows = model.objects.filter(organization_id=record.organization_id, **{key: getattr(record, key)})
    if record.revision is not None:
        rows = rows.filter(revision__lte=record.revision)
    previous = rows.order_by('-revision').values_list('audience', flat=True).first()
    return tuple(previous) if isinstance(previous, list) else ()
