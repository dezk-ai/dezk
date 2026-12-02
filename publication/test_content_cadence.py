"""Change-driven metadata, bounded reference reads and per-cycle standing snapshots."""
from datetime import timedelta
import time
from unittest import mock, skipUnless
from uuid import uuid4

from django.db import OperationalError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from tenancy.models import Membership, Organization, PlatformSkill, User, World, WorldAssignment
from tenancy.rooms import create_room, join_room, leave_room
from tenancy.platform_skills import create_candidate, publish
from tenancy.test_platform_skills import stored_state
from tenancy.skill_test_fixtures import SkillCatalogFixture
from tenancy.test_platform_skills import add_evidence as add_verification, evidence
from testing.edition_test_support import open_edition
from workspaces.firecracker import ProviderDenied
from workspaces.skill_catalog_publication import LocalSkillCatalogPublication
from .content_cadence import ContentCadence
from .content_publisher import ContentPublisher
from .publisher_loop import PublicationLoop
from .test_publisher_query_counts import PublisherFixture


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class RoomCadenceTests(PublisherFixture, TestCase):
    def placed_holds(self):
        """The keep rules of the holds that an extension places, as the retention extension point sends them; the
        open edition places none and sends none (docs/editions.md). A change of the retention facts wakes the
        publisher, as a placed hold does."""
        from .authority_changes import record_changes
        record_changes([self.organization.pk], 'retention')
        return []

    def setUp(self):
        super().setUp()
        self.seconds = 0.0
        patcher = mock.patch('publication.content_publisher.time.monotonic', side_effect=lambda: self.seconds)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.calls, self.copies = [], {}
        self.fail_sync = self.fail_standing = False
        original = self.publisher.call
        def call(target, request):
            self.calls.append(dict(request))
            if request['action'] == 'room.sync':
                if self.fail_sync:
                    self.fail_sync = False
                    raise ProviderDenied('Room sync unavailable')
                self.copies[request['tenant']] = request['rooms']
                return True
            if request['action'] == 'room.standing':
                if self.fail_standing:
                    raise ProviderDenied('Room standing unavailable')
                return []
            answer = self.service_answer(target, request)
            return original(target, request) if answer is None else answer
        self.publisher.call = call
        self.room = create_room(self.members[0][0], 'Cadence room', 'company')
        self.publisher.content_cadence = ContentCadence()
        self.loop = self.publisher._change_loop = PublicationLoop(self.publisher.companies,
            self.publisher._publish_work, content_changes=self.publisher.content_cadence,
            wall=lambda: self.clock[0], monotonic=lambda: self.seconds,
            prune=lambda *args, **kwargs: None)
        self.publisher.step()
        self.publisher.step()  # drain initial schedule and authority changes
        self.calls.clear()

    def actions(self, action):
        return [request for request in self.calls if request['action'] == action]

    def advance_loop(self, seconds):
        self.seconds += seconds
        self.advance(seconds)
        self.publisher.step()

    def test_unchanged_rooms_stay_idle_until_the_sixty_second_resend(self):
        for seconds in (1, 10, 59):
            self.advance(seconds - self.seconds)
            self.seconds = seconds
            with self.assertNumQueries(0):
                self.publisher.keep_rooms(None, self.binding.tenant)
        self.assertEqual(self.actions('room.sync'), [])

        self.copies.clear()
        self.advance_loop(1)
        self.assertEqual(len(self.actions('room.sync')), 1)
        self.assertEqual(self.copies[self.binding.tenant][0]['id'], str(self.room.pk))

    def test_join_and_leave_reach_the_next_change_wake(self):
        other = self.members[1][0]
        join_room(other, self.room)
        self.advance_loop(1)
        self.assertIn(str(other.pk), {member['subject'] for member in self.copies[self.binding.tenant][0]['members']})
        self.assertEqual(len(self.actions('room.sync')), 1)
        leave_room(other, self.room)
        self.advance_loop(1)
        self.assertNotIn(str(other.pk), {member['subject'] for member in self.copies[self.binding.tenant][0]['members']})
        self.assertEqual(len(self.actions('room.sync')), 2)

    def test_direct_cycle_rechecks_sources_after_the_change_driver_has_run(self):
        other = self.members[1][0]
        join_room(other, self.room)
        self.publisher.cycle()  # no driver read to invalidate the stage clock
        self.assertIn(str(other.pk), {member['subject'] for member in self.copies[self.binding.tenant][0]['members']})
        self.assertEqual(len(self.actions('room.sync')), 1)

    def test_display_name_change_refreshes_room_metadata(self):
        User.objects.filter(pk=self.members[0][0].user_id).update(first_name='New', last_name='Name')
        self.advance_loop(1)
        self.assertEqual(self.copies[self.binding.tenant][0]['members'][0]['name'], 'New Name')
        self.assertEqual(len(self.actions('room.sync')), 1)

    def test_a_changed_activity_reach_reaches_the_content_service_within_a_minute(self):
        # ADR 0178: the reach travels with the rooms, at their next resend, without a room rescan.
        Organization.objects.filter(pk=self.organization.pk).update(activity_retention_days=30)
        counts = self.counted(lambda: self.advance_loop(1))
        self.assertEqual(counts['publisher:rooms'], 0)
        self.advance_loop(60)
        self.assertEqual(self.actions('room.sync')[-1]['activity_reach_days'], 30)
        # ADR 0229: a retention change wakes the publisher; an extension checks what it sends.
        self.placed_holds()
        self.advance_loop(1)
        self.retention_pass_checks(str(self.organization.pk))

    def service_answer(self, target, request):
        """The answer of the fake service to an action that only an extension's checks send, or None. The open
        publication sends none of them (docs/editions.md)."""
        return None

    def retention_pass_checks(self, tenant):
        """docs/editions.md: the open publisher sends no retention
        publication and runs no pass; the daily open run (workspaces.open_expiry) expires and erases. An extension
        checks its own publication and passes."""
        self.assertEqual(self.actions('retention.sync'), [])
        Membership.objects.filter(pk=self.members[0][0].pk).update(status=Membership.Status.DELETED)
        Organization.objects.filter(pk=tenant).update(conversation_expiry_on=True)
        self.publisher.content_cadence.extension_due.clear()
        self.seconds += 3600
        self.calls.clear()
        self.publisher.keep_retention({}, tenant)
        self.assertEqual(self.calls, [])

    def test_unrelated_company_change_does_not_rescan_room_sources(self):
        Organization.objects.filter(pk=self.organization.pk).update(name='Renamed company')
        counts = self.counted(lambda: self.advance_loop(1))
        self.assertEqual(counts['publisher:rooms'], 0)
        self.assertEqual(self.actions('room.sync'), [])

    def test_failed_room_send_remains_due_and_retries(self):
        join_room(self.members[1][0], self.room)
        self.fail_sync = True
        with self.assertRaises(ProviderDenied):
            self.advance_loop(1)
        self.advance_loop(5)
        self.assertEqual(len(self.actions('room.sync')), 2)
        self.assertEqual(len(self.copies[self.binding.tenant][0]['members']), 2)

    def test_log_failure_resets_room_source_evidence(self):
        self.loop.reader = mock.Mock(side_effect=OperationalError('Unreadable'))
        counts = self.counted(lambda: self.advance_loop(1))
        self.assertGreater(counts['publisher:rooms'], 0)

    def add_other_company(self):
        world = World.objects.create(pk='content-cadence')
        other = Organization.objects.create(name='Other', slug='content-other')
        WorldAssignment.objects.create(organization=other, world=world, state='ready')
        self.publisher.config['world'] = world.pk
        # This company once had rooms, so it also needs room-turn reconciliation.
        self.publisher._rooms_sent[str(other.pk)] = ('previous-empty-copy', self.seconds)
        return other

    def test_each_global_standing_list_is_read_once_for_multiple_companies(self):
        self.add_other_company()
        self.calls.clear()
        self.publisher.cycle()
        self.assertEqual(len(self.actions('schedule.standing')), 1)
        self.assertEqual(len(self.actions('room.standing')), 1)

    def test_standing_failure_is_shared_and_retried_next_cycle(self):
        self.add_other_company()
        self.fail_standing = True
        self.calls.clear()
        failures = {}
        self.publisher.cycle(failures=failures)
        self.assertEqual(len(failures), 2)
        self.assertEqual(len(self.actions('room.standing')), 1)
        self.fail_standing = False
        self.publisher.cycle()
        self.assertEqual(len(self.actions('room.standing')), 2)

    def test_room_resend_uses_the_shared_pass_cutoff(self):
        self.seconds = 55
        self.publisher._metadata_before = 60
        self.publisher.keep_rooms(None, self.binding.tenant)
        self.assertEqual(len(self.actions('room.sync')), 1)
        self.assertEqual(self.publisher.content_cadence.rooms[self.binding.tenant], 115)


class RoomTurnCadenceTests(PublisherFixture, TestCase):
    def setUp(self):
        super().setUp()
        from tenancy.rooms import invite_bot, accept_bot
        self.seconds = 0.0
        patcher = mock.patch('publication.content_publisher.time.monotonic', side_effect=lambda: self.seconds)
        patcher.start()
        self.addCleanup(patcher.stop)
        creator, owner = self.members[0][0], self.members[1][0]
        self.room = create_room(creator, 'Cached turn', 'company')
        join_room(owner, self.room)
        self.bot = accept_bot(owner, self.room, invite_bot(creator, self.room, owner).pk, str(uuid4()))
        self.turn = dict(id=str(uuid4()), tenant=self.binding.tenant, owner=str(owner.pk),
            room=str(self.room.pk), room_bot=str(self.bot.pk), asker=str(creator.pk),
            created=self.clock[0].timestamp(), authority_digest=None, workspace='')
        self.turns = [self.turn]
        original = self.publisher.call
        self.calls = []
        def call(target, request):
            self.calls.append(dict(request))
            if request['action'] == 'room.sync':
                return True
            if request['action'] == 'room.standing':
                return [dict(turn) for turn in self.turns]
            if request['action'] == 'room.bind':
                self.turn.update(authority_digest=request['authority_digest'], workspace=request['workspace'])
                return True
            return original(target, request)
        self.publisher.call = call
        self.publisher.content_cadence = ContentCadence()
        self.loop = self.publisher._change_loop = PublicationLoop(self.publisher.companies,
            self.publisher._publish_work, content_changes=self.publisher.content_cadence,
            wall=lambda: self.clock[0], monotonic=lambda: self.seconds,
            prune=lambda *args, **kwargs: None)
        for _ in range(3):
            self.step()
        self.calls.clear()

    def step(self, seconds=1):
        self.seconds += seconds
        self.advance(seconds)
        self.publisher.step()

    def document(self):
        from .models import NodeAuthorityPublication
        from workspaces.node_authority import NodeAuthorityDocument
        return NodeAuthorityDocument.decode(bytes(NodeAuthorityPublication.objects.get().document))

    def test_logout_rebuild_checks_sources_without_preparing_unchanged_room_turns(self):
        from django.contrib.sessions.models import Session
        from .models import DesktopEligibility
        row = DesktopEligibility.objects.get(membership=self.members[3][0], schedule=None, room_turn=None)
        Session.objects.filter(pk=row.session_key).delete()
        counts = self.counted(self.step)
        self.assertLessEqual(counts['publisher:room-turn-standing'], 2)
        self.assertNotIn(row.pk, {session.session_digest for session in self.document().sessions})
        self.assertIn(self.turn['authority_digest'], {session.session_digest for session in self.document().sessions})
        self.assertFalse(any(call['action'] == 'room.bind' for call in self.calls))

    def test_removed_bot_invalidates_cached_metadata_and_withdraws_its_turn(self):
        from tenancy.rooms import remove_bot
        from .models import DesktopEligibility
        remove_bot(self.members[1][0], self.room, self.bot.pk)
        self.step()
        self.assertNotIn(self.turn['authority_digest'], {session.session_digest for session in self.document().sessions})
        self.assertFalse(DesktopEligibility.objects.filter(pk=self.turn['authority_digest'], revoked_at=None).exists())

    def test_lost_content_binding_is_repaired_from_current_sources(self):
        digest, workspace = self.turn['authority_digest'], self.turn['workspace']
        self.turn.update(authority_digest=None, workspace='')
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from workspaces.stream_wake import ROOM_DUE
        with CaptureQueriesContext(connection) as queries:
            self.step(5)
        self.assertEqual((self.turn['authority_digest'], self.turn['workspace']), (digest, workspace))
        self.assertEqual(sum(call['action'] == 'room.bind' for call in self.calls), 1)
        # After the node document holds the bound turn, one notice wakes the runtime's due read.
        sent = [index for index, query in enumerate(queries.captured_queries) if ROOM_DUE in query['sql']]
        self.assertEqual(len(sent), 1)
        self.assertTrue(any('nodeauthoritypublication' in query['sql'].lower() for query in queries.captured_queries[:sent[0]]))
        with CaptureQueriesContext(connection) as queries:
            self.step(5)  # A cycle that binds nothing sends no notice.
        self.assertFalse(any(ROOM_DUE in query['sql'] for query in queries.captured_queries))

    def test_missing_live_binding_cannot_use_cached_preparation(self):
        from .models import DesktopEligibility
        old = self.turn['authority_digest']
        DesktopEligibility.objects.filter(pk=old).update(revoked_at=self.clock[0], revocation_reason='fixture-ended')
        self.step()
        self.assertNotEqual(self.turn['authority_digest'], old)
        self.assertIn(self.turn['authority_digest'], {session.session_digest for session in self.document().sessions})

    def test_log_failure_discards_preparation_metadata(self):
        self.loop.reader = mock.Mock(side_effect=OperationalError('Unreadable'))
        counts = self.counted(self.step)
        self.assertGreater(counts['publisher:room-turn-standing'], 2)
        self.assertIn(self.turn['authority_digest'], {session.session_digest for session in self.document().sessions})

    def test_direct_cycle_rechecks_instead_of_using_driver_metadata(self):
        counts = self.counted(self.publisher.cycle)
        self.assertGreater(counts['publisher:room-turn-standing'], 2)
        self.assertIn(self.turn['authority_digest'], {session.session_digest for session in self.document().sessions})


    def test_ended_turn_is_removed_and_its_metadata_is_discarded(self):
        from .models import RoomTurnAuthority
        self.turns.clear()
        self.step(5)
        self.assertIsNotNone(RoomTurnAuthority.objects.get(pk=self.turn['id']).revoked_at)
        self.assertNotIn(self.turn['authority_digest'], {session.session_digest for session in self.document().sessions})
        self.assertEqual(self.publisher.content_cadence.room_turns.get(self.binding.tenant, {}), {})


class CatalogCadenceTests(SkillCatalogFixture):
    def setUp(self):
        super().setUp()
        self.seconds = 0.0
        self.base_wall = time.time()
        wall = mock.patch('publication.content_publisher.time.time', side_effect=lambda: self.base_wall + self.seconds)
        wall.start()
        self.addCleanup(wall.stop)
        patcher = mock.patch('publication.content_publisher.time.monotonic', side_effect=lambda: self.seconds)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.operator = User.objects.create_user(username='content-cadence-operator', is_staff=True)
        self.skill = create_candidate(operator=self.operator.username, reason='synthetic fixture', bundle={
            'name': 'cadence-plan', 'description': 'Plan.', 'identifier': 'official/cadence-plan',
            'source': 'official', 'trust_level': 'official', 'scan_verdict': 'safe', 'files': {'SKILL.md': '# Plan'}})
        add_verification(operator=self.operator.username, reason='synthetic fixture', skill_id=self.skill.pk,
                         **evidence(model_families=[]))
        publish(operator=self.operator.username, reason='synthetic fixture', skill_id=self.skill.pk)
        self.references = [{'scope': 'platform', 'catalog_id': str(self.skill.pk), 'revision': self.skill.revision,
                            'digest': self.skill.digest}]
        self.local = LocalSkillCatalogPublication()
        self.requests, self.events = [], []
        self.failure = None
        publisher = self.publisher = object.__new__(ContentPublisher)
        publisher.config = {'skill_catalog_profile': 'desktop-v1', 'audit_socket': '/test-audit'}
        publisher.content_cadence = ContentCadence()
        publisher._skill_catalog_previous = {}
        publisher.timings, publisher._stage, publisher._entered = {}, 'startup', 0.0
        publisher.call = self.call
        audit = mock.patch('publication.content_publisher.rpc', side_effect=self.audit)
        audit.start()
        self.addCleanup(audit.stop)
        self.refresh()
        self.requests.clear()
        self.events.clear()

    def audit(self, path, request):
        self.events.append(('audit', request['action'], request.get('outcome')))
        return str(uuid4()) if request['action'] == 'reserve' else True

    def call(self, target, request):
        action = request['action']
        self.requests.append(dict(request))
        self.events.append(('content', action))
        if self.failure == (action, request.get('subject')):
            raise ProviderDenied('Catalog unavailable')
        if action == 'skill_catalog.subject_refs':
            return self.references if request['subject'] == str(self.inside.pk) else []
        if action == 'skill_catalog.begin':
            return self.local.begin(**{key: value for key, value in request.items() if key != 'action'})
        if action == 'skill_catalog.add':
            self.local.add(request['token'], request['revision'])
            return True
        if action == 'skill_catalog.commit':
            return self.local.commit(request['token'])
        if action == 'skill_catalog.confirm':
            return self.local.confirm(request['token'])
        raise AssertionError(action)

    def refresh(self):
        self.publisher.publish_skill_catalog(None, str(self.company.pk))

    def actions(self, action):
        return [request for request in self.requests if request['action'] == action]

    def current(self):
        return self.local.current({'tenant': str(self.company.pk), 'subject': str(self.inside.pk)})

    def test_catalog_is_idle_before_reference_refresh_at_fifty_seconds(self):
        self.seconds = 49
        with self.assertNumQueries(0):
            self.refresh()
        self.assertEqual(self.requests, [])

        self.seconds = 50
        self.refresh()
        subjects = list(Membership.objects.filter(organization=self.company, status='active'))
        self.assertEqual(len(self.actions('skill_catalog.subject_refs')), len(subjects))
        self.assertTrue(self.actions('skill_catalog.add'))
        for request in self.actions('skill_catalog.add'):
            self.assertNotIn('ambient_guide', request['revision'])
        self.assertEqual(len(self.current().revisions), 1)
        for subject in subjects:
            begin = next(request for request in self.requests if request['action'] == 'skill_catalog.begin'
                         and request['subject'] == str(subject.pk))
            self.assertEqual(begin['count'], 1)

    def test_retirement_withdraws_using_retained_references_without_waiting(self):
        stored_state(PlatformSkill.objects.get(pk=self.skill.pk), PlatformSkill.State.RETIRED)
        self.publisher.content_cadence.changed(None, 'platform_skill')
        self.seconds = 1
        self.refresh()
        self.assertEqual(self.actions('skill_catalog.subject_refs'), [])
        self.assertEqual(self.current().revisions, {})
        self.assertIn(('audit', 'reserve', None), self.events)
        self.assertLess(self.events.index(('audit', 'reserve', None)),
                        self.events.index(('content', 'skill_catalog.begin')))
        commit = self.events.index(('content', 'skill_catalog.commit'))
        finish = self.events.index(('audit', 'finish', 'created'))
        confirm = self.events.index(('content', 'skill_catalog.confirm'))
        self.assertLess(commit, finish)
        self.assertLess(finish, confirm)

    def test_source_time_limit_revalidates_eligibility_without_reference_rpc(self):
        from tenancy.models import PolicyTeamMembership
        expiry = timezone.now() + timedelta(seconds=1)
        PolicyTeamMembership.objects.filter(team=self.engineering, subject=self.inside).update(expires_at=expiry)
        self.publisher.content_cadence.changed(str(self.company.pk), 'team_membership')
        self.refresh()
        self.requests.clear()
        self.publisher.content_cadence.expired(str(self.company.pk))
        with mock.patch('django.utils.timezone.now', return_value=expiry):
            self.refresh()
        self.assertEqual(self.actions('skill_catalog.subject_refs'), [])
        self.assertNotIn(str(self.engineering.pk), self.current().teams)

    def test_new_content_reference_waits_for_next_reference_window(self):
        self.references.clear()
        self.publisher.content_cadence.changed(str(self.company.pk), 'membership')
        self.seconds = 1
        self.refresh()
        self.assertEqual(len(self.current().revisions), 1)
        self.assertEqual(self.actions('skill_catalog.subject_refs'), [])
        self.seconds = 50
        self.refresh()
        self.assertTrue(all(item.catalog_readable and not item.verified_profiles
                            for item in self.current().revisions.values()))

    def test_failed_subject_read_remains_due_and_other_subjects_continue(self):
        self.seconds = 50
        self.failure = ('skill_catalog.subject_refs', str(self.inside.pk))
        self.refresh()
        self.assertTrue(any(request['subject'] != str(self.inside.pk)
                            for request in self.actions('skill_catalog.begin')))
        self.failure = None
        self.requests.clear()
        self.seconds = 51
        self.refresh()
        self.assertEqual([request['subject'] for request in self.actions('skill_catalog.subject_refs')],
                         [str(self.inside.pk)])
        self.assertEqual(len(self.current().revisions), 1)

    def test_failed_publication_does_not_mark_a_subject_refreshed(self):
        prior = dict(self.publisher._skill_catalog_previous)
        self.seconds = 50
        self.failure = ('skill_catalog.begin', str(self.inside.pk))
        self.refresh()
        self.assertEqual(self.publisher._skill_catalog_previous[str(self.inside.pk)], prior[str(self.inside.pk)])
        self.assertIn(('audit', 'finish', 'unknown'), self.events)
        self.failure = None
        self.seconds = 51
        self.refresh()
        self.assertGreater(self.publisher._skill_catalog_previous[str(self.inside.pk)][1], 50)

    def test_observed_platform_retirement_invalidates_the_catalog_clock(self):
        tenant = str(self.company.pk)
        def publish_work(tenants, *, full=False):
            self.refresh()
            return {tenant: None}, {}
        loop = PublicationLoop(lambda: (tenant,), publish_work,
            content_changes=self.publisher.content_cadence,
            monotonic=lambda: self.seconds, prune=lambda *args, **kwargs: None)
        loop.step()
        self.requests.clear()
        stored_state(PlatformSkill.objects.get(pk=self.skill.pk), PlatformSkill.State.RETIRED)
        self.seconds = 1
        loop.step()
        self.assertEqual(self.current().revisions, {})
        self.assertEqual(self.actions('skill_catalog.subject_refs'), [])

    def test_ambient_guide_publication_and_retirement_refresh_warm_refs(self):
        tenant = str(self.company.pk)
        def work(tenants, *, full=False):
            self.refresh()
            return {tenant: None}, {}
        loop = PublicationLoop(lambda: (tenant,), work, content_changes=self.publisher.content_cadence,
            monotonic=lambda: self.seconds, prune=lambda *args, **kwargs: None)
        loop.step()
        row = create_candidate(operator=self.operator.username, reason='guide scenario', bundle={
            'name': 'dezk-help-admin', 'description': 'Product help.', 'identifier': 'official/dezk-help-admin',
            'source': 'official', 'trust_level': 'official', 'scan_verdict': 'safe', 'files': {'SKILL.md': 'Product help.'}})
        add_verification(operator=self.operator.username, reason='guide scenario', skill_id=row.pk,
            **evidence(model_families=[], limitations='Model-independent text; synthetic only.'))
        publish(operator=self.operator.username, reason='guide scenario', skill_id=row.pk)
        self.requests.clear()
        self.seconds = 1
        loop.step()
        self.assertEqual([item.name for item in self.current().revisions.values() if item.catalog_readable and item.name == 'dezk-help-admin'], ['dezk-help-admin'])
        self.assertTrue(any(request['revision'].get('catalog_readable') is True
                            for request in self.actions('skill_catalog.add')))
        self.assertEqual(self.actions('skill_catalog.subject_refs'), [])
        stored_state(PlatformSkill.objects.get(pk=row.pk), PlatformSkill.State.RETIRED)
        self.seconds = 2
        loop.step()
        self.assertNotIn('dezk-help-admin', [item.name for item in self.current().revisions.values()])
        self.assertEqual(self.actions('skill_catalog.subject_refs'), [])

    def test_failed_confirmation_remains_due(self):
        prior = dict(self.publisher._skill_catalog_previous)
        self.seconds = 50
        self.failure = ('skill_catalog.confirm', None)
        self.refresh()
        self.assertEqual(self.publisher._skill_catalog_previous, prior)
        self.failure = None
        self.requests.clear()
        self.seconds = 51
        self.refresh()
        with self.assertRaises(ProviderDenied):
            self.current()
        self.seconds = 81  # the existing 30-second prepared-stage lifetime has passed
        self.refresh()
        self.assertEqual(self.actions('skill_catalog.subject_refs'), [])
        self.assertGreater(self.publisher._skill_catalog_previous[str(self.inside.pk)][1], 50)

    def test_malformed_reference_read_does_not_become_fresh_evidence(self):
        valid = list(self.references)
        self.references[:] = [{'unexpected': 'field'}]
        self.seconds = 50
        self.refresh()
        retained = self.publisher.content_cadence.refs[(str(self.company.pk), str(self.inside.pk))]
        self.assertEqual(retained[1], 50)
        self.references[:] = valid
        self.requests.clear()
        self.seconds = 51
        self.refresh()
        self.assertEqual([request['subject'] for request in self.actions('skill_catalog.subject_refs')],
                         [str(self.inside.pk)])

    def test_shared_pass_refreshes_references_and_snapshot_before_next_pass(self):
        self.seconds = 45
        self.publisher._metadata_before = 50
        self.requests.clear()
        self.refresh()
        self.assertTrue(self.actions('skill_catalog.subject_refs'))
        self.assertTrue(self.actions('skill_catalog.confirm'))
        tenant = str(self.company.pk)
        for key, (_, deadline) in self.publisher.content_cadence.refs.items():
            if key[0] == tenant:
                self.assertEqual(deadline, 95)
        self.publisher._metadata_before = 0
        self.requests.clear()
        self.seconds = 46
        self.refresh()
        self.assertEqual(self.actions('skill_catalog.subject_refs'), [])

    def test_manual_cycle_cannot_leave_older_reference_evidence_for_the_driver(self):
        self.references.clear()
        self.seconds = 1
        with mock.patch.object(self.publisher, '_cycle', side_effect=lambda **kwargs: self.refresh()):
            self.publisher.cycle()
        self.assertTrue(all(item.catalog_readable and not item.verified_profiles
                            for item in self.current().revisions.values()))
        self.publisher.content_cadence.changed(str(self.company.pk), 'membership')
        self.seconds = 2
        self.refresh()
        self.assertTrue(all(item.catalog_readable and not item.verified_profiles
                            for item in self.current().revisions.values()))

    def test_inactive_subject_reference_cache_is_removed(self):
        Membership.objects.filter(pk=self.inside.pk).update(status=Membership.Status.SUSPENDED)
        self.publisher.content_cadence.changed(str(self.company.pk), 'membership')
        self.refresh()
        self.assertNotIn((str(self.company.pk), str(self.inside.pk)), self.publisher.content_cadence.refs)


class IdleContentCostTests(SimpleTestCase):
    def test_unchanged_stage_cost_is_zero_for_one_ten_fifty_companies(self):
        publisher = object.__new__(ContentPublisher)
        publisher.config = {'skill_catalog_profile': 'desktop-v1'}
        publisher.content_cadence = ContentCadence()
        publisher.call = mock.Mock(side_effect=AssertionError('Unexpected RPC'))
        # Other tests establish these clocks from real source reads and
        # publication. SimpleTestCase refuses any database use here.
        with mock.patch('publication.content_publisher.time.monotonic', return_value=1):
            for count in (1, 10, 50):
                tenants = [str(uuid4()) for _ in range(count)]
                for tenant in tenants:
                    publisher.content_cadence.rooms[tenant] = 60
                    publisher.content_cadence.catalog[tenant] = 50
                for tenant in tenants:
                    publisher.keep_rooms(None, tenant)
                    publisher.publish_skill_catalog(None, tenant)
        publisher.call.assert_not_called()
