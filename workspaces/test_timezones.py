"""ADR 0071: one rule for a person's zone, and the schedule arithmetic that depends on it."""
from datetime import datetime
from unittest import TestCase
from zoneinfo import ZoneInfo

from .schedule_store import next_due, parse_due
from .timezones import zone, zone_name


class ZoneNameTests(TestCase):
    def test_known_iana_names_pass_and_everything_else_is_unknown(self):
        self.assertEqual(zone_name('America/New_York'), 'America/New_York')
        self.assertEqual(zone_name('UTC'), 'UTC')
        for bad in (None, '', 'Mars/Olympus', 'America/New York', '../etc/passwd', '/etc/localtime',
                    'x' * 65, 7, 'EST5EDT\n'):
            self.assertIsNone(zone_name(bad), bad)
        self.assertIsNone(zone(None))
        self.assertEqual(zone('Europe/Berlin'), ZoneInfo('Europe/Berlin'))


class ScheduleZoneTests(TestCase):
    def test_a_naive_due_time_is_read_in_the_owners_zone_else_utc(self):
        now = 1_800_000_000.0
        naive = '2027-03-01T09:00:00'
        self.assertEqual(parse_due(naive, now, 'America/New_York'),
                         datetime(2027, 3, 1, 9, tzinfo=ZoneInfo('America/New_York')).timestamp())
        self.assertEqual(parse_due(naive, now, None), datetime(2027, 3, 1, 9, tzinfo=ZoneInfo('UTC')).timestamp())
        self.assertEqual(parse_due(naive, now, 'Nowhere/Nope'), parse_due(naive, now, None))
        # An explicit offset is never re-read in the zone.
        self.assertEqual(parse_due('2027-03-01T09:00:00+02:00', now, 'America/New_York'),
                         datetime(2027, 3, 1, 7, tzinfo=ZoneInfo('UTC')).timestamp())

    def test_daily_and_weekly_repeats_keep_their_local_hour_across_daylight_saving(self):
        zone_id = 'America/New_York'
        ny = ZoneInfo(zone_id)
        # Daily at 09:00 local on 2027-03-13; the clocks spring forward on 2027-03-14.
        due = datetime(2027, 3, 13, 9, tzinfo=ny).timestamp()
        following = next_due(due, 86400, due + 1, zone_id)
        self.assertEqual(datetime.fromtimestamp(following, ny).strftime('%Y-%m-%d %H:%M'), '2027-03-14 09:00')
        self.assertEqual(following - due, 23 * 3600)
        # The same interval without a zone is 24 hours of seconds, so the hour drifts.
        drifted = next_due(due, 86400, due + 1, None)
        self.assertEqual(datetime.fromtimestamp(drifted, ny).strftime('%H:%M'), '10:00')
        # Weekly at 09:00 Saturday, across the same change.
        weekly = next_due(due, 7 * 86400, due + 1, zone_id)
        self.assertEqual(datetime.fromtimestamp(weekly, ny).strftime('%A %H:%M'), 'Saturday 09:00')
        # Missed periods are skipped, never replayed: three days later, one re-arm.
        skipped = next_due(due, 86400, due + 3 * 86400 + 5, zone_id)
        self.assertEqual(datetime.fromtimestamp(skipped, ny).strftime('%Y-%m-%d %H:%M'), '2027-03-17 09:00')
