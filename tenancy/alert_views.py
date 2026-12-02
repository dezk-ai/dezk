"""Authenticated web adapter for alerts (ADR 0097); pushes never run in Django.

The owner is always the session's selected membership; the page supplies only
its device identifier and the browser's subscription. These are application
guards over the existing session authorization.
"""
import hashlib
import json

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from workspaces.service_rpc import rpc
from workspaces.firecracker import ProviderDenied


def _call(fields):
    return rpc(settings.ALERT_NOTIFIER_SOCKET, fields, expected_uid=settings.ALERT_NOTIFIER_UID)


def _owner(request):
    from .views import selected
    member = selected(request)
    if member is None or not settings.ALERT_NOTIFIER_SOCKET:
        raise Http404
    return {'tenant': str(member.organization_id), 'subject': str(member.pk)}


def _session(request):
    return hashlib.sha256(request.session.session_key.encode()).hexdigest()


def _body(request):
    try:
        value = json.loads(request.body or b'{}')
    except ValueError:
        value = None
    if type(value) is not dict:
        raise Http404
    return value


def _answer(fields, unavailable='Alerts are unavailable right now.'):
    try:
        return JsonResponse(_call(fields))
    except (ProviderDenied, OSError):
        return JsonResponse({'error': unavailable}, status=409)


@never_cache
@login_required
@require_GET
def key(request):
    _owner(request)
    return _answer({'action': 'alerts.key'})


@never_cache
@login_required
@require_POST
def subscribe(request):
    owner, value = _owner(request), _body(request)
    if set(value) != {'device', 'subscription'}:
        return JsonResponse({'error': 'This device could not be registered.'}, status=400)
    return _answer({'action': 'alerts.register', 'owner': owner, 'device': value['device'],
                    'subscription': value['subscription'], 'session': _session(request)},
                   'This device could not be registered.')


@never_cache
@login_required
@require_POST
def unsubscribe(request):
    owner, value = _owner(request), _body(request)
    if set(value) != {'device'}:
        return JsonResponse({'error': 'This device could not be removed.'}, status=400)
    return _answer({'action': 'alerts.unregister', 'owner': owner, 'device': value['device']},
                   'This device could not be removed.')


@never_cache
@login_required
@require_GET
def history(request):
    owner = _owner(request)
    raw = request.GET.get('before')
    try:
        before = None if raw in (None, '') else int(raw)
    except ValueError:
        return JsonResponse({'error': 'Invalid cursor.'}, status=400)
    try:
        page = _call({'action': 'alerts.history', 'owner': owner, 'before': before})
    except (ProviderDenied, OSError):
        return JsonResponse({'error': 'Alerts are unavailable right now.'}, status=409)
    return JsonResponse(_named_reconnects(owner, page))


def _named_reconnects(owner, page):
    """ADR 0097 amendment 2026-10-11: a reconnect alert names the connection
    whose grant the provider refused. The grant handle stays on the server; an
    alert for a grant no longer the member's keeps the generic text."""
    from .models import ConnectorGrant
    events = page.get('events') if isinstance(page, dict) else None
    if type(events) is not list:
        return page
    handles = {event.get('grant') for event in events if isinstance(event, dict) and isinstance(event.get('grant'), str)}
    grants = {str(row.handle): row for row in ConnectorGrant.objects.filter(
        subject_id=owner['subject'], organization_id=owner['tenant'], handle__in=list(handles)[:64])} if handles else {}
    for event in events:
        if not isinstance(event, dict):
            continue
        grant = grants.get(event.pop('grant', None))
        if event.get('kind') == 'reconnect-required' and grant is not None:
            account = grant.account or grant.connection_label
            event['text'] = (f'Your {grant.get_provider_display()} connection {account} expired. '
                             'Reconnect it in Connections.')
    return page


@never_cache
@login_required
@require_POST
def mark_read(request):
    owner, value = _owner(request), _body(request)
    if set(value) != {'event'}:
        return JsonResponse({'error': 'Invalid alert.'}, status=400)
    try:
        return JsonResponse(_call({'action': 'alerts.read', 'owner': owner, 'event': value['event']}))
    except (ProviderDenied, OSError):
        raise Http404 from None


@never_cache
@login_required
@require_POST
def delete(request):
    owner, value = _owner(request), _body(request)
    if set(value) != {'event'}:
        return JsonResponse({'error': 'Invalid alert.'}, status=400)
    try:
        return JsonResponse(_call({'action': 'alerts.delete', 'owner': owner, 'event': value['event']}))
    except (ProviderDenied, OSError):
        raise Http404 from None


@never_cache
@login_required
@require_POST
def delete_all(request):
    owner, value = _owner(request), _body(request)
    if value:
        return JsonResponse({'error': 'Invalid alert request.'}, status=400)
    return _answer({'action': 'alerts.delete_all', 'owner': owner},
                   'Alerts could not be deleted right now.')


@never_cache
@login_required
@require_GET
def resolve(request, event):
    owner = _owner(request)
    try:
        return JsonResponse(_call({'action': 'alerts.resolve', 'owner': owner, 'event': str(event)}))
    except (ProviderDenied, OSError):
        # Another member's, an unknown or an expired alert looks the same.
        raise Http404 from None


def end_alerts(member, session_key=None):
    """Best effort: end a session's or a member's devices. A notifier that is
    down never blocks sign-out, a company switch or a suspension."""
    if not settings.ALERT_NOTIFIER_SOCKET or member is None:
        return False
    fields = {'action': 'alerts.end', 'owner': {'tenant': str(member.organization_id), 'subject': str(member.pk)}}
    if session_key:
        fields['session'] = hashlib.sha256(session_key.encode()).hexdigest()
    try:
        _call(fields)
        return True
    except (ProviderDenied, OSError):
        return False
