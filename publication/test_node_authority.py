from types import SimpleNamespace
from uuid import uuid4

from django.db import transaction
from django.test import Client, TestCase
from django.utils import timezone

from tenancy.models import Membership, User
from workspaces.firecracker import ProviderDenied
from workspaces.models import Workspace
from workspaces.node_authority import NodeAuthorityBinding, SubjectAuthority

from .desktop import enroll_desktop
from .models import AuthorityRecord, TenantAuthority
from .node_authority import _candidate
from . import test_desktop


@transaction.atomic
def assemble_node_authority(binding, policies, *, now=None, lifetime_seconds=30):
    """Allocate one tenant-wide revision for a complete unsigned candidate, as the publisher does (only these
    tests call it, so it is no longer in publication/node_authority.py)."""
    document, authority = _candidate(binding, policies, now=now, lifetime_seconds=lifetime_seconds)
    authority.node_revision = document.revision
    authority.save(update_fields=('node_revision',))
    return document


class NodeAuthorityAssemblyTests(TestCase):
    audit_ack = test_desktop.DesktopPublicationTests.audit_ack
    enroll = test_desktop.DesktopPublicationTests.enroll

    def setUp(self):
        test_desktop.DesktopPublicationTests.setUp(self)
        self.binding = NodeAuthorityBinding(
            str(uuid4()), str(self.organization.pk),
            str(self.organization.authority_epoch))
        self.policy = SubjectAuthority(
            str(self.member.pk), ('conversation.read', 'model.respond'),
            (), ('audit',), (('model_tokens', 20_000),))

    def publish(self):
        self.issuer.publish_pending(self.organization.pk)

    def enroll_other(self):
        user = User.objects.create_user(username='other-node-subject')
        member = Membership.objects.create(user=user, organization=self.organization)
        workspace = Workspace.objects.create(
            subject=member, desired_state=Workspace.State.AWAKE,
            observed_state=Workspace.State.AWAKE)
        client = Client()
        client.force_login(user)
        enrollment = enroll_desktop(
            SimpleNamespace(user=user, session=client.session), member, workspace, 'other-csrf-token-32-characters-long')
        policy = SubjectAuthority(
            str(member.pk), ('conversation.read',), (), ('audit',), ())
        return enrollment, policy

    def test_assembly_requires_audited_eligibility_and_allocates_tenant_revision(self):
        with self.assertRaisesRegex(ProviderDenied, 'exactly cover'):
            assemble_node_authority(self.binding, (self.policy,))
        self.assertEqual(TenantAuthority.objects.get(pk=self.organization.pk).node_revision, 0)
        self.publish()
        first = assemble_node_authority(self.binding, (self.policy,))
        second = assemble_node_authority(self.binding, (self.policy,))
        self.assertEqual((first.revision, second.revision), (1, 2))
        self.assertEqual(first.binding, self.binding)
        self.assertEqual(first.policies, (self.policy,))
        self.assertEqual(first.sessions[0].session_digest, self.enrollment.pk)
        self.assertEqual(first.sessions[0].permission_revision,
                         self.workspace.authority_revision)
        self.assertNotIn(self.enrollment.session_key.encode(), first.encode())

    def test_saved_time_zone_is_carried_in_the_shared_session(self):
        from workspaces.node_authority import NodeAuthorityDocument
        user = self.enrollment.user
        user.timezone = 'America/New_York'
        user.save(update_fields=('timezone',))
        self.publish()
        document = assemble_node_authority(self.binding, (self.policy,))
        self.assertEqual(document.sessions[0].timezone, 'America/New_York')
        self.assertEqual(NodeAuthorityDocument.decode(document.encode()), document)

    def test_only_a_member_login_is_marked_interactive(self):
        from datetime import timedelta
        from workspaces.node_authority import NodeAuthorityDocument, SessionEligibility
        from .desktop import enroll_schedule
        schedule = enroll_schedule(
            uuid4(), self.member, self.workspace, conversation=uuid4(), proposer_session_digest='a' * 64,
            proposer_run=uuid4(), permission_revision=self.workspace.authority_revision,
            ends_at=timezone.now() + timedelta(days=1))
        self.publish()
        document = assemble_node_authority(self.binding, (self.policy,))
        self.assertEqual({item.session_digest: item.interactive for item in document.sessions},
                         {self.enrollment.pk: True, schedule.pk: None})
        self.assertEqual(NodeAuthorityDocument.decode(document.encode()), document)
        login = next(item for item in document.sessions if item.interactive).value()
        self.assertIs(login['interactive'], True)
        standing = next(item for item in document.sessions if not item.interactive).value()
        self.assertNotIn('interactive', standing)
        for marker in (False, 1, 'yes'):
            with self.subTest(marker=marker), self.assertRaises(ProviderDenied):
                SessionEligibility.from_value({**standing, 'interactive': marker})

    def test_every_eligible_subject_requires_exactly_one_compiled_policy(self):
        _, other_policy = self.enroll_other()
        self.publish()
        with self.assertRaisesRegex(ProviderDenied, 'exactly cover'):
            assemble_node_authority(self.binding, (self.policy,))
        document = assemble_node_authority(
            self.binding, tuple(sorted((self.policy, other_policy), key=lambda item: item.subject)))
        self.assertEqual(
            [item.subject for item in document.policies],
            sorted((str(self.member.pk), other_policy.subject)))
        self.assertEqual(len(document.sessions), 2)

    def test_source_restriction_removes_session_without_reviving_it(self):
        self.publish()
        self.member.status = Membership.Status.SUSPENDED
        self.member.save(update_fields=('status',))
        document = assemble_node_authority(self.binding, (), now=timezone.now())
        self.assertEqual(document.policies, ())
        self.assertEqual(document.sessions, ())

    def test_wrong_epoch_tenant_and_policy_scope_fail_closed(self):
        wrong_epoch = NodeAuthorityBinding(
            self.binding.node, self.binding.tenant, str(uuid4()))
        with self.assertRaisesRegex(ProviderDenied, 'source is unavailable'):
            assemble_node_authority(wrong_epoch, ())
        other_policy = SubjectAuthority(
            str(uuid4()), ('conversation.read',), (), (), ())
        self.publish()
        with self.assertRaisesRegex(ProviderDenied, 'exactly cover'):
            assemble_node_authority(self.binding, (other_policy,))

    def test_first_node_revision_advances_past_existing_restrictions(self):
        AuthorityRecord.objects.create(
            organization=self.organization,
            revision=7,
            kind=AuthorityRecord.Kind.RESTRICTION,
            payload={'operation': 'test-restriction'},
        )
        self.publish()
        document = assemble_node_authority(self.binding, (self.policy,))
        self.assertEqual(document.restriction_high_water, 7)
        self.assertEqual(document.revision, 8)


class PublicationLockOrderTests(TestCase):
    """Every path takes row locks in the publisher's order: eligibility rows,
    then their session or schedule authority, then the tenant authority.
    Recorded per select_for_update call, so this holds on SQLite, which
    ignores FOR UPDATE, as well as on PostgreSQL, where the inversions
    deadlocked."""
    audit_ack = NodeAuthorityAssemblyTests.audit_ack
    enroll = NodeAuthorityAssemblyTests.enroll
    setUp = NodeAuthorityAssemblyTests.setUp
    publish = NodeAuthorityAssemblyTests.publish

    def locked(self, call):
        from contextlib import contextmanager
        from unittest.mock import patch
        from django.db.models.query import QuerySet
        order, original = [], QuerySet.select_for_update

        def recording(queryset, *args, **kwargs):
            order.append(queryset.model.__name__)
            return original(queryset, *args, **kwargs)

        with patch.object(QuerySet, 'select_for_update', recording):
            call()
        return order

    def assertBefore(self, order, first, then):
        self.assertIn(first, order)
        self.assertIn(then, order)
        self.assertLess(max(i for i, name in enumerate(order) if name == first),
                        min(i for i, name in enumerate(order) if name == then), order)

    def test_assembly_locks_the_tenant_authority_last(self):
        self.publish()
        order = self.locked(lambda: assemble_node_authority(self.binding, (self.policy,)))
        self.assertBefore(order, 'DesktopEligibility', 'TenantAuthority')
        self.assertBefore(order, 'Session', 'TenantAuthority')

    def test_the_node_fetch_takes_no_tenant_lock(self):
        from .models import NodeAuthorityPublication
        from .node_authority import current_node_authority
        self.publish()
        document = assemble_node_authority(self.binding, (self.policy,))
        NodeAuthorityPublication.objects.create(organization_id=self.organization.pk, node=self.binding.node,
                                                document=document.encode(), audit_event=uuid4())
        order = self.locked(lambda: current_node_authority(self.binding))
        self.assertNotIn('TenantAuthority', order)
