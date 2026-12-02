"""The approver's decision on an egress access request (ADR 0120).

The company Network tab lists the tenant's pending requests; an administrator
who holds a network role approves or rejects one here. The decision itself is
`tenancy.egress_requests.approve` or `reject`: an application guard that
creates the same group grant the administrator could write by hand, bounded by
the company ceiling and the revision delta. The actor is the selected active
membership of the signed-in user, never a posted identity.
"""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .egress_requests import NETWORK_ROLES, approve, reject
from .models import EgressAccessRequest, Team
from .views import selected

DECISIONS = ('approve', 'reject')
MAX_FIELD = 64


def _text(post, name, limit):
    value = post.get(name, '')
    if not isinstance(value, str) or len(value) > limit:
        raise ValidationError(f'The {name} field is invalid.')
    return value.strip()


def _decide(member, post):
    """Apply the posted decision; returns the notice text."""
    request_id = _text(post, 'request_id', MAX_FIELD)
    decision = _text(post, 'decision', MAX_FIELD)
    note = _text(post, 'note', EgressAccessRequest.MAX_NOTE)
    if decision not in DECISIONS:
        raise ValidationError('Choose approve or reject.')
    if decision == 'reject':
        reject(member, request_id, note=note)
        return 'Egress request rejected.'
    revision = _text(post, 'network_revision', MAX_FIELD)
    if not revision.isdigit():
        raise ValidationError('The network revision is missing.')
    team = _text(post, 'team', MAX_FIELD) or None
    row = approve(member, request_id, note=note, expected_network_revision=int(revision), team=team)
    group = Team.objects.filter(pk=row.team_id, organization_id=member.organization_id).first()
    return (f'Egress request approved: {row.destination} granted to '
            f'{group.name if group else "the group"} in revision {row.granted_revision}.')


@never_cache
@require_POST
@login_required
def decide(request):
    member = selected(request)
    if member is None or not member.has_any_role(NETWORK_ROLES):
        raise Http404
    try:
        text, ok = _decide(member, request.POST), True
    except ValidationError as exc:
        text, ok = '; '.join(exc.messages), False
    if 'application/json' in request.headers.get('Accept', ''):
        # The Network tab decides in place and applies the fresh snapshot: a
        # reload reset the open tab and the scroll (2026-10-11). A plain form
        # post still lands on the Network tab with the notice.
        from .views import network_panel_snapshot
        return JsonResponse({'ok': ok, 'text': text, 'network': network_panel_snapshot(member)})
    request.session['network_notice'] = text
    request.session['settings_tab'] = 'network'
    return redirect('home')
