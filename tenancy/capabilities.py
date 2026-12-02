"""Product-role application guards over current trusted membership authority."""
from .capability_contract import Capability as C

PRODUCT = frozenset({C.MODELS, C.CATALOG, C.SHARING, C.PEOPLE, C.GROUPS, C.SIZES})
SECURITY = frozenset({C.SECURITY, C.ROLES, C.NETWORK, C.PEOPLE, C.GROUPS})
# The open capabilities of each stored role value. Each value of Membership.Role is a key, also a role that only an
# extension offers, so a stored role reads safely: for_roles gives nothing only for a value that is no role.
OPEN_ROLE_CAPABILITIES = {
    'member': frozenset(),
    'company_admin': PRODUCT,
    'security_admin': SECURITY,
    'billing_admin': frozenset(),
    'auditor': frozenset(),
    'network_admin': frozenset({C.NETWORK}),
    'hold_owner': frozenset(),
    'company_owner': PRODUCT | SECURITY | {C.OWNERSHIP},
    # ADR 0178: a role of its own, in no other bundle.
    'activity_viewer': frozenset({C.ACTIVITY}),
}


def _role_capabilities():
    """The open table with the capabilities that the role grant part of an extension adds to
    each role (the named part ``added_grants``). Read once, when this module loads, so each reader sees one table.
    The tree decides, not the environment, as in ``tenancy.capability_contract._added``: a hand-set open
    edition setting in a tree with extensions keeps what the part adds, and such a tree without the part refuses."""
    from workspaces.edition import COMMERCIAL, open_tree
    from workspaces.extensions import provided
    added = None if open_tree() else provided('added_grants', {'DEZK_EDITION': COMMERCIAL})
    if added is None:
        return dict(OPEN_ROLE_CAPABILITIES)
    return {role: values | frozenset(C(value) for value in added.ROLE_CAPABILITIES.get(role, ()))
            for role, values in OPEN_ROLE_CAPABILITIES.items()}


ROLE_CAPABILITIES = _role_capabilities()
# The labels of the open capabilities. The capabilities that an extension adds have their labels in that
# extension (docs/editions.md): see :func:`labels`.
LABELS = {
    C.MODELS: 'Manage models and provider keys', C.CATALOG: 'Manage connector and skill catalogs',
    C.SHARING: 'Manage app sharing within company security limits',
    C.PEOPLE: 'Manage ordinary company members', C.ROLES: 'Assign privileged roles and permissions',
    C.GROUPS: 'Manage permitted group settings', C.SECURITY: 'Manage security requirements',
    C.NETWORK: 'Manage network access policy',
    C.SIZES: 'Set computer sizes', C.OWNERSHIP: 'Manage company ownership',
    C.ACTIVITY: 'See who is active and what each agent is doing, without content',
}


def labels():
    """The label of each capability of this edition."""
    from workspaces.extensions import provided
    found = provided('company_setup')
    return LABELS if found is None else {**LABELS, **found.CAPABILITY_LABELS}


# docs/editions.md: the open capabilities. A role holds another capability only in an edition whose
# FeatureSet offers a feature group that lists it (tenancy.edition_features), so an empty registry opens none.
OPEN_CAPABILITIES = frozenset(LABELS)


def for_roles(roles):
    if not roles or any(role not in ROLE_CAPABILITIES for role in roles):
        return frozenset()
    from django.conf import settings
    from .edition_features import table
    held = frozenset().union(*(ROLE_CAPABILITIES[role] for role in roles))
    groups = table('capabilities')
    return frozenset(value for value in held if value in OPEN_CAPABILITIES
                     or groups.get(value) in settings.FEATURES)


def current_member(member, *, acting=False):
    """The current row of an active membership, or with ``acting`` of a membership in any status that acts for its
    company (tenancy.roles.acting_statuses)."""
    from .models import Membership
    from .roles import acting_statuses, current_membership
    if not isinstance(member, Membership):
        return None
    current = current_membership(member)
    if (current is None or not current.user.is_active
            or current.status not in (acting_statuses() if acting else ('active',))):
        return None
    return current


def capabilities(member, *, acting=False):
    current = current_member(member, acting=acting)
    return frozenset() if current is None else for_roles(current.assigned_roles)


def has_capability(member, capability, *, acting=False):
    return type(capability) is C and capability in capabilities(member, acting=acting)


def require(member, capability, *, acting=False):
    from django.core.exceptions import ValidationError
    current = current_member(member, acting=acting)
    if (current is None or type(capability) is not C
            or capability not in for_roles(current.assigned_roles)):
        raise ValidationError(f'{labels().get(capability, "Current company permission")} requires current company permission.')
    return current


def role_summaries():
    names = labels()
    return {role: [names[value] for value in sorted(values) if value in names] for role, values in ROLE_CAPABILITIES.items()}
