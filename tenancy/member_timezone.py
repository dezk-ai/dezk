"""Server-rendered times in the member's own time zone.

Admin pages formatted times in UTC while the browser formatted other views in local time, so one
screen said 12:59 and the next 1:12 PM for the same moment (screenshot review, 2026-10-13). The zone
is the one the member's browser reported (Account → Preferences); an unknown or empty value keeps
the server default.
"""
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone


def member_zone(user):
    name = getattr(user, 'timezone', '') if getattr(user, 'is_authenticated', False) else ''
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


class MemberTimezoneMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        zone = member_zone(getattr(request, 'user', None))
        if zone is None:
            return self.get_response(request)
        timezone.activate(zone)
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()
