"""Delete members and free their computers (ADR 0150 slices 2 and 3).

People deletes a suspended member; an extension may delete members of its own.
Either way the deletion is recorded before any host
effect, and then the host is sent one command per member, derived from the
membership so every retry repeats it. A busy or unreachable host leaves the
computer pending; the hourly sweep (:func:`start_hourly_sweep`) and People's retry
ask again.

Extensions may route deletion, freeing, and sweeps through ``authority.write``, and may supply hold checks
(:func:`hold_reason`, ``tenancy.record_purges.record_holds``). In the open edition no holds are placed and
startup refuses a database with placed hold rows (``tenancy.record_purges.refuse_placed_holds``).
"""
import logging
import threading
import time
from uuid import NAMESPACE_URL, uuid5

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from workspaces.service_rpc import rpc
from workspaces.errors import ProviderDenied
from workspaces.models import Workspace

from . import audit_sink
from .models import Membership
from .authority_write_hooks import authority_change, reserve, routed_write

# Stored actor label for system-initiated member deletions.
DIRECTORY = 'directory'
SWEEP_LIMIT = 200
SWEEP_SECONDS = 3600
SWEEP_START_SECONDS = SWEEP_RETRY_SECONDS = 300  # The host is not ready at worker start.
log = logging.getLogger(__name__)


def command_for(member):
    return str(uuid5(NAMESPACE_URL, f'agent-platform:member-delete:{member.pk}'))


def hold_reason(member):
    """Why a hold refuses deleting this member, or None. The part answers None or a non-empty text; another answer
    refuses (``EditionRefused``), so a caller that tests the reason for truth never lets a hold go."""
    # Only an extension places holds; its part names the hold that refuses.
    from .record_purges import record_holds
    holds = record_holds()
    if holds is None:
        return None
    from workspaces.extensions import exact
    return exact(holds.member_hold_reason(member), 'refusal', 'the hold reason of a member')


def checked_confirmation(member, confirm):
    if member.status != Membership.Status.SUSPENDED:
        raise ValidationError('Suspend the member before deleting them.')
    if not isinstance(confirm, str) or not confirm.strip() or confirm.strip().lower() != (member.user.email or '').lower():
        raise ValidationError("Type the member's email to confirm the deletion.")


@routed_write
def delete_member(actor, target_id, confirm):
    """People's outer deletion service; the current membership owns the action."""
    from .capability_contract import Capability as C
    from .member_status import checked_target
    from .models import Organization
    with authority_change(), transaction.atomic():
        Organization.objects.select_for_update().get(pk=actor.organization_id)
        actor = Membership.objects.select_for_update().get(pk=actor.pk, organization_id=actor.organization_id,
                                                          status=Membership.Status.ACTIVE)
        if not actor.has_capability(C.PEOPLE):
            raise Membership.DoesNotExist
        target = checked_target(actor, target_id)
        if target.status == Membership.Status.DELETED:
            return target, False
        checked_confirmation(target, confirm)
        mark_deleted(target, actor=actor)
        from .rooms import remove_member_bots_everywhere
        remove_member_bots_everywhere(target, actor=actor)
        return target, True


@routed_write
def mark_deleted(member, *, actor):
    """Inside the caller's transaction: a suspended member becomes deleted.
    A routed writer (``authority.write``) may write the change itself."""
    checked_deletion(member)
    reserve('member_deleted', member)
    member.status, member.deleted_at = Membership.Status.DELETED, timezone.now()
    member.save(update_fields=['status', 'deleted_at'])
    deletion_recorded(member, actor)


def checked_deletion(member):
    """Refuse the deletion of a member who is not suspended, or whom a hold covers."""
    if member.status != Membership.Status.SUSPENDED:
        raise ValidationError('Suspend the member before deleting them.')
    reason = hold_reason(member)
    if reason:
        raise ValidationError(reason)


def deletion_recorded(member, actor):
    """A person's deletion is a membership change naming them."""
    from .models import MembershipChange
    MembershipChange.objects.create(organization_id=member.organization_id, membership=member, actor=actor,
                                    field=MembershipChange.Field.STATUS, previous=Membership.Status.SUSPENDED,
                                    current=Membership.Status.DELETED)


def computer_freed(member):
    """True when the member has no computer left to free."""
    workspace = Workspace.objects.filter(subject=member).first()
    return workspace is None or workspace.observed_state == Workspace.State.DELETED


def _record_workspace_state(workspace, field, *, member, composer, actor=None):
    """Archive SQL intent or observation; never call the host while locked. The caller resolved the record
    ``composer`` (:func:`audit_sink.records`) before any effect."""
    with authority_change(), transaction.atomic():
        current = Workspace.objects.select_for_update().get(pk=workspace.pk, subject=member)
        if getattr(current, field) == Workspace.State.DELETED:
            return
        key = {'desired_state': 'desired', 'observed_state': 'observed'}[field]
        reserve('workspace_state', current, key)
        Workspace.objects.filter(pk=current.pk, subject=member).update(**{field: Workspace.State.DELETED})
        if field == 'observed_state':
            audit_sink.reserve_then_record(audit_sink.composed('member.computer-deleted', {
                'tenant': str(member.organization_id), 'member': str(member.pk),
                'by': str(actor.pk) if actor is not None else None}, composer))


@routed_write
def free_computer(member, actor=None, *, socket=None):
    """'freed' or 'pending'; never raises for a host that cannot answer now."""
    composer = audit_sink.records()
    if member.status != Membership.Status.DELETED:
        raise ValueError('Only a deleted member\'s computer is freed.')
    workspace = Workspace.objects.filter(subject=member).first()
    if workspace is None or workspace.observed_state == Workspace.State.DELETED:
        return 'freed'
    # Even an already-recorded request must verify current source authority
    # before another host call. A captured local state cannot authorize retry.
    try:
        _record_workspace_state(workspace, 'desired_state', member=member, composer=composer, actor=actor)
    except ProviderDenied:
        return 'pending'
    socket = socket or settings.DESKTOP_AUTHORITY_SOCKET
    if not socket:
        return 'pending'
    command = command_for(member)
    operation = _delete_operation(member, workspace, actor)
    try:
        result = rpc(socket, operation, wait=120)
    except (ProviderDenied, OSError, TimeoutError):
        return 'pending'
    if (not isinstance(result, dict) or set(result) != {'status', 'command'} or result['command'] != command
            or result['status'] not in ('completed', 'absent', 'busy')):
        return 'pending'
    if result['status'] == 'busy':
        return 'pending'
    try:
        _record_workspace_state(workspace, 'observed_state', member=member, composer=composer, actor=actor)
    except ProviderDenied:
        return 'pending'
    return 'freed'


def _delete_operation(member, workspace, actor):
    return {'action': 'member_delete',
                 'owner': {'tenant': str(member.organization_id), 'subject': str(member.pk),
                           'workspace': str(workspace.pk)},
                 'actor': ({'kind': 'customer', 'id': str(actor.user_id)} if actor is not None
                           else {'kind': 'system', 'id': DIRECTORY}),
                 'command': {'command': command_for(member), 'confirmation': 'DELETE'}}


@routed_write
def sweep(*, socket=None, limit=SWEEP_LIMIT):
    """Retry every deleted member's pending computer. Nothing raises.
    A writer that an extension routes the sweep to (``authority.write``) may add its own deletions to the counts.
    It resolves the record composer (``audit_sink.records``) before the first member."""
    audit_sink.records()
    result = {'deleted': 0, 'held': 0, 'freed': 0, 'pending': 0}
    deleted = Membership.objects.filter(status=Membership.Status.DELETED, pk__in=Workspace.objects.exclude(
        observed_state=Workspace.State.DELETED).values('subject_id'))
    for member in deleted.order_by('deleted_at')[:limit]:
        result[free_computer(member, socket=socket)] += 1
    return result


def retire_grants(grants):
    """End each of these active or revoking connector grants; an extension may wrap ``grant.retiring`` to also revoke
    a grant at its provider. A grant that cannot be retired stays pending so the sweep retries it. Shared by the
    member sweep and password recovery."""
    from workspaces.edition import EditionRefused
    from workspaces.extensions import required_around
    from .views import revoke_token_grant
    result = {'grants_revoked': 0, 'grants_pending': 0}
    retire = required_around('grant.retiring', revoke_token_grant)
    for grant in grants:
        try:
            done = retire(grant)
        except EditionRefused:
            raise
        except Exception as exc:  # noqa: BLE001 - one grant's failure must not skip later grants
            log.warning('Connector grant retirement failed: %s', type(exc).__name__)
            done = False
        result['grants_revoked' if done else 'grants_pending'] += 1
    return result


def revoke_deleted_grants(*, limit=SWEEP_LIMIT):
    """End each active connector grant of a deleted member and each revoking grant awaiting retirement
    (``retire_grants``); the next sweep retries any grant that stays unconfirmed."""
    from django.db.models import Q
    from .models import ConnectorGrant
    return retire_grants(
        ConnectorGrant.objects.filter(
            Q(status=ConnectorGrant.Status.REVOKING)
            | Q(status=ConnectorGrant.Status.ACTIVE, subject__status=Membership.Status.DELETED)
        ).select_related('subject').order_by('pk')[:limit]
    )


def erase_deleted_member_records(*, limit=SWEEP_LIMIT):
    """Run the ``member.erasing`` hooks for deleted members: {} in an open tree, which has none; a tree with
    extensions that lacks its hook refuses (``EditionRefused``)."""
    from .member_hooks import erase_deleted
    return erase_deleted(limit=limit)


def scheduled_sweep():
    """One hourly pass with this process's own audit sink and desktop
    authority settings. Without both, nothing changes: a deletion
    must reserve its audit record, and a freed computer needs the host. An open
    tree's audit sink is its in-process NullAudit (docs/editions.md decision 5), so
    there the audit is always enabled and only the desktop authority is needed."""
    if not audit_sink.enabled() or not settings.DESKTOP_AUTHORITY_SOCKET:
        log.warning('Member sweep refused: audit sink or desktop authority is not configured.')
        return None
    # Audit 17 (P2H-9): each step runs on its own, so a step that fails does not stop the later ones. A refusal
    # of a tree with extensions that lacks a guard hook (EditionRefused) is logged as an error with its text, never
    # swallowed; the pass then answers None, and the next pass retries every step.
    from workspaces.edition import EditionRefused
    result, failed = {}, False
    for name, step in (('computers', lambda: sweep(socket=settings.DESKTOP_AUTHORITY_SOCKET)),
                       ('grants', revoke_deleted_grants), ('records', erase_deleted_member_records)):
        try:
            result.update(step())
        except EditionRefused as exc:
            log.error('Member sweep %s refused: %s', name, exc)
            failed = True
        except Exception as exc:  # noqa: BLE001 - the next hour retries
            log.warning('Member sweep %s failed: %s', name, type(exc).__name__)
            failed = True
    if failed:
        # The counts of the steps that ran stay in the log.
        log.warning('Member sweep partial: %s', ' '.join(f'{key}={value}' for key, value in sorted(result.items())))
        return None
    if any(result.values()):
        log.warning('Member sweep: %s', ' '.join(f'{key}={value}' for key, value in sorted(result.items())))
    return result


def share_store_reconcile():
    """Once an hour, delete the stored copies of shares that ended (``reconcile_store``, which also stops
    the file shares that have no stored copy where an extension gives that part). Without the audit sink or the
    store, nothing changes. A refusal of a tree with extensions that lacks the part (``EditionRefused``) changes
    nothing and is logged as an error with its text; the sweep thread keeps running, and the next pass retries."""
    from workspaces.edition import EditionRefused
    from .published_pages import reconcile_store
    if not audit_sink.enabled() or not getattr(settings, 'SHARE_STORE_ROOT', ''):
        return None
    try:
        return reconcile_store()
    except EditionRefused as exc:
        log.error('Share store reconcile refused: %s', exc)
        return None
    except Exception as exc:  # noqa: BLE001 - the next hour retries
        log.warning('Share store reconcile failed: %s', type(exc).__name__)
        return None


def start_hourly_sweep(*, interval=SWEEP_SECONDS, retry=SWEEP_RETRY_SECONDS, first=SWEEP_START_SECONDS,
                       sleep=time.sleep):
    """ADR 0150 slice 3 on its own thread of the supervised worker that starts it, so a
    slow host answer never delays the other work of that worker. The first pass waits for
    the host, and a computer still pending is asked again after ``retry``."""
    def loop():
        from django.db import close_old_connections
        sleep(first)
        while True:
            result = None
            close_old_connections()
            try:
                result = scheduled_sweep()
                share_store_reconcile()
            except Exception as exc:  # noqa: BLE001 - keep the hourly sweep thread alive
                log.warning('Member sweep pass failed: %s', type(exc).__name__)
            finally:
                close_old_connections()
            sleep(retry if result and (result.get('pending') or result.get('grants_pending')) else interval)
    thread = threading.Thread(target=loop, name='member-sweep', daemon=True)
    thread.start()
    return thread
