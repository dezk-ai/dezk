"""A security administrator reads and changes the company's sign-in
session limits. The browser names no company; each change is a new revision."""
import json

from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from workspaces.errors import ProviderDenied

from . import audit_sink
from .models import Membership
from .session_limits import ADMIN_ROLES, save_limits, view
from .views import selected


@never_cache
@require_http_methods(['GET', 'POST'])
def session_limits_api(request):
    member = selected(request) if request.user.is_authenticated else None
    if member is None or member.status != Membership.Status.ACTIVE or not member.has_any_role(ADMIN_ROLES):
        raise Http404
    if request.method == 'POST':
        try:
            value = json.loads(request.body or b'{}')
        except ValueError:
            value = None
        if (type(value) is not dict
                or not ({'idle_seconds', 'absolute_seconds', 'expected_revision'} <= set(value)
                        <= {'idle_seconds', 'absolute_seconds', 'max_concurrent_sessions', 'expected_revision'})):
            return JsonResponse({'error': 'Invalid sign-in session request.'}, status=400)
        try:
            kwargs = {}
            if 'max_concurrent_sessions' in value:
                kwargs['max_concurrent_sessions'] = value['max_concurrent_sessions']
            save_limits(member, idle_seconds=value['idle_seconds'], absolute_seconds=value['absolute_seconds'],
                        expected_revision=value['expected_revision'], **kwargs)
        except ValidationError as exc:
            return JsonResponse({'error': ' '.join(exc.messages)}, status=409)
        except (ProviderDenied, OSError, audit_sink.AuditUnavailable):
            return JsonResponse({'error': 'The change outcome is unconfirmed. Reload before trying again.'}, status=503)
    return JsonResponse(view(member.organization_id))
