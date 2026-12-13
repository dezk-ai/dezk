"""Member-initiated VM repair and reset through the private host command channel."""

import json
import logging
import time
from uuid import UUID, uuid4, uuid5

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from workspaces.denials import CATALOG
from workspaces.service_rpc import rpc
from workspaces.errors import FreshnessUnavailable, ProviderDenied
from workspaces.models import Workspace

from . import audit_sink
from .capability_contract import Capability as C
from .models import Membership, Organization
from .views import selected


# A pending admin reset command is replayed only within this window.
PENDING_RESET_SECONDS = 300
# The kind of the reset's security record; the commercial composer makes the record from its outcome fields.
ACTION = 'membership.computer-reset'
# The closed host refusal codes whose catalog text an admin's reset notice shows.
RESET_REFUSALS = frozenset({'workspace-held'})


@never_cache
@require_POST
@login_required
def recover(request):
    member = selected(request)
    if member is None:
        raise Http404
    workspace = Workspace.objects.filter(subject=member).exclude(
        observed_state=Workspace.State.DELETED).first()
    if workspace is None:
        raise Http404
    try:
        value = json.loads(request.body) if request.content_type == 'application/json' and len(request.body) <= 1024 else None
        if not isinstance(value, dict) or set(value) != {'mode', 'command', 'confirmation'}:
            raise ValueError
        command = str(UUID(value['command']))
        if command != value['command'] or value['mode'] not in ('repair', 'reset', 'restart'):
            raise ValueError
        if value['confirmation'] != value['mode'].upper():
            raise ValueError
    except (TypeError, ValueError, KeyError, AttributeError, UnicodeError):
        return JsonResponse({'error': 'Confirm the selected VM recovery action.'}, status=400)
    if not settings.DESKTOP_AUTHORITY_SOCKET:
        return JsonResponse({'error': "Computer repair isn't available for your company yet. Ask whoever runs Dezk for your company."}, status=503)
    operation = {'action': 'member_vm_recovery',
                 'owner': {'tenant': str(member.organization_id), 'subject': str(member.pk),
                           'workspace': str(workspace.pk)},
                 'actor': {'kind': 'customer', 'id': str(request.user.pk)},
                 'command': value}
    try:
        result = rpc(settings.DESKTOP_AUTHORITY_SOCKET, operation, wait=90)
    except (ProviderDenied, OSError, TimeoutError) as exc:
        # The host's own log holds the reason; this names only the class and the RPC phase.
        logging.getLogger(__name__).warning('VM recovery outcome not confirmed: %s %s', type(exc).__name__,
                                            getattr(exc, 'rpc_phase', None) or '')
        return JsonResponse({'error': 'The VM recovery outcome is not confirmed. Retry the same request.'}, status=503)
    if (not isinstance(result, dict) or set(result) != {'status', 'mode', 'command'}
            or result['mode'] != value['mode'] or result['command'] != command
            or result['status'] not in ('completed', 'failed', 'in_progress', 'unresolved', 'busy')):
        return JsonResponse({'error': 'The VM recovery outcome is not confirmed. Retry the same request.'}, status=503)
    return JsonResponse(result, status=409 if result['status'] == 'busy' else 200 if result['status'] == 'completed' else 202)


def _people_notice(request, text):
    request.session['settings_notice'] = text
    request.session['settings_tab'] = 'people'
    return redirect('home')


def _member_name(user):
    return (user.get_full_name() or '').strip() or user.email or user.username


@never_cache
@require_POST
@login_required
def people_reset_computer(request):
    """A company admin with People resets another member's computer.

    Uses the same host reset path as member recovery (disk retired and wiped, same workspace row).
    Membership, roles, agents, connector grants and workspace-bound records stay.
    """
    from .member_deletion import hold_reason
    from .member_status import checked_target
    actor = selected(request)
    if actor is None or not actor.has_capability(C.PEOPLE):
        raise Http404
    # Note: the record composer resolves before any effect; a commercial tree without it refuses here.
    composer = audit_sink.records()
    raw_command = (request.POST.get('command') or '').strip()
    if raw_command:
        try:
            submitted_command = str(UUID(raw_command))
        except (TypeError, ValueError, AttributeError):
            return _people_notice(request, 'Invalid reset request.')
        if submitted_command != raw_command:
            return _people_notice(request, 'Invalid reset request.')
    else:
        submitted_command = str(uuid4())
    try:
        with transaction.atomic():
            Organization.objects.select_for_update().get(pk=actor.organization_id)
            actor = Membership.objects.select_for_update().get(
                pk=actor.pk, organization_id=actor.organization_id, status=Membership.Status.ACTIVE)
            if not actor.has_capability(C.PEOPLE):
                raise Http404
            target = checked_target(actor, request.POST.get('membership', ''), protect_last=False, allow_self=False)
            name = _member_name(target.user)
            if target.status == Membership.Status.DELETED:
                return _people_notice(request, f'{name} is deleted.')
            confirm = request.POST.get('confirm', '')
            email = (target.user.email or '').lower()
            if not isinstance(confirm, str) or not confirm.strip() or not email or confirm.strip().lower() != email:
                return _people_notice(request, "Type the member's email to confirm the reset.")
            reason = hold_reason(target)
            if reason:
                return _people_notice(request, reason)
            workspace = Workspace.objects.filter(subject=target).exclude(
                observed_state=Workspace.State.DELETED).first()
    except (ValueError, Membership.DoesNotExist) as exc:
        raise Http404 from exc
    except ValidationError as exc:
        return _people_notice(request, '; '.join(exc.messages))
    if workspace is None:
        return _people_notice(request, f'{name} has no computer to reset.')
    if not settings.DESKTOP_AUTHORITY_SOCKET:
        return _people_notice(request, "Computer reset isn't available for your company yet. Ask whoever runs Dezk for your company.")
    # Keep the pending command UUID in session per target until a terminal or refused reply so a
    # retry after "could not be confirmed" sends the same command, and bind it to this target via uuid5.
    # The entry expires after PENDING_RESET_SECONDS, so a later deliberate reset never replays an old
    # command whose completed result the host would report again without a new reset.
    target_key = str(target.pk)
    now = time.time()
    pending = {key: entry for key, entry in dict(request.session.get('pending_computer_resets') or {}).items()
               if isinstance(entry, dict) and isinstance(entry.get('command'), str)
               and isinstance(entry.get('at'), (int, float)) and 0 <= now - entry['at'] < PENDING_RESET_SECONDS}
    entry = pending.get(target_key)
    if entry is None:
        entry = {'command': submitted_command, 'at': now}
        pending[target_key] = entry
    request.session['pending_computer_resets'] = pending
    base_command = entry['command']
    command = str(uuid5(UUID(base_command), f'people-reset/{target.organization_id}/{target.pk}/{workspace.pk}'))

    def _clear_pending():
        current = dict(request.session.get('pending_computer_resets') or {})
        if current.pop(target_key, None) is not None:
            request.session['pending_computer_resets'] = current

    fields = {'tenant': str(target.organization_id), 'member': str(actor.pk), 'target': str(target.pk),
              'request': command}

    def _record(outcome, **options):
        audit_sink.emit(audit_sink.composed(ACTION, {**fields, 'outcome': outcome}, composer), **options)

    try:
        _record('reserved', required=True)
    except audit_sink.AuditUnavailable:
        return HttpResponse('The reset could not be started. Refresh before trying again.',
                            status=503, content_type='text/plain; charset=utf-8')
    operation = {'action': 'member_vm_recovery',
                 'owner': {'tenant': str(target.organization_id), 'subject': str(target.pk),
                           'workspace': str(workspace.pk)},
                 'actor': {'kind': 'customer', 'id': str(request.user.pk)},
                 'command': {'mode': 'reset', 'command': command, 'confirmation': 'RESET'}}
    try:
        result = rpc(settings.DESKTOP_AUTHORITY_SOCKET, operation, wait=90)
    except ProviderDenied as exc:
        if getattr(exc, 'rpc_phase', None) == 'response' and not isinstance(exc, FreshnessUnavailable):
            # A final host denial: the host judged this command, so a later reset starts a new one. A code of
            # RESET_REFUSALS gives its catalog text; any other code gives the reset's own text.
            _clear_pending()
            _record('refused')
            code = (getattr(exc, 'diagnostic', None) or {}).get('code')
            return _people_notice(request, CATALOG[code][1] if code in RESET_REFUSALS
                                  else f"{name}'s computer could not be reset now. Try again shortly.")
        logging.getLogger(__name__).warning('Admin VM reset outcome not confirmed: %s %s', type(exc).__name__,
                                            getattr(exc, 'rpc_phase', None) or '')
        _record('unknown')
        return _people_notice(request, f"The reset for {name}'s computer could not be confirmed. Try again shortly.")
    except (OSError, TimeoutError) as exc:
        logging.getLogger(__name__).warning('Admin VM reset outcome not confirmed: %s %s', type(exc).__name__,
                                            getattr(exc, 'rpc_phase', None) or '')
        _record('unknown')
        return _people_notice(request, f"The reset for {name}'s computer could not be confirmed. Try again shortly.")
    if (not isinstance(result, dict) or set(result) != {'status', 'mode', 'command'}
            or result['mode'] != 'reset' or result['command'] != command
            or result['status'] not in ('completed', 'failed', 'in_progress', 'unresolved', 'busy')):
        _record('unknown')
        return _people_notice(request, f"The reset for {name}'s computer could not be confirmed. Try again shortly.")
    status = result['status']
    if status in ('completed', 'busy', 'failed'):
        _clear_pending()
    outcome = {'completed': 'succeeded', 'busy': 'refused', 'failed': 'failed'}.get(status, 'unknown')
    _record(outcome)
    if status == 'completed':
        return _people_notice(request, f"{name}'s computer was reset. Their next turn starts on a fresh computer.")
    if status == 'busy':
        return _people_notice(request, f"{name}'s computer is busy with a running turn or open session. Try again when it is idle.")
    if status == 'failed':
        return _people_notice(request, f"{name}'s computer could not be reset now. Try again shortly.")
    return _people_notice(request, f"The reset for {name}'s computer is still in progress. Check back shortly.")
