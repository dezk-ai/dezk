"""The first policies of a new company (ADR 0109 amendments of 2026-09-25 and 2026-10-08).

A new company starts with an operations profile, so policy resolves for its members at once.
Both editions use these defaults. The Security page initializes a missing operations policy
(``tenancy.operations_policy``). The operator repair (``seed_operations_policy``) saves a missing profile.
These are application guards in the control plane; the publication and egress checks still apply.
"""
from django.db import transaction

from .models import Organization


# ADR 0138: members publish apps from their workspace at public links. Only a group setting row grants it, and an
# administrator turns it on from Security.
APPS_OPERATION = 'workspace:apps:publish'
# docs/editions.md: the operations that the open edition knows. Its node world can publish only these: the
# operations of the bots and the desktop window, the browser tools of a pinned launch, the activity view and its stop,
# and the apps operation.
OPEN_OPERATIONS = frozenset({
    'activity:read', 'activity:stop', 'bot:dispatch', 'browser:automate',
    'conversation:access', 'conversation:deliver', 'desktop:window', 'model:respond', APPS_OPERATION})


def _switches():
    from workspaces.extensions import provided
    return provided('added_grants')


def known_operations():
    """The operations that this edition knows: :data:`OPEN_OPERATIONS` and the switched operations of an extension
    (the named part ``added_grants``)."""
    added = _switches()
    return OPEN_OPERATIONS if added is None else OPEN_OPERATIONS | added.SWITCHED_OPERATIONS


def refused(operation, *, row_only=False):
    """ADR 0109 amendment 2026-10-08, ADR 0157 item 7: whether a profile, a company default or a generic rule loses
    ``operation``. With ``row_only``, the operations that only a group setting row grants; otherwise also the
    operations that an administrator switches on from Security. An extension names them
    (``added_grants.ROW_OPERATIONS`` and ``SWITCHED_OPERATIONS``). Without one, the apps operation and every
    operation that the open edition does not know (:func:`known_operations`) are refused, so an operation that an
    earlier release stored is refused too. These are application guards."""
    added = _switches()
    if added is not None:
        return operation in (_row_operations(added) if row_only else added.SWITCHED_OPERATIONS)
    return operation == APPS_OPERATION or operation not in OPEN_OPERATIONS


def _row_operations(added):
    from workspaces.edition import EditionRefused
    operations = getattr(added, 'ROW_OPERATIONS', None)
    if type(operations) not in (set, frozenset) or any(type(op) is not str or not op for op in operations):
        raise EditionRefused('This edition gives invalid group access operations.')
    return frozenset(operations)


def row_operations():
    """The operations that only a group setting row grants and that :func:`refused` with ``row_only`` names in an
    extension; the open edition has only the apps operation."""
    added = _switches()
    return frozenset({APPS_OPERATION}) if added is None else _row_operations(added)


def default_operations(world_operations=None):
    """The first profile's operations: the platform's own, the activity view, the operations that an extension
    adds (the named part ``added_grants``, docs/editions.md), and none of the computer or app features an
    administrator switches on. A profile that an earlier release saved keeps the operations that it names."""
    if world_operations is None:
        from workspaces.node_world_runtime import WORLD_OPERATIONS as world_operations
    added = _switches()
    return sorted(operation for operation in {*world_operations, *(() if added is None else added.DEFAULT_OPERATIONS),
                                              'activity:read', 'activity:stop'} if not refused(operation))


@transaction.atomic
def default_operations_policy(organization, *, actor=None):
    """ADR 0109 amendment (2026-10-08): a new company starts with an
    operations profile, so policy resolves for its members at once. Without
    one every policy check failed closed and the company's bots could do nothing.
    Returns the profile, or None if one exists."""
    from publication.models import AuthorityRecord
    from publication.services import reserve_authority_change
    from .models import PolicyProfile
    Organization.objects.select_for_update().get(pk=organization.pk)
    if PolicyProfile.objects.filter(organization=organization).exists():
        return None
    rows = [{'name': 'operations', 'type': 'allowed-set', 'value': default_operations()}]
    record = reserve_authority_change(
        organization_id=organization.pk, kind=AuthorityRecord.Kind.RESTRICTION,
        payload={'schema': 1, 'operation': 'default-operations-policy',
                 'actor': None if actor is None else str(actor)})
    return PolicyProfile.objects.create(organization=organization, revision=record.revision,
                                        platform_envelope=rows, company_defaults=rows,
                                        team_delegation_ceiling=rows)
