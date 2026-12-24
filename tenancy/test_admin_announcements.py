"""ADR 0155 amendment 2026-10-23: announcements through the Admin assistant's supported interfaces."""
import json
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.db import connection, transaction
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from testing.edition_test_support import open_edition

from . import admin_proposal_views, announcements
from .admin_assistant import _run_tool, command, refusal_value
from .admin_command_service import MembershipPrincipal, confirm, execute
from .admin_commands import AdminCommandError, Failure
from .models import AdminConversation, AdminProposal, Announcement, AnnouncementChange, Membership, Organization, User
from .role_authoring import replace_roles
from .sign_in import AUTH_AT, AUTH_METHOD

TOOL_NAMES = ('propose_announcement', 'propose_announcement_edit', 'propose_announcement_cancel',
              'propose_announcement_end')


def local(moment, zone='Europe/Berlin'):
    return moment.astimezone(ZoneInfo(zone)).strftime('%Y-%m-%dT%H:%M')


class _AnnouncementFixture:
    """The company, members and helpers of the announcement tests; the tests of an extension share it too."""

    def setUp(self):
        cache.clear()
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.company = Organization.objects.create(name='Notice Co', slug='notice-co')
        self.other = Organization.objects.create(name='Other Co', slug='notice-other')
        self.user = User.objects.create_user(username='notice-admin', email='admin@notice.example', password='x',
                                             first_name='Ada', last_name='Admin')
        self.user.timezone = 'Europe/Berlin'
        self.user.save()
        self.admin = self.member(self.user, self.company, 'company_admin')
        self.billing = self.member(User.objects.create_user(username='notice-billing', password='x'), self.company,
                                   'billing_admin')
        self.outsider = self.member(User.objects.create_user(username='notice-outsider', password='x'), self.other,
                                    'company_admin')

    def member(self, user, company, role):
        member = Membership.objects.create(user=user, organization=company)
        with transaction.atomic():
            replace_roles(member, [role])
        return Membership.objects.get(pk=member.pk)

    def principal(self, member=None):
        return MembershipPrincipal(Membership.objects.get(pk=(member or self.admin).pk))

    def notice(self, member=None, *, action='schedule', **changes):
        values = {'title': 'Planned maintenance', 'message': 'Save your work.\nA short break is expected.',
                  'importance': 20, 'starts_at': self.now - timedelta(minutes=5),
                  'ends_at': self.now + timedelta(hours=2), 'popup': True, 'repeat_hours': 24, **changes}
        return announcements.change(member=member or self.admin, action=action, reason='Planned event', values=values)

    def tool(self, name, member=None, **arguments):
        return execute(self.principal(member), command(name, arguments))

    def refused(self, name, member=None, **arguments):
        with self.assertRaises(AdminCommandError) as caught:
            self.tool(name, member, **arguments)
        return refusal_value(name, caught.exception)

    def create_arguments(self, **changes):
        start, end = self.now + timedelta(days=1), self.now + timedelta(days=1, hours=2)
        return {'title': 'Office closed', 'message': 'The office is closed on Friday.\nWork from home.',
                'importance': 'important', 'starts_at': local(start), 'ends_at': local(end),
                'time_zone': 'Europe/Berlin', 'reason': 'Holiday', **changes}



@override_settings(ADMIN_ASSISTANT_ENABLED=True,
                   PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class AdminAnnouncementTests(_AnnouncementFixture, TestCase):
    # Read.


    def test_the_list_shows_own_company_notices_with_a_preview_and_both_times(self):
        long_text = ' '.join(['Word'] * 200)
        mine = self.notice(message=long_text)
        draft = self.notice(action='draft', title='Unpublished')
        foreign = self.notice(self.outsider, title='Foreign notice')
        # A stored announcement of no company, which only an extension's site writes.
        platform = Announcement.objects.create(organization=None, title='Platform notice', message='x', issuer='Ops',
                                               starts_at=self.now, ends_at=self.now + timedelta(hours=1),
                                               published=True)
        listed = self.tool('list_records', kind='announcements')
        self.assertEqual(listed['time_zone'], 'Europe/Berlin')
        rows = {row['announcement']: row for row in listed['rows']}
        self.assertEqual(set(rows), {str(mine.pk), str(draft.pk)})
        row = rows[str(mine.pk)]
        self.assertEqual((row['state'], row['importance'], row['popup'], row['repeat'], row['revision']),
                         ('active', 'Important', True, 'Every 24 hours', 1))
        self.assertEqual(row['issuer'], 'Ada Admin')
        self.assertEqual(row['audience'], 'Everyone in Notice Co')
        self.assertLessEqual(len(row['preview']), 160)
        self.assertNotIn('message', row)
        self.assertEqual(row['starts_at'], mine.starts_at.astimezone(dt_timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
        self.assertEqual(row['starts_local'], local(mine.starts_at))
        self.assertEqual(rows[str(draft.pk)]['state'], 'draft')
        self.assertNotIn('truncated', listed)
        self.assertEqual([row['announcement'] for row in self.tool('list_records', kind='announcements',
                                                                     state='draft')['rows']], [str(draft.pk)])
        full = self.tool('inspect_record', kind='announcements', target=str(mine.pk))
        self.assertEqual(full['message'], long_text)
        self.assertEqual(full['history'][0]['by'], 'Ada Admin')
        for row in (foreign, platform):
            self.assertEqual(self.refused('inspect_record', kind='announcements', target=str(row.pk))['error'],
                             'not_found')
        self.assertEqual(self.refused('inspect_record', kind='announcements', target='not-an-id')['error'],
                         'invalid_arguments')
        # The member feed shows the company's published announcements; the row of no company is not checked here.
        feed = {item['id']: item['scope'] for item in announcements.feed(self.admin, now=self.now)['announcements']}
        if open_edition():
            self.assertNotIn(str(platform.pk), feed)
        feed.pop(str(platform.pk), None)
        self.assertEqual(feed, {str(mine.pk): 'company'})

    def test_the_list_is_bounded_and_says_so(self):
        self.notice()
        principal, value = self.principal(), command('list_records', {'kind': 'announcements'})
        with CaptureQueriesContext(connection) as one:
            execute(principal, value)
        rows = [Announcement(organization=self.company, title=f'Notice {index}', message='x', issuer='Ada',
                             starts_at=self.now, ends_at=self.now + timedelta(hours=1)) for index in range(100)]
        Announcement.objects.bulk_create(rows)
        with CaptureQueriesContext(connection) as many:
            listed = execute(principal, value)
        self.assertEqual(len(many.captured_queries), len(one.captured_queries))
        self.assertEqual(len(listed['rows']), 100)
        self.assertTrue(listed['truncated'])
        self.assertIn('Only the newest 100', listed['note'])
        self.assertEqual(self.refused('list_records', kind='announcements', cursor='x' * 30)['detail'],
                         {'field': 'cursor', 'reason': 'conflict'})

    # Proposals.

    def test_create_validation_refuses_with_field_and_reason(self):
        cases = [
            ({'title': 'T' * 121}, 'title', 'too_long'),
            ({'message': 'M' * 4001}, 'message', 'too_long'),
            ({'importance': 'urgent'}, 'importance', 'not_allowed_value'),
            ({'starts_at': '2026-11-01T09:00+01:00'}, 'starts_at', 'bad_format'),
            ({'time_zone': 'Mars/Base'}, 'time_zone', 'not_allowed_value'),
            ({'ends_at': local(self.now + timedelta(hours=12))}, 'ends_at', 'conflict'),
            ({'repeat': 'every_24_hours'}, 'repeat', 'conflict'),
            ({'reason': ' '}, 'reason', 'missing'),
            ({'starts_at': local(self.now - timedelta(days=3)), 'ends_at': local(self.now - timedelta(days=2))},
             'starts_at', 'out_of_range'),
            ({'starts_at': 'now', 'ends_at': local(self.now - timedelta(hours=1))}, 'ends_at', 'conflict'),
            ({'starts_at': 'soon'}, 'starts_at', 'bad_format'),
        ]
        for changes, field, reason in cases:
            with self.subTest(field=field):
                refusal = self.refused('propose_announcement', **self.create_arguments(**changes))
                self.assertEqual(refusal['error'], 'invalid_arguments')
                self.assertEqual(refusal['detail'], {'field': field, 'reason': reason})
        arguments = self.create_arguments()
        arguments.pop('time_zone')
        self.assertEqual(self.refused('propose_announcement', **arguments)['detail'],
                         {'field': 'time_zone', 'reason': 'missing'})
        self.assertFalse(AdminProposal.objects.exists())
        self.assertFalse(Announcement.objects.exists())


    def test_a_draft_is_created_and_an_audit_refusal_changes_nothing(self):
        answer = self.tool('propose_announcement', **self.create_arguments())
        self.assertEqual(answer['preview']['after']['state'], 'Draft')
        with override_settings(SECURITY_AUDIT_SOCKET='/audit-test'), \
                mock.patch('tenancy.audit_sink._send', side_effect=OSError):
            with self.assertRaises(AdminCommandError) as caught:
                confirm(self.principal(), answer['proposal'])
        self.assertIs(caught.exception.code, Failure.AUDIT_UNAVAILABLE)
        self.assertFalse(Announcement.objects.exists())
        self.assertFalse(AnnouncementChange.objects.exists())
        self.assertEqual(AdminProposal.objects.get().state, 'pending')
        receipt, _ = confirm(self.principal(), answer['proposal'])
        self.assertEqual((receipt['state'], receipt['outcome']['state']), ('applied', 'draft'))
        self.assertFalse(Announcement.objects.get().published)

    def test_an_edit_binds_the_revision_and_applies_only_the_named_fields(self):
        row = self.notice()
        self.assertEqual(self.refused('propose_announcement_edit', announcement=str(row.pk), expected_revision=1,
                                      reason='Fix')['detail'], {'field': 'title', 'reason': 'missing'})
        self.assertEqual(self.refused('propose_announcement_edit', announcement=str(row.pk), title='New',
                                      reason='Fix')['detail'], {'field': 'expected_revision', 'reason': 'missing'})
        self.assertEqual(self.refused('propose_announcement_edit', announcement=str(row.pk), expected_revision=1,
                                      ends_at=local(self.now + timedelta(hours=5)), reason='Fix')['detail'],
                         {'field': 'time_zone', 'reason': 'missing'})
        self.assertEqual(self.refused('propose_announcement_edit', announcement=str(row.pk), expected_revision=1,
                                      schedule=True, reason='Fix')['detail'], {'field': 'schedule', 'reason': 'conflict'})
        self.assertEqual(self.refused('propose_announcement_edit', announcement=str(row.pk), expected_revision=1,
                                      title=row.title, reason='Fix')['message'], 'Nothing would change.')
        self.assertEqual(self.refused('propose_announcement_edit', announcement=str(row.pk), expected_revision=7,
                                      title='New', reason='Fix')['error'], 'stale_revision')
        answer = self.tool('propose_announcement_edit', announcement=str(row.pk), expected_revision=1,
                           title='Maintenance moved', importance='critical', reason='Moved')
        self.assertEqual((answer['preview']['before']['title'], answer['preview']['after']['title']),
                         ('Planned maintenance', 'Maintenance moved'))
        with mock.patch('tenancy.admin_announcements.change', wraps=announcements.change) as shared:
            receipt, _ = confirm(self.principal(), answer['proposal'])
        self.assertEqual(receipt['state'], 'applied')
        self.assertEqual((shared.call_args.kwargs['action'], shared.call_args.kwargs['expected_revision']), ('edit', 1))
        row.refresh_from_db()
        self.assertEqual((row.title, row.importance, row.revision, row.message, row.popup), (
            'Maintenance moved', 30, 2, 'Save your work.\nA short break is expected.', True))
        change = AnnouncementChange.objects.filter(announcement=row).latest('created_at')
        self.assertEqual((change.previous['title'], change.current['title'], change.reason),
                         ('Planned maintenance', 'Maintenance moved', 'Moved'))

    def test_a_revision_change_after_the_proposal_is_refused_at_confirmation(self):
        row = self.notice()
        answer = self.tool('propose_announcement_edit', announcement=str(row.pk), expected_revision=1,
                           title='From the assistant', reason='Fix')
        announcements.change(member=self.admin, action='edit', reason='Page edit', notice_id=row.pk,
                             expected_revision=1, values={**{name: getattr(row, name) for name in announcements.FIELDS},
                                                          'title': 'From the page'})
        receipt, _ = confirm(self.principal(), answer['proposal'])
        self.assertEqual((receipt['state'], receipt['outcome']['failure']), ('refused', 'stale_revision'))
        row.refresh_from_db()
        self.assertEqual((row.title, row.revision), ('From the page', 2))


    def test_cancel_and_end_need_a_reason_and_keep_the_history(self):
        active = self.notice()
        upcoming = self.notice(starts_at=self.now + timedelta(hours=1), title='Later')
        for name in ('propose_announcement_cancel', 'propose_announcement_end'):
            self.assertEqual(self.refused(name, announcement=str(active.pk), expected_revision=1)['detail'],
                             {'field': 'reason', 'reason': 'missing'})
        self.assertEqual(self.refused('propose_announcement_end', announcement=str(upcoming.pk), expected_revision=1,
                                      reason='Early')['detail'], {'field': 'announcement', 'reason': 'operation_rule'})
        self.assertEqual(self.refused('propose_announcement_cancel', announcement=str(self.notice(self.outsider).pk),
                                      expected_revision=1, reason='Foreign')['error'], 'not_found')
        end = self.tool('propose_announcement_end', announcement=str(active.pk), expected_revision=1, reason='Done early')
        cancel = self.tool('propose_announcement_cancel', announcement=str(upcoming.pk), expected_revision=1,
                           reason='Not needed')
        self.assertEqual(end['preview']['after'], {'state': 'Ended', 'end': 'When you confirm'})
        self.assertEqual(cancel['preview']['notice']['title'], 'Later')
        self.assertEqual(confirm(self.principal(), end['proposal'])[0]['state'], 'applied')
        self.assertEqual(confirm(self.principal(), cancel['proposal'])[0]['state'], 'applied')
        active.refresh_from_db()
        upcoming.refresh_from_db()
        self.assertLessEqual(active.ends_at, timezone.now())
        self.assertIsNotNone(upcoming.cancelled_at)
        self.assertEqual(AnnouncementChange.objects.filter(announcement=active).count(), 2)
        self.assertEqual(AnnouncementChange.objects.filter(announcement=upcoming, action='cancel').get().reason, 'Not needed')
        self.assertEqual(self.refused('propose_announcement_edit', announcement=str(upcoming.pk), expected_revision=2,
                                      title='Again', reason='Retry')['detail'],
                         {'field': 'announcement', 'reason': 'operation_rule'})

    def test_a_lost_capability_refuses_confirmation(self):
        answer = self.tool('propose_announcement', **self.create_arguments())
        with transaction.atomic():
            replace_roles(self.admin, ['billing_admin'])
        receipt, _ = confirm(MembershipPrincipal(Membership.objects.get(pk=self.admin.pk)), answer['proposal'])
        self.assertEqual(receipt['state'], 'refused')
        self.assertFalse(Announcement.objects.exists())


    # The owner (2026-10-23): "starts now" banners, the state after confirmation, and draft versus schedule.

    def at(self, zone, *parts):
        return datetime(*parts, tzinfo=ZoneInfo(zone))

    def propose(self, now, **changes):
        return execute(self.principal(), command('propose_announcement', self.create_arguments(**changes)), now=now)

    def test_start_now_is_resolved_when_the_administrator_confirms(self):
        proposed = self.at('UTC', 2026, 10, 23, 20, 9)
        answer = self.propose(proposed, starts_at='now', ends_at='2026-10-23T23:59', time_zone='America/New_York',
                              schedule=True)
        after = answer['preview']['after']
        self.assertEqual((after['state'], after['start']), ('Active', 'When you confirm'))
        self.assertEqual(AdminProposal.objects.get().arguments['changes']['starts_at'], 'now')
        confirmed = proposed + timedelta(minutes=7, seconds=12)
        receipt, _ = confirm(self.principal(), answer['proposal'], now=confirmed)
        row = Announcement.objects.get()
        self.assertEqual((row.published, row.starts_at), (True, confirmed))
        self.assertEqual(row.ends_at, self.at('America/New_York', 2026, 10, 23, 23, 59))
        outcome = receipt['outcome']
        self.assertEqual((outcome['state'], outcome['publication']), ('active', 'announcement'))
        self.assertEqual(outcome['starts_at'], '2026-10-23T20:16:12Z')
        self.assertIn('Active now', outcome['note'])
        # The model reads the same state through proposal_result.
        result = execute(self.principal(), command('proposal_result', {'proposal': answer['proposal']}),
                         now=confirmed)
        self.assertEqual((result['state'], result['outcome']['state']), ('applied', 'active'))

    def test_a_start_in_the_past_is_refused_unless_it_is_now(self):
        now = self.at('UTC', 2026, 10, 23, 20, 12)
        # 4 PM Eastern on 23 October is 20:00 UTC: twelve minutes ago.
        with self.assertRaises(AdminCommandError) as caught:
            self.propose(now, starts_at='2026-10-23T16:00', ends_at='2026-10-24T00:00',
                         time_zone='America/New_York', schedule=True)
        refusal = refusal_value('propose_announcement', caught.exception)
        self.assertEqual(refusal['detail']['field'], 'starts_at')
        self.assertEqual(refusal['detail']['reason'], 'out_of_range')
        self.assertIn('starts_at "now"', refusal['message'])
        self.assertFalse(AdminProposal.objects.exists())
        # Three minutes ago is accepted; it starts at the confirmation, as does "now".
        answer = self.propose(now, starts_at='2026-10-23T16:09', ends_at='2026-10-24T00:00',
                              time_zone='America/New_York', schedule=True)
        receipt, _ = confirm(self.principal(), answer['proposal'], now=now + timedelta(minutes=10))
        row = Announcement.objects.get()
        self.assertEqual((receipt['outcome']['state'], row.published, row.starts_at),
                         ('active', True, now + timedelta(minutes=10)))
        self.assertEqual(row.ends_at, self.at('UTC', 2026, 10, 24, 4, 0))


    # ADR 0155 amendment "Inline confirmation": the chat card uses the same view as JSON.

    def signed_in(self, client=None, *, age=0):
        client = client or self.client
        client.force_login(self.user)
        session = client.session
        session[AUTH_AT] = int(timezone.now().timestamp()) - age
        session.save()
        return client


    def test_an_old_sign_in_confirms_the_change(self):
        # ADR 0098 amendment, 2026-10-30: a live session needs no recent sign-in to confirm.
        answer = self.tool('propose_announcement', **self.create_arguments(schedule=True))
        self.signed_in(age=5 * 3600)
        url = reverse('admin-proposal', args=[answer['proposal']])
        response = self.client.post(url, HTTP_ACCEPT='application/json')
        self.assertEqual((response.status_code, response.json()['state']), (200, 'applied'), response.content)
        self.assertEqual(AdminProposal.objects.get().state, 'applied')
        self.assertTrue(Announcement.objects.exists())

    def test_discard_closes_the_proposal_and_a_later_confirmation_changes_nothing(self):
        answer = self.tool('propose_announcement', **self.create_arguments(schedule=True))
        url = reverse('admin-proposal', args=[answer['proposal']])
        discard = reverse('admin-proposal-discard', args=[answer['proposal']])
        self.signed_in()
        self.assertEqual(self.client.get(discard).status_code, 405)
        other = self.member(User.objects.create_user(username='notice-admin-2', password='x'), self.company,
                            'company_admin')
        self.client.force_login(other.user)
        self.assertEqual(self.client.post(discard, HTTP_ACCEPT='application/json').status_code, 404)
        self.signed_in()
        response = self.client.post(discard, HTTP_ACCEPT='application/json')
        self.assertEqual((response.status_code, response.json()['state']), (200, 'discarded'))
        self.assertEqual(response.json()['message'], admin_proposal_views.DISCARDED)
        proposal = AdminProposal.objects.get()
        self.assertEqual((proposal.state, proposal.outcome), ('expired', {'failure': 'expired', 'discarded': True}))
        again = self.client.post(url, HTTP_ACCEPT='application/json')
        self.assertEqual(again.json()['state'], 'discarded')
        self.assertFalse(Announcement.objects.exists())
        self.assertContains(self.client.get(url), admin_proposal_views.DISCARDED)

    def test_an_expired_proposal_answers_expired_on_the_card(self):
        answer = self.tool('propose_announcement', **self.create_arguments(schedule=True))
        AdminProposal.objects.update(created_at=timezone.now() - timedelta(minutes=20),
                                     expires_at=timezone.now() - timedelta(seconds=1))
        self.signed_in()
        url = reverse('admin-proposal', args=[answer['proposal']])
        self.assertEqual(self.client.get(url, HTTP_ACCEPT='application/json').json()['state'], 'expired')
        response = self.client.post(url, HTTP_ACCEPT='application/json')
        self.assertEqual(response.json()['state'], 'expired')
        self.assertFalse(Announcement.objects.exists())
        # Discarding an expired proposal does not mark it discarded.
        discard = self.client.post(reverse('admin-proposal-discard', args=[answer['proposal']]),
                                   HTTP_ACCEPT='application/json')
        self.assertEqual(discard.json()['state'], 'expired')

    def test_the_chat_lists_a_discarded_card(self):
        conversation = AdminConversation.objects.create(organization=self.company, membership=self.admin)
        result, _, _ = _run_tool(self.principal(), conversation, 'c1', 'propose_announcement',
                                 self.create_arguments(schedule=True))
        token = json.loads(result)['proposal']
        from .admin_assistant import view
        self.assertEqual(view(conversation)['proposals'][0]['state'], 'pending')
        self.signed_in()
        self.client.post(reverse('admin-proposal-discard', args=[token]), HTTP_ACCEPT='application/json')
        self.assertEqual(view(conversation)['proposals'][0]['state'], 'discarded')


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class CompanyAnnouncementApiTests(_AnnouncementFixture, TestCase):
    def _login(self, user):
        self.client.force_login(user)
        session = self.client.session
        session[AUTH_METHOD] = 'password_totp'
        session[AUTH_AT] = int(timezone.now().timestamp())
        session.save()

    def _post(self, payload, *, query=''):
        return self.client.post(
            reverse('announcements-manage-api') + query,
            data=json.dumps(payload),
            content_type='application/json',
        )

    def test_company_manage_api_validation_filters_and_lifecycle(self):
        url = reverse('announcements-manage-api')
        self.assertEqual(self.client.get(url).status_code, 401)
        self._login(self.billing.user)
        self.assertEqual(self.client.get(url).status_code, 404)
        self._login(self.user)
        self.assertEqual(self.client.get(url + '?filter=bogus').status_code, 400)
        self.assertEqual(self.client.get(url + '?extra=1').status_code, 400)

        draft = self.notice(action='draft', title='Draft Notice')
        now = timezone.now()
        active = self.notice(title='Active Now', starts_at=now, ends_at=now + timedelta(hours=1))
        upcoming = self.notice(title='Later', starts_at=now + timedelta(hours=2), ends_at=now + timedelta(hours=4))
        with CaptureQueriesContext(connection) as ctx:
            listed = self.client.get(url + '?filter=active')
        self.assertEqual(listed.status_code, 200)
        body = listed.json()
        self.assertEqual(body['counts'], {'all': 3, 'active': 1, 'upcoming': 1, 'draft': 1, 'ended': 0})
        self.assertEqual([r['title'] for r in body['records']], ['Active Now'])
        self.assertTrue(body['records'][0]['can_end'])
        count_queries = [q for q in ctx if 'COUNT(' in q['sql']]
        self.assertEqual(len(count_queries), 1)
        ctx_key = body['context']

        self.assertEqual(self._post({'context': 'wrong', 'action': 'draft'}).status_code, 409)
        self.assertEqual(self._post({'context': ctx_key, 'action': 'draft', 'bogus': 1}).status_code, 400)
        for bad_rev in (None, True, [1]):
            resp = self._post({'context': ctx_key, 'action': 'end', 'id': str(active.pk), 'revision': bad_rev, 'reason': 'x'})
            self.assertEqual(resp.status_code, 400)

        scheduled = self._post({
            'context': ctx_key, 'action': 'schedule', 'title': 'UTC Z Notice', 'message': 'Check UTC.',
            'importance': 10, 'starts_at': (now + timedelta(hours=5)).strftime('%Y-%m-%dT%H:%M:00Z'),
            'ends_at': (now + timedelta(hours=6)).strftime('%Y-%m-%dT%H:%M:00Z'),
            'popup': False, 'repeat_hours': 0, 'reason': 'Deploy',
        })
        self.assertEqual(scheduled.status_code, 200, scheduled.content)
        self.assertEqual(scheduled.json()['counts']['upcoming'], 2)

        ended = self._post({'context': ctx_key, 'action': 'end', 'id': str(active.pk), 'revision': active.revision, 'reason': 'Done'})
        self.assertEqual(ended.status_code, 200, ended.content)
        cancelled = self._post({'context': ctx_key, 'action': 'cancel', 'id': str(upcoming.pk), 'revision': upcoming.revision, 'reason': 'Cancelled'})
        self.assertEqual(cancelled.status_code, 200, cancelled.content)
        self.assertEqual(cancelled.json()['counts']['ended'], 2)
        self.assertEqual(draft.published, False)
