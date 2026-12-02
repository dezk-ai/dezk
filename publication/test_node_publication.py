"""Candidate persistence through the audit sink and local node retrieval; no guest enforcement."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
import json
import os
from pathlib import Path
from queue import Queue
import threading
from unittest.mock import patch
from uuid import uuid4

from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from workspaces.service_rpc import rpc, serve
from testing.audit_sink_test_support import AuditEvents, MemoryAudit
from workspaces.firecracker import ProviderDenied
from workspaces.node_authority import NodeAuthorityDocument
from workspaces.node_authority_runtime import DurableNodeAuthority
from workspaces.node_authority_source import LocalNodeAuthoritySource, NodePublicationAudit
from workspaces.test_node_authority import Enforcer
from . import test_node_authority as assembly_fixtures
from .models import AuthorityRecord, DesktopEligibility, NodeAuthorityPublication, TenantAuthority
from .node_authority import NodePublicationService, current_node_authority, publish_node_authority


class PublicationFixture:
    audit_ack = assembly_fixtures.NodeAuthorityAssemblyTests.audit_ack
    enroll = assembly_fixtures.NodeAuthorityAssemblyTests.enroll

    def setUp(self):
        assembly_fixtures.NodeAuthorityAssemblyTests.setUp(self)
        self.issuer.publish_pending(self.organization.pk)
        self.events = []

    def candidate_audit(self, document):
        event = str(uuid4())
        self.events.append((event, document))
        return event

    def publish_candidate(self, **kwargs):
        policies = kwargs.pop('policies', (self.policy,))
        return publish_node_authority(self.binding, policies,
                                      kwargs.pop('audit', self.candidate_audit), **kwargs)

    def changed_policy(self):
        from dataclasses import replace
        return replace(self.policy, operations=tuple(sorted({*self.policy.operations, 'conversation:audit'})))


class NodePublicationTests(PublicationFixture, TestCase):
    def test_matching_stored_document_retains_the_current_audited_publication(self):
        first = self.publish_candidate()
        self.assertIs(self.publish_candidate(stored_document=first), first)
        self.assertEqual(len(self.events), 1)
        self.assertEqual(bytes(NodeAuthorityPublication.objects.get().document), first.encode())

    def test_old_document_hint_cannot_replace_a_new_stored_policy(self):
        first = self.publish_candidate()
        second = self.publish_candidate(policies=(self.changed_policy(),))
        current = self.publish_candidate(policies=(self.changed_policy(),), stored_document=first)
        self.assertEqual(current.encode(), second.encode())
        self.assertEqual(len(self.events), 2)

    def test_document_hint_cannot_hide_corrupt_stored_bytes(self):
        first = self.publish_candidate()
        NodeAuthorityPublication.objects.update(document=b'corrupt')
        current = self.publish_candidate(stored_document=first)
        self.assertGreater(current.revision, first.revision)
        self.assertEqual(len(self.events), 2)
        self.assertEqual(bytes(NodeAuthorityPublication.objects.get().document), current.encode())

    def test_foreign_binding_hint_uses_the_current_stored_publication(self):
        first = self.publish_candidate()
        foreign = replace(first, binding=replace(first.binding, node=str(uuid4())))
        current = self.publish_candidate(stored_document=foreign)
        self.assertEqual(current.encode(), first.encode())
        self.assertEqual(len(self.events), 1)

    def test_document_lookalike_is_not_used_as_validated_input(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        first = self.publish_candidate()
        encode = Mock(side_effect=AssertionError('Unvalidated document method'))
        lookalike = SimpleNamespace(binding=first.binding, encode=encode)
        self.assertEqual(self.publish_candidate(stored_document=lookalike).encode(), first.encode())
        encode.assert_not_called()
        self.assertEqual(len(self.events), 1)

    def test_matching_hint_does_not_hide_source_loss_during_candidate_audit(self):
        from django.contrib.sessions.models import Session
        first = self.publish_candidate()
        def remove(document):
            Session.objects.filter(pk=self.enrollment.session_key).delete()
            return self.candidate_audit(document)
        with self.assertRaises(ProviderDenied):
            self.publish_candidate(policies=(self.changed_policy(),), stored_document=first, audit=remove)
        self.assertEqual(bytes(NodeAuthorityPublication.objects.get().document), first.encode())
        self.assertEqual(TenantAuthority.objects.get(pk=self.organization.pk).node_revision, first.revision)

    def test_session_removed_during_audit_refuses_candidate(self):
        from django.contrib.sessions.models import Session
        def remove(document):
            Session.objects.filter(pk=self.enrollment.session_key).delete()
            return self.candidate_audit(document)
        with self.assertRaises(ProviderDenied):
            self.publish_candidate(audit=remove)
        self.assertFalse(NodeAuthorityPublication.objects.exists())
        self.assertEqual(TenantAuthority.objects.get(pk=self.organization.pk).node_revision, 0)

    def select_registered_endpoint(self):
        """ADR 0200: the company model is a registered endpoint."""
        from tenancy.models import ModelEndpoint, ModelSelection
        endpoint = ModelEndpoint.objects.create(
            organization=self.organization, revision=1, label='gpu-vllm', kind='openai',
            base_url='https://spark.example.test', model='qwen3.8-flash-next', context_tokens=131072,
            max_output_tokens=4096, created_by=self.member)
        return ModelSelection.objects.create(organization=self.organization, revision=1,
            transport=ModelSelection.Transport.ENDPOINT, endpoint=endpoint, created_by=self.member)

    def test_model_restriction_changed_during_audit_refuses_candidate(self):
        from tenancy.models import Membership, ModelAccessPolicy
        self.select_registered_endpoint()
        audited = []
        def restrict(document):
            subject = json.loads(document.model_settings)['subjects'][str(self.member.pk)]
            self.assertEqual((subject['state'], subject['selection']['transport']), ('selected', 'endpoint'))
            audited.append(document)
            ModelAccessPolicy.objects.create(organization=self.organization, revision=900,
                allowed_models=[], allowed_origins=None, created_by=self.member)
            self.assertEqual(Membership.objects.get(pk=self.member.pk).status, Membership.Status.ACTIVE)
            self.assertIsNone(DesktopEligibility.objects.get(pk=self.enrollment.pk).revoked_at)
            return self.candidate_audit(document)
        with self.assertRaisesMessage(ProviderDenied, 'Node model settings publication unavailable.'):
            self.publish_candidate(audit=restrict)
        self.assertEqual(len(audited), 1)
        self.assertFalse(NodeAuthorityPublication.objects.exists())
        self.assertEqual(TenantAuthority.objects.get(pk=self.organization.pk).node_revision, 0)

    def test_model_change_during_audit_retains_the_previous_publication(self):
        from tenancy.models import ModelAccessPolicy
        self.select_registered_endpoint()
        first = self.publish_candidate()
        previous = NodeAuthorityPublication.objects.get()
        previous_event = previous.audit_event
        audited = []
        def restrict(document):
            self.assertEqual(document.model_settings, first.model_settings)
            self.assertGreater(document.revision, first.revision)
            self.assertEqual(document.restriction_high_water, first.restriction_high_water)
            audited.append(document)
            ModelAccessPolicy.objects.create(organization=self.organization, revision=900,
                allowed_models=[], allowed_origins=None, created_by=self.member)
            return self.candidate_audit(document)
        with self.assertRaisesMessage(ProviderDenied, 'Node model settings publication unavailable.'):
            self.publish_candidate(policies=(self.changed_policy(),), audit=restrict)
        self.assertEqual(len(audited), 1)
        previous.refresh_from_db()
        self.assertEqual(bytes(previous.document), first.encode())
        self.assertEqual(previous.audit_event, previous_event)
        self.assertEqual(current_node_authority(self.binding), first.encode())
        self.assertEqual(TenantAuthority.objects.get(pk=self.organization.pk).node_revision, first.revision)
        self.assertEqual(len(self.events), 2)

    def test_member_suspended_during_audit_refuses_candidate(self):
        from tenancy.models import Membership
        def suspend(document):
            Membership.objects.filter(pk=self.member.pk).update(status=Membership.Status.SUSPENDED)
            return str(uuid4())
        with self.assertRaises(ProviderDenied):
            self.publish_candidate(audit=suspend)
        self.assertFalse(NodeAuthorityPublication.objects.exists())

    def test_only_audited_candidates_are_committed_and_latest_replaces_old(self):
        for audit in (None, lambda document: True):
            with self.assertRaises(ProviderDenied):
                self.publish_candidate(audit=audit)
        self.assertEqual(NodeAuthorityPublication.objects.count(), 0)
        self.assertEqual(TenantAuthority.objects.get(pk=self.organization.pk).node_revision, 0)
        first = self.publish_candidate()
        self.assertEqual(current_node_authority(self.binding), first.encode())
        row = NodeAuthorityPublication.objects.get()
        self.assertEqual(str(row.audit_event), self.events[0][0])
        self.assertEqual(bytes(row.document), first.encode())
        with patch('publication.node_authority._renewal_due', return_value=True):
            second = self.publish_candidate()
        self.assertEqual(NodeAuthorityPublication.objects.count(), 1)
        self.assertGreater(second.revision, first.revision)
        self.assertEqual(current_node_authority(self.binding), second.encode())
        self.assertNotIn(self.enrollment.session_key.encode(), second.encode())

    def test_audit_or_database_failure_never_exposes_new_candidate(self):
        first = self.publish_candidate()
        def failed(document):
            raise ProviderDenied('Audit unavailable')
        changed = (self.changed_policy(),)
        with self.assertRaises(ProviderDenied):
            self.publish_candidate(audit=failed, policies=changed)
        self.assertEqual(current_node_authority(self.binding), first.encode())
        with patch.object(NodeAuthorityPublication.objects, 'update_or_create', side_effect=RuntimeError('commit failed')):
            with self.assertRaises(RuntimeError):
                self.publish_candidate(policies=changed)
        self.assertEqual(current_node_authority(self.binding), first.encode())
        self.assertEqual(TenantAuthority.objects.get(pk=self.organization.pk).node_revision, first.revision)
        self.assertEqual(len(self.events), 2)  # Candidate creation, not enforcement or commit.

    def test_a_renewal_keeps_the_change_audit_event_and_a_change_records_one(self):
        # The publisher reissues the document every few seconds with only the
        # times moved; that is not a change to audit (2026-09-21).
        first = self.publish_candidate()
        self.assertEqual(len(self.events), 1)
        with patch('publication.node_authority._renewal_due', return_value=True):
            second = self.publish_candidate()
        self.assertGreater(second.revision, first.revision)
        self.assertEqual(len(self.events), 1)  # a renewal
        self.assertEqual(str(NodeAuthorityPublication.objects.get().audit_event), self.events[0][0])
        third = self.publish_candidate(policies=(self.changed_policy(),))
        self.assertEqual(len(self.events), 2)  # a change
        self.assertEqual(str(NodeAuthorityPublication.objects.get().audit_event), self.events[1][0])
        self.assertEqual(current_node_authority(self.binding), third.encode())

    def test_a_renewal_writes_nothing_until_half_its_lifetime_has_passed(self):
        # An unchanged document is reissued only when it, or a session
        # in it, is within half its 30 s lifetime of expiry.
        start = timezone.now()
        with patch('django.utils.timezone.now', return_value=start):
            first = self.publish_candidate()
        for seconds in (5, 14):
            with self.subTest(seconds=seconds), \
                    patch('django.utils.timezone.now', return_value=start + timedelta(seconds=seconds)):
                self.assertEqual(self.publish_candidate(), first)
                self.assertEqual(current_node_authority(self.binding), first.encode())
        self.assertEqual(TenantAuthority.objects.get(pk=self.organization.pk).node_revision, first.revision)
        with patch('django.utils.timezone.now', return_value=start + timedelta(seconds=15)):
            renewed = self.publish_candidate()
            self.assertTrue(renewed.renews(first))
            self.assertEqual(current_node_authority(self.binding), renewed.encode())
        self.assertEqual(len(self.events), 1)  # a renewal keeps the change's audit event

    def test_a_session_near_its_expiry_reissues_the_renewal(self):
        start = timezone.now()
        DesktopEligibility.objects.filter(pk=self.enrollment.pk).update(valid_until=start + timedelta(seconds=20))
        with patch('django.utils.timezone.now', return_value=start):
            first = self.publish_candidate()
        self.assertEqual(first.sessions[0].expires_at_ms, int((start + timedelta(seconds=20)).timestamp() * 1000))
        DesktopEligibility.objects.filter(pk=self.enrollment.pk).update(valid_until=start + timedelta(seconds=36))
        with patch('django.utils.timezone.now', return_value=start + timedelta(seconds=4)):
            self.assertEqual(self.publish_candidate(), first)
        with patch('django.utils.timezone.now', return_value=start + timedelta(seconds=6)):
            renewed = self.publish_candidate()
        self.assertGreater(renewed.revision, first.revision)
        self.assertEqual(renewed.sessions[0].expires_at_ms, int((start + timedelta(seconds=36)).timestamp() * 1000))

    def test_a_change_is_published_at_once_while_the_stored_document_is_fresh(self):
        first = self.publish_candidate()
        changed = self.publish_candidate(policies=(self.changed_policy(),))
        self.assertGreater(changed.revision, first.revision)
        self.assertEqual(current_node_authority(self.binding), changed.encode())
        self.assertEqual(len(self.events), 2)

    def test_nodes_share_allocator_without_invalidating_other_assignments(self):
        first = self.publish_candidate()
        other = replace(self.binding, node=str(uuid4()))
        second = publish_node_authority(other, (self.policy,), self.candidate_audit)
        self.assertGreater(second.revision, first.revision)
        self.assertEqual(current_node_authority(self.binding), first.encode())
        self.assertEqual(current_node_authority(other), second.encode())

    def test_missing_foreign_and_old_epoch_have_same_unavailable_result(self):
        self.publish_candidate()
        for binding in (replace(self.binding, node=str(uuid4())),
                        replace(self.binding, tenant=str(uuid4())),
                        replace(self.binding, tenant_epoch=str(uuid4()))):
            with self.assertRaisesRegex(ProviderDenied, '^Node publication unavailable.$'):
                current_node_authority(binding)

    def test_new_restriction_blocks_old_document_until_republished(self):
        first = self.publish_candidate()
        AuthorityRecord.objects.create(organization=self.organization, revision=first.revision + 1,
            kind=AuthorityRecord.Kind.RESTRICTION, payload={'operation': 'synthetic-restriction'})
        with self.assertRaises(ProviderDenied):
            current_node_authority(self.binding)
        replacement = self.publish_candidate()
        self.assertEqual(replacement.restriction_high_water, first.revision + 1)
        self.assertEqual(current_node_authority(self.binding), replacement.encode())

    def test_revoked_session_is_not_returned_or_silently_filtered(self):
        first = self.publish_candidate()
        DesktopEligibility.objects.filter(pk=self.enrollment.pk).update(revoked_at=timezone.now())
        with self.assertRaises(ProviderDenied):
            current_node_authority(self.binding)
        self.assertEqual(bytes(NodeAuthorityPublication.objects.get().document), first.encode())
        empty = publish_node_authority(self.binding, (), self.candidate_audit)
        self.assertEqual(empty.sessions, ())
        self.assertEqual(current_node_authority(self.binding), empty.encode())

    def test_source_suspension_and_expiry_deny_without_trusting_saved_document(self):
        self.publish_candidate()
        with patch('publication.node_authority.timezone.now', return_value=timezone.now() + timedelta(seconds=31)):
            with self.assertRaises(ProviderDenied):
                current_node_authority(self.binding)
        self.member.status = self.member.Status.SUSPENDED
        self.member.save(update_fields=('status',))
        with self.assertRaises(ProviderDenied):
            current_node_authority(self.binding)

    def test_expiry_during_audit_does_not_commit_candidate(self):
        now = timezone.now()
        with patch('publication.node_authority.timezone.now', return_value=now + timedelta(seconds=31)):
            with self.assertRaises(ProviderDenied):
                self.publish_candidate(now=now)
        self.assertEqual(NodeAuthorityPublication.objects.count(), 0)
        self.assertEqual(TenantAuthority.objects.get(pk=self.organization.pk).node_revision, 0)


class NodePublicationTransportTests(PublicationFixture, TransactionTestCase):
    @contextmanager
    def server(self, name, factory):
        path = Path(self.temp.name) / (name + '.sock')
        ready = Queue()
        def run():
            core = None
            try:
                core = factory()
                with serve(path, core) as server:
                    ready.put(server)
                    server.serve_forever(poll_interval=.01)
            except BaseException as exc:
                ready.put(exc)
            finally:
                if getattr(core, 'db', None) is not None:
                    core.db.close()
                connections.close_all()
        thread = threading.Thread(target=run)
        thread.start()
        server = ready.get(timeout=5)
        if isinstance(server, BaseException):
            thread.join(5)
            raise server
        try:
            yield path
        finally:
            server.shutdown()
            thread.join(5)
            self.assertFalse(thread.is_alive())

    def test_real_audit_publication_transport_and_node_restart(self):
        audit = MemoryAudit(os.getuid())
        with self.server('audit', lambda: audit) as audit_path:
            document = self.publish_candidate(audit=NodePublicationAudit(audit_path, audit_uid=os.getuid()))
        record = NodeAuthorityPublication.objects.get()
        [row] = audit.records.event_page(0, 10)
        event, metadata, outcome = row['event'], row['metadata'], row['outcome']
        self.assertEqual(event, str(record.audit_event))
        self.assertEqual(outcome, 'created')
        self.assertEqual(json.loads(metadata)['document_sha256'], document.digest)
        directory = Path(self.temp.name) / 'node'
        directory.mkdir(mode=0o700)
        with self.server('publisher', lambda: NodePublicationService(
                self.binding, node_uids=frozenset({os.getuid()}))) as path:
            source = LocalNodeAuthoritySource(path, self.binding, publisher_uid=os.getuid())
            self.assertEqual(source.current(self.binding), document.encode())
            with self.assertRaises(ProviderDenied):
                source.current(replace(self.binding, tenant=str(uuid4())))
            with self.assertRaisesRegex(ProviderDenied, 'identity'):
                LocalNodeAuthoritySource(path, self.binding, publisher_uid=os.getuid()+1).current(self.binding)
            for request in ({'action': 'node.current', 'tenant': self.binding.tenant}, {'action': 'install'}):
                with self.assertRaises(ProviderDenied):
                    rpc(path, request, expected_uid=os.getuid())
            from workspaces.node_fixture_records import FixtureNodeRecords
            records = FixtureNodeRecords(self.binding)
            store = DurableNodeAuthority(directory, self.binding, records=records.open_backend())
            try:
                with self.assertRaises(ProviderDenied):
                    store.refresh(source, Enforcer(False))
                with self.assertRaises(ProviderDenied):
                    store.resolve(self.enrollment.pk)
                receipt = store.refresh(source, Enforcer())
                self.assertEqual(receipt.digest, document.digest)
            finally:
                store.close()
            store = DurableNodeAuthority(directory, self.binding, records=records.open_backend())
            try:
                with self.assertRaises(ProviderDenied):
                    store.resolve(self.enrollment.pk)
                store.refresh(source, Enforcer())
                self.assertEqual(store.resolve(self.enrollment.pk).session.subject, str(self.member.pk))
            finally:
                store.close()

    def test_wrong_node_peer_and_audit_capacity_deny(self):
        with self.server('audit', lambda: MemoryAudit(os.getuid(), capacity=0)) as path:
            with self.assertRaises(ProviderDenied):
                self.publish_candidate(audit=NodePublicationAudit(path, audit_uid=os.getuid()))
        self.assertEqual(NodeAuthorityPublication.objects.count(), 0)
        self.publish_candidate()
        with self.server('publisher', lambda: NodePublicationService(
                self.binding, node_uids=frozenset({os.getuid()+1}))) as path:
            with self.assertRaises(ProviderDenied):
                LocalNodeAuthoritySource(path, self.binding, publisher_uid=os.getuid()).current(self.binding)

    def test_unconfirmed_audit_finish_does_not_publish(self):
        class UnconfirmedAudit(MemoryAudit):
            def handle(inner, request, uid):
                result = super().handle(request, uid)
                return False if request.get('action') == 'finish' else result
        records = AuditEvents()
        with self.server('audit', lambda: UnconfirmedAudit(os.getuid(), records=records)) as path:
            with self.assertRaisesRegex(ProviderDenied, 'completion unconfirmed'):
                self.publish_candidate(audit=NodePublicationAudit(path, audit_uid=os.getuid()))
        self.assertEqual(NodeAuthorityPublication.objects.count(), 0)
        with self.assertRaises(ProviderDenied):
            current_node_authority(self.binding)
        self.assertEqual(records.outcomes(), ['created'])

    def test_document_larger_than_model_frame_uses_explicit_authority_profile(self):
        operations = tuple(f'op-{index:04d}-' + 'x' * 160 for index in range(4096))
        self.policy = replace(self.policy, operations=operations)
        document = self.publish_candidate()
        from workspaces.service_rpc import RPC_MAX_RESPONSE_LIMIT
        self.assertGreater(len(document.encode()), RPC_MAX_RESPONSE_LIMIT)
        with self.server('publisher', lambda: NodePublicationService(
                self.binding, node_uids=frozenset({os.getuid()}))) as path:
            with self.assertRaises(ProviderDenied):
                rpc(path, {'action': 'node.current'}, expected_uid=os.getuid())
            source = LocalNodeAuthoritySource(path, self.binding, publisher_uid=os.getuid())
            self.assertEqual(NodeAuthorityDocument.decode(source.current(self.binding)), document)
