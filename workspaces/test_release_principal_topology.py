"""Application tests for the closed release-fixture principal topology."""

from pathlib import Path
import sys
from uuid import uuid4

from django.test import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from tenancy.models import Membership, Organization, User
from demo_runtime import pending_assignment, provision_cross_company_principal, provision_fixture_principals
from workspaces.firecracker import ProviderDenied
from workspaces.models import Workspace


class ReleasePrincipalTopologyProvisioningTests(TestCase):
    def setUp(self):
        self.first = Organization.objects.create(name='First', slug='first')
        self.second = Organization.objects.create(name='Second', slug='second')

    def provision(self):
        return provision_fixture_principals(
            organizations=[self.first, self.second],
            owner_count=3,
            password='fixture-password-long-enough',
            user_model=User,
            membership_model=Membership,
            workspace_model=Workspace,
        )

    def test_trusted_fixture_creates_two_subjects_then_one_cross_tenant_subject(self):
        owners, members, names = self.provision()
        self.assertEqual(names, ['synthetic', 'synthetic2', 'synthetic-cross'])
        self.assertEqual(
            [member.organization_id for _, member, _ in members],
            [self.first.pk, self.first.pk, self.second.pk],
        )
        self.assertEqual([owner.tenant for owner in owners], [
            self.first.pk, self.first.pk, self.second.pk,
        ])
        self.assertEqual(len({owner.subject for owner in owners}), 3)
        self.assertEqual(len({owner.workspace for owner in owners}), 3)

    def test_cross_tenant_fixture_user_with_an_existing_membership_is_denied(self):
        user = User.objects.create_user(
            username='synthetic-cross', password='fixture-password-long-enough')
        Membership.objects.create(user=user, organization=self.first)
        with self.assertRaisesRegex(ProviderDenied, 'another membership'):
            self.provision()


class CrossCompanyPrincipalTests(TestCase):
    """ADR 0107 slice 7: a synthetic second company in a node-mode world."""
    password = 'fixture-password-long-enough'

    def provision(self, company_id):
        return provision_cross_company_principal(
            company_id=company_id, password=self.password, organization_model=Organization,
            user_model=User, membership_model=Membership, workspace_model=Workspace, assign=pending_assignment)

    def test_the_company_starts_pending_with_one_member_on_the_fixture_password(self):
        from tenancy.models import WorldAssignment
        company_id = str(uuid4())
        organization = self.provision(company_id)
        self.assertEqual(str(organization.pk), company_id)
        self.assertEqual(WorldAssignment.objects.get(organization=organization).state, WorldAssignment.State.PENDING)
        user = User.objects.get(username='synthetic-cross')
        self.assertTrue(user.check_password(self.password))
        member = Membership.objects.get(user=user)
        self.assertEqual((str(member.organization_id), member.assigned_roles), (company_id, [Membership.Role.SECURITY_ADMIN]))
        self.assertEqual(Workspace.objects.filter(subject=member).count(), 1)
        # A restart reopens the same company, member and workspace and resets a changed password.
        user.set_password('changed-password-long-enough')
        user.save()
        self.assertEqual(str(self.provision(company_id).pk), company_id)
        self.assertTrue(User.objects.get(username='synthetic-cross').check_password(self.password))
        self.assertEqual(Workspace.objects.filter(subject=member).count(), 1)

    def test_a_member_of_another_company_is_refused(self):
        other = Organization.objects.create(name='Other', slug='other')
        user = User.objects.create_user(username='synthetic-cross', password=self.password)
        Membership.objects.create(user=user, organization=other)
        with self.assertRaisesRegex(ProviderDenied, 'another membership'):
            self.provision(str(uuid4()))
