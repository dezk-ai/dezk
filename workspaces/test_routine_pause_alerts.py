"""ADR 0133/0097, 2026-10-11: a routine pausing alerts its owner once, and a
later approval or end resolves the alert."""
from unittest import TestCase
from uuid import uuid4

from .alert_notifier import routine_source
from .conversation_service import ConversationService
from .firecracker import ProviderDenied
from testing.service_schema_test_support import ContentServiceFixture
from .test_alert_notifier import _AlertNotifierFixture
from .test_room_store import current
# Modules, not their test classes, so their tests are not collected twice here.
from . import test_room_relays, test_room_routines

NOW = 1_800_000_000.0


def rows(store, tenant, after=0):
    return store.alert_rows(tenant, after, now=NOW)['rows']


@current
class RelayPauseAlertTests(ContentServiceFixture, TestCase):
    base = test_room_relays.RoomRelayTests
    record, setUp, sync, propose, approve = base.record, base.setUp, base.sync, base.propose, base.approve

    def test_a_relay_pause_alerts_its_owner_once_and_approval_or_its_end_resolves_it(self):
        self.propose()
        self.approve()
        self.assertEqual(rows(self.store, self.tenant), [])
        self.sync(members=[self.sales])
        paused = rows(self.store, self.tenant)
        self.assertEqual(len(paused), 1)
        self.assertEqual({key: paused[0][key] for key in ('subject', 'outcome', 'routine', 'conversation')},
                         {'subject': self.sales, 'outcome': 'routine-paused', 'routine': self.schedule,
                          'conversation': self.conversation})
        self.assertEqual(paused[0]['text'], "Your routine with Assistant that posts to Deals is paused: "
                                            "the room's members changed. Approve the new members to resume it.")
        # Staying paused across syncs raises nothing more.
        self.sync(members=[self.sales])
        self.assertEqual(len(rows(self.store, self.tenant)), 1)
        self.approve()
        resolved = rows(self.store, self.tenant, paused[0]['id'])
        self.assertEqual([(row['outcome'], row['routine']) for row in resolved], [('routine-resolved', self.schedule)])
        self.assertNotIn('text', resolved[0])
        # The owner leaving is a second pause; the room's deletion resolves it
        # and tells the owner once why the routine ended.
        self.sync(members=[self.finance])
        left = rows(self.store, self.tenant, resolved[0]['id'])
        self.assertIn('you are no longer in the room. Once you are back in the room, approve it to resume it.', left[0]['text'])
        self.sync(rooms=[])
        gone = rows(self.store, self.tenant, left[0]['id'])
        self.assertEqual([(row['outcome'], row['subject'], row['routine'], row['conversation']) for row in gone],
                         [('routine-resolved', self.sales, self.schedule, None),
                          ('routine-ended', self.sales, self.schedule, self.conversation)])
        self.assertEqual(gone[1]['text'], 'Your routine with Assistant that posted to Deals ended: the room was deleted.')
        self.sync(rooms=[])
        self.assertEqual(rows(self.store, self.tenant, gone[1]['id']), [])
        # Another tenant reads none of these.
        self.assertEqual(rows(self.store, self.other_tenant), [])

    def test_a_cancel_resolves_and_a_routine_never_paused_raises_nothing(self):
        self.propose()
        self.approve()
        self.sync(members=[self.sales])
        self.store.relay_decision(self.tenant, self.sales, self.schedule, 'cancel', now=NOW)
        self.assertEqual([row['outcome'] for row in rows(self.store, self.tenant)], ['routine-paused', 'routine-resolved'])
        other = str(uuid4())
        self.propose(other)
        self.store.relay_decision(self.tenant, self.sales, other, 'cancel', now=NOW)
        self.assertEqual(len(rows(self.store, self.tenant)), 2)
        self.assertEqual(self.store.alert_rows(self.tenant, None, now=NOW), {'latest': 2, 'rows': []})


@current
class RoomRoutinePauseAlertTests(ContentServiceFixture, TestCase):
    base = test_room_routines.RoomRoutineTests
    record, setUp, sync, running_turn = base.record, base.setUp, base.sync, base.running_turn
    propose, decide, routine = base.propose, base.decide, base.routine

    def test_a_sourced_routine_pause_alerts_the_bot_owner_with_its_prompt_and_room(self):
        self.room_bot['profile'], self.room_bot['profile_version'] = ['mail'], 1
        self.sync()
        proposed = self.propose({'prompt': 'Post the open GitLab issues, grouped by label, with a one-line summary each.',
                                 'due': 3600, 'every': 7 * 86400})
        self.decide(proposed['id'], 'approve')
        self.sync(members=[self.sales, self.finance, self.auditor])
        paused = rows(self.store, self.tenant)
        self.assertEqual([(row['subject'], row['outcome'], row['routine'], row['conversation']) for row in paused],
                         [(self.finance, 'routine-paused', proposed['id'], None)])
        self.assertEqual(paused[0]['text'],
                         'Your routine "Post the open GitLab issues, grouped by label, with a one-l…" in Deals '
                         "is paused: the room's members changed. Approve the new members to resume it.")
        self.sync(members=[self.sales, self.finance, self.auditor])
        self.assertEqual(len(rows(self.store, self.tenant)), 1)
        self.decide(proposed['id'], 'approve', now=NOW + 60)
        self.assertEqual([row['outcome'] for row in rows(self.store, self.tenant, paused[0]['id'])], ['routine-resolved'])
        # A changed profile pauses it again, and a cancel resolves that.
        self.room_bot['profile_version'] = 2
        self.sync()
        again = rows(self.store, self.tenant, paused[0]['id'] + 1)
        self.assertIn("your agent's sources in the room changed", again[0]['text'])
        self.decide(proposed['id'], 'cancel')
        self.assertEqual([row['outcome'] for row in rows(self.store, self.tenant, again[0]['id'])], ['routine-resolved'])


    def test_a_room_routine_ended_by_the_rooms_deletion_tells_its_owner_once(self):
        proposed = self.propose()
        self.decide(proposed['id'], 'approve')
        self.store.sync(self.tenant, [], now=NOW)
        ended = rows(self.store, self.tenant)
        self.assertEqual([(row['subject'], row['outcome'], row['routine'], row['conversation']) for row in ended],
                         [(self.finance, 'routine-ended', proposed['id'], None)])
        self.assertTrue(ended[0]['text'].endswith('in Deals ended: the room was deleted.'))
        # A routine that had already ended raises nothing.
        self.store.sync(self.tenant, [], now=NOW)
        self.assertEqual(len(rows(self.store, self.tenant)), 1)


class RoutineAlertNotifierTests(_AlertNotifierFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.routine, self.conversation = str(uuid4()), str(uuid4())
        self.pages = []

        def call(request):
            self.assertEqual(set(request), {'action', 'tenant', 'source', 'after'})
            self.assertEqual((request['action'], request['source']), ('alerts.since', 'routines'))
            if request['after'] is None:
                return {'latest': 0, 'rows': []}
            found = [row for row in self.pages if row['id'] > request['after']]
            return {'latest': max([request['after']] + [row['id'] for row in found]), 'rows': found}
        self.name, read = routine_source(call, self.tenant)
        self.notifier.sources = ((self.name, read),)

    def history(self):
        return self.call({'action': 'alerts.history', 'owner': self.owner, 'before': None})['events']

    def test_a_pause_is_one_warning_alert_and_its_resolution_retires_it(self):
        self.assertEqual(self.name, f'routines:{self.tenant}')
        self.register()
        self.notifier.ingest()
        text = "Your routine with Assistant that posts to TEST is paused: the room's members changed. Approve the new members to resume it."
        self.pages.append({'id': 1, 'subject': self.subject, 'outcome': 'routine-paused', 'routine': self.routine,
                           'conversation': self.conversation, 'text': text})
        self.pages.append({'id': 2, 'subject': self.subject, 'outcome': 'something-else', 'routine': self.routine})
        self.assertEqual(self.notifier.ingest(), 1)
        events = self.history()
        self.assertEqual([(event['kind'], event['severity'], event['text'], event['conversation']) for event in events],
                         [('routine-paused', 'warning', text, self.conversation)])
        self.pages.append({'id': 3, 'subject': self.subject, 'outcome': 'routine-resolved', 'routine': self.routine,
                           'conversation': None})
        self.assertEqual(self.notifier.ingest(), 0)
        self.assertEqual(self.history(), [])
        # A pending push for a resolved alert is not sent.
        self.assertEqual(self.query("SELECT count(*) FROM deliveries WHERE state='pending'"), [(0,)])

    def test_a_routine_ended_by_its_rooms_deletion_is_one_info_alert(self):
        self.notifier.ingest()
        text = 'Your routine with Assistant that posted to TEST ended: the room was deleted.'
        self.pages.append({'id': 1, 'subject': self.subject, 'outcome': 'routine-ended', 'routine': self.routine,
                           'conversation': self.conversation, 'text': text})
        self.pages.append({'id': 2, 'subject': self.subject, 'outcome': 'routine-ended', 'routine': self.routine,
                           'conversation': None})
        self.assertEqual(self.notifier.ingest(), 1)
        self.assertEqual([(event['kind'], event['severity'], event['text']) for event in self.history()],
                         [('routine-ended', 'info', text)])

    def test_a_resolution_for_another_routine_or_member_leaves_the_alert(self):
        self.notifier.ingest()
        self.pages.append({'id': 1, 'subject': self.subject, 'outcome': 'routine-paused', 'routine': self.routine,
                           'conversation': None, 'text': 'Your routine "x" in TEST is paused.'})
        self.pages.append({'id': 2, 'subject': self.subject, 'outcome': 'routine-resolved', 'routine': str(uuid4())})
        self.pages.append({'id': 3, 'subject': self.other, 'outcome': 'routine-resolved', 'routine': self.routine})
        self.notifier.ingest()
        self.assertEqual(len(self.history()), 1)


class RoutineAlertReadTests(TestCase):
    def test_the_notifier_reads_routine_alerts_by_source_and_nothing_else(self):
        tenant = str(uuid4())
        service = object.__new__(ConversationService)
        service.role, service.alerts_uid, service.caller_uid, service.publisher_uid = 'content', 7, 8, 9
        service.consumer = type('Consumer', (), {'authority': staticmethod(lambda value: {} if value == tenant else None),
                                                  'node_sessions': False})()
        calls = []
        service.rooms = type('Rooms', (), {'alert_rows': staticmethod(
            lambda value, after: calls.append((value, after)) or {'latest': 3, 'rows': []})})()
        self.assertEqual(service._handle_once({'action': 'alerts.since', 'tenant': tenant, 'source': 'routines',
                                               'after': 2}, 7), {'latest': 3, 'rows': []})
        self.assertEqual(calls, [(tenant, 2)])
        for request in ({'action': 'alerts.since', 'tenant': tenant, 'source': 'rooms', 'after': 2},
                        {'action': 'alerts.since', 'tenant': str(uuid4()), 'source': 'routines', 'after': 2},
                        {'action': 'alerts.since', 'tenant': tenant, 'source': 'routines', 'after': -1}):
            with self.subTest(request=request), self.assertRaises(ProviderDenied):
                service._handle_once(request, 7)
        service.rooms = None
        self.assertEqual(service.alerts_since({'action': 'alerts.since', 'tenant': tenant, 'source': 'routines',
                                               'after': None}), {'latest': 0, 'rows': []})
