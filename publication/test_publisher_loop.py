"""ADR 0162: committed change reads, source timers and notification recovery."""
from datetime import timedelta
import threading
from unittest import mock, skipUnless
from uuid import uuid4

from django.db import connection, connections, OperationalError
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.utils import timezone

from .authority_changes import Change, ChangeBatch, prune_processed, read_changes
from .models import AuthorityChange
from .publisher_loop import PostgresWake, PublicationLoop
from .test_publisher_query_counts import PublisherFixture


class Clock:
    def __init__(self):
        self.seconds = 0.0
        self.started = timezone.now()

    def wall(self):
        return self.started + timedelta(seconds=self.seconds)

    def sleep(self, seconds):
        self.seconds += seconds


class Wake:
    def __init__(self, clock):
        self.clock, self.connected, self.notified = clock, False, False
        self.broken = False

    def connect(self):
        new = not self.connected
        self.connected = True
        return new

    def wait(self, seconds):
        if self.broken:
            self.connected = False
            raise OSError('Disconnected')
        if self.notified:
            notified, self.notified = self.notified, False
            return notified
        self.clock.sleep(seconds)
        return False

    def close(self):
        self.connected = False

    def heartbeat(self):
        pass


class LoopTests(SimpleTestCase):
    def setUp(self):
        self.clock = Clock()
        self.rows, self.reads, self.published = [], [], []
        self.failed = set()
        self.next_bounds = {}
        self.loop = self.make_loop()

    def make_loop(self, wake=None):
        return PublicationLoop(lambda: ('a', 'b'), self.publish, reader=self.read,
            prune=lambda *args, **kwargs: None, wake=wake, wall=self.clock.wall,
            monotonic=lambda: self.clock.seconds, sleep=self.clock.sleep)

    def read(self, cursor):
        self.reads.append((self.clock.seconds, cursor))
        return ChangeBatch(tuple(row for row in self.rows if row.id > cursor))

    def publish(self, tenants, *, full=False):
        self.published.append((tenants, full))
        return ({tenant: self.next_bounds.get(tenant) for tenant in tenants if tenant not in self.failed},
                {tenant: RuntimeError('Refused') for tenant in tenants if tenant in self.failed})

    def settle(self):
        self.loop.step()
        self.published.clear()
        self.reads.clear()


    def test_a_global_row_publishes_all_companies_and_a_foreign_row_publishes_none(self):
        self.settle()
        self.rows.append(Change(1, 'foreign', 'membership'))
        self.clock.seconds = 1
        self.loop.step()
        self.assertEqual(self.published, [])
        self.rows.append(Change(2, None, 'platform_skill'))
        self.clock.seconds = 2
        self.loop.step()
        self.assertEqual(self.published, [(('a', 'b'), False)])


    def test_a_full_batch_drains_before_one_combined_publication(self):
        self.loop.reader = mock.Mock(side_effect=[ChangeBatch((Change(1, 'a', 'membership'),), more=True),
                                                  ChangeBatch((Change(2, 'b', 'membership'),)), ChangeBatch(())])
        self.loop.step()
        self.assertEqual(self.published, [])
        self.assertEqual(self.loop.pending, {'a', 'b'})
        self.assertEqual(self.loop.cursor, 1)
        self.loop.wait()
        self.assertEqual(self.clock.seconds, .2)
        self.loop.step()
        self.assertEqual(self.loop.cursor, 2)
        self.assertEqual(self.published, [(('a', 'b'), False)])
        self.assertEqual(self.loop.pending, set())
        self.assertFalse(self.loop.read_requested)
        # A notice of work that waits for its authority starts the next maintenance pass early.
        self.clock.seconds = 0
        wake = Wake(self.clock)
        self.loop = self.make_loop(wake)
        self.settle()
        for seconds, expected in ((.3, 1), (3, 3.2)):  # A second after the last pass, or at the shortest wait.
            self.clock.seconds, wake.notified = seconds, 'authority-due'
            self.loop.wait()
            self.loop.wait()
            self.assertEqual(self.clock.seconds, expected)
            self.loop.step()
            self.assertEqual(self.loop.maintenance_at, self.clock.seconds + 5)


class ReaderTests(TestCase):
    def test_batches_keep_the_id_order_and_report_more_work(self):
        AuthorityChange.objects.all().delete()
        rows = [AuthorityChange.objects.create(tenant=uuid4(), source='test') for _ in range(5)]
        with mock.patch('publication.authority_changes.CHANGE_BATCH_SIZE', 2):
            first = read_changes(0)
            second = read_changes(first.rows[-1].id)
            third = read_changes(second.rows[-1].id)
        self.assertEqual([row.id for row in (*first.rows, *second.rows, *third.rows)], [row.pk for row in rows])
        self.assertEqual([first.more, second.more, third.more], [True, True, False])

    def test_retention_keeps_failed_global_recent_and_unread_records(self):
        AuthorityChange.objects.all().delete()
        successful, failed = uuid4(), uuid4()
        old = AuthorityChange.objects.create(tenant=successful, source='test')
        blocked = AuthorityChange.objects.create(tenant=failed, source='test')
        global_row = AuthorityChange.objects.create(tenant=None, source='test')
        recent = AuthorityChange.objects.create(tenant=successful, source='test')
        unread = AuthorityChange.objects.create(tenant=successful, source='test')
        now = timezone.now()
        AuthorityChange.objects.exclude(pk=recent.pk).update(at=now - timedelta(hours=2))
        self.assertEqual(prune_processed(recent.pk, {str(failed)}, now=now), 1)
        self.assertFalse(AuthorityChange.objects.filter(pk=old.pk).exists())
        self.assertEqual(set(AuthorityChange.objects.values_list('pk', flat=True)),
                         {blocked.pk, global_row.pk, recent.pk, unread.pk})
        self.assertEqual(prune_processed(recent.pk, set(), now=now), 2)


class PublisherLoopTests(PublisherFixture, TestCase):
    def setUp(self):
        super().setUp()
        # Use the SQLite poll shape in both databases; PostgreSQL wake and commit
        # ordering have independent transaction tests below.
        self.elapsed = 0.0
        self.loop = PublicationLoop(self.publisher.companies, self.publisher._publish_work,
            wall=lambda: self.clock[0], monotonic=lambda: self.elapsed,
            prune=lambda *args, **kwargs: None)
        self.publisher._change_loop = self.loop
        self.publisher.step()
        # Drain the publisher's initial source writes.
        self.advance_loop(1)

    def advance_loop(self, seconds):
        self.elapsed += seconds
        self.advance(seconds)
        self.publisher.step()

    def test_a_restriction_reaches_the_next_source_wake(self):
        from .models import AuthorityRecord, NodeAuthorityPublication
        from workspaces.node_authority import NodeAuthorityDocument
        AuthorityRecord.objects.create(organization=self.organization, revision=10000,
            kind=AuthorityRecord.Kind.RESTRICTION, payload={'operation': 'synthetic-restriction'})
        self.advance_loop(1)
        document = NodeAuthorityDocument.decode(bytes(NodeAuthorityPublication.objects.get().document))
        self.assertEqual(document.restriction_high_water, 10000)

    def test_a_source_read_error_forces_a_complete_build(self):
        from . import node_authority
        self.loop.reader = mock.Mock(side_effect=OperationalError('Unreadable'))
        with mock.patch('publication.node_authority._model_settings', wraps=node_authority._model_settings) as build:
            self.advance_loop(1)
        self.assertGreater(build.call_count, 0)

    def test_a_login_time_limit_revokes_without_a_source_write(self):
        from .models import DesktopEligibility
        row = DesktopEligibility.objects.filter(schedule=None).first()
        limit = self.clock[0] + timedelta(seconds=2)
        DesktopEligibility.objects.filter(pk=row.pk).update(absolute_login_expiry=limit, session_limit=limit)
        self.advance_loop(1)  # The change is processed and the time bound retained.
        self.advance_loop(1)  # No write at the bound itself.
        row.refresh_from_db()
        self.assertIsNotNone(row.revoked_at)

    def test_a_launch_failure_does_not_block_another_pending_company(self):
        from tenancy.models import Organization
        other = str(Organization.objects.create(name='Other company', slug='other-company').pk)
        calls = []
        original = self.publisher.publish_company

        def publish(content, tenant):
            calls.append(tenant)
            if tenant == str(self.organization.pk):
                raise OperationalError('Unavailable')
            return original(content, tenant)
        self.loop.companies = lambda: (str(self.organization.pk), other)
        self.loop.maintenance_at = 0
        self.loop.pending.update((str(self.organization.pk), other))
        errors = []
        with mock.patch.object(self.publisher, 'publish_company', side_effect=publish):
            for _ in range(2):
                try:
                    with self.captureOnCommitCallbacks(execute=True):
                        self.publisher.step()
                except OperationalError as error:
                    errors.append(error)
        self.assertEqual(len(errors), 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(set(calls), {str(self.organization.pk), other})
        self.assertEqual(self.loop.pending, {str(self.organization.pk)})
        self.assertIsNotNone(self.publisher.company_networks[other].document)


@skipUnless(connection.vendor == 'postgresql', 'PostgreSQL listener and committed prefix')
class PostgresLoopTests(TransactionTestCase):
    def connect(self, **kwargs):
        import psycopg
        result = psycopg.connect(**{**connection.get_connection_params(), **kwargs})
        self.addCleanup(result.close)
        return result

    def test_reader_waits_for_an_earlier_uncommitted_id(self):
        writer = self.connect()
        lower = writer.execute('INSERT INTO publication_authoritychange (tenant, source, at) '
                               "VALUES (NULL, 'test', clock_timestamp()) RETURNING id").fetchone()[0]
        later = self.connect(autocommit=True)
        higher = later.execute('INSERT INTO publication_authoritychange (tenant, source, at) '
                               "VALUES (NULL, 'test', clock_timestamp()) RETURNING id").fetchone()[0]
        self.assertGreater(higher, lower)
        self.assertFalse(AuthorityChange.objects.filter(pk=lower).exists())
        attempted, done, result = threading.Event(), threading.Event(), []

        def collect(execute, sql, params, many, context):
            if sql.startswith('LOCK TABLE'):
                attempted.set()
            return execute(sql, params, many, context)

        def read():
            try:
                with connection.execute_wrapper(collect):
                    result.append(read_changes(0))
            except Exception as exc:
                result.append(exc)
            finally:
                connections.close_all()
                done.set()
        thread = threading.Thread(target=read)
        thread.start()
        try:
            self.assertTrue(attempted.wait(2))
            self.assertFalse(done.wait(.03))
        finally:
            writer.commit()
            thread.join(5)
        self.assertTrue(done.is_set())
        self.assertIsInstance(result[0], ChangeBatch)
        ids = [row.id for row in result[0].rows]
        self.assertIn(lower, ids)
        self.assertIn(higher, ids)

    def test_a_blocked_log_read_times_out_and_releases_its_transaction(self):
        writer = self.connect()
        writer.execute('INSERT INTO publication_authoritychange (tenant, source, at) '
                       "VALUES (NULL, 'test', clock_timestamp())")
        with self.assertRaises(OperationalError):
            read_changes(0)
        writer.rollback()
        self.assertIsInstance(read_changes(0), ChangeBatch)

    def test_listener_wakes_after_a_committed_source_write_and_reconnects(self):
        from tenancy.models import Organization
        wake = PostgresWake()
        self.addCleanup(wake.close)
        self.assertTrue(wake.connect())
        self.assertFalse(wake.connect())
        company = Organization.objects.create(name='Wake', slug='wake')
        self.assertTrue(wake.wait(1))
        self.assertIn(str(company.pk), {row.tenant for row in read_changes(0).rows})
        # ADR 0225: the heartbeat reaches a runtime_change listener of the same database.
        import psycopg
        edge = psycopg.connect(**connection.get_connection_params(), autocommit=True)
        self.addCleanup(edge.close)
        edge.execute('LISTEN runtime_change')
        wake.heartbeat()
        self.assertEqual([notice.payload for notice in edge.notifies(timeout=1, stop_after=1)], ['control'])
        # A content service's notice that work waits for its authority reaches the publisher only; other keys do not.
        from workspaces.stream_wake import AUTHORITY_DUE, NOTIFY
        edge.execute(NOTIFY, [['page', AUTHORITY_DUE, 'after']])
        self.assertEqual(wake.wait(1), AUTHORITY_DUE)
        self.assertEqual([notice.payload for notice in edge.notifies(timeout=1, stop_after=2)], ['page', 'after'])
        wake.connection.close()
        self.assertTrue(wake.connect())


class HostDriverTests(SimpleTestCase):
    def test_host_calls_the_driver_and_closes_it_when_wait_is_interrupted(self):
        from scripts import content_publisher as launcher
        from .publisher_loop import PublisherDriver
        driver = mock.Mock(spec=PublisherDriver)
        driver.wait.side_effect = KeyboardInterrupt
        config = {'private_key': '/tmp/unused-key'}
        with mock.patch.dict('os.environ'), \
                mock.patch.object(launcher.resource, 'setrlimit'), \
                mock.patch.object(launcher.Path, 'read_bytes', return_value=b'synthetic-key'), \
                mock.patch('publication.content_publisher.ContentPublisher', return_value=driver), \
                mock.patch.object(launcher.time, 'monotonic', return_value=0):
            with self.assertRaises(KeyboardInterrupt):
                launcher.run(config)
        driver.step.assert_called_once_with()
        driver.wait.assert_called_once_with()
        driver.close.assert_called_once_with()


class IdleWakeQueryTests(TestCase):
    def test_idle_wake_query_count_is_constant_for_one_ten_and_fifty_companies(self):
        from django.test.utils import CaptureQueriesContext
        counts = []
        for count in (1, 10, 50):
            clock = Clock()
            companies = tuple(str(uuid4()) for _ in range(count))
            publish = mock.Mock(side_effect=lambda tenants, full: ({tenant: None for tenant in tenants}, {}))
            loop = PublicationLoop(lambda *, _companies=companies: _companies, publish, wall=clock.wall,
                                   wake=Wake(clock) if connection.vendor == "postgresql" else None,
                                   monotonic=lambda *, _clock=clock: _clock.seconds, sleep=clock.sleep)
            loop.step()
            publish.reset_mock()
            clock.seconds = 1
            with CaptureQueriesContext(connection) as queries:
                loop.step()
            counts.append(len(queries))
            publish.assert_not_called()
        self.assertEqual(len(set(counts)), 1, counts)
        self.assertEqual(counts[0], 0 if connection.vendor == "postgresql" else 1, counts)
