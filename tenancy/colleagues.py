"""The colleagues a member may name when sharing a bot (ADR 0052 amendment
2026-10-12).

An active member reads the other active members of the same company: the
display name, the sign-in handle, and the subject identifier the content
service's `bot_share` names. A member of another company, an inactive
member, and the caller are absent. A subject identifier carries no
authority. This is a control-plane application guard; a share still names
only the recipient, and the recipient's session is published by the control
plane as before.
"""
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .models import Membership
from .people import display_name
from .rooms import handle

COLLEAGUE_LIMIT = 4096


def colleagues(member):
    """The active colleagues of `member`'s company, oldest membership first."""
    rows = Membership.objects.filter(organization_id=member.organization_id,
                                     status=Membership.Status.ACTIVE).exclude(pk=member.pk)
    return [{'subject': str(row.pk), 'name': display_name(row.user), 'handle': handle(row)}
            for row in rows.select_related('user').order_by('created_at', 'pk')[:COLLEAGUE_LIMIT]]


@never_cache
@require_GET
def colleagues_api(request):
    from .views import selected
    member = selected(request) if request.user.is_authenticated else None
    if member is None or member.status != Membership.Status.ACTIVE:
        raise Http404
    return JsonResponse({'colleagues': colleagues(member)})
