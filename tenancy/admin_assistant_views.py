"""ADR 0155: the Admin drawer's assistant API.

GET reads the administrator's newest open conversation and the closed list of
starter-prompt areas that the administrator's current capabilities admit. POST
sends a message, answers the reads the panel performed from the node, or
starts a new conversation. Only the conversation's
own administrator reaches it; a POST under /company/ needs a CSRF token
like other company settings. Application guards.
"""
import json

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .admin_assistant import answer, areas, say, start_new, view
from .admin_command_service import MembershipPrincipal
from .admin_commands import ADMIN_CAPABILITIES, AdminCommandError, Failure
from .models import AdminConversation
from .views import selected

REQUEST_LIMIT = 256 * 1024


def available(member):
    from .capabilities import capabilities
    return bool(settings.ADMIN_ASSISTANT_ENABLED and member is not None
                and capabilities(member) & ADMIN_CAPABILITIES)


def model():
    from .admin_round_client import ServiceModelRound
    return ServiceModelRound()


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def assistant_api(request):
    member = selected(request)
    if not available(member):
        raise Http404
    if request.method == 'GET':
        from .capabilities import capabilities
        newest = AdminConversation.objects.filter(membership=member, closed_at__isnull=True).order_by('-updated_at').first()
        shown = view(newest) if newest is not None else {
            'conversation': None, 'messages': [], 'proposals': [], 'pending': [], 'running': False}
        from .model_selection import company_model_name
        # The starter-prompt areas, from the member's current capabilities on the server.
        # The About section names the company model the assistant uses.
        return JsonResponse({**shown, 'areas': areas(capabilities(member)), 'model': company_model_name(member.organization)})
    if len(request.body) > REQUEST_LIMIT:
        return JsonResponse({'error': 'The request is too large.'}, status=413)
    try:
        body = json.loads(request.body)
    except ValueError:
        return JsonResponse({'error': 'Invalid request.'}, status=400)
    principal = MembershipPrincipal(member)
    try:
        if type(body) is dict and set(body) <= {'conversation', 'message'} and 'message' in body:
            return JsonResponse(say(principal, member, model(), body['message'], body.get('conversation')))
        if type(body) is dict and set(body) == {'conversation', 'results'}:
            return JsonResponse(answer(principal, member, model(), body['conversation'], body['results']))
        if type(body) is dict and set(body) == {'conversation', 'new'} and body['new'] is True:
            from .capabilities import capabilities
            return JsonResponse({**start_new(member, body['conversation']), 'areas': areas(capabilities(member))})
    except AdminCommandError as error:
        if error.code is Failure.NOT_FOUND:
            raise Http404 from None
        return JsonResponse({'error': str(error)}, status=400)
    except ValueError:
        return JsonResponse({'error': 'Invalid request.'}, status=400)
    return JsonResponse({'error': 'Invalid request.'}, status=400)
