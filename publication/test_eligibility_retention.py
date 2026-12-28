"""Ended access keeps only its last publication after 30 days."""
from datetime import timedelta
from uuid import uuid4

from django.test import TestCase
from django.utils import timezone

from types import SimpleNamespace
from unittest import mock

from .desktop import LeaseDenied, enroll_room_turn, enroll_schedule
from .eligibility_retention import RETENTION, STANDING_RETENTION, purge_ended_eligibility, purge_ended_publications
from .models import DesktopEligibility, DesktopEligibilityPublication, RoomTurnAuthority, ScheduleAuthority
from . import test_desktop


class EligibilityRetentionTests(TestCase):
    audit_ack = test_desktop.DesktopPublicationTests.audit_ack
    enroll = test_desktop.DesktopPublicationTests.enroll

    def setUp(self):
        test_desktop.DesktopPublicationTests.setUp(self)
        self.enrollment = self.enroll()
        self.issuer.publish_pending(self.organization.pk)
        first = DesktopEligibilityPublication.objects.get(eligibility=self.enrollment)
        for revision in range(first.revision + 1, first.revision + 4):
            DesktopEligibilityPublication.objects.create(
                eligibility=self.enrollment, organization=self.organization, revision=revision,
                payload=first.payload, audit_acknowledged=True, published=True)
        self.newest = first.revision + 3

    def revisions(self):
        return sorted(DesktopEligibilityPublication.objects.filter(
            eligibility=self.enrollment).values_list('revision', flat=True))

    def end(self, ago):
        DesktopEligibility.objects.filter(pk=self.enrollment.pk).update(
            revoked_at=timezone.now() - ago)


    def test_access_ended_past_retention_keeps_only_its_last_publication(self):
        self.end(RETENTION + timedelta(days=1))
        self.assertEqual(purge_ended_publications(now=timezone.now()), 3)
        self.assertEqual(self.revisions(), [self.newest])
        # Expiry without revocation ends access too.
        DesktopEligibility.objects.filter(pk=self.enrollment.pk).update(
            revoked_at=None, valid_until=timezone.now() - RETENTION - timedelta(days=1))
        self.assertEqual(purge_ended_publications(now=timezone.now()), 0)
        # The row goes only when it is revoked, past the window, and its login cannot return.
        purge = lambda: purge_ended_eligibility(now=timezone.now())
        now, old = timezone.now(), timezone.now() - RETENTION - timedelta(days=1)
        rows = DesktopEligibility.objects.filter(pk=self.enrollment.pk)
        self.assertEqual(purge()['DesktopEligibility.login'], 0)  # Not revoked.
        rows.update(revoked_at=old, absolute_login_expiry=now + timedelta(days=1), session_limit=old)
        self.assertEqual(purge()['DesktopEligibility.login'], 0)  # The login could still come back.
        rows.update(absolute_login_expiry=old)
        waiting = DesktopEligibilityPublication.objects.create(eligibility=self.enrollment,
            organization=self.organization, revision=self.newest + 1, payload={}, published=False)
        self.assertEqual(purge()['DesktopEligibility.login'], 0)  # An unpublished row waits for its audit.
        waiting.delete()
        holds = SimpleNamespace(held_companies=lambda: {self.organization.pk})
        with mock.patch('tenancy.record_purges.record_holds', return_value=holds):
            self.assertEqual(purge()['DesktopEligibility.login'], 0)  # A company that a hold keeps keeps its rows.
        self.assertEqual(purge()['DesktopEligibility.login'], 1)
        self.assertFalse(rows.exists())
        self.assertFalse(DesktopEligibilityPublication.objects.filter(eligibility_id=self.enrollment.pk).exists())
        # A schedule: its ended eligibility goes after a day, and its authority only once the schedule
        # has finished, because a revoked row is what refuses a new grant.
        schedule, ends = uuid4(), now + timedelta(days=2)
        grant = enroll_schedule(schedule, self.member, self.workspace, conversation=uuid4(),
                                proposer_session_digest='a' * 64, proposer_run=uuid4(),
                                permission_revision=0, ends_at=ends)
        self.issuer.publish_pending(self.organization.pk)
        past = now - STANDING_RETENTION - timedelta(hours=1)
        authority = ScheduleAuthority.objects.filter(pk=schedule)
        self.assertEqual(purge()['ScheduleAuthority'], 0)  # Live.
        DesktopEligibility.objects.filter(pk=grant.pk).update(revoked_at=past)
        authority.update(revoked_at=past, revocation_reason='source-restriction')
        self.assertEqual(purge()['DesktopEligibility.standing'], 1)
        self.assertEqual(purge()['ScheduleAuthority'], 0)  # Still a refusal for a schedule that stands.
        with self.assertRaisesRegex(LeaseDenied, 'authority ended'):
            enroll_schedule(schedule, self.member, self.workspace, conversation=uuid4(),
                            proposer_session_digest='a' * 64, proposer_run=uuid4(),
                            permission_revision=0, ends_at=ends)
        authority.update(revoked_at=now - timedelta(hours=1), revocation_reason='ended')
        self.assertEqual(purge()['ScheduleAuthority'], 0)  # Inside its day.
        authority.update(revoked_at=past)
        self.assertEqual(purge()['ScheduleAuthority'], 1)
        self.assertFalse(authority.exists())
        # A room turn: once it is past its end, a repeat is refused without the row.
        from tenancy.rooms import accept_bot, create_room, invite_bot
        room = create_room(self.member, 'Retained room', 'company')
        bot = accept_bot(self.member, room, invite_bot(self.member, room, self.member).pk, str(uuid4()))
        turn = uuid4()
        grant = enroll_room_turn(turn, self.member, self.workspace, room=room, room_bot=bot, asker=self.member,
                                 ends_at=now + timedelta(minutes=10))
        self.issuer.publish_pending(self.organization.pk)
        DesktopEligibility.objects.filter(pk=grant.pk).update(revoked_at=past)
        authority = RoomTurnAuthority.objects.filter(pk=turn)
        authority.update(revoked_at=past, revocation_reason='answered')
        self.assertEqual(purge()['RoomTurnAuthority'], 0)  # Not past its end.
        authority.update(ends_at=past)
        self.assertEqual(purge()['RoomTurnAuthority'], 1)
        with self.assertRaisesRegex(LeaseDenied, 'would end at once'):
            enroll_room_turn(turn, self.member, self.workspace, room=room, room_bot=bot, asker=self.member, ends_at=past)
        # Only an explicit extension moves a standing authority's ends_at forward, replacing its live eligibility.
        extending, convo = uuid4(), uuid4()
        initial = enroll_schedule(extending, self.member, self.workspace, conversation=convo,
                                  proposer_session_digest='a' * 64, proposer_run=uuid4(),
                                  permission_revision=0, ends_at=ends)
        same = enroll_schedule(extending, self.member, self.workspace, conversation=convo,
                               proposer_session_digest='a' * 64, proposer_run=uuid4(),
                               permission_revision=0, ends_at=ends + timedelta(days=1))
        self.assertEqual((same.pk, ScheduleAuthority.objects.get(pk=extending).ends_at), (initial.pk, ends))
        extended = enroll_schedule(extending, self.member, self.workspace, conversation=convo,
                                   proposer_session_digest='a' * 64, proposer_run=uuid4(),
                                   permission_revision=0, ends_at=ends + timedelta(days=1), extend=True)
        self.assertNotEqual(extended.pk, initial.pk)
        self.assertIsNotNone(DesktopEligibility.objects.get(pk=initial.pk).revoked_at)
        self.assertEqual(ScheduleAuthority.objects.get(pk=extending).ends_at, ends + timedelta(days=1))


class PublisherSweepTests(TestCase):
    def test_the_publisher_sweeps_at_most_once_per_interval(self):
        from unittest import mock
        from . import content_publisher
        publisher = content_publisher.ContentPublisher.__new__(content_publisher.ContentPublisher)
        clock = [1000.0]
        publisher.timings, publisher._stage, publisher._entered = {}, 'startup', clock[0]
        with mock.patch('publication.eligibility_retention.purge_ended_publications', return_value=2) as purge, \
                mock.patch.object(content_publisher.time, 'monotonic', side_effect=lambda: clock[0]):
            self.assertEqual(publisher.sweep_ended_publications(), 2)
            clock[0] += content_publisher.PUBLICATION_RETENTION_INTERVAL - 1
            self.assertEqual(publisher.sweep_ended_publications(), 0)
            clock[0] += 1
            self.assertEqual(publisher.sweep_ended_publications(), 2)
        self.assertEqual(purge.call_count, 2)
        # The daily sign-in sweep removes expired sessions and refused
        # sign-ins past the 92-day audit signal range, and keeps recent ones.
        from django.contrib.sessions.models import Session
        from tenancy.models import SignInFailure
        Session.objects.create(session_key='e' * 32, session_data='', expire_date=timezone.now() - timedelta(seconds=1))
        old, recent = (SignInFailure.objects.create(username_digest=c * 64, method='password') for c in 'ab')
        SignInFailure.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=93))
        with mock.patch.object(content_publisher.time, 'monotonic', side_effect=lambda: clock[0]):
            self.assertEqual(publisher.sweep_sign_in_records(), 1)
            SignInFailure.objects.filter(pk=recent.pk).update(created_at=timezone.now() - timedelta(days=93))
            clock[0] += content_publisher.SIGN_IN_RETENTION_INTERVAL - 1
            self.assertEqual(publisher.sweep_sign_in_records(), 0)
        self.assertFalse(Session.objects.filter(session_key='e' * 32).exists())
        self.assertEqual(list(SignInFailure.objects.values_list('pk', flat=True)), [recent.pk])
        # Slice A: the daily record sweep removes an administrator proposal 30 days after its expiry,
        # in bounded batches; a recent row and the rows of a company that an extension's record hold keeps stay.
        from tenancy.models import AdminProposal, Membership, Organization, User
        from tenancy import record_purges
        companies = [Organization.objects.create(name=name, slug=f'purge-{name}') for name in ('free', 'held')]
        members = [Membership.objects.create(user=User.objects.create_user(username=f'purge-{company.slug}'),
                                             organization=company) for company in companies]

        def propose(member, number, days):
            created = timezone.now() - timedelta(days=days)
            return AdminProposal.objects.create(
                organization=member.organization, membership=member, token_sha256=f'{member.organization.slug}{number}',
                adapter='web', action='list_members', arguments={}, command_sha256='c', state_sha256='s',
                role_revision=1, preview={}, created_at=created - timedelta(hours=1), expires_at=created)
        for member in members:
            for number in range(3):
                propose(member, number, 31)
        fresh = propose(members[0], 3, 29)
        holds = SimpleNamespace(held_companies=lambda: {companies[1].pk})
        self.enterContext(mock.patch('tenancy.record_purges.record_holds', return_value=holds))
        with mock.patch.object(content_publisher.time, 'monotonic', side_effect=lambda: clock[0]), \
                mock.patch.object(record_purges, 'BATCH', 2), mock.patch.object(record_purges, 'LIMIT', 2):
            counts = publisher.sweep_records()
            clock[0] += content_publisher.RECORD_RETENTION_INTERVAL - 1
            self.assertEqual(publisher.sweep_records(), {})
        self.assertEqual(counts['AdminProposal'], 2)
        self.assertEqual(record_purges.purge_records(now=timezone.now())['AdminProposal'], 1)
        self.assertEqual(list(AdminProposal.objects.filter(membership=members[0]).values_list('pk', flat=True)),
                         [fresh.pk])
        self.assertEqual(AdminProposal.objects.filter(membership=members[1]).count(), 3)
        # Owner decision of 2026-11-28: the open expiry run reads the newest period of each company. It reads no
        # hold (owner decision of 2026-11-29): only the start refuses a database with a placed hold.
        from tenancy.models import RetentionPolicy
        from workspaces.open_expiry import company_periods
        for revision, days in ((1, 365), (2, 120)):
            RetentionPolicy.objects.create(organization=companies[0], revision=revision, conversation_days=days,
                                           reason='period', created_by=members[0])
        with mock.patch('tenancy.record_purges.held_companies', side_effect=AssertionError('read a hold')):
            periods = dict(company_periods())
        self.assertEqual((periods[str(companies[0].pk)], periods[str(companies[1].pk)]), (120, 90))
        # An open tree does not start on a database with a placed hold row (a database that a commercial install
        # wrote): an incident hold or a record hold. A tree with extensions keeps its holds and starts.
        from tenancy.models import IncidentHoldRecord, LegalHold
        from workspaces.edition import EditionRefused
        from workspaces.models import Workspace
        workspace = Workspace.objects.create(subject=members[1])
        placed = (lambda: IncidentHoldRecord.objects.bulk_create([IncidentHoldRecord(
                      id=uuid4(), organization=companies[1], workspace=workspace, generation=1, owner=members[1],
                      reason='Incident', runtime_record_sha256='d' * 64, placed_at=timezone.now())]),
                  lambda: LegalHold.objects.bulk_create([LegalHold(
                      organization=companies[1], scope='conversation', conversation=uuid4(), reason='Matter',
                      placed_by=members[1])]))
        for place, model in zip(placed, (IncidentHoldRecord, LegalHold), strict=True):
            with self.subTest(model=model.__name__), mock.patch('workspaces.edition.open_tree', return_value=True):
                record_purges.refuse_placed_holds()
                place()
                with self.assertRaisesRegex(EditionRefused, 'keeps records that this edition cannot release'):
                    record_purges.refuse_placed_holds()
                with mock.patch('workspaces.edition.open_tree', return_value=False):
                    record_purges.refuse_placed_holds()
                model.objects.all().delete()
                record_purges.refuse_placed_holds()
        # Note: the run erases a deleted member once their computer is gone, then marks them erased.
        from workspaces.models import Workspace
        from workspaces.open_expiry import deleted_members, mark_erased
        from workspaces import open_expiry
        def member(name, company, status):
            return Membership.objects.create(user=User.objects.create_user(username=f'erase-{name}'),
                                             organization=company, status=status, deleted_at=timezone.now())
        # A pending computer deleted first, then a member with no workspace row, a suspended member and a member of
        # the other company; members[0] is active.
        busy = member('busy', companies[0], Membership.Status.DELETED)
        gone = member('gone', companies[0], Membership.Status.DELETED)
        suspended = member('suspended', companies[0], Membership.Status.SUSPENDED)
        other = member('other', companies[1], Membership.Status.DELETED)
        Workspace.objects.create(subject=busy)
        company = str(companies[0].pk)
        with mock.patch.object(open_expiry, 'MEMBER_LIMIT', 1):
            self.assertEqual(deleted_members([company]), {company: [str(gone.pk)]})
        everyone = [str(row.pk) for row in (members[0], suspended, other, gone)]
        self.assertEqual(mark_erased({company: everyone}), 1)
        self.assertEqual(list(Membership.objects.filter(content_erased_at__isnull=False).values_list('pk', flat=True)),
                         [gone.pk])
        self.assertEqual(deleted_members([company]), {company: []})
        # The hourly assistant sweep, not the read path, removes Admin
        # assistant conversations 30 days after their last change.
        from tenancy.models import AdminConversation
        old, recent = (AdminConversation.objects.create(organization=companies[0], membership=members[0]) for _ in 'ab')
        AdminConversation.objects.filter(pk=old.pk).update(updated_at=timezone.now() - timedelta(days=31))
        with mock.patch.object(content_publisher.time, 'monotonic', side_effect=lambda: clock[0]):
            self.assertTrue(publisher.sweep_assistant_records())
            clock[0] += content_publisher.ASSISTANT_RETENTION_INTERVAL - 1
            self.assertFalse(publisher.sweep_assistant_records())
        self.assertEqual(list(AdminConversation.objects.values_list('pk', flat=True)), [recent.pk])
