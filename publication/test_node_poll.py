"""Checked memory polls, observed invalidations and database fallback under ADR 0162."""
from dataclasses import replace
from datetime import timedelta
import threading
from unittest import mock
from uuid import uuid4

from django.db import IntegrityError, OperationalError, transaction
from django.test import SimpleTestCase, TestCase

from workspaces.firecracker import ProviderDenied
from workspaces.node_authority import NodeAuthorityBinding, NodeAuthorityDocument, SessionEligibility, SubjectAuthority
from .authority_changes import Change, ChangeBatch
from .models import AuthorityRecord, DesktopEligibility
from .node_authority import NodePublicationService
from .node_poll import NodePollCache
from .publisher_loop import PublicationLoop
from .test_publisher_loop import Clock, Wake
from .test_publisher_query_counts import PublisherFixture


def document(binding, now, revision=1):
    issued = int(now.timestamp() * 1000)
    return NodeAuthorityDocument(binding, revision, 0, issued, issued + 30_000, (), ())


class MemoryPollTests(SimpleTestCase):
    def setUp(self):
        self.clock = Clock()
        self.binding = NodeAuthorityBinding(str(uuid4()), str(uuid4()), str(uuid4()))
        self.cache = NodePollCache(self.binding.node, 'demo', wall=self.clock.wall,
                                   monotonic=lambda: self.clock.seconds)
        self.document = document(self.binding, self.clock.wall())
        self.cache.store(self.document, None)
        self.cache.verified(5)
        self.service = NodePublicationService(self.binding, node_uids=frozenset({10}), world='demo', cache=self.cache)

    def get(self, **kwargs):
        return self.cache.get(self.binding.node, self.binding.tenant, 'demo', **kwargs)

    def test_one_ten_fifty_company_idle_polls_use_no_database(self):
        # SimpleTestCase forbids all database access, including named-company
        # route resolution. These entries come only from the trusted publisher.
        for count in (1, 10, 50):
            bindings = [self.binding, *[replace(self.binding, tenant=str(uuid4())) for _ in range(count - 1)]]
            for binding in bindings:
                self.cache.store(document(binding, self.clock.wall()), None)
            for binding in bindings:
                value = self.service.handle({'action': 'node.current', 'tenant': binding.tenant}, 10)
                self.assertEqual(NodeAuthorityDocument.decode(value.encode()).binding, binding)
        self.assertEqual(self.service.handle({'action': 'node.current'}, 10), self.document.encode().decode())

    def test_invalid_peer_and_request_never_read_memory(self):
        requests = [({'action': 'node.current'}, 0), ({'action': 'node.current'}, True),
            ({'action': 'node.current', 'tenant': 'bad'}, 10),
            ({'action': 'node.current', 'tenant': self.binding.tenant.upper()}, 10),
            ({'action': 'node.current', 'tenant': self.binding.tenant, 'extra': True}, 10)]
        with mock.patch.object(self.cache, 'get', wraps=self.cache.get) as get:
            for request, uid in requests:
                with self.subTest(request=request, uid=uid), self.assertRaises(ProviderDenied):
                    self.service.handle(request, uid)
            get.assert_not_called()


    def test_document_deadline_applies_even_with_a_long_health_limit(self):
        self.cache.verified(100)
        self.clock.seconds = 30
        self.assertIsNone(self.get())


    def test_failed_cache_read_uses_the_checked_fetch(self):
        with mock.patch.object(self.cache, 'get', side_effect=RuntimeError('Unavailable')), \
                mock.patch('publication.node_authority.current_node_authority', return_value=b'checked'):
            self.assertEqual(self.service.handle({'action': 'node.current'}, 10), 'checked')


class StreamGateTests(SimpleTestCase):
    def setUp(self):
        self.clock = Clock()
        self.binding = NodeAuthorityBinding(str(uuid4()), str(uuid4()), str(uuid4()))
        self.cache = NodePollCache(self.binding.node, wall=self.clock.wall, monotonic=lambda: self.clock.seconds)
        self.wake = Wake(self.clock)
        self.rows, self.failed, self.full = [], False, []
        self.value = document(self.binding, self.clock.wall())
        self.loop = PublicationLoop(lambda: (self.binding.tenant,), self.publish, wake=self.wake,
            reader=self.read, prune=lambda *args, **kwargs: None, poll_cache=self.cache,
            wall=self.clock.wall, monotonic=lambda: self.clock.seconds, sleep=self.clock.sleep)
        self.loop.step()
        self.assertEqual(self.get(), self.value.encode())

    def get(self):
        return self.cache.get(self.binding.node, self.binding.tenant, None)

    def read(self, cursor):
        return ChangeBatch(tuple(row for row in self.rows if row.id > cursor))

    def publish(self, tenants, *, full=False):
        self.full.append(full)
        if self.failed:
            return {}, {self.binding.tenant: ProviderDenied('Build unavailable')}
        self.cache.store(self.value, None)
        return {self.binding.tenant: None}, {}


    def test_short_sqlite_reads_keep_concurrent_authenticated_polls_in_memory(self):
        self.loop.wake = None
        self.loop.read_at = 0
        self.check_continuous_polls(slow_read=True)

    def test_short_company_checks_keep_concurrent_authenticated_polls_in_memory(self):
        self.check_continuous_polls(slow_read=False)

    def check_continuous_polls(self, *, slow_read):
        service = NodePublicationService(self.binding, node_uids=frozenset({10}), cache=self.cache)
        polls = []
        def elapsed(seconds):
            target = self.clock.seconds + seconds
            while self.clock.seconds < target:
                self.clock.seconds = min(target, self.clock.seconds + .01)
                polls.append(service.handle({'action': 'node.current'}, 10))
        if slow_read:
            read = self.loop.reader
            def checked_read(cursor):
                elapsed(.04)
                return read(cursor)
            self.loop.reader = checked_read
        else:
            companies = self.loop.companies
            def checked_companies():
                elapsed(.04)
                return companies()
            self.loop.companies = checked_companies
        self.loop.sleep = elapsed
        self.wake.wait = lambda seconds: (elapsed(seconds), False)[1]
        with mock.patch('publication.node_authority.current_node_authority', return_value=b'fallback') as fallback:
            while self.clock.seconds < 10:
                self.loop.wait()
                self.loop.step()
        self.assertGreater(len(polls), 900)
        self.assertEqual(set(polls), {self.value.encode().decode()})
        fallback.assert_not_called()


    def test_wait_retry_floor_cannot_cross_a_near_health_check(self):
        self.clock.seconds = .85
        self.loop.wait()
        self.assertAlmostEqual(self.clock.seconds, .9)
        self.assertEqual(self.get(), self.value.encode())


    def test_notification_suspends_memory_before_the_log_read(self):
        self.wake.notified = True
        self.loop.wait()
        self.assertIsNone(self.get())
        self.loop.step()
        self.assertEqual(self.get(), self.value.encode())


    def test_database_read_failure_closes_a_silent_listener_before_memory_returns(self):
        self.loop.reader = mock.Mock(side_effect=[OperationalError('Unavailable'), ChangeBatch(())])
        self.loop.read_requested = True
        self.loop.step()
        self.assertFalse(self.wake.connected)
        self.assertIsNone(self.get())
        self.loop.reader = self.read
        self.loop.step()
        self.assertTrue(self.wake.connected)
        self.assertTrue(self.full[-1])
        self.assertEqual(self.get(), self.value.encode())


    def test_retention_connection_failure_resets_listener_without_losing_work(self):
        self.loop.prune = mock.Mock(side_effect=OperationalError('Unavailable'))
        self.loop.prune_at = 0
        self.loop.step()
        self.assertFalse(self.wake.connected)
        self.assertIsNone(self.get())
        self.assertEqual(self.loop.pending, set())
        self.loop.prune = lambda *args, **kwargs: None
        self.loop.step()
        self.assertTrue(self.wake.connected)
        self.assertTrue(self.full[-1])
        self.assertEqual(self.get(), self.value.encode())


    def test_listener_loss_and_reconnect_invalidate_memory(self):
        self.wake.broken = True
        self.loop.wait()
        self.assertIsNone(self.get())
        self.wake.broken = False
        self.loop.step()
        self.assertTrue(self.full[-1])
        self.assertEqual(self.get(), self.value.encode())

    def test_unread_log_tail_never_permits_memory(self):
        self.loop.reader = lambda cursor: ChangeBatch((), more=True)
        self.loop.read_requested = True
        self.loop.step()
        self.assertIsNone(self.get())


    def test_unexpected_driver_error_and_close_clear_memory(self):
        self.loop.companies = mock.Mock(side_effect=RuntimeError('Unavailable'))
        self.loop.maintenance_at = 0
        with self.assertRaises(RuntimeError):
            self.loop.step()
        self.assertIsNone(self.get())
        self.cache.store(self.value, None)
        self.cache.verified(5)
        self.loop.close()
        self.assertIsNone(self.get())


class PublisherMemoryTests(PublisherFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.elapsed = 0.0
        self.cache = self.publisher.node_poll_cache = NodePollCache(self.binding.node,
            wall=lambda: self.clock[0], monotonic=lambda: self.elapsed)
        self.loop = self.publisher._change_loop = PublicationLoop(self.publisher.companies,
            self.publisher._publish_work, wall=lambda: self.clock[0], monotonic=lambda: self.elapsed,
            poll_cache=self.cache, prune=lambda *args, **kwargs: None)
        self.service = NodePublicationService(self.binding, node_uids=frozenset({0}), cache=self.cache)
        self.step()
        self.step()  # drain source writes made during first publication

    def step(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.publisher.step()

    def poll(self):
        return self.service.handle({'action': 'node.current'}, 0)

    def advance_loop(self, seconds=1):
        self.elapsed += seconds
        self.advance(seconds)
        self.step()

    def test_wake_follows_commit_and_the_driver_post_work_read(self):
        self.publisher.node_wake = mock.Mock()
        self.publisher._node_wake_pending = False
        events = []
        original = self.loop.reader
        def read(cursor):
            result = original(cursor)
            events.append('read')
            return result
        self.loop.reader = read
        self.publisher.node_wake.request.side_effect = lambda: events.append('wake')
        self.loop.pending.add(self.binding.tenant)
        self.step()  # TestCase executes commit callbacks after the step returns.
        self.publisher.node_wake.request.assert_not_called()
        self.assertTrue(self.publisher._node_wake_pending)
        self.loop.read_requested = True
        self.step()
        self.publisher.node_wake.request.assert_called_once_with()
        self.assertEqual(events[-2:], ['read', 'wake'])

    def test_rolled_back_publication_does_not_schedule_a_wake(self):
        from django.db import transaction
        self.publisher.node_wake = mock.Mock()
        self.publisher._node_wake_pending = False
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                self.publisher._remember_poll(self.publisher.node_network)
                transaction.set_rollback(True)
        self.step()
        self.publisher.node_wake.request.assert_not_called()
        self.assertFalse(self.publisher._node_wake_pending)

    def test_published_document_and_renewal_poll_without_database_queries(self):
        with self.assertNumQueries(0):
            first = self.poll()
        for _ in range(20):
            self.advance_loop()
        with self.assertNumQueries(0):
            renewed = self.poll()
        before, after = [NodeAuthorityDocument.decode(raw.encode()) for raw in (first, renewed)]
        self.assertTrue(after.renews(before))
        self.assertEqual(after.binding, self.binding)

    def test_failed_restriction_publication_cannot_return_old_memory(self):
        AuthorityRecord.objects.create(organization=self.organization, revision=10000,
            kind=AuthorityRecord.Kind.RESTRICTION, payload={'operation': 'synthetic-restriction'})
        with mock.patch.object(self.publisher.node_network, 'audit', side_effect=ProviderDenied('Refused')):
            with self.assertRaises(ProviderDenied):
                self.advance_loop()
        with self.assertRaises(ProviderDenied):
            self.poll()

    def test_busy_publisher_cannot_hide_a_restriction_at_the_two_second_poll(self):
        AuthorityRecord.objects.create(organization=self.organization, revision=10000,
            kind=AuthorityRecord.Kind.RESTRICTION, payload={'operation': 'synthetic-restriction'})
        self.elapsed += 2
        self.advance(2)  # no publisher work or log read while it is blocked
        with self.assertRaises(ProviderDenied):
            self.poll()

    def test_login_expiry_refuses_before_the_driver_runs(self):
        row = DesktopEligibility.objects.filter(schedule=None).first()
        limit = self.clock[0] + timedelta(seconds=2)
        DesktopEligibility.objects.filter(pk=row.pk).update(absolute_login_expiry=limit, session_limit=limit)
        self.advance_loop()
        self.advance(1)
        self.elapsed += 1
        with self.assertRaises(ProviderDenied):
            self.poll()

    def test_post_publication_read_observes_a_committed_source_change(self):
        original = self.loop.publish
        def publish(tenants, *, full=False):
            result = original(tenants, full=full)
            from workspaces.models import Workspace
            Workspace.objects.filter(pk=self.members[0][1].pk).update(authority_revision=999)
            return result
        self.loop.publish = publish
        self.loop.pending.add(self.binding.tenant)
        self.step()
        with self.assertRaises(ProviderDenied):
            self.poll()

    def test_named_company_assignment_removal_revokes_memory_route(self):
        from tenancy.models import Organization, World, WorldAssignment
        world = World.objects.create(pk='memory-world')
        other = Organization.objects.create(name='Other', slug='other-memory')
        WorldAssignment.objects.create(organization=other, world=world, state='ready')
        self.publisher.config['world'] = world.pk
        self.cache.world = world.pk
        self.service.world = world.pk
        self.loop.maintenance_at = 0
        self.step()
        self.step()
        request = {'action': 'node.current', 'tenant': str(other.pk)}
        with self.assertNumQueries(0):
            raw = self.service.handle(request, 0)
        self.assertEqual(NodeAuthorityDocument.decode(raw.encode()).binding.tenant, str(other.pk))
        WorldAssignment.objects.filter(organization=other).update(state='refused')
        self.advance_loop()
        with self.assertRaises(ProviderDenied):
            self.service.handle(request, 0)
        self.step()
        with self.assertNumQueries(0):
            self.poll()

    def test_rollback_never_installs_uncommitted_document_evidence(self):
        self.cache.invalidate()
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                self.publisher._publish_work((self.binding.tenant,))
                self.assertIsNone(self.cache.get(self.binding.node, self.binding.tenant, None))
                transaction.set_rollback(True)
        self.assertIsNone(self.cache.get(self.binding.node, self.binding.tenant, None))

    def test_commit_callback_cannot_restore_an_invalidated_document(self):
        self.cache.invalidate()
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self.publisher._publish_work((self.binding.tenant,))
        self.assertTrue(callbacks)
        self.cache.invalidate((self.binding.tenant,))
        for callback in callbacks:
            callback()
        self.assertIsNone(self.cache.get(self.binding.node, self.binding.tenant, None))
