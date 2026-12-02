"""Server-rendered times follow the member's reported time zone (screenshot review, 2026-10-13)."""
from types import SimpleNamespace

from django.test import SimpleTestCase
from django.utils import timezone

from .member_timezone import MemberTimezoneMiddleware


class MemberTimezoneTests(SimpleTestCase):
    def zone_during(self, user):
        seen = []
        middleware = MemberTimezoneMiddleware(lambda request: seen.append(timezone.get_current_timezone_name()))
        middleware(SimpleNamespace(user=user))
        return seen[0]


    def test_an_unknown_empty_or_signed_out_zone_keeps_the_server_default(self):
        for user in (SimpleNamespace(is_authenticated=True, timezone='Mars/Olympus'),
                     SimpleNamespace(is_authenticated=True, timezone=''),
                     SimpleNamespace(is_authenticated=False, timezone='America/New_York')):
            self.assertEqual(self.zone_during(user), 'UTC')
