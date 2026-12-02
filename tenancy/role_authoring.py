"""Closed ADR 0149 mutations, serialized with all membership permission edits."""
from collections.abc import Mapping

from django.core.exceptions import ValidationError
from django.db import transaction
from .models import Membership, MembershipRole, MembershipRoleChange, Organization
from .roles import ROLE_CATALOG, checked_roles, role_query
from .capability_contract import Capability as C
from .authority_write_hooks import reserve, routed_write


def _added_grants():
    """The named part ``added_grants`` of a tree with extensions, or None in an open tree."""
    from workspaces.edition import COMMERCIAL, open_tree
    if open_tree():
        return None
    from workspaces.extensions import provided
    return provided('added_grants', {'DEZK_EDITION': COMMERCIAL})


def workflow_roles(grants=None):
    """``{role: refusal}``: the roles of an extension that only its own workflow assigns, so neither a role change
    nor an invitation gives them. An open tree has none."""
    grants = _added_grants() if grants is None else grants
    if grants is None:
        return {}
    from workspaces.edition import EditionRefused
    restrictions = getattr(grants, 'WORKFLOW_ROLES', None)
    if not isinstance(restrictions, Mapping) or any(
            type(role) not in (str, Membership.Role) or role not in ROLE_CATALOG
            or type(reason) is not str or not reason.strip() for role, reason in restrictions.items()):
        raise EditionRefused('This edition gives invalid workflow role restrictions.')
    return dict(restrictions)


def active_role_members(organization, roles):
    return Membership.objects.filter(organization_id=organization.pk,status=Membership.Status.ACTIVE,user__is_active=True).filter(role_query(roles)).distinct()


def replace_roles(target, roles):
    """Internal transaction step; the caller writes the MembershipRoleChange row, or gives the change to the operator
    history writer."""
    previous = target.assigned_roles
    roles = checked_roles(roles)
    reserve('roles', target, roles)
    MembershipRole.objects.filter(membership=target).delete()
    MembershipRole.objects.bulk_create([MembershipRole(membership=target,role=role) for role in checked_roles(roles)])
    target.role_revision += 1
    target.save(update_fields=['role_revision'])
    target._prefetched_objects_cache = {}
    return previous


@routed_write
def set_roles(actor, target_id, *, roles, expected_revision, ownership=False, acknowledged=False):
    """A writer that an extension routes this write to (``authority.write``) may do it in place of this path."""
    return _set_roles(actor, target_id, roles=roles, expected_revision=expected_revision,
                      ownership=ownership, acknowledged=acknowledged)


def checked_role_change(actor, target_id, *, roles, expected_revision, ownership=False, acknowledged=False):
    """Shared read-only policy check; caller owns the company transaction."""
    roles = checked_roles(roles)
    company = Organization.objects.select_for_update().get(pk=actor.organization_id)
    actor = Membership.objects.select_for_update().get(pk=actor.pk,organization=company)
    if not actor.has_capability(C.ROLES):
        raise ValidationError('An active company administrator is required.')
    target = Membership.objects.select_for_update().get(pk=target_id,organization=company)
    current = target.assigned_roles
    if target.role_revision != expected_revision:
        raise ValidationError('Roles changed. Reload before editing.')
    # docs/editions.md: a role that this edition does not offer grants nothing here, so it cannot be added.
    from .edition_features import offers_role
    unoffered = sorted(role for role in set(roles) - set(current) if not offers_role(role))
    if unoffered:
        raise ValidationError(f'This edition does not offer the {", ".join(unoffered)} role.')
    grants = _added_grants()
    owner = Membership.Role.COMPANY_OWNER
    if ownership:
        if not actor.has_role(owner) or not acknowledged:
            raise ValidationError('An owner must confirm ownership changes.')
        expected_ordinary = set(current)-{owner}
        if owner not in roles and not expected_ordinary:
            expected_ordinary = {'member'}
        if expected_ordinary != set(roles)-{owner}:
            raise ValidationError('Change ordinary roles separately.')
        if owner in roles and target.status != Membership.Status.ACTIVE:
            raise ValidationError('Only an active membership can become a company owner.')
    else:
        if (owner in current) != (owner in roles):
            raise ValidationError('Use the separate ownership confirmation.')
        # docs/editions.md: an extension may let an owner add one of its roles to their own membership (the named
        # part ``added_grants``); the open edition has no such role.
        if target.pk == actor.pk and not (grants is not None and grants.own_grant(actor, current, roles, acknowledged)):
            raise ValidationError('Another company administrator manages your ordinary roles.')
    if owner in current and not actor.has_role(owner):
        raise ValidationError('Only a company owner manages another owner.')
    if current == roles:
        return actor, target, roles
    # An extension's role that only its own workflow assigns (the named part ``added_grants``).
    for role, refusal in workflow_roles(grants).items():
        if role not in current and role in roles:
            raise ValidationError(refusal)
    if owner in current and owner not in roles and target.status == Membership.Status.ACTIVE:
        if not active_role_members(company,[owner]).exclude(pk=target.pk).exists():
            raise ValidationError('Add another active company owner before removing this owner.')
    if (target.has_role(Membership.Role.SECURITY_ADMIN)
            and not ({Membership.Role.SECURITY_ADMIN,owner}&set(roles))
            and target.status == Membership.Status.ACTIVE
            and not active_role_members(company,[Membership.Role.SECURITY_ADMIN]).exclude(pk=target.pk).exists()):
        raise ValidationError('Add another active company administrator first.')
    return actor, target, roles


@routed_write
@transaction.atomic
def _set_roles(actor, target_id, *, roles, expected_revision, ownership=False, acknowledged=False):
    actor, target, roles = checked_role_change(actor, target_id, roles=roles, expected_revision=expected_revision,
        ownership=ownership, acknowledged=acknowledged)
    if target.assigned_roles == roles:
        return target
    previous = replace_roles(target,roles)
    MembershipRoleChange.objects.create(organization=actor.organization,membership=target,actor=actor,
        previous=previous,current=roles,revision=target.role_revision)
    return target


def initialize_owner(member):
    """Trusted new-company creation step; never exposed as a tenant action."""
    if Membership.objects.filter(organization=member.organization).exclude(pk=member.pk).exists():
        raise ValidationError('Initial ownership requires the newly created company membership.')
    previous=replace_roles(member,['company_owner'])
    MembershipRoleChange.objects.create(organization=member.organization,membership=member,actor=member,
        previous=previous,current=['company_owner'],revision=member.role_revision)
