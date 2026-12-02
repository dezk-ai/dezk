"""End a membership's web sessions, as sign-out does (ADR 0104).

Suspension in People, an authenticator reset and a revoked authority call these.
"""
from django.contrib.sessions.models import Session
from django.utils import timezone


def end_web_sessions(member):
    """Delete every live web session signed in to this membership; the publisher then
    retires its edge authority. Suspension in People uses it too."""
    from .models import SessionMembership
    from .session_limits import membership_of
    now = timezone.now()
    ended = 0
    # The session store indexes each session's membership on every save,
    # so only this membership's sessions are decoded, not the deployment's.
    # Each one's own data is still checked before it is ended.
    keys = list(SessionMembership.objects.filter(membership=str(member.pk))
                .values_list('session_key', flat=True))
    for session in Session.objects.filter(session_key__in=keys, expire_date__gt=now).iterator():
        data = session.get_decoded()
        if membership_of(data) == str(member.pk) and data.get('_auth_user_id') == str(member.user_id):
            session.delete()
            ended += 1
    SessionMembership.objects.filter(session_key__in=keys).exclude(
        session_key__in=Session.objects.filter(session_key__in=keys).values('session_key')).delete()
    return ended
