"""The retention period read and write (ADR 0147 slice 4): a security
administrator's own company only. The browser names no company, and every
change carries a reason.

docs/editions.md (owner decision of 2026-11-25): an extension may give record holds.
Their view fields, request shapes and changes come from that extension
(:func:`_holds`). The open edition has none: its answer holds no hold
field, and it refuses a hold request as an invalid request."""
import json

from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from workspaces.firecracker import ProviderDenied

from . import audit_sink
from .models import Membership
from .people import display_name
from .retention import ADMIN_ROLES, MINIMUM_DAYS, current, maximum_days, save_period
from .views import selected


def _name(member):
    return display_name(member.user) if member is not None else ''


def _holds():
    """The record holds of an extension (a named part of the providers registry), or None in the open edition. An
    edition with extensions and without the part refuses."""
    from workspaces.extensions import provided
    return provided('hold_rules')


def _view(organization, holds):
    policy = current(organization)
    view = {
        'schema': 1,
        'revision': None if policy is None else policy.revision,
        'conversation_days': None if policy is None else policy.conversation_days,
        'changed_at': None if policy is None else policy.created_at.isoformat(),
        'changed_by': None if policy is None else _name(policy.created_by),
        'minimum_days': MINIMUM_DAYS, 'maximum_days': maximum_days(organization),
    }
    if holds is not None:
        view.update(holds.view(organization))
    return view


SHAPES = {'period': {'action', 'conversation_days', 'reason', 'expected_revision'}}


@never_cache
@require_http_methods(['GET', 'POST'])
def retention_api(request):
    member = selected(request) if request.user.is_authenticated else None
    if member is None or member.status != Membership.Status.ACTIVE or not member.has_any_role(ADMIN_ROLES):
        raise Http404
    holds = _holds()
    if request.method == 'POST':
        try:
            value = json.loads(request.body or b'{}')
        except ValueError:
            value = None
        action = value.get('action') if type(value) is dict else None
        shapes = SHAPES if holds is None else {**SHAPES, **holds.SHAPES}
        if type(value) is not dict or shapes.get(action) != set(value):
            return JsonResponse({'error': 'Invalid retention request.'}, status=400)
        try:
            if action == 'period':
                save_period(member, conversation_days=value['conversation_days'], reason=value['reason'],
                            expected_revision=value['expected_revision'])
            else:
                holds.change(member, value)
        except ValidationError as exc:
            return JsonResponse({'error': ' '.join(exc.messages)}, status=409)
        except (ProviderDenied, OSError, audit_sink.AuditUnavailable):
            return JsonResponse({'error': 'Retention change outcome is unconfirmed. Reload before trying again.'}, status=503)
    return JsonResponse(_view(member.organization, holds))
