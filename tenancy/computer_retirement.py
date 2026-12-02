"""An operator retires one stopped computer on its host (owner, 2026-11-14).

The operator names the computer by the owner identifiers of the host's journal. A member's current
computer (the Workspace row of that membership) gets a new empty disk on the current system image,
so the member keeps a computer; any other computer is deleted. Both retire the old disk key, so
the computer's files are gone and cannot be restored. A running, held or busy computer is refused.

`plan` asks the host and changes nothing. `retire` gives the outcome fields of the audit sink's reservation
before the host effect and of the exact outcome after it, and gives the reason to the operator history writer
(an open tree keeps no history row).
These are operator actions under an operator identity; the host's store and its disk key
retirement are the effect. The checks here are application guards, not a security boundary.
"""
from uuid import UUID, uuid4

from django.conf import settings

from workspaces.service_rpc import rpc
from workspaces.firecracker import ProviderDenied
from workspaces.models import Workspace

from . import audit_sink
from .member_deletion import hold_reason
from .models import Membership, Organization
from .operator_actions import ConsoleDenied, checked_reason, operator_account, operator_history

ACTION = 'computer.retire'


def checked_owner(tenant, subject, workspace):
    try:
        return {name: str(UUID(str(value))) for name, value in
                (('tenant', tenant), ('subject', subject), ('workspace', workspace))}
    except ValueError:
        raise ConsoleDenied('Name the computer by its company, member and workspace identifiers.') from None


def mode_for(owner):
    """``reset`` for a member's current computer, ``delete`` for any other."""
    current = Workspace.objects.filter(subject_id=owner['subject']).values_list('pk', flat=True).first()
    return 'reset' if current is not None and str(current) == owner['workspace'] else 'delete'


def _checked(owner, operator):
    operator_account(operator)
    organization = Organization.objects.filter(pk=owner['tenant']).first()
    member = (None if organization is None else
              Membership.objects.filter(pk=owner['subject'], organization=organization).first())
    if member is None:
        raise ConsoleDenied('No member of that company has that identifier.')
    refusal = hold_reason(member)
    if refusal:
        raise ConsoleDenied(refusal)
    if not settings.DESKTOP_AUTHORITY_SOCKET:
        raise ConsoleDenied('This process has no host connection.')
    return organization


def _host(owner, operator, mode, command, *, inspect):
    request = {'action': 'computer_retire_inspect' if inspect else 'computer_retire', 'owner': owner,
               'actor': {'kind': 'operator', 'id': operator}, 'mode': mode,
               'command': {'command': command, 'confirmation': 'DELETE'}}
    value = rpc(settings.DESKTOP_AUTHORITY_SOCKET, request, expected_uid=settings.DESKTOP_AUTHORITY_UID, wait=90)
    statuses = ('completed', 'absent', 'ready', 'busy') if inspect else ('completed', 'absent', 'busy')
    if (type(value) is not dict or set(value) != {'status', 'command'} or value['command'] != command
            or value['status'] not in statuses):
        raise ProviderDenied('Exact computer retirement result required.')
    return value['status']


def plan(*, owner, operator):
    """What `retire` would do: ``{'mode', 'status'}``; ``ready`` means it would run. No effect."""
    _checked(owner, operator)
    mode = mode_for(owner)
    return {'mode': mode, 'status': _host(owner, operator, mode, str(uuid4()), inspect=True)}


def retire(*, owner, operator, reason):
    """Retire the computer; returns the host's status. Refuses before any effect unless it is ready."""
    reason = checked_reason(reason)
    composer, history = audit_sink.records(), operator_history()
    organization = _checked(owner, operator)
    if not audit_sink.enabled():
        raise ConsoleDenied('The audit sink is not configured, so the computer is kept.')
    mode, command = mode_for(owner), str(uuid4())
    status = _host(owner, operator, mode, command, inspect=True)
    if status != 'ready':
        raise ConsoleDenied(f'The host answered {status}; the computer is kept.')
    fields = {'tenant': owner['tenant'], 'operator': operator, 'workspace': owner['workspace'], 'mode': mode,
              'request': command}
    try:
        audit_sink.emit(audit_sink.composed(ACTION, {**fields, 'outcome': 'reserved'}, composer), required=True)
    except audit_sink.AuditUnavailable:
        raise ConsoleDenied('The audit sink refused the reservation, so the computer is kept.') from None
    try:
        status = _host(owner, operator, mode, command, inspect=False)
    except (ProviderDenied, OSError, ValueError):
        audit_sink.emit(audit_sink.composed(ACTION, {**fields, 'outcome': 'unknown'}, composer))
        raise ConsoleDenied('The host did not answer; the outcome is unknown. Run plan to read it.') from None
    audit_sink.emit(audit_sink.composed(
        ACTION, {**fields, 'outcome': 'succeeded' if status == 'completed' else 'failed'}, composer))
    if status == 'completed':
        history(action=ACTION, organization=organization, operator=operator, reason=reason,
                detail={'workspace': owner['workspace'], 'mode': mode, 'request': command})
    return status
