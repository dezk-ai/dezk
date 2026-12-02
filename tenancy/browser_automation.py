"""Operations profile helpers and the operator browser grant command."""
from datetime import timedelta
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from publication.models import AuthorityRecord
from publication.services import reserve_authority_change

from .groups import administrator
from .models import ManagedPolicyRule, Organization, PolicyProfile, Team

CAPABILITY = 'browser:automate'
MAX_GRANT_DAYS = 90


def _operations(dimensions):
    for item in dimensions:
        if item.get('name') == 'operations' and item.get('type') == 'allowed-set':
            return set(item['value'])
    return None


def _with_operations(dimensions, change):
    result = []
    for item in dimensions:
        if item.get('name') == 'operations' and item.get('type') == 'allowed-set':
            item = {**item, 'value': sorted(change(set(item['value'])))}
        result.append(item)
    return result


def delegated(profile):
    """Whether a profile lets a group grant the capability while nobody has it by default."""
    if not isinstance(profile, PolicyProfile):
        return False
    envelope, ceiling, defaults = (_operations(profile.platform_envelope),
                                   _operations(profile.team_delegation_ceiling),
                                   _operations(profile.company_defaults))
    return (envelope is not None and ceiling is not None and defaults is not None
            and CAPABILITY in envelope and CAPABILITY in ceiling and CAPABILITY not in defaults)


def company_enabled(profile):
    if not isinstance(profile, PolicyProfile):
        return False
    envelope, defaults = _operations(profile.platform_envelope), _operations(profile.company_defaults)
    return envelope is not None and defaults is not None and CAPABILITY in envelope and CAPABILITY in defaults


def newest_profile(organization):
    return PolicyProfile.objects.filter(organization=organization).order_by('-revision').first()


@transaction.atomic
def delegate_browser_automation(organization, *, defaults=None):
    """Operator step: save a profile revision that delegates the capability to groups.

    The newest profile's dimensions are kept; the operation is added to its
    envelope and team ceiling and removed from its defaults. Without a saved
    profile the caller supplies the defaults the launch previously relied on.
    """
    if not isinstance(organization, Organization):
        raise ValidationError('A company is required.')
    Organization.objects.select_for_update().get(pk=organization.pk)
    newest = newest_profile(organization)
    if delegated(newest) or company_enabled(newest):
        return newest
    if newest is not None:
        base = (newest.platform_envelope, newest.company_defaults, newest.team_delegation_ceiling)
    elif isinstance(defaults, list) and _operations(defaults) is not None:
        base = (defaults, defaults, defaults)
    else:
        raise ValidationError('Save company defaults with an operations dimension first.')
    envelope = _with_operations(base[0], lambda value: value | {CAPABILITY})
    company = _with_operations(base[1], lambda value: value - {CAPABILITY})
    ceiling = _with_operations(base[2], lambda value: value | {CAPABILITY})
    record = reserve_authority_change(organization_id=organization.pk,
        kind=AuthorityRecord.Kind.RESTRICTION, payload={
            'schema': 1, 'operation': 'browser-automation-delegation',
            'previous_profile_revision': newest.revision if newest is not None else None})
    return PolicyProfile.objects.create(organization=organization, revision=record.revision,
        platform_envelope=envelope, company_defaults=company, team_delegation_ceiling=ceiling)


@transaction.atomic
def grant_group_browser_automation(member, group, *, days=30, reason):
    """Grant the capability to one active group until an absolute expiry."""
    member = administrator(member)
    Organization.objects.select_for_update().get(pk=member.organization_id)
    try:
        team = Team.objects.get(pk=UUID(str(group)), organization_id=member.organization_id, active=True)
    except (Team.DoesNotExist, ValueError, TypeError):
        raise ValidationError('Group unavailable.') from None
    if type(days) is not int or not 1 <= days <= MAX_GRANT_DAYS:
        raise ValidationError(f'Choose a grant of 1 to {MAX_GRANT_DAYS} days.')
    if type(reason) is not str or not 1 <= len(reason.strip()) <= 512:
        raise ValidationError('Give a reason of up to 512 characters.')
    if not delegated(newest_profile(member.organization)):
        raise ValidationError('Company policy does not delegate browser automation to groups.')
    now = timezone.now()
    expires_at = now + timedelta(days=days)
    record = reserve_authority_change(organization_id=member.organization_id,
        kind=AuthorityRecord.Kind.RESTRICTION, payload={
            'schema': 1, 'operation': 'browser-automation-grant', 'actor': str(member.pk),
            'group': str(team.pk), 'expires_at': expires_at.isoformat()})
    return ManagedPolicyRule.objects.create(
        organization_id=member.organization_id,
        dimension={'name': 'operations', 'type': 'allowed-set', 'value': [CAPABILITY]},
        operation=ManagedPolicyRule.Operation.GRANT, tier=ManagedPolicyRule.Tier.TEAM,
        owner=team.pk, actor=member, actor_authority=ManagedPolicyRule.Authority.COMPANY_SECURITY,
        administered_teams=[], revision=record.revision, starts_at=now, expires_at=expires_at,
        reason=reason.strip())
