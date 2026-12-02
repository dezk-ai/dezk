"""The operator identity and the operator actions of both editions under ADR 0102.

Each action requires the operator's own staff account and a reason, and gives the operator, the reason, the previous
value and the new value to the history writer (``operator_history``); an open tree keeps no history row. The
management commands call these functions, and an extension's operator pages may call them too. An operator is not
a tenant: nothing here creates an operator membership or reads tenant content. docs/editions.md (amendment of 2026-11-24):
the open edition has no site for operators, so an operator of a Community install acts only through these functions
in management commands on the host. These are application guards, not a security boundary.
"""
from django.contrib.auth import get_user_model
from django.db import transaction

from .models import Membership, Organization, SignInPolicyChange
from .authority_write_hooks import routed_write
from .sign_in import extension_methods


class ConsoleDenied(Exception):
    """A fixed refusal whose message is safe to show an operator."""


def operator_account(username):
    user = get_user_model().objects.filter(username=username, is_staff=True, is_active=True).first()
    if user is None:
        raise ConsoleDenied('The operator must be an active staff account.')
    return user


def operator_history():
    """Note: the writer of the history row of an operator action, which a caller resolves before any effect and
    calls in the action's transaction with ``action``, ``organization``, ``operator``, ``reason``, ``detail`` and,
    where the action runs on another database, ``using``; a caller that holds only the company's identifier gives
    ``organization=None`` and ``organization_id``. The tree decides, not the environment: an open
    tree keeps no history row, so its writer does nothing; a tree with extensions takes its ``operator.history``
    hook and refuses (``EditionRefused``) when none is registered. An application guard, not a boundary."""
    from workspaces.extensions import required_around
    return required_around('operator.history', _no_history)


def _no_history(**fields):
    return None


def checked_reason(reason):
    reason = (reason or '').strip()
    if not reason or len(reason) > 500:
        raise ConsoleDenied('A reason of 1 to 500 characters is required.')
    return reason


def _start_operations_policy(organization):
    """Save the default operations profile for a company that has none. An existing profile is kept.
    Returns the new profile revision, or None."""
    from .company_defaults import default_operations_policy
    profile = default_operations_policy(organization)
    return None if profile is None else profile.revision


def initialize_operations_policy(*, organization, operator, reason):
    """The operator repair for a company that has no operations profile: save the
    default profile once. Returns its revision, or None for a company that has a profile:
    that profile is kept and nothing changes."""
    operator_account(operator)
    reason = checked_reason(reason)
    history = operator_history()
    with transaction.atomic():
        revision = _start_operations_policy(organization)
        if revision is None:
            return None
        history(action='policy.default-operations', organization=organization, operator=operator, reason=reason,
                detail={'revision': revision})
    return revision


@routed_write
def establish_company_owner(*,organization,membership_id,expected_revision,operator,reason,verification_reference,confirmed):
    """Operator recovery after verifying the authorized company representative."""
    operator_account(operator)
    reason=checked_reason(reason)
    verification_reference=checked_reason(verification_reference)
    if confirmed is not True:raise ConsoleDenied('Verify and confirm the authorized company representative first.')
    from .role_authoring import active_role_members,replace_roles
    history=operator_history()
    with transaction.atomic():
        company=Organization.objects.select_for_update().get(pk=organization.pk)
        if active_role_members(company,[Membership.Role.COMPANY_OWNER]).exists():
            raise ConsoleDenied('An active company owner already exists; use owner delegation.')
        target=Membership.objects.select_for_update().filter(pk=membership_id,organization=company,status=Membership.Status.ACTIVE,user__is_active=True).first()
        if target is None or target.role_revision!=expected_revision:
            raise ConsoleDenied('The exact active membership or expected role revision is unavailable.')
        previous=replace_roles(target,sorted({*target.assigned_roles,Membership.Role.COMPANY_OWNER}))
        history(action='company-owner.establish',organization=company,operator=operator,reason=reason,
            detail={'membership':str(target.pk),'verification_reference':verification_reference,'previous':previous,
                    'current':target.assigned_roles,'role_revision':target.role_revision})
    return target


def set_sign_in_policy(*, organization, policy, operator, reason):
    operator_account(operator)
    reason = checked_reason(reason)
    if policy not in Organization.SignInPolicy.values:
        raise ConsoleDenied('Unknown sign-in policy.')
    # docs/editions.md: only an extension's sign-in methods (``tenancy.sign_in.extension_methods``) switch a company to
    # provider-only sign-in. The open edition has no sign-in provider, so it refuses that policy and changes nothing.
    methods = None
    if policy == Organization.SignInPolicy.FEDERATED_ONLY:
        methods = extension_methods()
        if methods is None:
            from workspaces.extensions import NOT_OFFERED
            raise ConsoleDenied(NOT_OFFERED)
        methods.policy_allowed(organization, policy)
    with transaction.atomic():
        row = Organization.objects.select_for_update().get(pk=organization.pk)
        if row.sign_in_policy == policy:
            return False
        previous, row.sign_in_policy = row.sign_in_policy, policy
        row.save(update_fields=['sign_in_policy'])
        if methods is not None:
            methods.policy_saved(row, previous)
        SignInPolicyChange.objects.create(organization=row, operator=operator, reason=reason,
                                          previous=previous, current=policy)
    return True
