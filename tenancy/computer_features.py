"""The group setting row of the computer features and its inbound apps choice (ADR 0138, docs/editions.md).

One group setting row holds the inbound apps choice (ADR 0138), which is core, and the
choices of features that an extension adds on the same row.
The open edition stores the same row and publishes one rule for it.
An extension gives its own choices of the row through the ``group_access`` value of its ``policy.features``
contribution (:func:`group_access`).
Without an extension, a row has only its apps choice, and a save that names another choice refuses.
Each edition refuses the operations that only a group setting row grants in an older generic grant
(:func:`without_ssh`) and in the company defaults of a switch change (``tenancy.company_defaults.refused``): an
extension names them, and the open edition refuses each operation that it does not know.

These are application policy guards. A published grant and the run-bound broker remain necessary for every
effect, and the edge, the guest relay and host packet policy carry and confine app traffic.
"""
from collections.abc import Mapping
from uuid import UUID, uuid5, NAMESPACE_URL

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import BooleanField

from publication.models import AuthorityRecord
from publication.services import reserve_authority_change
from workspaces.edition import EditionRefused, open_only
from workspaces.extensions import NOT_OFFERED, required_contribution
from workspaces.firecracker import ProviderDenied

from .browser_automation import _operations, _with_operations, newest_profile
from .groups import administrator
from .models import GroupDeviceSshPolicy as GroupAccessPolicy
from .models import Organization, PolicyProfile, Team
from .capability_contract import Capability as C
from .edition_text import text

from .company_defaults import APPS_OPERATION as APPS_CAPABILITY, OPEN_OPERATIONS, refused, row_operations


def ready(profile):
    """Whether the company operations policy is saved in a shape that the computer feature switches can change."""
    return isinstance(profile, PolicyProfile) and all(_operations(dimensions) is not None for dimensions in (
        profile.platform_envelope, profile.company_defaults, profile.team_delegation_ceiling))


def allowed_capabilities(member):
    """The member's current effective group setting capabilities; any failure allows nothing."""
    from .managed_policy import resolve_subject_policy
    try:
        result = resolve_subject_policy(member)
        operations = next(dim.value for dim in result.policy.dimensions if dim.name == 'operations')
    except (ProviderDenied, StopIteration, ValueError, TypeError):
        return frozenset()
    return frozenset(operations) & row_operations()


def _company_allows(profile, capability):
    if not isinstance(profile, PolicyProfile):
        return False
    envelope = _operations(profile.platform_envelope)
    ceiling = _operations(profile.team_delegation_ceiling)
    defaults = _operations(profile.company_defaults)
    return (envelope is not None and ceiling is not None and defaults is not None
            and capability in envelope and capability in ceiling and capability not in defaults)


def apps_enabled(profile):
    return _company_allows(profile, APPS_CAPABILITY)


def group_access(profile):
    """The ``group_access`` value that an extension contributes to ``policy.features`` for ``profile``, or None.
    Its members are the ones this module calls: ``on``, ``refusal()``, ``choices(...)``, ``operations(setting)``
    and ``posted(...)``. Its ``choice_fields`` map names each extension choice and its row column.
    A tree with extensions that lacks the hook refuses."""
    features = required_contribution('policy.features', profile=profile)
    if features == {}:
        open_only('This edition gives no group access settings.')
        return None
    access = features.get('group_access') if isinstance(features, dict) else None
    methods = ('refusal', 'choices', 'operations', 'posted')
    if (type(getattr(access, 'on', None)) is not bool
            or any(not callable(getattr(access, name, None)) for name in methods)):
        raise EditionRefused('This edition gives invalid group access settings.')
    return access


def current_group_access_policy(team):
    return team.device_ssh_policies.order_by('-revision').first()


def without_ssh(dimension):
    """Only a team setting grants the group setting operations; an older generic grant cannot."""
    if (isinstance(dimension, dict) and dimension.get('name') == 'operations'
            and dimension.get('type') == 'allowed-set' and isinstance(dimension.get('value'), list)
            and all(type(value) is str for value in dimension['value'])):
        return {**dimension, 'value': sorted(value for value in set(dimension['value'])
                                             if not refused(value, row_only=True))}
    return dimension


def _profile(member, operation, change):
    record = reserve_authority_change(
        organization_id=member.organization_id, kind=AuthorityRecord.Kind.RESTRICTION,
        payload={'schema': 1, 'operation': operation, 'actor': str(member.pk),
                 'previous_profile_revision': newest_profile(member.organization).revision})
    profile = newest_profile(member.organization)
    return PolicyProfile.objects.create(
        organization_id=member.organization_id, revision=record.revision,
        platform_envelope=_with_operations(profile.platform_envelope, change),
        company_defaults=_with_operations(profile.company_defaults, lambda ops: {
            op for op in ops if not refused(op, row_only=True)}),
        team_delegation_ceiling=_with_operations(profile.team_delegation_ceiling, change))


def _revoke_after_commit(member):
    """Revoke published grants and stop apps that the change no longer permits, once it is durable.
    A grant whose revocation is unconfirmed keeps being refused by the host while its
    dispatch ceiling lacks the capability, and the next change retries it."""
    organization = member.organization_id

    def revoke():
        from .inbound_apps import revoke_unpermitted_apps
        # The apps stop first, so a tree with extensions that lacks the revoking hook still stops them, then refuses.
        stopped = revoke_unpermitted_apps(organization)
        failed = list(required_contribution('policy.revoking', organization=organization)) + stopped
        if failed:
            print(f'Group computer grant revocation unconfirmed: count={len(failed)}', flush=True)
    transaction.on_commit(revoke)


def _locked(member, capability=C.SECURITY):
    member = administrator(member, capability)
    Organization.objects.select_for_update().get(pk=member.organization_id)
    member = administrator(member, capability)
    if not ready(newest_profile(member.organization)):
        raise ValidationError('Save a company operations policy before changing computer features.')
    return member


@transaction.atomic
def enable_inbound_apps(member):
    member = _locked(member)
    profile = newest_profile(member.organization)
    if apps_enabled(profile):
        return profile
    return _profile(member, 'inbound-apps-enable', lambda ops: ops | {APPS_CAPABILITY})


@transaction.atomic
def disable_inbound_apps(member):
    """Stop every inbound app at once; keep team choices."""
    member = _locked(member)
    profile = newest_profile(member.organization)
    if not apps_enabled(profile):
        return profile
    _revoke_after_commit(member)
    return _profile(member, 'inbound-apps-disable', lambda ops: ops - {APPS_CAPABILITY})


def _apps_only(previous, choices, apps, check_apps):
    """The open edition: a row has only its apps choice, so a save that names another choice refuses."""
    if choices:
        raise ValidationError(NOT_OFFERED)
    if type(apps) is not bool:
        raise ValidationError(text('computers.choose'))
    check_apps()
    return {}, {}


def _extension_choices(access, member, previous, choices, apps, check_apps, reserved):
    """Check the extension's payload entries and their matching boolean columns before writing either."""
    model_fields = {field.name: field for field in GroupAccessPolicy._meta.fields
                    if isinstance(field, BooleanField) and field.name != 'apps_enabled'}
    declaration = getattr(access, 'choice_fields', None)
    if not isinstance(declaration, Mapping):
        raise EditionRefused('This edition gives invalid group access fields.')
    names = dict(declaration)
    if (len(names) != len(model_fields)
            or any(type(key) is not str or not key or key in reserved or type(field) is not str
                   for key, field in names.items()) or set(names.values()) != model_fields.keys()):
        raise EditionRefused('This edition gives invalid group access fields.')
    # Only a security administrator may change the extension choices. Capture the saved values before its call.
    prior = None if member.has_capability(C.SECURITY) else {
        name: field.get_default() if previous is None else getattr(previous, name)
        for name, field in model_fields.items()}
    answer = access.choices(member, previous, choices, apps, check_apps)
    if type(answer) is not tuple or len(answer) != 2 or not all(isinstance(item, Mapping) for item in answer):
        raise EditionRefused('This edition gives invalid group access choices.')
    entries, fields = (dict(item) for item in answer)
    if (any(type(key) is not str or type(value) is not bool
            for item in (entries, fields) for key, value in item.items())
            or entries.keys() != names.keys() or fields.keys() != model_fields.keys()
            or any(entries[key] is not fields[field] for key, field in names.items())
            or prior is not None and fields != prior):
        raise EditionRefused('This edition gives invalid group access choices.')
    if type(apps) is not bool:
        raise ValidationError(text('computers.choose'))
    check_apps()
    return entries, fields


@transaction.atomic
def save_group_access_policy(member, team, *, expected_revision, apps=None, **choices):
    """Save a new revision of a group's setting row: the inbound apps choice ``apps`` (None keeps the saved one)
    and the ``choices`` that an extension checks (``group_access``). The row gets one authority record."""
    member = _locked(member, C.SECURITY if member.has_capability(C.SECURITY) else C.SHARING)
    try:
        team = Team.objects.select_for_update().get(
            pk=team.pk if isinstance(team, Team) else UUID(str(team)),
            organization_id=member.organization_id, active=True)
    except (Team.DoesNotExist, ValueError, TypeError):
        raise ValidationError('Group unavailable.') from None
    profile = newest_profile(member.organization)
    access = group_access(profile)
    if not apps_enabled(profile) and not (access is not None and access.on):
        raise ValidationError('Enable inbound apps in Security first.' if access is None else access.refusal())
    previous = current_group_access_policy(team)
    if apps is None:
        apps = bool(previous and previous.apps_enabled)

    def check_apps():
        if apps and not apps_enabled(profile) and (previous is None or not previous.apps_enabled):
            raise ValidationError('Enable inbound apps in Security first.')
    payload = {'schema': 1, 'operation': 'group-device-ssh-policy', 'actor': str(member.pk), 'group': str(team.pk),
               'previous_revision': None if previous is None else previous.revision}
    if access is None:
        entries, fields = _apps_only(previous, choices, apps, check_apps)
    else:
        entries, fields = _extension_choices(access, member, previous, choices, apps, check_apps,
                                             payload.keys() | {'apps'})
    if expected_revision != (None if previous is None else previous.revision):
        raise ValidationError(text('computers.changed'))
    if previous is not None and previous.apps_enabled == apps and all(
            getattr(previous, name) == value for name, value in fields.items()):
        return previous
    if previous is not None and (previous.apps_enabled > apps or any(
            getattr(previous, name) > value for name, value in fields.items())):
        _revoke_after_commit(member)
    record = reserve_authority_change(
        organization_id=member.organization_id, kind=AuthorityRecord.Kind.RESTRICTION,
        payload={**payload, **entries, 'apps': apps})
    return GroupAccessPolicy.objects.create(
        organization_id=member.organization_id, team=team, revision=record.revision, **fields,
        apps_enabled=apps, created_by=member)


def synthetic_grants(principal, teams, authority_revision):
    """Compile latest immutable team settings into the normal policy algebra: one rule for each row."""
    from workspaces.managed_policy_compiler import Dimension
    from workspaces.managed_policy_rules import PolicyRule

    profile = newest_profile(principal.organization)
    access = group_access(profile)
    apps_on = apps_enabled(profile)
    if not apps_on and not (access is not None and access.on):
        return ()
    permitted = frozenset() if access is None else row_operations() - OPEN_OPERATIONS
    result = []
    for team in teams:
        setting = current_group_access_policy(team)
        if setting is None:
            continue
        if (setting.organization_id != principal.organization_id
                or setting.created_by.organization_id != principal.organization_id
                or setting.revision > authority_revision):
            raise ProviderDenied(text('computers.authority_unavailable'))
        extra = () if access is None else access.operations(setting)
        if type(extra) not in (list, tuple) or any(type(op) is not str or op not in permitted for op in extra):
            raise EditionRefused('This edition gives invalid group access operations.')
        operations = sorted([*extra, *((APPS_CAPABILITY,) if setting.apps_enabled and apps_on else ())])
        if not operations:
            continue
        result.append(PolicyRule(
            str(uuid5(NAMESPACE_URL, f'group-device-ssh:{setting.pk}')), str(principal.organization_id),
            Dimension('operations', 'allowed-set', operations), 'grant', 'team',
            str(team.pk), str(setting.created_by_id), 'company-security', (),
            setting.revision, 0, None, False, text('computers.rule_label')))
    return tuple(result)
