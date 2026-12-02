"""ADR 0178: the people of the company activity view, read by an Activity viewer.

The chat edge has no access to this database, so the page reads each
member's presence here and the bots' states from the content service.
Presence is the newest sign-in session stamp of each active member; no
history is kept. With presence off, people are listed without a state.
An application guard, not a security boundary: the ACTIVITY check is the gate.
"""
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .capability_contract import Capability as C
from .models import Membership
from .presence import last_seen_by_membership

ACTIVE_SECONDS = 5 * 60
IDLE_SECONDS = 30 * 60
RULES = {
    'active': 'Seen within the last 5 minutes.',
    'idle': 'Seen 5 to 30 minutes ago.',
    'no_signal': 'Signed in, but not seen for more than 30 minutes.',
    'offline': 'No current sign-in.',
}


def presence_state(last_seen, now):
    """One member's state from the newest stamp of their live sessions."""
    if last_seen is None:
        return 'offline'
    age = now - last_seen
    return 'active' if age <= ACTIVE_SECONDS else 'idle' if age <= IDLE_SECONDS else 'no_signal'


def people(member, now=None):
    """Every active member of the viewer's own company, with presence when it is on."""
    now = now or timezone.now()
    organization = member.organization
    presence = organization.activity_presence
    seen = last_seen_by_membership(organization, now) if presence else {}
    rows = (Membership.objects.filter(organization_id=organization.pk, status=Membership.Status.ACTIVE, user__is_active=True)
            .select_related('user').order_by('user__first_name', 'user__last_name', 'user__email'))
    stamp = now.timestamp()
    result = []
    for row in rows:
        entry = {'subject': str(row.pk), 'name': row.user.get_full_name() or row.user.email}
        if presence:
            last = seen.get(row.pk)
            entry.update(state=presence_state(last, stamp), last_seen=last)
        result.append(entry)
    return {'schema': 1, 'at': stamp, 'presence': presence, 'rules': dict(RULES) if presence else {},
            'update_seconds': ACTIVE_SECONDS, 'people': result}


@never_cache
@login_required
@require_GET
def company_activity_people(request):
    """ADR 0178: the people lanes; an Activity viewer of the selected company only."""
    from .views import selected
    member = selected(request)
    if member is None or not member.has_capability(C.ACTIVITY):
        raise Http404
    return JsonResponse(people(member))
