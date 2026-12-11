"""Suspend and reactivate a membership (ADR 0082, ADR 0150).

The People page and the administrative assistant (ADR 0155) share these
rules. The caller holds the company and actor row locks. A suspended
member's sessions end on the publisher's next cycle, their bots leave every
room, and after commit their alerts end and their apps stop. Deletion stays
on the People page. These are application guards.
"""
from uuid import UUID

from django.core.exceptions import ValidationError
from .capability_contract import Capability as C
from .models import Membership
from .authority_write_hooks import authority_change, revoked, routed_write


def checked_target(actor, target_id, *, protect_last=True, allow_self=False):
    """The membership an action names: the actor's own company, never the
    actor's own membership, and never the company's last active owner or
    security administrator. A foreign or unknown target raises
    Membership.DoesNotExist."""
    target = Membership.objects.select_for_update().get(pk=UUID(str(target_id)), organization=actor.organization)
    if Membership.Role.COMPANY_OWNER in target.assigned_roles and not actor.has_role(Membership.Role.COMPANY_OWNER):
        raise ValidationError('Only a company owner manages another owner.')
    if not actor.has_capability(C.ROLES) and set(target.assigned_roles) - {'member'}:
        raise ValidationError('A Company owner or Security administrator manages privileged memberships.')
    if target.pk == actor.pk and not allow_self:
        raise ValidationError('Your own membership is changed by another security administrator.')
    from .role_authoring import active_role_members
    if (protect_last and target.has_role(Membership.Role.COMPANY_OWNER)
            and not active_role_members(actor.organization, [Membership.Role.COMPANY_OWNER]).exclude(pk=target.pk).exists()):
        raise ValidationError('Add another active company owner first.')
    if (protect_last and target.has_role(Membership.Role.SECURITY_ADMIN) and target.status == Membership.Status.ACTIVE
            and not active_role_members(actor.organization, [Membership.Role.SECURITY_ADMIN]).exclude(pk=target.pk).exists()):
        raise ValidationError('The last active security administrator keeps the role; add another first.')
    return target


def checked_status(target, status):
    """Refuse a status that People does not set, a deleted member, or activating an un-onboarded membership."""
    if status not in (Membership.Status.SUSPENDED, Membership.Status.ACTIVE):
        raise ValidationError('Choose suspend or reactivate.')
    if target.status == Membership.Status.DELETED:
        raise ValidationError('This member is deleted. Invite them again to give them a new computer.')
    if status == Membership.Status.ACTIVE and target.status in (
            Membership.Status.PROVISIONED, Membership.Status.SETUP):
        raise ValidationError('This member must complete sign-in setup before becoming active.')


@routed_write
def change_member_status(actor, target_id, status):
    """People's outer service; trusted membership supplies company and actor.
    A writer that an extension routes this write to (``authority.write``) may do it in place of this path."""
    from django.db import transaction
    from .models import Organization
    with authority_change(), transaction.atomic():
        Organization.objects.select_for_update().get(pk=actor.organization_id)
        actor = Membership.objects.select_for_update().get(pk=actor.pk, organization_id=actor.organization_id,
                                                          status=Membership.Status.ACTIVE)
        if not actor.has_capability(C.PEOPLE):
            raise Membership.DoesNotExist
        target = checked_target(actor, target_id)
        changed = set_member_status(actor, target, status)
        return target, changed


@routed_write
def set_member_status(actor, target, status):
    """Suspend or reactivate a checked target inside the caller's transaction.
    A routed writer (``authority.write``) may write more fields of the status change, or write into its own plan."""
    checked_status(target, status)
    if target.status == status:
        return False
    previous = target.status
    target.status = str(status)
    target.save(update_fields=['status'])
    status_recorded(actor, target, previous, status)
    return True


def status_recorded(actor, target, previous, status):
    """The record of a status change, and the end of a suspended member's access, in the caller's transaction."""
    from .models import MembershipChange
    MembershipChange.objects.create(organization=actor.organization, membership=target, actor=actor,
                                    field=MembershipChange.Field.STATUS, previous=previous, current=status)
    if status != Membership.Status.ACTIVE:
        # ADR 0133: a suspended owner's bots leave every room; their rooms stay.
        from .rooms import remove_member_bots_everywhere
        remove_member_bots_everywhere(target, actor=actor)
        # robust: a follow-up failure never skips a caller's later callback,
        # such as the administrative assistant's succeeded audit.
        revoked(target)


def suspended(target):
    """After commit: end the suspended member's web sessions and alerts, and stop their apps.

    Each step runs even when the other fails. An app stop that is not
    confirmed is reported here, as the other revocation paths report theirs.
    The next device or app policy change retries it through
    revoke_unpermitted_apps, which stops every inactive member's apps.
    Returns the apps whose stop is unconfirmed."""
    from .alert_views import end_alerts
    from .inbound_apps import stop_member_apps
    from .session_end import end_web_sessions
    # Sessions now last up to 30 days, so a suspension ends them at once.
    try:
        end_web_sessions(target)
    except Exception as error:  # noqa: BLE001 - a follow-up never undoes the committed suspension
        print(f'Suspended member session end failed: {type(error).__name__}', flush=True)
    try:
        end_alerts(target)
    except Exception as error:  # noqa: BLE001 - a follow-up never undoes the committed suspension
        print(f'Suspended member alert end failed: {type(error).__name__}', flush=True)
    try:
        failed = stop_member_apps(target)
    except Exception as error:  # noqa: BLE001
        print(f'Suspended member app stop failed: {type(error).__name__}', flush=True)
        return None
    if failed:
        print(f'Suspended member app stop unconfirmed: count={len(failed)}', flush=True)
    return failed
