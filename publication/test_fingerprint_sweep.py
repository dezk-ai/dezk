"""Change-driven renewal, staggered repair, and complete poll fallback."""
from dataclasses import replace
from datetime import timedelta
from io import StringIO
from unittest import mock
from uuid import uuid4

from django.db import connection, transaction
from django.test import SimpleTestCase, TestCase

from tenancy.models import Membership, Team, PolicyTeamMembership
from workspaces.firecracker import ProviderDenied
from workspaces.node_authority import NodeAuthorityBinding
from . import node_authority
from .authority_changes import ChangeBatch
from .authority_triggers import trigger_names
from .authority_trigger_registry import SOURCES
from .fingerprint_sweep import FingerprintSweep
from .models import NodeAuthorityPublication
from .node_sources import Fingerprint
from .publisher_loop import PublicationLoop
from .test_node_poll import document
from .test_publisher_loop import Clock
from .test_publisher_query_counts import PublisherFixture
from django.conf import settings
from django.contrib.sessions.models import Session
from django.test import Client, override_settings
from tenancy.session_store import SessionStore
from .desktop import DesktopEligibility, revoke_desktop
from .models import AuthorityChange


class SweepTests(SimpleTestCase):
    def setUp(self):
        self.clock = Clock()
        self.reader = mock.Mock(return_value=Fingerprint('same', None, {'membership': 'same'}))
        self.sweep = FingerprintSweep(monotonic=lambda: self.clock.seconds, reader=self.reader)
        self.binding = NodeAuthorityBinding(str(uuid4()), str(uuid4()), str(uuid4()))
        self.doc = document(self.binding, self.clock.wall())
        self.sweep.remember(self.binding, self.reader.return_value, self.clock.wall(), self.doc, None)

    def get(self):
        return self.sweep.get(self.binding, self.doc.encode(), self.clock.wall())

    def due(self):
        self.clock.seconds = self.sweep.deadlines[self.binding.tenant]
        return self.sweep.sweep(self.clock.wall())


    def test_company_phases_spread_one_hundred_checks_within_five_minutes(self):
        for _ in range(100):
            binding = replace(self.binding, tenant=str(uuid4()))
            self.sweep.remember(binding, self.reader.return_value, self.clock.wall(), document(binding, self.clock.wall()), None)
        deadlines = list(self.sweep.deadlines.values())
        self.assertTrue(all(0 < value <= 300 for value in deadlines))
        self.assertGreater(max(deadlines) - min(deadlines), 250)
        self.assertEqual(len(set(deadlines)), 101)
        self.assertEqual(self.sweep.sweep(self.clock.wall()), set())
        self.reader.assert_not_called()


    def test_error_or_missing_company_removes_evidence_and_retries_after_five_seconds(self):
        for failure in (RuntimeError('unreadable'), None):
            self.sweep.remember(self.binding, Fingerprint('same', None), self.clock.wall(), self.doc, None)
            self.reader.side_effect = failure
            self.reader.return_value = None
            self.assertEqual(self.due(), {self.binding.tenant})
            self.assertIsNone(self.get())
            self.assertAlmostEqual(self.sweep.next_at() - self.clock.seconds, 5)

    def test_local_and_global_invalidations_are_scoped(self):
        other = replace(self.binding, tenant=str(uuid4()))
        self.sweep.remember(other, self.reader.return_value, self.clock.wall(), document(other, self.clock.wall()), None)
        self.sweep.changed(other.tenant)
        self.assertIsNotNone(self.get())
        self.sweep.changed(None)
        self.assertIsNone(self.get())

    def test_time_and_monotonic_limits_and_document_hash_fail_closed(self):
        self.assertIsNone(self.sweep.get(self.binding, b'other', self.clock.wall()))
        bound = self.clock.wall() + timedelta(seconds=7)
        self.sweep.remember(self.binding, self.reader.return_value, self.clock.wall(), self.doc, bound)
        self.clock.seconds = 7
        self.assertIsNone(self.get())
        self.clock.seconds = 6
        self.assertIsNone(self.sweep.get(self.binding, self.doc.encode(), bound))


    def test_loop_sweep_invalidates_poll_and_metadata_before_publication(self):
        from .content_cadence import ContentCadence
        cadence = ContentCadence()
        cadence.rooms[self.binding.tenant] = cadence.catalog[self.binding.tenant] = 100
        cache = mock.Mock()
        def publish(tenants, full=False):
            self.assertIsNone(self.get())
            self.assertNotIn(self.binding.tenant, cadence.rooms)
            self.assertNotIn(self.binding.tenant, cadence.catalog)
            cache.invalidate.assert_called_with(tenants)
            return {self.binding.tenant: None}, {}
        loop = PublicationLoop(lambda: (self.binding.tenant,), publish,
            reader=lambda after: ChangeBatch(()), prune=lambda *args, **kwargs: None,
            wall=self.clock.wall, monotonic=lambda: self.clock.seconds,
            source_changes=self.sweep, content_changes=cadence, poll_cache=cache)
        loop.known = (self.binding.tenant,)
        loop.maintenance_at = 100
        self.reader.return_value = Fingerprint('different', None, {'membership': 'changed'})
        self.sweep.deadlines[self.binding.tenant] = 1
        self.clock.seconds = 1
        self.assertEqual(loop.step(), {})


class DriverSweepTests(PublisherFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.seconds = 0
        patcher = mock.patch('time.monotonic', side_effect=lambda: self.seconds)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sweep = self.publisher.fingerprint_sweep = FingerprintSweep(monotonic=lambda: self.seconds)
        self.loop = self.publisher._change_loop = PublicationLoop(self.publisher.companies, self.publisher._publish_work,
            source_changes=self.sweep, wall=lambda: self.clock[0], monotonic=lambda: self.seconds,
            prune=lambda *args, **kwargs: None)
        with self.captureOnCommitCallbacks(execute=True):
            self.publisher.step()
        self.tick(1)  # observe changes made by initial source preparation
        self.tick(1)

    def tick(self, seconds):
        self.seconds += seconds
        self.advance(seconds)
        with self.captureOnCommitCallbacks(execute=True):
            self.publisher.step()

    def stored(self):
        from workspaces.node_authority import NodeAuthorityDocument
        return NodeAuthorityDocument.decode(bytes(NodeAuthorityPublication.objects.get().document))

    def test_unchanged_driver_and_batched_renewals_have_no_fingerprint_query(self):
        self.sweep.deadlines[self.binding.tenant] = 299
        before = self.stored()
        with mock.patch.object(self.sweep, 'read', side_effect=AssertionError('Hot path fingerprint')):
            for _ in range(4):
                self.tick(5)
        self.assertTrue(self.stored().renews(before))
        self.assertGreater(self.stored().expires_at_ms, before.expires_at_ms)

    def test_observed_source_change_rebuilds_at_next_wake(self):
        member = self.members[2][0]
        Membership.objects.filter(pk=member.pk).update(status=Membership.Status.SUSPENDED)
        self.tick(1)
        self.assertNotIn(str(member.pk), {value.subject for value in self.stored().sessions})

    def test_missing_trigger_is_found_by_sweep_and_logs_source(self):
        source = next(source for source in SOURCES if source.name == 'membership')
        names = trigger_names(source, connection.vendor)
        # DDL is private to this transactional test database and rolls back.
        with connection.cursor() as cursor:
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
            cursor.execute(f'ALTER TABLE "tenancy_membership" DISABLE TRIGGER "{names[0]}"')
        member = self.members[2][0]
        Membership.objects.filter(pk=member.pk).update(status=Membership.Status.SUSPENDED)
        # No reader event is available: only the safety sweep can invalidate.
        self.loop.reader = lambda after: ChangeBatch(())
        self.sweep.deadlines[self.binding.tenant] = self.seconds + 1
        with mock.patch('sys.stdout', new_callable=StringIO) as output:
            self.tick(1)
        self.assertIn('source=membership', output.getvalue())
        self.assertNotIn(str(member.pk), {value.subject for value in self.stored().sessions})

    def test_sweep_error_forces_complete_build_without_retained_evidence(self):
        self.sweep.deadlines[self.binding.tenant] = self.seconds + 1
        real = node_authority._model_settings
        with mock.patch.object(self.sweep, 'reader', side_effect=RuntimeError('Unavailable')), \
                mock.patch('publication.node_authority._model_settings', wraps=real) as build:
            self.tick(1)
        self.assertGreater(build.call_count, 0)
        self.assertNotIn(self.binding, self.sweep.entries)

    def test_log_error_clears_evidence_before_recovery_build(self):
        self.loop.reader = mock.Mock(side_effect=RuntimeError('Unavailable'))
        real = node_authority._model_settings
        with mock.patch('publication.node_authority._model_settings', wraps=real) as build:
            self.tick(1)
        self.assertGreater(build.call_count, 0)

    def test_failed_complete_build_does_not_restore_evidence(self):
        self.sweep.changed(self.binding.tenant)
        self.loop.pending.add(self.binding.tenant)
        with mock.patch('publication.node_authority._model_settings', side_effect=ProviderDenied('Refused')):
            with self.assertRaises(ProviderDenied):
                self.tick(5)
        self.assertNotIn(self.binding, self.sweep.entries)

    def test_source_time_limit_rebuilds_without_a_database_write(self):
        team = Team.objects.create(organization=self.organization, name='Timed', revision=1)
        PolicyTeamMembership.objects.create(team=team, subject=self.members[0][0], revision=1,
            starts_at=self.clock[0] - timedelta(seconds=1), expires_at=self.clock[0] + timedelta(seconds=8))
        self.tick(1)
        bound = self.publisher.node_network.source_bound
        self.assertEqual(bound, self.clock[0] + timedelta(seconds=7))
        real = node_authority._model_settings
        with mock.patch('publication.node_authority._model_settings', wraps=real) as build:
            self.tick(7)
        self.assertGreater(build.call_count, 0)

    def test_database_poll_fallback_never_reads_a_fingerprint(self):
        with mock.patch('publication.node_sources.fingerprint', side_effect=AssertionError('Poll fingerprint')):
            self.assertEqual(node_authority.current_node_authority(self.binding), self.stored().encode())

    def test_rolled_back_batch_document_cannot_use_new_evidence(self):
        from .renewals import refresh_eligibilities, renew_nodes
        from .content_publisher import ELIGIBILITY_RENEW_BELOW
        before = self.stored().encode()
        network = self.publisher.node_network
        network.source_evidence = self.sweep
        self.advance(20)
        with transaction.atomic():
            refresh_eligibilities(self.publisher.issuer, [self.binding.tenant], now=self.clock[0],
                                 renew_below=ELIGIBILITY_RENEW_BELOW)
            renew_nodes([network], now=self.clock[0])
            self.assertNotEqual(self.stored().encode(), before)
            transaction.set_rollback(True)
        self.assertIsNone(self.sweep.get(self.binding, before, self.clock[0]))
        network.source_evidence = None

    def test_catalog_revisions_are_part_of_the_sweep(self):
        from tenancy.models import User
        from tenancy.platform_skills import create_candidate
        operator = User.objects.create_user(username='sweep-operator', is_staff=True, date_joined=self.clock[0])
        create_candidate(operator=operator.username, reason='synthetic sweep fixture', bundle={
            'name': 'sweep-plan', 'description': 'Plan.', 'identifier': 'official/sweep-plan',
            'source': 'official', 'trust_level': 'official', 'scan_verdict': 'safe', 'files': {'SKILL.md': '# Plan'}})
        self.loop.reader = lambda after: ChangeBatch(())
        self.sweep.deadlines[self.binding.tenant] = self.seconds + 1
        with mock.patch('sys.stdout', new_callable=StringIO) as output:
            self.tick(1)
        self.assertIn('source=platform_skill', output.getvalue())

    def test_rollback_of_same_document_build_cannot_install_source_evidence(self):
        team = Team.objects.create(organization=self.organization, name='Rollback bound', revision=1)
        membership = PolicyTeamMembership.objects.create(team=team, subject=self.members[0][0], revision=1,
            starts_at=self.clock[0] - timedelta(seconds=1), expires_at=self.clock[0] + timedelta(seconds=10))
        self.tick(1)
        before = self.stored().encode()
        network = self.publisher.node_network
        network.source_evidence = self.sweep
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                PolicyTeamMembership.objects.filter(pk=membership.pk).update(
                    expires_at=self.clock[0] + timedelta(seconds=100))
                self.sweep.changed(self.binding.tenant)
                network.publish()
                self.assertEqual(self.stored().encode(), before)
                transaction.set_rollback(True)
        self.assertNotIn(self.binding, self.sweep.entries)
        network.source_evidence = None

    def test_direct_cycle_discards_change_driver_evidence(self):
        self.publisher.cycle()
        self.assertEqual(self.sweep.entries, {})


# --- Merged from publication/test_session_publication.py ---

PASSWORD = 'session-publication-Pass-2026'

@override_settings(DESKTOP_RENEWAL_ENABLED=True, BOT_CHAT_CONFIGURED=True)
class SessionPublicationTests(PublisherFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.seconds = 0
        patcher = mock.patch('time.monotonic', side_effect=lambda: self.seconds)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sweep = self.publisher.fingerprint_sweep = FingerprintSweep(monotonic=lambda: self.seconds)
        self.loop = self.publisher._change_loop = PublicationLoop(
            self.publisher.companies, self.publisher._publish_work, source_changes=self.sweep,
            wall=lambda: self.clock[0], monotonic=lambda: self.seconds, prune=lambda *args, **kwargs: None)
        for _ in range(3):
            self.tick(1)
        self.member, _ = self.members[2]
        self.user = self.member.user
        self.user.set_password(PASSWORD)
        self.user.save()
        # The fixture enrolled this member without a page; the page signs in below.
        revoke_desktop(DesktopEligibility.objects.get(membership=self.member).session_digest)
        self.tick(1)
        self.client = Client()

    def tick(self, seconds):
        self.seconds += seconds
        self.advance(seconds)
        with self.captureOnCommitCallbacks(execute=True):
            self.publisher.step()

    def stored(self):
        from workspaces.node_authority import NodeAuthorityDocument
        return NodeAuthorityDocument.decode(bytes(NodeAuthorityPublication.objects.get().document))

    def sign_in(self):
        response = self.client.post('/accounts/login/', {'username': self.user.username, 'password': PASSWORD},
                                    secure=True)
        self.assertEqual(response.status_code, 302)

    def authorize(self):
        response = self.client.post('/desktop/authorize', '{}', content_type='application/json', secure=True)
        self.assertEqual(response.status_code, 200)
        return DesktopEligibility.objects.get(membership=self.member, revoked_at__isnull=True)

    def published(self):
        return {session.session_digest for session in self.stored().sessions}

    def changes(self, source):
        return AuthorityChange.objects.filter(source=source, tenant=self.organization.pk).count()

    def tick_without_sweep(self, seconds=1):
        # The next sweep is far away: only the change log can wake this work.
        deadline = self.sweep.deadlines[self.binding.tenant] = self.seconds + 1000
        self.tick(seconds)
        self.assertEqual(self.sweep.deadlines[self.binding.tenant], deadline)

    def settle(self):
        """Wake until a full build's evidence stands; the sign-in's own writes come first."""
        for _ in range(3):
            self.tick_without_sweep()
            if self.sweep.entries and not self.loop.pending:
                return
        self.fail('No source evidence after the sign-in.')

    def sweep_output(self):
        self.assertTrue(self.sweep.entries)
        self.sweep.deadlines[self.binding.tenant] = self.seconds + 1
        with mock.patch('sys.stdout', new_callable=StringIO) as output:
            self.tick(1)
        return output.getvalue()

    # A 15-minute idle limit needs 4 publisher wakes; the default 8 hours needed 97.
    @override_settings(SIGN_IN_IDLE_SECONDS=900)
    def test_a_new_sign_in_after_an_idle_end_is_published_at_the_next_wake(self):
        self.sign_in()
        first = self.authorize()
        self.tick_without_sweep()
        self.assertIn(first.session_digest, self.published())
        # The idle limit ends the login with no write; the publisher withdraws it.
        for _ in range(settings.SIGN_IN_IDLE_SECONDS // 300 + 1):
            self.tick(300)
        self.assertNotIn(first.session_digest, self.published())
        self.assertEqual(self.client.get('/', secure=True).status_code, 302)
        self.sign_in()
        second = self.authorize()
        self.assertNotEqual(second.session_digest, first.session_digest)
        self.tick_without_sweep()
        self.assertIn(second.session_digest, self.published())
        # The page authorizes again and reports activity; neither is a change.
        self.settle()
        self.advance(60)
        self.assertEqual(self.authorize(), second)
        self.client.post('/api/session/activity', '{}', content_type='application/json', secure=True)
        self.assertNotIn('mismatch', self.sweep_output())


    def test_a_rolled_back_session_save_records_nothing(self):
        from django.db import transaction
        self.sign_in()
        enrollment = self.authorize()
        before = self.changes('session')
        store = SessionStore(session_key=enrollment.session_key)
        with transaction.atomic():
            store['desktop_epoch'] = 9
            store.save()
            self.assertEqual(self.changes('session'), before + 1)
            transaction.set_rollback(True)
        self.assertEqual(self.changes('session'), before)
        self.assertEqual(Session.objects.get(session_key=enrollment.session_key).get_decoded()['desktop_epoch'], 1)
