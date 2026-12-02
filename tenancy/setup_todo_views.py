"""The Admin Overview setup to-do list, read and changed by a member
of the selected company. The browser names no company."""
import json

from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .setup_todos import act, summary
from .views import selected


@never_cache
@require_http_methods(['GET', 'POST'])
def setup_todos_api(request):
    member = selected(request) if request.user.is_authenticated else None
    if member is None:
        raise Http404
    if request.method == 'POST':
        try:
            value = json.loads(request.body or b'{}')
        except ValueError:
            value = None
        if type(value) is not dict or set(value) != {'step', 'action'}:
            return JsonResponse({'error': 'Invalid setup step request.'}, status=400)
        try:
            act(member, value['step'], value['action'])
        except ValidationError as exc:
            return JsonResponse({'error': ' '.join(exc.messages)}, status=409)
    try:
        return JsonResponse(summary(member))
    except ValidationError:
        raise Http404 from None
