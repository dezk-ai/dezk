"""ADR 0209 phase 2: the page's relay endpoints for the assistant bots.

The member's open assistant page posts each `assistant_call` event that the
chat edge listed for it, and posts the signed answer back to the chat edge.
A POST under /company/ needs the signed-in session and a CSRF token, like
the assistant API. The
control plane builds the principal for each call from this session. Each
endpoint answers 404 while `ASSISTANT_BOTS_ENABLED` is off or the member does
not qualify for the kind. Application guards, not boundaries.

- `POST call/` with {event} or {event, rows}: the answer, a page read request,
  or another step that the side of an extension's kind gives.
- `GET state/?conversation=<id>`: the proposal cards of one assistant bot
  conversation, or what the side of the kind shows, from the control plane's
  own records.

An extension's kind may add its own routes for its own steps (docs/editions.md).

There is no routine registration: assistant routines stay control-plane runs
of an internal change outside any bot run (ADR 0209 section 7, amended 2026-10-23).
"""
import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from workspaces.assistant_contract import ADMIN

from . import assistant_bots
from .assistant_bots import CallRefused
from .views import selected

REQUEST_LIMIT = 256 * 1024


def _member(request, kind):
    member = selected(request)
    if not assistant_bots.enabled() or member is None or kind not in assistant_bots.qualifies(member):
        raise Http404
    return member


def _body(request):
    if len(request.body) > REQUEST_LIMIT:
        raise ValidationError('The request is too large.')
    try:
        body = json.loads(request.body)
    except ValueError:
        raise ValidationError('Invalid request.') from None
    if type(body) is not dict:
        raise ValidationError('Invalid request.')
    return body


def _refused(error):
    if error.code == 'not_found':
        raise Http404
    return JsonResponse({'error': str(error), 'code': error.code}, status=400)


def _call(request, kind):
    member = _member(request, kind)
    try:
        body = _body(request)
        if set(body) not in ({'event'}, {'event', 'rows'}):
            raise ValidationError('Invalid request.')
        return JsonResponse(assistant_bots.answer_call(member, kind, body['event'], body.get('rows')))
    except CallRefused as error:
        return _refused(error)
    except ValidationError as error:
        return JsonResponse({'error': error.messages[0]}, status=400)


@never_cache
@login_required
@require_http_methods(['POST'])
def admin_call(request):
    return _call(request, ADMIN)


def _state(request, kind):
    member = _member(request, kind)
    try:
        return JsonResponse(assistant_bots.conversation_state(member, kind, request.GET.get('conversation')))
    except CallRefused as error:
        return _refused(error)


@never_cache
@login_required
@require_http_methods(['GET'])
def admin_state(request):
    return _state(request, ADMIN)
