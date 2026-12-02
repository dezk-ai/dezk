"""The Routines API of the assistants.

GET lists the member's own routines of one assistant with the starters that
their current access allows and a cost estimate; GET with a routine reads
its results. POST creates, edits, pauses, resumes, deletes, or asks for a
run now. Only a member who can use the assistant reaches it, and only their
own routines exist for them; any other routine answers 404. A POST under
/company/ needs a CSRF token like other company settings. The member comes
from the session, never from the request.
Application guards, not a boundary.
"""
import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from . import assistant_routines as routines
from .models import AssistantRoutine
from .views import selected

REQUEST_LIMIT = 64 * 1024
ACTIONS = {
    'create': {'action', 'name', 'prompt', 'schedule'},
    'edit': {'action', 'routine', 'revision', 'name', 'prompt', 'schedule'},
    'pause': {'action', 'routine'}, 'resume': {'action', 'routine'}, 'delete': {'action', 'routine'},
    'run_now': {'action', 'routine'},
}


def _member(request, assistant):
    member = selected(request)
    if not routines.can_use(member, assistant):
        raise Http404
    return member


def _error(error):
    if isinstance(error, routines.RoutineError) and error.not_found:
        raise Http404
    message = error.messages[0] if isinstance(error, ValidationError) else str(error)
    return JsonResponse({'error': message}, status=400)


def _routines(request, assistant):
    member = _member(request, assistant)
    if request.method == 'GET':
        return JsonResponse(routines.listing(member, assistant))
    if len(request.body) > REQUEST_LIMIT:
        return JsonResponse({'error': 'The request is too large.'}, status=413)
    try:
        body = json.loads(request.body)
    except ValueError:
        body = None
    if type(body) is not dict or set(body) != ACTIONS.get(body.get('action'), ()):
        return JsonResponse({'error': 'Invalid request.'}, status=400)
    action = body['action']
    try:
        if action == 'create':
            routine = routines.create(member, assistant, body)
        elif action == 'edit':
            routine = routines.edit(member, assistant, body['routine'], body['revision'], body)
        elif action == 'delete':
            routines.delete(member, assistant, body['routine'])
            return JsonResponse({'deleted': True})
        else:
            routine = {'pause': routines.pause, 'resume': routines.resume, 'run_now': routines.run_now}[action](
                member, assistant, body['routine'])
    except (ValidationError, routines.RoutineError) as error:
        return _error(error)
    return JsonResponse({'routine': routines.summary(routine)})


def _results(request, assistant, identifier):
    member = _member(request, assistant)
    try:
        return JsonResponse(routines.results(member, assistant, identifier))
    except routines.RoutineError:
        raise Http404 from None


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def admin_routines(request):
    return _routines(request, AssistantRoutine.Assistant.ADMIN)


@never_cache
@login_required
@require_GET
def admin_routine(request, identifier):
    return _results(request, AssistantRoutine.Assistant.ADMIN, identifier)
