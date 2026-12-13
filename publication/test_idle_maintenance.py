"""Full-driver idle cost and source/content failure behavior under ADR 0162."""
import collections
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.utils import timezone

from control_plane import query_volume
from tenancy.models import World, WorldAssignment
from workspaces.node_authority import NodeAuthorityDocument
from workspaces.skill_catalog_publication import LocalSkillCatalogPublication
from . import test_renewals
from .content_publisher import ContentPublisher
from .models import NodeAuthorityPublication
from .node_authority import NodePublicationService
from .node_network import NodeNetworkPublisher
from .node_poll import NodePollCache
from .publisher_loop import PublicationLoop
from .test_publisher_query_counts import PublisherFixture


class DriverCostTests(test_renewals.BatchFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        base = timezone.now()
        cls.issuer_incarnation = uuid4()
        seed = SimpleNamespace(issuer=test_renewals.batch_issuer(cls.issuer_incarnation))
        cohorts = []
        for index, total in enumerate((1, 5, 20)):
            # Allow for startup and the measured minute before the next cohort.
            offset = timedelta(minutes=2 * index)
            seed.now = base + offset
            with mock.patch('django.utils.timezone.now', return_value=seed.now):
                bindings = tuple(
                    cls.company(seed, total * 100 + company, publish=False).binding
                    for company in range(total)
                )
            cohorts.append((offset, seed.now, bindings))
        cls.cohorts = tuple(cohorts)

    def test_one_five_twenty_company_full_driver_cost_is_flat_except_sweep(self):
        self.measure()

    def test_wait_driven_staggered_catalogs_do_not_add_company_timer_transactions(self):
        self.measure(wait_for_catalog=True)

    def measure(self, *, wait_for_catalog=False):
        rows = []
        self.seconds = 0
        with mock.patch('time.monotonic', side_effect=lambda: self.seconds), \
                mock.patch('publication.content_publisher.rpc', side_effect=lambda path, req:
                           str(uuid4()) if req['action'] == 'reserve' else True):
            # Three cohorts show a flat cost; 20 companies cost a third of 50.
            for offset, started_at, bindings in self.cohorts:
                self.seconds = offset.total_seconds()
                self.now = started_at
                total = len(bindings)
                world = World.objects.create(pk='load-' + str(total))
                # Startup publishes after world assignment and final node binding.
                networks = [NodeNetworkPublisher(binding, lambda document: str(uuid4())) for binding in bindings]
                for binding in bindings:
                    WorldAssignment.objects.create(organization_id=binding.tenant, world=world, state='ready')
                publisher = object.__new__(ContentPublisher)
                publisher.config = {'tenant': networks[0].binding.tenant, 'world': world.pk, 'node_authority': True,
                    'targets': {'content': {'id': 'c'}, 'custody': {'id': 'k'}}}
                publisher.node_network = networks[0]
                publisher.company_networks = {n.binding.tenant: n for n in networks[1:]}
                publisher.issuer = self.issuer
                publisher._skill_catalog_previous = {}
                publisher.acks, publisher.timings = {}, {}
                publisher._stage, publisher._entered = 'startup', self.seconds
                publisher.call = lambda target, request: []
                if wait_for_catalog:
                    local = LocalSkillCatalogPublication()
                    publisher.config.update(skill_catalog_profile='desktop-v1', audit_socket='/test-audit')
                    def call(target, request, *, _local=local):
                        action = request['action']
                        if action in ('schedule.standing', 'room.standing', 'skill_catalog.subject_refs'):
                            return []
                        if action == 'retention.sync':
                            return {'holds': 0}
                        if action == 'retention.expire':
                            return {'available': False}
                        if action in ('skill_catalog.commit', 'skill_catalog.confirm'):
                            return getattr(_local, action.split('.')[1])(request['token'])
                        if action == 'skill_catalog.begin':
                            return _local.begin(**{key: value for key, value in request.items() if key != 'action'})
                        raise AssertionError(action)
                    publisher.call = call
                if wait_for_catalog:
                    original_call = publisher.call
                    def delayed_call(target, request, *, _original_call=original_call):
                        # Real RPCs take time, so company and subject clocks differ.
                        self.seconds += .007
                        self.now += timedelta(seconds=.007)
                        return _original_call(target, request)
                    publisher.call = delayed_call
                publisher.node_poll_cache = NodePollCache(networks[0].binding.node, world.pk)
                # All companies in this world use its one assigned node.
                for network in networks[1:]:
                    network.binding = replace(network.binding, node=networks[0].binding.node)
                # Startup is bounded to one company per step. Finish pending
                # startup work before measuring the unchanged healthy driver.
                for _ in range(total + 3):
                    with self.captureOnCommitCallbacks(execute=True):
                        publisher.step()
                    if not publisher._change_loop.pending:
                        break
                    self.seconds += .1
                    self.now += timedelta(seconds=.1)
                self.assertEqual(publisher._change_loop.pending, set())
                for _ in range(3):
                    with self.captureOnCommitCallbacks(execute=True):
                        publisher.step()
                    self.seconds += 5
                    self.now += timedelta(seconds=5)
                self.assertEqual(set(publisher.companies()), {n.binding.tenant for n in networks})
                for network in networks:
                    self.assertIsNotNone(network.document)
                    self.assertEqual(network.document.binding, network.binding)
                    self.assertEqual(len(network.document.sessions), 1)
                    self.assertEqual(len(network.document.policies), 1)
                def sleep(seconds):
                    self.seconds += seconds
                    self.now += timedelta(seconds=seconds)
                loop = publisher._change_loop
                if wait_for_catalog:
                    class QuietWake:
                        def connect(self): return False
                        def wait(self, seconds): sleep(seconds); return False
                        def close(self): pass
                    if loop.wake is not None:
                        loop.wake.close()
                    loop.wake = QuietWake()
                    loop.read_at = self.seconds + 60
                stages = collections.Counter()
                post_work_reads = [0]
                def count(execute, sql, params, many, context, *, _stages=stages, _post_work_reads=post_work_reads):
                    label = query_volume.label.get()
                    _stages[label] += 1
                    if label == 'publisher:ready' and sql.lstrip().upper().startswith('SELECT') and 'publication_authoritychange' in sql:
                        _post_work_reads[0] += 1
                    return execute(sql, params, many, context)
                reads = mock.Mock(wraps=publisher.fingerprint_sweep.reader)
                publisher.fingerprint_sweep.reader = reads
                with connection.execute_wrapper(count):
                    end = self.seconds + 60
                    while self.seconds < end:
                        with self.captureOnCommitCallbacks(execute=True):
                            publisher.step()
                        if wait_for_catalog:
                            publisher.wait()
                        else:
                            sleep(1)
                rows.append({'companies': total, 'queries': sum(stages.values()),
                             'by_stage': dict(stages), 'sweep_queries': reads.call_count,
                             'post_work_reads': post_work_reads[0]})
                publisher.close()
        # The staggered safety sweep necessarily compares one company per query.
        # All remaining driver queries must be independent of company count.
        base = [row['queries'] - row['sweep_queries'] for row in rows]
        if wait_for_catalog:
            # Each shared pass has one post-work read, even with staggered
            # subject deadlines. No per-company metadata transactions occur.
            for row in rows:
                self.assertLessEqual(row['post_work_reads'], 14, rows)
            self.assertLessEqual(max(base) - min(base), 25, rows)
        else:
            self.assertEqual(base, [base[0]] * 3, rows)
        self.assertLess(base[0], 350)
        print('FULL_DRIVER_QUERY_COUNTS', [(r['companies'], r['queries'], r['sweep_queries']) for r in rows])


class MaintenanceTests(PublisherFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.seconds = 0
        patcher = mock.patch('time.monotonic', side_effect=lambda: self.seconds)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.publisher.node_poll_cache = NodePollCache(self.binding.node)
        self.loop = self.publisher._change_loop = PublicationLoop(self.publisher.companies, self.publisher._publish_work,
            wall=lambda: self.clock[0], monotonic=lambda: self.seconds,
            poll_cache=self.publisher.node_poll_cache, prune=lambda *args, **kwargs: None)
        with self.captureOnCommitCallbacks(execute=True):
            self.publisher.step()
        # The node path starts the skill catalog worker once.
        self.addCleanup(self.publisher.catalog_worker.stop)
        self.tick(1)
        self.tick(1)
        self.service = NodePublicationService(self.binding, node_uids=frozenset({10}), cache=self.publisher.node_poll_cache)

    def tick(self, seconds):
        self.seconds += seconds
        self.advance(seconds)
        with self.captureOnCommitCallbacks(execute=True):
            self.publisher.step()

    def document(self):
        return NodeAuthorityDocument.decode(bytes(NodeAuthorityPublication.objects.get().document))

    def test_healthy_maintenance_keeps_polling_live_without_company_work(self):
        actions = []
        original = self.publisher.call
        expected = self.document_bytes()

        def call(target, request):
            actions.append(request['action'])
            with self.assertNumQueries(0):
                self.assertEqual(self.service.handle({'action': 'node.current'}, 10), expected)
            return original(target, request)

        worker = self.publisher.catalog_worker
        with mock.patch.object(self.publisher, 'call', side_effect=call), \
                mock.patch.object(self.publisher, 'publish_company', side_effect=AssertionError('Unchanged company work')), \
                mock.patch.object(self.publisher.node_poll_cache, 'invalidate', wraps=self.publisher.node_poll_cache.invalidate) as invalidate:
            self.tick(3)
        self.assertEqual(actions, ['schedule.standing', 'room.standing'])
        self.assertIs(self.publisher.catalog_worker, worker)
        invalidate.assert_not_called()
        with self.assertNumQueries(0):
            self.assertEqual(self.service.handle({'action': 'node.current'}, 10), expected)

    def document_bytes(self):
        return self.publisher.node_network.document.encode().decode()

    def test_shared_refresh_horizon_is_cleared_after_a_send_failure(self):
        with mock.patch.object(self.publisher, 'keep_rooms', side_effect=RuntimeError('Unavailable')):
            with self.assertRaises(RuntimeError):
                self.tick(3)
        self.assertEqual(self.publisher._metadata_before, 0)
        self.assertFalse(self.publisher._unchanged_metadata)

    def test_source_change_during_metadata_work_removes_the_memory_answer(self):
        from workspaces.models import Workspace
        original = self.publisher.keep_rooms
        def changed(content, tenant):
            original(content, tenant)
            Workspace.objects.filter(pk=self.members[0][1].pk).update(authority_revision=999)
        with mock.patch.object(self.publisher, 'keep_rooms', side_effect=changed):
            self.tick(3)
        from workspaces.firecracker import ProviderDenied
        with self.assertRaises(ProviderDenied):
            self.service.handle({'action': 'node.current'}, 10)

    def test_shared_renewal_updates_memory_without_another_company_pass(self):
        before, events = self.document(), len(self.audits)
        with mock.patch.object(self.publisher, 'publish_company', side_effect=AssertionError('Unchanged company work')):
            self.tick(18)
        after = self.document()
        self.assertTrue(after.renews(before))
        self.assertGreater(after.expires_at_ms, before.expires_at_ms)
        self.assertEqual(len(self.audits), events)
        with self.assertNumQueries(0):
            self.assertEqual(self.service.handle({'action':'node.current'}, 10), after.encode().decode())

    def test_observed_session_loss_rebuilds_before_a_lease_is_due(self):
        from django.contrib.sessions.models import Session
        from .models import DesktopEligibility
        row = DesktopEligibility.objects.filter(schedule=None).first()
        Session.objects.filter(pk=row.session_key).delete()
        self.tick(1)
        row.refresh_from_db()
        self.assertIsNotNone(row.revoked_at)
        self.assertNotIn(row.pk, {session.session_digest for session in self.document().sessions})

    def test_unchanged_node_reads_stored_bytes_without_a_write_transaction(self):
        from .renewals import renew_nodes
        network = self.publisher.node_network
        network.source_evidence = self.publisher.fingerprint_sweep
        try:
            with self.assertNumQueries(1):
                self.assertEqual(renew_nodes([network], now=self.clock[0]), set())
        finally:
            network.source_evidence = None

    def prepare_due_node(self):
        from .renewals import refresh_eligibilities
        from .content_publisher import ELIGIBILITY_RENEW_BELOW
        self.seconds += 20
        self.advance(20)
        refresh_eligibilities(self.publisher.issuer, [self.binding.tenant], now=self.clock[0],
                             renew_below=ELIGIBILITY_RENEW_BELOW)
        network = self.publisher.node_network
        network.source_evidence = self.publisher.fingerprint_sweep
        self.addCleanup(setattr, network, 'source_evidence', None)
        return network

    def test_mismatched_remembered_document_uses_current_stored_authority(self):
        from .renewals import renew_nodes
        network = self.prepare_due_node()
        stored = self.document()
        network.document = replace(stored, revision=stored.revision + 100,
                                   restriction_high_water=stored.restriction_high_water + 100)
        self.assertEqual(renew_nodes([network], now=self.clock[0]), {self.binding.tenant})
        self.assertTrue(network.document.renews(stored))
        self.assertEqual(network.document.encode(), self.document().encode())

    def test_document_lookalike_cannot_supply_renewal_fields(self):
        from types import SimpleNamespace
        from .renewals import renew_nodes
        network = self.prepare_due_node()
        stored = self.document()
        encode = mock.Mock(side_effect=AssertionError('Unvalidated document method'))
        network.document = SimpleNamespace(binding=stored.binding, encode=encode)
        self.assertEqual(renew_nodes([network], now=self.clock[0]), {self.binding.tenant})
        encode.assert_not_called()
        self.assertTrue(network.document.renews(stored))

    def test_remembered_document_cannot_hide_source_loss_before_log_observation(self):
        from django.contrib.sessions.models import Session
        from .models import DesktopEligibility
        from .renewals import renew_nodes
        network = self.prepare_due_node()
        before = self.document().encode()
        row = DesktopEligibility.objects.filter(schedule=None).first()
        Session.objects.filter(pk=row.session_key).delete()
        self.assertEqual(renew_nodes([network], now=self.clock[0]), set())
        self.assertEqual(self.document().encode(), before)

    def test_changed_stored_bytes_after_preflight_are_not_overwritten(self):
        from . import renewals
        network = self.prepare_due_node()
        changed = replace(self.document(), revision=self.document().revision + 100).encode()
        write = renewals._renew_driven_nodes
        def competing_write(networks, candidates, *, now):
            NodeAuthorityPublication.objects.filter(organization_id=self.binding.tenant).update(document=changed)
            return write(networks, candidates, now=now)
        with mock.patch.object(renewals, '_renew_driven_nodes', side_effect=competing_write):
            self.assertEqual(renewals.renew_nodes([network], now=self.clock[0]), set())
        self.assertEqual(self.document().encode(), changed)

    def test_expired_source_proof_after_preflight_cannot_renew(self):
        from . import renewals
        network = self.prepare_due_node()
        before = self.document().encode()
        sweep = self.publisher.fingerprint_sweep
        sweep.entries[self.binding] = replace(sweep.entries[self.binding], until=self.seconds + .1)
        write = renewals._renew_driven_nodes
        def delayed_write(networks, candidates, *, now):
            self.seconds += .2
            self.advance(.2)
            return write(networks, candidates, now=now)
        with mock.patch.object(renewals, '_renew_driven_nodes', side_effect=delayed_write):
            self.assertEqual(renewals.renew_nodes([network], now=self.clock[0]), set())
        self.assertEqual(self.document().encode(), before)

    def test_rolled_back_renewal_is_detected_even_before_next_document_is_due(self):
        from django.db import transaction
        from .renewals import renew_nodes
        network = self.prepare_due_node()
        before = self.document().encode()
        with transaction.atomic():
            self.assertEqual(renew_nodes([network], now=self.clock[0]), {self.binding.tenant})
            transaction.set_rollback(True)
        self.assertEqual(self.document().encode(), before)
        with self.assertNumQueries(1):
            self.assertEqual(renew_nodes([network], now=self.clock[0]), set())
        self.assertNotIn(self.binding, self.publisher.fingerprint_sweep.entries)

    def test_new_and_ended_standing_schedules_are_reconciled(self):
        new = {**self.standing[0], 'id':str(uuid4()), 'authority_digest':None}
        self.standing.append(new)
        self.tick(3)
        count = len(self.document().sessions)
        self.assertEqual(count, 6)
        self.standing.clear()
        self.tick(5)
        self.assertEqual(len(self.document().sessions), 4)

    def test_observed_source_change_still_invalidates_before_full_publication(self):
        from tenancy.models import Membership
        member = self.members[2][0]
        Membership.objects.filter(pk=member.pk).update(status=Membership.Status.SUSPENDED)
        self.tick(1)
        self.assertNotIn(str(member.pk), {row.subject for row in self.document().sessions})

    def test_refused_batch_candidate_uses_company_checks(self):
        with mock.patch('publication.renewals.renew_nodes', return_value=set()), \
                mock.patch.object(self.publisher, 'publish_company', wraps=self.publisher.publish_company) as publish:
            self.tick(18)
        publish.assert_called_once()
        self.assertGreater(self.document().expires_at_ms, int(self.clock[0].timestamp()*1000))

    def test_failed_batch_uses_full_recovery(self):
        with mock.patch('publication.renewals.renew_nodes', side_effect=RuntimeError('Unavailable')), \
                mock.patch.object(self.publisher, 'publish_company', wraps=self.publisher.publish_company) as publish:
            self.tick(3)
        publish.assert_called_once()

    def test_standing_failure_is_retried_without_discarding_company_failure_scope(self):
        original = self.publisher.call
        def failed(target, request):
            if request['action'] == 'room.standing':
                raise RuntimeError('Unavailable')
            return original(target, request)
        with mock.patch.object(self.publisher, 'call', side_effect=failed):
            self.tick(3)  # no room history: unrelated room-list failure cannot refuse this company
        self.tick(5)
        with self.assertNumQueries(0):
            self.service.handle({'action':'node.current'}, 10)

    def test_room_resend_uses_retained_metadata_without_a_database_read(self):
        from tenancy.rooms import create_room
        original = self.publisher.call
        copies = []
        def call(target, request):
            if request['action'] == 'room.sync':
                copies.append(request['rooms'])
                return True
            return original(target, request)
        self.publisher.call = call
        create_room(self.members[0][0], 'Retained room', 'company')
        self.tick(1)
        self.tick(1)
        copies.clear()
        counts = self.counted(lambda: self.tick(60))
        self.assertEqual(counts['publisher:rooms'], 0)
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0][0]['name'], 'Retained room')
