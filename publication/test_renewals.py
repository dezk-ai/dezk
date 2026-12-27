"""Unchanged renewals share source reads and retain the checked audit path."""
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from tenancy.models import Membership, Organization, User
from workspaces.models import Workspace
from workspaces.node_authority import NodeAuthorityBinding, NodeAuthorityDocument
from . import node_authority
from .content_publisher import ELIGIBILITY_RENEW_BELOW
from .desktop import DesktopIssuer, enroll_desktop
from .models import AuthorityChange, DesktopEligibility, DesktopEligibilityPublication, NodeAuthorityPublication
from .node_network import NodeNetworkPublisher
from .node_sources import Fingerprint
from .renewals import refresh_eligibilities, renew_nodes
from .test_publisher_query_counts import PublisherFixture


def enroll_login(member, workspace):
    client = Client()
    client.force_login(member.user)
    return enroll_desktop(SimpleNamespace(user=member.user, session=client.session),
        member, workspace, 'csrf-' + 'x' * 30)


class StartupLeaseTests(PublisherFixture, TestCase):
    def test_first_document_refreshes_fresh_leases_and_later_cycles_wait(self):
        self.advance(10)
        row = DesktopEligibility.objects.filter(schedule=None).order_by('user__username', 'pk').first()
        self.assertGreater(row.valid_until - self.clock[0], ELIGIBILITY_RENEW_BELOW)
        self.publisher.cycle()
        row.refresh_from_db()
        self.assertEqual(row.validated_at, self.clock[0])
        self.assertEqual(row.valid_until, self.clock[0] + timedelta(seconds=30))
        document = self.publisher.node_network.document
        session = next(s for s in document.sessions if s.session_digest == row.pk)
        self.assertEqual(session.expires_at_ms, int(row.valid_until.timestamp() * 1000))
        self.assertEqual(document.expires_at_ms - document.issued_at_ms, 30_000)


        before = row.validated_at, row.valid_until, row.revision
        self.advance(5)
        self.publisher.cycle()
        row.refresh_from_db()
        self.assertEqual((row.validated_at, row.valid_until, row.revision), before)

    def test_initial_refresh_cannot_outlive_a_shorter_source(self):
        self.advance(10)
        row = DesktopEligibility.objects.filter(schedule=None).order_by('user__username', 'pk').first()
        limit = self.clock[0] + timedelta(seconds=8)
        Session.objects.filter(pk=row.session_key).update(expire_date=limit)
        self.publisher.cycle()
        row.refresh_from_db()
        self.assertLessEqual(row.valid_until, limit)
        session = next(s for s in self.publisher.node_network.document.sessions if s.session_digest == row.pk)
        self.assertLessEqual(session.expires_at_ms, int(limit.timestamp() * 1000))


class RenewalTests(PublisherFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.publisher.cycle()
        self.advance(20)

    def refresh(self):
        refresh_eligibilities(self.publisher.issuer, [self.binding.tenant],
            now=self.clock[0], renew_below=ELIGIBILITY_RENEW_BELOW)

    def document(self):
        return NodeAuthorityDocument.decode(bytes(NodeAuthorityPublication.objects.get().document))

    def test_unchanged_renewals_keep_audit_identity_and_lifetimes(self):
        before, audits = self.document(), list(self.audits)
        changes = AuthorityChange.objects.count()
        self.refresh()
        self.assertEqual(renew_nodes([self.publisher.node_network], now=self.clock[0]), {self.binding.tenant})
        after = self.document()
        self.assertTrue(after.renews(before))
        self.assertEqual(after.expires_at_ms - after.issued_at_ms, 30_000)
        self.assertEqual(list(self.audits), audits)
        self.assertEqual(AuthorityChange.objects.count(), changes)
        self.assertEqual(len(after.sessions), len(before.sessions))
        self.assertTrue(all(row.valid_until <= self.clock[0] + timedelta(seconds=30)
                            for row in DesktopEligibility.objects.all()))
        self.assertTrue(all(row.published and row.audit_acknowledged for row in
                            DesktopEligibilityPublication.objects.filter(renewal=True)))
        self.assertEqual(node_authority.current_node_authority(self.binding), after.encode())

    def test_deleted_session_is_revoked_and_not_renewed(self):
        row = DesktopEligibility.objects.filter(schedule=None).order_by('user__username', 'pk').first()
        Session.objects.filter(pk=row.session_key).delete()
        self.refresh()
        row.refresh_from_db()
        self.assertIsNotNone(row.revoked_at)
        self.assertEqual(row.revocation_reason, 'source-restriction')
        self.assertEqual(renew_nodes([self.publisher.node_network], now=self.clock[0]), set())
        self.publisher.cycle()
        self.assertNotIn(row.pk, {item.session_digest for item in self.document().sessions})

    def test_room_turn_source_loss_uses_the_existing_restriction_path(self):
        from tenancy.rooms import create_room, join_room, invite_bot, accept_bot, leave_room
        from .desktop import enroll_room_turn
        member, workspace = self.members[1]
        room = create_room(self.members[0][0], 'Renewed room', 'company')
        join_room(member, room)
        invitation = invite_bot(self.members[0][0], room, member)
        bot = accept_bot(member, room, invitation.pk, str(uuid4()))
        row = enroll_room_turn(uuid4(), member, workspace, room=room, room_bot=bot,
            asker=self.members[0][0], ends_at=self.clock[0] + timedelta(minutes=10))
        self.publisher.issuer.publish_pending(self.organization.pk)
        self.advance(20)
        self.refresh()
        row.refresh_from_db()
        self.assertIsNone(row.revoked_at)
        self.assertGreater(row.valid_until, self.clock[0])
        leave_room(member, room)
        self.refresh()
        row.refresh_from_db()
        self.assertIsNotNone(row.revoked_at)
        self.assertEqual(row.revocation_reason, 'source-restriction')
        # The publisher ends a turn that is no longer standing outside any transaction; TestCase
        # hides a missing atomic, which once stopped every renewal of a company.
        from .desktop import revoke_room_turn
        self.assertTrue(hasattr(revoke_room_turn, '__wrapped__'))

    def assert_source_loss_holds_peers(self):
        lost = DesktopEligibility.objects.filter(schedule=None).order_by('user__username', 'pk').first()
        peers = dict(DesktopEligibility.objects.exclude(pk=lost.pk).values_list('pk', 'revision'))
        Session.objects.filter(pk=lost.session_key).delete()
        self.refresh()
        self.assertEqual(dict(DesktopEligibility.objects.exclude(pk=lost.pk).values_list('pk', 'revision')), peers)
        lost.refresh_from_db()
        self.assertIsNotNone(lost.revoked_at)
        self.assertEqual(lost.revocation_reason, 'source-restriction')

    def test_source_loss_barrier_holds_other_eligibility_renewals(self):
        self.assert_source_loss_holds_peers()

    def test_a_later_batch_checks_a_new_restriction(self):
        self.refresh()
        self.advance(20)
        self.assert_source_loss_holds_peers()

    def test_restriction_read_failure_rolls_back_source_retirement(self):
        lost = DesktopEligibility.objects.filter(schedule=None).order_by('user__username', 'pk').first()
        before = dict(DesktopEligibility.objects.values_list('pk', 'revision'))
        Session.objects.filter(pk=lost.session_key).delete()
        with mock.patch.object(NodeAuthorityDocument, 'decode', side_effect=RuntimeError('Unavailable document')):
            with self.assertRaises(RuntimeError):self.refresh()
        self.assertEqual(dict(DesktopEligibility.objects.values_list('pk', 'revision')), before)
        lost.refresh_from_db()
        self.assertIsNone(lost.revoked_at)

    def test_missing_fingerprint_prevents_node_renewal(self):
        self.refresh()
        before = self.document().encode()
        with mock.patch('publication.node_authority._sources', return_value=None):
            self.assertEqual(renew_nodes([self.publisher.node_network], now=self.clock[0]), set())
        self.assertEqual(self.document().encode(), before)

    def test_a_new_restriction_uses_full_publication_and_a_new_audit(self):
        self.refresh()
        before = self.document()
        Workspace.objects.filter(pk=self.members[1][1].pk).update(authority_revision=999)
        self.assertEqual(renew_nodes([self.publisher.node_network], now=self.clock[0]), set())
        self.publisher.cycle()
        after = self.document()
        self.assertFalse(after.renews(before))
        self.assertGreater(len(self.audits), 1)
        self.assertNotIn(str(self.members[1][0].pk), {item.subject for item in after.sessions})

    def test_a_changed_eligibility_payload_keeps_the_audit_path(self):
        row = DesktopEligibility.objects.filter(schedule=None).order_by('user__username', 'pk').first()
        DesktopEligibility.objects.filter(pk=row.pk).update(
            absolute_login_expiry=row.absolute_login_expiry - timedelta(minutes=1))
        self.refresh()
        pending = DesktopEligibilityPublication.objects.filter(eligibility=row, published=False)
        self.assertEqual(pending.count(), 1)
        self.assertFalse(pending.get().renewal)
        self.assertFalse(pending.get().audit_acknowledged)

    def test_a_failed_node_write_does_not_change_cache_evidence(self):
        self.refresh()
        before = self.document().encode()
        retained = dict(node_authority._published)
        with mock.patch.object(NodeAuthorityPublication.objects, 'bulk_update', side_effect=RuntimeError('Write failed')):
            with self.assertRaises(RuntimeError):
                renew_nodes([self.publisher.node_network], now=self.clock[0])
        self.assertEqual(self.document().encode(), before)
        self.assertEqual(node_authority._published, retained)

    def test_a_failed_batch_falls_back_to_the_company_path(self):
        with mock.patch('publication.renewals.refresh_eligibilities', side_effect=RuntimeError('Read failed')), \
                mock.patch('publication.renewals.renew_nodes', side_effect=RuntimeError('Read failed')):
            self.publisher.cycle()
        self.assertGreater(self.document().expires_at_ms, int(self.clock[0].timestamp() * 1000))
        self.assertTrue(all(row.valid_until > self.clock[0] for row in DesktopEligibility.objects.filter(revoked_at=None)))

    def test_an_outer_rollback_cannot_authorize_the_rolled_back_document(self):
        self.refresh()
        before = self.document().encode()
        with transaction.atomic():
            renew_nodes([self.publisher.node_network], now=self.clock[0])
            self.assertNotEqual(self.document().encode(), before)
            transaction.set_rollback(True)
        self.assertEqual(node_authority.current_node_authority(self.binding), before)

    def test_a_natural_login_limit_is_not_extended(self):
        from django.test import override_settings
        row = DesktopEligibility.objects.filter(schedule=None).order_by('user__username', 'pk').first()
        limit = self.clock[0] + timedelta(seconds=3)
        DesktopEligibility.objects.filter(pk=row.pk).update(absolute_login_expiry=limit)
        with override_settings(SIGN_IN_ABSOLUTE_CEILING=7 * 86400):
            self.refresh()
            row.refresh_from_db()
            self.assertLessEqual(row.valid_until, limit)
            self.advance(3)
            self.refresh()
            row.refresh_from_db()
            self.assertIsNotNone(row.revoked_at)


class DueSelectionTests(PublisherFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.publisher.cycle()
        self.advance(5)

    def refresh(self, *, due_only):
        return refresh_eligibilities(self.publisher.issuer, [self.binding.tenant],
            now=self.clock[0], renew_below=ELIGIBILITY_RENEW_BELOW, due_only=due_only)

    def test_only_due_lease_renews_after_the_exact_cutoff_and_keeps_its_audit(self):
        row = DesktopEligibility.objects.filter(schedule=None).order_by('user__username', 'pk').first()
        before = dict(DesktopEligibility.objects.values_list('pk', 'revision'))
        audits = list(self.audits)
        with self.assertNumQueries(1):
            self.refresh(due_only=True)
        self.assertEqual(dict(DesktopEligibility.objects.values_list('pk', 'revision')), before)

        DesktopEligibility.objects.filter(pk=row.pk).update(valid_until=self.clock[0] + ELIGIBILITY_RENEW_BELOW)
        with self.assertNumQueries(1):
            self.refresh(due_only=True)
        self.assertEqual(dict(DesktopEligibility.objects.values_list('pk', 'revision')), before)

        self.advance(.001)
        self.refresh(due_only=True)
        row.refresh_from_db()
        self.assertEqual(row.valid_until, self.clock[0] + timedelta(seconds=30))
        after = dict(DesktopEligibility.objects.values_list('pk', 'revision'))
        self.assertGreater(after.pop(row.pk), before.pop(row.pk))
        self.assertEqual(after, before)
        self.assertEqual(self.audits, audits)
        publication = DesktopEligibilityPublication.objects.filter(eligibility=row).latest('revision')
        self.assertTrue(publication.renewal and publication.published and publication.audit_acknowledged)

    def test_coalescing_checks_and_renews_healthy_peers_only_when_one_is_due(self):
        rows = list(DesktopEligibility.objects.filter(schedule=None))
        before = {row.pk: row.revision for row in rows}
        with self.assertNumQueries(1):
            refresh_eligibilities(self.publisher.issuer, [self.binding.tenant], now=self.clock[0],
                renew_below=ELIGIBILITY_RENEW_BELOW, due_only=True, coalesce=True)
        DesktopEligibility.objects.filter(pk=rows[0].pk).update(valid_until=self.clock[0] + timedelta(seconds=10))
        audits = list(self.audits)
        refresh_eligibilities(self.publisher.issuer, [self.binding.tenant], now=self.clock[0],
            renew_below=ELIGIBILITY_RENEW_BELOW, due_only=True, coalesce=True)
        for row in rows:
            row.refresh_from_db()
            self.assertGreater(row.revision, before[row.pk])
            self.assertEqual(row.valid_until, self.clock[0] + timedelta(seconds=30))
        self.assertEqual(self.audits, audits)

    def test_coalescing_does_not_renew_a_fresh_peer_with_a_lost_source(self):
        rows = list(DesktopEligibility.objects.filter(schedule=None))
        DesktopEligibility.objects.filter(pk=rows[0].pk).update(valid_until=self.clock[0] + timedelta(seconds=10))
        Session.objects.filter(pk=rows[1].session_key).delete()
        refresh_eligibilities(self.publisher.issuer, [self.binding.tenant], now=self.clock[0],
            renew_below=ELIGIBILITY_RENEW_BELOW, due_only=True, coalesce=True)
        rows[1].refresh_from_db()
        self.assertEqual(rows[1].revocation_reason, 'source-restriction')
        self.assertIsNotNone(rows[1].revoked_at)

    def test_direct_call_still_revokes_fresh_lease_after_session_loss(self):
        row = DesktopEligibility.objects.filter(schedule=None).order_by('user__username', 'pk').first()
        self.assertGreater(row.valid_until, self.clock[0] + ELIGIBILITY_RENEW_BELOW)
        Session.objects.filter(pk=row.session_key).delete()
        self.refresh(due_only=False)
        row.refresh_from_db()
        self.assertEqual(row.revocation_reason, 'source-restriction')
        self.assertIsNotNone(row.revoked_at)


def batch_network(binding):
    return NodeNetworkPublisher(binding, lambda document: str(uuid4()))


def batch_issuer(incarnation=None):
    return DesktopIssuer(issuer_incarnation=incarnation or uuid4(), audit_publish=lambda record: True)


class BatchFixture:
    issuer_incarnation = None

    def setUp(self):
        self.now = timezone.now()
        patcher = mock.patch('django.utils.timezone.now', side_effect=lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)
        for cache in (node_authority._published, node_authority._checked):
            cache.clear()
            self.addCleanup(cache.clear)
        self.issuer = batch_issuer(self.issuer_incarnation)

    def company(self, index, *, publish=True):
        organization = Organization.objects.create(name=f'Batch {index}', slug=f'batch-{index}')
        user = User.objects.create_user(username=f'batch-{index}', date_joined=self.now)
        member = Membership.objects.create(user=user, organization=organization)
        workspace = Workspace.objects.create(subject=member, desired_state='awake', observed_state='awake')
        enroll_login(member, workspace)
        self.issuer.publish_pending(organization.pk)
        binding = NodeAuthorityBinding(str(uuid4()), str(organization.pk), str(organization.authority_epoch))
        network = batch_network(binding)
        if publish:
            network.publish()
        return network

    def additional_login(self, network):
        member = Membership.objects.get(organization_id=network.binding.tenant)
        return enroll_login(member, Workspace.objects.get(subject=member))


class BatchRenewalTests(BatchFixture, TestCase):
    def test_multiple_update_batches_keep_all_renewals_and_audit_identity(self):
        networks = [self.company(index) for index in range(2)]
        for network in networks:
            self.now += timedelta(seconds=1)
            self.additional_login(network)
            self.issuer.publish_pending(network.binding.tenant)
            network.publish()
        before = {row.pk: row for row in DesktopEligibility.objects.all()}
        proofs = list(DesktopEligibilityPublication.objects.filter(renewal=False).values_list('pk', flat=True))
        self.now += timedelta(seconds=20)
        with mock.patch('publication.renewals.ELIGIBILITY_UPDATE_BATCH_SIZE', 2):
            refresh_eligibilities(self.issuer, [n.binding.tenant for n in networks],
                now=self.now, renew_below=ELIGIBILITY_RENEW_BELOW)
        for row in DesktopEligibility.objects.all():
            self.assertEqual(row.revision, before[row.pk].revision + 1)
            self.assertEqual(row.validated_at, self.now)
            self.assertEqual(row.valid_until, self.now + timedelta(seconds=30))
            self.assertEqual(row.absolute_login_expiry, before[row.pk].absolute_login_expiry)
            self.assertEqual(row.session_limit, before[row.pk].session_limit)
            record = DesktopEligibilityPublication.objects.get(eligibility=row, revision=row.revision)
            self.assertTrue(record.renewal and record.published and record.audit_acknowledged)
        self.assertEqual(list(DesktopEligibilityPublication.objects.filter(renewal=False)
                              .values_list('pk', flat=True)), proofs)

    def test_later_update_failure_rolls_back_earlier_batch_and_publications(self):
        network = self.company(0)
        for _ in range(3):self.additional_login(network)
        self.issuer.publish_pending(network.binding.tenant)
        network.publish()
        before = list(DesktopEligibility.objects.order_by('pk').values())
        proofs = list(DesktopEligibilityPublication.objects.order_by('pk').values())
        self.now += timedelta(seconds=20)
        writes = []
        def fail_second_update(execute, sql, params, many, context):
            if sql.startswith('UPDATE "publication_desktopeligibility"'):
                writes.append(sql)
                if len(writes) == 2:
                    self.assertNotEqual(list(DesktopEligibility.objects.order_by('pk').values()), before)
                    raise RuntimeError('Later batch failed')
            return execute(sql, params, many, context)
        with mock.patch('publication.renewals.ELIGIBILITY_UPDATE_BATCH_SIZE', 2), \
                connection.execute_wrapper(fail_second_update):
            with self.assertRaisesMessage(RuntimeError, 'Later batch failed'):
                refresh_eligibilities(self.issuer, [network.binding.tenant],
                    now=self.now, renew_below=ELIGIBILITY_RENEW_BELOW)
        self.assertEqual(len(writes), 2)
        self.assertEqual(list(DesktopEligibility.objects.order_by('pk').values()), before)
        self.assertEqual(list(DesktopEligibilityPublication.objects.order_by('pk').values()), proofs)

    def test_full_publication_session_reads_do_not_grow_with_login_count(self):
        network = self.company(0)
        counts = []
        for total in (2, 12):
            rows = DesktopEligibility.objects.filter(membership__organization_id=network.binding.tenant)
            while rows.count() < total:self.additional_login(network)
            self.issuer.publish_pending(network.binding.tenant)
            with CaptureQueriesContext(connection) as reads:
                document = network.publish()
            self.assertEqual(len(document.sessions), total)
            counts.append(sum('"django_session"' in query['sql'] for query in reads))
        self.assertEqual(counts[0], counts[1])
        self.assertLessEqual(counts[1], 5)

    def test_held_document_reads_do_not_grow_with_peer_sessions(self):
        counts = []
        for index, total in enumerate((3, 12)):
            network = self.company(index)
            for _ in range(total - 1):self.additional_login(network)
            self.issuer.publish_pending(network.binding.tenant);network.publish()
            self.now += timedelta(seconds=20)
            rows = DesktopEligibility.objects.filter(membership__organization_id=network.binding.tenant)
            lost = rows.first()
            peers = dict(rows.exclude(pk=lost.pk).values_list('pk', 'revision'))
            Session.objects.filter(pk=lost.session_key).delete()
            with CaptureQueriesContext(connection) as reads:
                refresh_eligibilities(self.issuer, [network.binding.tenant], now=self.now,
                    renew_below=ELIGIBILITY_RENEW_BELOW)
            counts.append(sum('FROM "publication_nodeauthoritypublication"' in q['sql'] for q in reads))
            self.assertEqual(dict(rows.exclude(pk=lost.pk).values_list('pk', 'revision')), peers)
            lost.refresh_from_db();self.assertIsNotNone(lost.revoked_at)
        self.assertEqual(counts, [1, 1])

    def test_one_tenant_restriction_does_not_hold_another_tenant(self):
        held, free = self.company(0), self.company(1)
        self.additional_login(held)
        self.issuer.publish_pending(held.binding.tenant);held.publish()
        lost = DesktopEligibility.objects.filter(membership__organization_id=held.binding.tenant).order_by('user__username', 'pk').first()
        peer = DesktopEligibility.objects.filter(membership__organization_id=held.binding.tenant).exclude(pk=lost.pk).get()
        healthy = DesktopEligibility.objects.get(membership__organization_id=free.binding.tenant)
        peer_revision, healthy_revision = peer.revision, healthy.revision
        Session.objects.filter(pk=lost.session_key).delete()
        self.now += timedelta(seconds=20)
        refresh_eligibilities(self.issuer, [held.binding.tenant, free.binding.tenant], now=self.now,
            renew_below=ELIGIBILITY_RENEW_BELOW)
        peer.refresh_from_db();healthy.refresh_from_db()
        self.assertEqual(peer.revision, peer_revision)
        self.assertGreater(healthy.revision, healthy_revision)

    def test_driven_batch_aligns_staggered_documents_without_an_empty_write(self):
        from .fingerprint_sweep import FingerprintSweep
        sweep, networks = FingerprintSweep(), []
        for index in range(2):
            network = self.company(index)
            sources = sweep.read(network.binding.tenant, self.now)
            sweep.remember(network.binding, sources, self.now, network.document, None)
            network.source_evidence = sweep
            networks.append(network)
            self.now += timedelta(seconds=8)
        before = [network.document for network in networks]
        refresh_eligibilities(self.issuer, [n.binding.tenant for n in networks], now=self.now,
                             renew_below=ELIGIBILITY_RENEW_BELOW, due_only=True, coalesce=True)
        self.assertEqual(renew_nodes(networks, now=self.now, coalesce=True), {n.binding.tenant for n in networks})
        for network, prior in zip(networks, before, strict=True):
            self.assertTrue(network.document.renews(prior))
            self.assertEqual(network.document.issued_at_ms, int(self.now.timestamp() * 1000))
            self.assertEqual(network.document.expires_at_ms - network.document.issued_at_ms, 30_000)
        with self.assertNumQueries(1):
            self.assertEqual(renew_nodes(networks, now=self.now, coalesce=True), set())


class BatchCostTests(BatchFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.started_at = timezone.now()
        cls.issuer_incarnation = uuid4()
        seed = SimpleNamespace(issuer=batch_issuer(cls.issuer_incarnation))
        cohorts, previous_total = [], 0
        for stage, total in enumerate((1, 5, 20)):
            # Each new cohort starts when the previous cohort finished renewing.
            seed.now = cls.started_at + timedelta(seconds=20 * stage)
            with mock.patch('django.utils.timezone.now', return_value=seed.now):
                cohort = []
                for index in range(previous_total, total):
                    network = cls.company(seed, index, publish=False)
                    try:
                        document = network.publish()
                        cohort.append((document, node_authority._published[network.binding]))
                    finally:
                        node_authority._published.pop(network.binding, None)
                        node_authority._checked.pop(network.binding, None)
            cohorts.append((total, tuple(cohort)))
            previous_total = total
        cls.cohorts = tuple(cohorts)

    def setUp(self):
        super().setUp()
        self.now = self.started_at

    def cohort_networks(self, publications):
        # The documents and proofs are immutable. Each case owns its publishers and their caches.
        networks = []
        for document, evidence in publications:
            network = batch_network(document.binding)
            network.document = document
            node_authority._published[network.binding] = evidence
            networks.append(network)
        return networks

    def test_shared_renewal_queries_do_not_grow_from_one_to_twenty_companies(self):
        networks, measured = [], []
        for total, publications in self.cohorts:
            # New companies already have a full build. Refresh only companies
            # carried from the previous cohort before measuring renewals.
            for network in networks:
                node_authority._published.pop(network.binding, None)
                network.publish()
            networks.extend(self.cohort_networks(publications))
            self.now += timedelta(seconds=20)
            with CaptureQueriesContext(connection) as reads:
                refresh_eligibilities(self.issuer, [network.binding.tenant for network in networks],
                    now=self.now, renew_below=ELIGIBILITY_RENEW_BELOW)
            lease_queries = len(reads)
            def unchanged(tenant, since):
                binding = next(binding for binding in node_authority._published if binding.tenant == tenant)
                return Fingerprint(node_authority._published[binding].digest, self.now + timedelta(seconds=30))
            with mock.patch('publication.node_authority._sources', side_effect=unchanged) as fingerprints, \
                    CaptureQueriesContext(connection) as reads:
                renewed = renew_nodes(networks, now=self.now)
            self.assertEqual(len(renewed), total)
            self.assertEqual(fingerprints.call_count, total)
            measured.append((lease_queries, len(reads)))
        self.assertEqual(measured[0], measured[1])
        self.assertEqual(measured[0], measured[2])
        print('RENEWAL_BATCH_QUERY_COUNTS', measured)

    def test_driven_renewal_cost_is_constant_without_fingerprints(self):
        from .fingerprint_sweep import FingerprintSweep
        sweep = FingerprintSweep()
        networks, measured = [], []
        for total, publications in self.cohorts:
            new_networks = self.cohort_networks(publications)
            for network in new_networks:
                sources = sweep.read(network.binding.tenant, self.now)
                sweep.remember(network.binding, sources, self.now, network.document, None)
                network.source_evidence = sweep
            networks.extend(new_networks)
            self.now += timedelta(seconds=20)
            with mock.patch('publication.node_sources.fingerprint', side_effect=AssertionError('Hot path fingerprint')), \
                    mock.patch.object(sweep, 'reader', side_effect=AssertionError('Hot path fingerprint')), \
                    CaptureQueriesContext(connection) as reads:
                refresh_eligibilities(self.issuer, [network.binding.tenant for network in networks],
                    now=self.now, renew_below=ELIGIBILITY_RENEW_BELOW)
                renewed = renew_nodes(networks, now=self.now)
            self.assertEqual(len(renewed), total)
            measured.append(len(reads))
        self.assertEqual(measured, [measured[0]] * 3)
        print('DRIVEN_RENEWAL_BATCH_QUERY_COUNTS', measured)
