"""Authenticated web adapter for MCP tool write approvals; no MCP call runs in Django.

The amendment of ADR 0127 for an internal issue. The member's own proposals are
listed and decided through the MCP connector service's call-log reader
socket, as the member this request authenticated. A nonce names a proposal
and authorizes nothing: the service accepts a decision only for the owner
named here, and any other nonce appears not to exist.

The member can remember an approval and remove a remembered one,
and a Company administrator can mark a waiting tool Read from its card through
the Connectors page's own save path.
"""
import json

from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from workspaces.service_rpc import RPC_MAX_RESPONSE_LIMIT, rpc
from workspaces.firecracker import ProviderDenied
from workspaces.models import Workspace

from .connector_log import configured_peer

UNAVAILABLE = 'This approval is unavailable or access has ended.'
AUDITED = ('mcp.write.decide', 'mcp.write.forget')


def configured():
    """Whether this deployment serves MCP write approvals to the web."""
    return configured_peer('mcp') is not None


def _owner(request):
    from .views import selected
    member = selected(request)
    workspace = Workspace.objects.filter(subject=member).first() if member else None
    if not member or not workspace or not configured():
        raise Http404
    return {'tenant': str(member.organization_id), 'subject': str(member.pk), 'workspace': str(workspace.pk)}


def _call(request, fields):
    owner = _owner(request)
    path, uid = configured_peer('mcp')
    audited = None
    if fields['action'] in AUDITED:
        # ADR 0103: a decision or a removed saved approval gives the outcome fields of its audit reservation
        # first; a refused reservation refuses it.
        from uuid import uuid4
        from .audit_sink import AuditUnavailable, composed, emit, records
        composer = records()
        audited = {'tenant': owner['tenant'], 'member': owner['subject'], 'nonce': fields.get('nonce'),
                   'rule': fields.get('rule'), 'approved': bool(fields['approved']) if 'approved' in fields else None,
                   'remember': bool(fields.get('remember')), 'request': uuid4().hex}
        try:
            emit(composed(fields['action'], {**audited, 'outcome': 'reserved'}, composer), required=True)
        except AuditUnavailable:
            return JsonResponse({'error': UNAVAILABLE}, status=409)
    try:
        result = rpc(path, {**fields, 'owner': owner}, expected_uid=uid, response_limit=RPC_MAX_RESPONSE_LIMIT)
    except (ProviderDenied, OSError):
        if audited is not None:
            emit(composed(fields['action'], {**audited, 'outcome': 'failed'}, composer))
        return JsonResponse({'error': UNAVAILABLE}, status=409)
    if audited is not None:
        emit(composed(fields['action'], {**audited, 'outcome': 'succeeded'}, composer))
    if fields['action'] == 'mcp.write.list':
        # A Company administrator's waiting card offers "Mark this tool Read".
        from .views import selected
        result = {**result, 'can_mark_read': _administrator(selected(request))}
    return JsonResponse(result)


def _administrator(member):
    from .catalog_access import require_catalog_administrator
    from django.core.exceptions import ValidationError
    try:
        require_catalog_administrator(member, 'Changing a tool requires a Company administrator.')
    except ValidationError:
        return False
    return True


@never_cache
@login_required
@require_GET
def pending(request):
    return _call(request, {'action': 'mcp.write.list'})


@never_cache
@login_required
@require_POST
def decide(request):
    try:
        if len(request.body) > 1024:
            raise ValueError
        value = json.loads(request.body)
        if (type(value) is not dict or set(value) - {'remember'} != {'nonce', 'revision', 'approved'}
                or type(value['nonce']) is not str or len(value['nonce']) > 64
                or type(value['revision']) is not int or value['revision'] < 1
                or type(value['approved']) is not bool or type(value.get('remember', False)) is not bool):
            raise ValueError
    except (ValueError, UnicodeError):
        return JsonResponse({'error': 'Invalid approval decision.'}, status=400)
    return _call(request, {'action': 'mcp.write.decide', **value})


@never_cache
@login_required
@require_POST
def forget(request):
    """Stop auto-approving one remembered MCP tool."""
    try:
        if len(request.body) > 256:
            raise ValueError
        value = json.loads(request.body)
        if type(value) is not dict or set(value) != {'rule'} or type(value['rule']) is not str or len(value['rule']) > 64:
            raise ValueError
    except (ValueError, UnicodeError):
        return JsonResponse({'error': 'Invalid saved approval removal.'}, status=400)
    return _call(request, {'action': 'mcp.write.forget', **value})


@never_cache
@login_required
@require_POST
def mark_read(request):
    """A Company administrator marks one enabled tool Read from its card. It is the
    Connectors page's save (`set_connector_operations`), so its authorization, revision and audit
    are the same; only this tool's class changes. Owner, 2026-11-14: the card's own
    waiting request then runs too, so the card's proposal is approved as marked Read."""
    from django.core.exceptions import ValidationError
    from .connector_endpoints import current_connector, set_connector_operations
    from .views import selected
    member = selected(request)
    if member is None or not _administrator(member):
        raise Http404
    try:
        if len(request.body) > 256:
            raise ValueError
        value = json.loads(request.body)
        if (type(value) is not dict or set(value) - {'nonce', 'revision'} != {'connector', 'tool'}
                or ('nonce' in value) != ('revision' in value)
                or type(value['connector']) is not str or len(value['connector']) > 32
                or type(value['tool']) is not str or len(value['tool']) > 128
                or 'nonce' in value and (type(value['nonce']) is not str or len(value['nonce']) > 64
                                         or type(value['revision']) is not int or value['revision'] < 1)):
            raise ValueError
    except (ValueError, UnicodeError):
        return JsonResponse({'error': 'Invalid tool change.'}, status=400)
    record = current_connector(member.organization, value['connector'])
    if record is None or record.kind != 'mcp' or value['tool'] not in record.operations:
        raise Http404
    try:
        record = set_connector_operations(member, record, list(record.operations), {value['tool']: 'read'})
    except ValidationError:
        return JsonResponse({'error': 'The tool could not be changed. Open Connectors and try again.'}, status=409)
    approved = False
    if 'nonce' in value:
        # The card's request was waiting for this decision; a card that expired or was decided stays as it is.
        try:
            approved = _call(request, {'action': 'mcp.write.decide', 'nonce': value['nonce'],
                                       'revision': value['revision'], 'approved': True,
                                       'marked_read': True}).status_code == 200
        except Http404:  # The tool is Read already; only the card's own approval is unavailable.
            pass
    return JsonResponse({'connector': record.label, 'tool': value['tool'], 'effect': record.effects[value['tool']],
                         'approved': approved})
