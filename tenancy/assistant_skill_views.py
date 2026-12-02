"""ADR 0241 amendment: the Skills view of the host assistants' panel."""
import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import assistant_routines, assistant_skill_choices as choices
from .views import selected


def _skills(request, assistant):
    member = selected(request)
    # The host assistants' own rule, as for Routines. The assistant bots setting is another feature.
    if not assistant_routines.can_use(member, assistant):
        raise Http404
    if request.method == 'POST':
        try:
            body = json.loads(request.body)
            action, name = body['action'], body['name']
        except (KeyError, TypeError, ValueError):
            raise Http404 from None
        if action not in ('add', 'update', 'remove') or type(name) is not str:
            raise Http404
        try:
            (choices.remove if action == 'remove' else choices.choose)(member, assistant, name)
        except ValidationError as exc:
            return JsonResponse({**choices.listing(member, assistant), 'refused': '; '.join(exc.messages)})
    return JsonResponse(choices.listing(member, assistant))


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def admin_skills(request):
    return _skills(request, 'admin')
