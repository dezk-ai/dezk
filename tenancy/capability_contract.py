"""Closed control-plane capability seam; an application guard, not isolation.

The open edition declares the open capabilities. A part of a tree with extensions (:func:`_added`) can add
capabilities, each after the member that it names. The tree decides, not the environment. The values are
compared as plain strings in stored records and in node policy, and no migration or stored
record parses them into this enum.
"""
from enum import StrEnum

_CAPABILITIES = (
    ('MODELS', 'models.manage'),
    ('CATALOG', 'catalog.manage'),
    ('SHARING', 'sharing.manage'),
    ('PEOPLE', 'people.manage'),
    ('ROLES', 'roles.manage'),
    ('GROUPS', 'groups.manage'),
    ('SECURITY', 'security.manage'),
    ('NETWORK', 'network.manage'),
    ('SIZES', 'computer_sizes.manage'),
    ('OWNERSHIP', 'ownership.manage'),
    # ADR 0178: the company activity view; carried only by the Activity viewer role.
    ('ACTIVITY', 'activity.read'),
)


def _added():
    """The `(after, name, value)` entries of the role grant part of a tree with extensions; none in an open tree."""
    from workspaces.edition import COMMERCIAL, open_tree
    from workspaces.extensions import provided
    part = None if open_tree() else provided('added_grants', {'DEZK_EDITION': COMMERCIAL})
    return () if part is None else part.CAPABILITIES


def _members(own, added):
    """`own` with each `(after, name, value)` of `added` put after the member whose value is `after`. A missing
    anchor or a repeated name or value refuses (ValueError)."""
    members = list(own)
    for after, name, value in added:
        if value in {item[1] for item in members} or name in {item[0] for item in members}:
            raise ValueError(f'Duplicate capability {name}.')
        members.insert([item[1] for item in members].index(after) + 1, (name, value))
    return members


Capability = StrEnum('Capability', _members(_CAPABILITIES, _added()), module=__name__, qualname='Capability')
