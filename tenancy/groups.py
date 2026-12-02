"""Company group administration over the existing policy teams and outbox.

These application guards record desired membership; node publication applies it.
Group membership never shares a person's connector credentials.
"""
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from publication.models import AuthorityRecord
from publication.services import reserve_authority_change
from .models import Membership, Organization, PolicyTeamMembership, Team
from .capability_contract import Capability as C


def administrator(member, capability=C.SECURITY):
    if not isinstance(member, Membership):
        raise ValidationError('Group administration requires an active security administrator.')
    current = Membership.objects.filter(pk=member.pk, organization_id=member.organization_id,
        status=Membership.Status.ACTIVE).first()
    if current is None or not current.has_capability(capability):
        raise ValidationError('Group administration requires an active security administrator.')
    return current


def active_memberships(team, now=None):
    now = now or timezone.now()
    return PolicyTeamMembership.objects.filter(team=team, starts_at__lte=now).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=now))


def _refuse_group_change(organization_id, team, members, affected, now):
    """Run any extension assistant group-change guards; no-op when none are registered."""
    from .assistant_bots import sides
    for side in sides().values():
        side.group_change(organization_id, team, members, affected, now)


@transaction.atomic
def save_group(member, *, name, subjects, group=None, expected_revision=None):
    member = administrator(member, C.GROUPS)
    Organization.objects.select_for_update().get(pk=member.organization_id)
    # Recheck and lock the actor; a stale page cannot outlive role revocation.
    Membership.objects.select_for_update().get(pk=member.pk)
    member = administrator(member, C.GROUPS)
    if type(name) is not str or not 1 <= len(name.strip()) <= 200:
        raise ValidationError('Enter a group name of up to 200 characters.')
    name = name.strip()
    if type(subjects) is not list or len(subjects) > 500:
        raise ValidationError('Choose at most 500 company members.')
    try:
        ids = [str(UUID(value)) for value in subjects]
        if ids != subjects or len(set(ids)) != len(ids):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ValidationError('Choose current company members.') from None
    now = timezone.now()
    # A member already in the group may stay while suspended, so the
    # group can still be saved and that member removed; a new member must be active.
    kept = set()
    if group is not None:
        try:
            kept = {str(value) for value in PolicyTeamMembership.objects.filter(
                team_id=UUID(str(group)), team__organization_id=member.organization_id).values_list('subject_id', flat=True)}
        except ValueError:
            pass  # An invalid group id keeps no member; the lookup below refuses it.
    locked_subjects = list(Membership.objects.select_for_update().filter(
        pk__in=ids, organization_id=member.organization_id).exclude(status=Membership.Status.DELETED).order_by('pk'))
    if (len(locked_subjects) != len(ids)
            or any(row.status != Membership.Status.ACTIVE and str(row.pk) not in kept for row in locked_subjects)):
        raise ValidationError('Choose current company members.')
    if group is None:
        if expected_revision is not None:
            raise ValidationError('New groups have no prior revision.')
        team = Team(id=uuid4(), organization_id=member.organization_id, name=name, revision=1)
        prior = []
    else:
        try:
            team = Team.objects.select_for_update().get(pk=group, organization_id=member.organization_id, active=True)
        except (Team.DoesNotExist, ValueError, ValidationError, TypeError):
            raise ValidationError('Group unavailable.') from None
        if type(expected_revision) is not int or expected_revision != team.revision:
            raise ValidationError('This group changed. Reload before saving.')
        if PolicyTeamMembership.objects.filter(team=team, starts_at__gt=now).exists():
            raise ValidationError('Resolve scheduled membership changes before editing this group.')
        prior = sorted(str(value) for value in active_memberships(team, now).values_list('subject_id', flat=True))
        if team.name == name and prior == sorted(ids):
            return team
    if not member.has_capability(C.SECURITY) and prior != sorted(ids):
        raise ValidationError('A Security administrator must change group membership because it affects access and restrictions.')
    if Team.objects.filter(organization_id=member.organization_id, name=name).exclude(pk=team.pk).exists():
        raise ValidationError('A group already has that name.')
    if group is not None and prior != sorted(ids):
        # A new group has no review policy yet, so joining it cannot widen anything.
        _refuse_group_change(member.organization_id, team, set(ids), set(prior) | set(ids), now)
    # Removal can widen a restriction or remove a grant. Treat every change
    # conservatively as a restriction barrier until the new snapshot is applied.
    record = reserve_authority_change(organization_id=member.organization_id,
        kind=AuthorityRecord.Kind.RESTRICTION, payload={
            'schema': 1, 'operation': 'policy-group-update', 'actor': str(member.pk),
            'group': str(team.pk), 'previous_revision': None if group is None else team.revision,
            'previous_name': None if group is None else team.name, 'name': name,
            'previous_members': prior, 'members': sorted(ids)})
    team.name, team.revision = name, record.revision
    team.full_clean()
    team.save()
    if group is None and member.has_capability(C.SECURITY):
        from workspaces.extensions import run
        run('group.created', member=member, team=team)
    removed = set(prior) - set(ids)
    if removed:
        active_memberships(team, now).filter(subject_id__in=removed).update(expires_at=now)
    for subject in set(ids) - set(prior):
        PolicyTeamMembership.objects.create(team=team, subject_id=subject, revision=record.revision, starts_at=now)
    return team


def _audience_names(rows, team, field):
    key = str(team.pk)
    return sorted(getattr(row, field) for row in rows
                  if isinstance(row.audience, list) and key in row.audience)


def dependency_catalog(organization):
    """The company records that may name a group, read once so a page listing
    every group does not read them again per group."""
    from .company_plugins import current_company_plugins
    from .connector_endpoints import current_connectors
    from .hostname_policy import current_hostname_policy
    from .models import TenantSkillRevision
    from .revisions import newest
    from workspaces.extensions import required_contribution
    return {
        'network': current_hostname_policy(organization),
        # docs/editions.md: the records of an extension's own features that may name a group.
        **required_contribution('group.catalog', organization=organization,
                                reserved={'network', 'connectors', 'plugins', 'curated'}),
        'connectors': list(current_connectors(organization)),
        'plugins': list(current_company_plugins(organization)),
        'curated': list(newest(TenantSkillRevision.objects.filter(organization=organization), 'name').exclude(
            state=TenantSkillRevision.State.RETIRED).only('name', 'audience')),
    }


def group_dependencies(organization, team, catalog=None):
    """What still names this group: each entry says where to change it.

    A removed group matches no member, so each of these would silently apply
    to no one and block later saves; removal waits until they move
    (ADR 0083, 2026-10-12; dormant legacy skills are excluded by ADR 0125).
    Settings the group owns (its model, review and access policies)
    retire with it and are not listed.
    ``catalog`` is a dependency_catalog of the same company, or None to read it."""
    if catalog is None:
        catalog = dependency_catalog(organization)
    document, key = catalog['network'], str(team.pk)
    hostnames, addresses = ((0, 0) if document is None else
                            (len(document.team_grants.get(key, [])), len(document.team_address_grants.get(key, []))))
    found = []
    parts = [f'{count} {noun}{"" if count == 1 else "s"}' for count, noun in
             ((hostnames, 'hostname'), (addresses, 'IP address rule')) if count]
    if parts:
        found.append(f'it still grants {" and ".join(parts)} in Network → Access policy')
    # docs/editions.md: the settings of an extension's own features that still name the group.
    # A tree with extensions refuses without the hook, so a removal never skips a dependency (fail closed).
    # R18-27: the hooks give lists of texts, or None for no dependency; any other shape refuses.
    from workspaces.extensions import required_reasons
    found.extend(required_reasons('group.dependencies', team=team, catalog=catalog))
    found += [f'connector "{name}" in Connectors' for name in _audience_names(catalog['connectors'], team, 'label')]
    found += [f'company plugin "{name}" in Skills' for name in _audience_names(catalog['plugins'], team, 'name')]
    found += [f'curated skill "{name}" in Skills Hub' for name in _audience_names(catalog['curated'], team, 'name')]
    return found


def group_dependencies_message(found):
    return (f'This group is still in use: {"; ".join(found)}. '
            'Move these to other groups or remove them before removing the group; '
            'a removed group would apply them to no one.')


@transaction.atomic
def remove_group(member, group, *, expected_revision):
    """Retire a group and its current memberships without erasing its history."""
    member = administrator(member)
    Organization.objects.select_for_update().get(pk=member.organization_id)
    Membership.objects.select_for_update().get(pk=member.pk)
    member = administrator(member)
    try:
        team = Team.objects.select_for_update().get(
            pk=UUID(str(group)), organization_id=member.organization_id, active=True)
    except (Team.DoesNotExist, ValueError, TypeError):
        raise ValidationError('Group unavailable.') from None
    if type(expected_revision) is not int or team.revision != expected_revision:
        raise ValidationError('This group changed. Reload before removing it.')
    now = timezone.now()
    if PolicyTeamMembership.objects.filter(team=team, starts_at__gt=now).exists():
        raise ValidationError('Resolve scheduled membership changes before removing this group.')
    found = group_dependencies(member.organization, team)
    if found:
        raise ValidationError(group_dependencies_message(found))
    prior = sorted(str(value) for value in active_memberships(team, now).values_list('subject_id', flat=True))
    if prior:
        _refuse_group_change(member.organization_id, team, set(), set(prior), now)
    record = reserve_authority_change(organization_id=member.organization_id,
        kind=AuthorityRecord.Kind.RESTRICTION, payload={
            'schema': 1, 'operation': 'policy-group-remove', 'actor': str(member.pk),
            'group': str(team.pk), 'previous_revision': team.revision,
            'previous_name': team.name, 'previous_members': prior})
    active_memberships(team, now).update(expires_at=now)
    team.active = False
    # The archived row keeps its identifier and policy history, while the
    # visible name can be reused by a new group under the unique constraint.
    team.name = f'Retired group {team.pk}'
    team.revision = record.revision
    team.save(update_fields=['active', 'name', 'revision'])
    return team
