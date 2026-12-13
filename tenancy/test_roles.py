from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta
from unittest import mock
from testing.edition_test_support import operator_history

from .models import Membership, MembershipRoleChange, User
from .roles import checked_roles, role_query
from .role_authoring import replace_roles, set_roles
from .skill_test_fixtures import SkillCatalogFixture


class CompanyRoleTests(SkillCatalogFixture):
    def test_legacy_roles_preserve_access_without_implicit_owner(self):
        self.assertEqual(self.admin.assigned_roles,['security_admin'])
        self.assertTrue(self.admin.has_role('security_admin'))
        self.assertFalse(self.admin.has_role('company_owner'))
        self.assertFalse(self.inside.has_role('security_admin'))
        # A safe request reads a member's current row and roles once; a check
        # outside that scope (a write or a worker) reads them again each time.
        from .capability_contract import Capability
        from .roles import request_rows
        with self.assertNumQueries(2),request_rows():
            for _ in range(3):
                self.assertTrue(self.admin.has_role('security_admin'))
                self.assertTrue(self.admin.has_capability(Capability.ROLES))
        with self.assertNumQueries(4):
            self.admin.has_role('security_admin');self.admin.has_role('security_admin')

    def test_composed_roles_and_owner_have_exact_capabilities(self):
        with transaction.atomic():
            replace_roles(self.inside,['activity_viewer','network_admin'])
            replace_roles(self.admin,['company_owner'])
        self.assertTrue(self.inside.has_role('activity_viewer'))
        self.assertTrue(self.inside.has_role('network_admin'))
        self.assertFalse(self.inside.has_role('security_admin'))
        self.assertTrue(self.admin.has_role('security_admin'))
        self.assertFalse(self.admin.has_role('hold_owner'))
        self.assertEqual(self.inside.get_role_display(),'Activity viewer, Network administrator')
        self.assertEqual(Membership.objects.filter(role_query(['security_admin'])).count(),1)


    def test_role_change_audit_failure_rolls_back(self):
        with mock.patch('tenancy.role_authoring.MembershipRoleChange.objects.create',side_effect=RuntimeError('audit unavailable')):
            with self.assertRaises(RuntimeError):
                set_roles(self.admin,self.inside.pk,roles=['activity_viewer'],expected_revision=0)
        self.inside.refresh_from_db()
        self.assertEqual(self.inside.assigned_roles,['member'])
        self.assertEqual(self.inside.role_revision,0)

    def test_self_foreign_owner_assignment_and_last_administrator_are_refused(self):
        with self.assertRaises(ValidationError):set_roles(self.admin,self.admin.pk,roles=['network_admin'],expected_revision=0)
        with self.assertRaises(ValidationError):set_roles(self.admin,self.inside.pk,roles=['company_owner'],expected_revision=0)
        foreign=Membership.objects.create(organization=self.other,user=self.outside_user)
        with self.assertRaises(Membership.DoesNotExist):set_roles(self.admin,foreign.pk,roles=['network_admin'],expected_revision=0)

    def test_owner_transfer_requires_confirmation_and_preserves_last_owner(self):
        with transaction.atomic():replace_roles(self.admin,['company_owner'])
        with self.assertRaises(ValidationError):
            set_roles(self.admin,self.inside.pk,roles=['company_owner','member'],expected_revision=0,ownership=True)
        set_roles(self.admin,self.inside.pk,roles=['company_owner','member'],expected_revision=0,ownership=True,acknowledged=True)
        set_roles(self.admin,self.admin.pk,roles=['member'],expected_revision=1,ownership=True,acknowledged=True)
        self.inside.refresh_from_db()
        with self.assertRaises(ValidationError):
            set_roles(self.inside,self.inside.pk,roles=['member'],expected_revision=1,ownership=True,acknowledged=True)


class CompanyRoleHttpTests(SkillCatalogFixture):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin_user)

    def post_roles(self,**changes):
        fields=dict(membership=str(self.inside.pk),expected_role_revision='0',roles='["activity_viewer","network_admin"]')
        fields.update(changes)
        return self.client.post(reverse('people-roles'),fields)


    def test_closed_role_wire_and_foreign_targets(self):
        for fields in ({'roles':'["unknown"]'},{'roles':'[]'},{'roles':'["activity_viewer","activity_viewer"]'},
                       {'roles':'["network_admin","activity_viewer"]'},{'tenant':str(self.other.pk)},
                       {'expected_role_revision':['0','0']},{'roles':'["company_owner"]'}):
            self.post_roles(**fields)
        self.assertEqual(MembershipRoleChange.objects.count(),0)
        foreign=Membership.objects.create(organization=self.other,user=self.outside_user)
        self.assertEqual(self.post_roles(membership=str(foreign.pk)).status_code,404)
        # An authenticator reset for a value that is not an identifier names no member.
        self.assertEqual(self.client.post(reverse('people-status'),dict(action='factor-reset',membership='not-an-id')).status_code,404)
        self.post_roles()
        self.inside.refresh_from_db()
        self.assertEqual(self.inside.assigned_roles,['activity_viewer','network_admin'])
        self.assertEqual(self.inside.role_revision,1)


    def test_owner_cannot_suspend_last_owner_or_delegate_without_ack(self):
        with transaction.atomic():replace_roles(self.admin,['company_owner'])
        self.client.post(reverse('people-ownership'),dict(membership=str(self.inside.pk),
            expected_role_revision='0',enabled='true'))
        self.inside.refresh_from_db()
        self.assertEqual(self.inside.assigned_roles,['member'])
        set_roles(self.admin,self.outside.pk,roles=['security_admin'],expected_revision=0)
        self.client.force_login(self.outside_user)
        self.client.post(reverse('people-status'),dict(membership=str(self.admin.pk),action='suspend'))
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.status,'active')


class CompanyOwnerRecoveryTests(SkillCatalogFixture):
    def setUp(self):
        super().setUp()
        self.operator=User.objects.create_user(username='operator',is_staff=True)
        # Note: the fields that each operator action gives its history writer.
        self.history=self.enterContext(operator_history())

    def recover(self,**changes):
        from .operator_actions import establish_company_owner
        fields=dict(organization=self.company,membership_id=self.admin.pk,expected_revision=0,
            operator='operator',reason='Verified company representative request',verification_reference='ticket-test-123',confirmed=True)
        fields.update(changes)
        return establish_company_owner(**fields)

    def test_initial_operator_recovery_preserves_roles_and_records_operator_identity(self):
        result=self.recover()
        self.assertEqual(result.assigned_roles,['company_owner','security_admin'])
        self.assertFalse(result.can_publish_network_scripts)
        [evidence]=[row for row in self.history if row['action']=='company-owner.establish']
        self.assertEqual(evidence['operator'],'operator')
        self.assertEqual(evidence['organization'],self.company)
        self.assertEqual(evidence['detail']['membership'],str(self.admin.pk))
        self.assertEqual(evidence['detail']['verification_reference'],'ticket-test-123')
        self.assertEqual(MembershipRoleChange.objects.count(),0)

    def test_unconfirmed_foreign_stale_non_operator_and_second_recovery_refused(self):
        from .operator_actions import ConsoleDenied
        foreign=Membership.objects.create(organization=self.other,user=self.outside_user)
        for changes in ({'confirmed':False},{'expected_revision':1},{'membership_id':foreign.pk},{'operator':'sec'}):
            with self.assertRaises(ConsoleDenied):self.recover(**changes)
        self.recover()
        with self.assertRaises(ConsoleDenied):self.recover(membership_id=self.inside.pk)

    def test_operator_audit_failure_rolls_back_owner_assignment(self):
        from workspaces import extensions
        around=extensions.required_around
        failing=lambda event,call:mock.Mock(side_effect=RuntimeError('audit unavailable')) if event=='operator.history' else around(event,call)  # noqa: E731
        with mock.patch.object(extensions,'required_around',failing):
            with self.assertRaises(RuntimeError):self.recover()
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.assigned_roles,['security_admin'])
        self.assertEqual(self.admin.role_revision,0)


class CompanyRoleInvitationTests(SkillCatalogFixture):
    def invite(self,email='worker@example.test',roles=None,password=False):
        # A password invitation (ADR 0245) joins in each edition; federated enrollment is commercial.
        from .enrollment import issue_invitation
        if password:
            from .models import SIGN_IN_PASSWORD_TOTP, Organization
            Organization.objects.filter(pk=self.company.pk).update(sign_in_policy=SIGN_IN_PASSWORD_TOTP)
        return issue_invitation(organization=self.company,actor=self.admin_user,email=email,
            expires_at=timezone.now()+timedelta(hours=1),roles=roles or ['activity_viewer','network_admin'],password=password)


    def test_invitation_cannot_assign_owner_and_stale_inviter_fails_without_partial_member(self):
        from .enrollment import accept_password_invitation,EnrollmentDenied
        with self.assertRaises(EnrollmentDenied):self.invite(roles=['company_owner'])
        # docs/editions.md: an open tree offers no commercial role, on either invitation path, so none is stored.
        from django.test import override_settings
        with mock.patch('workspaces.edition.open_tree',return_value=True),override_settings(FEATURES=frozenset()):
            for roles in (['auditor'],['auditor','member']):
                with self.assertRaises(EnrollmentDenied):self.invite(roles=roles)
            from .models import SIGN_IN_PASSWORD_TOTP, Organization
            Organization.objects.filter(pk=self.company.pk).update(sign_in_policy=SIGN_IN_PASSWORD_TOTP)
            self.client.force_login(self.admin_user)
            from .sign_in import AUTH_METHOD
            session=self.client.session;session[AUTH_METHOD]=SIGN_IN_PASSWORD_TOTP;session.save()
            for field,value in (('role','auditor'),('roles','["auditor"]')):
                self.client.post(reverse('people-invite'),{'email':'crafted@example.test',field:value})
                self.assertEqual(self.client.session['settings_notice'],'Choose one of the listed roles.')
        from .models import CohortInvitation
        self.assertFalse(CohortInvitation.objects.filter(organization=self.company).exists())
        # The single-role path takes each offered role, such as an open role outside the former six.
        self.client.post(reverse('people-invite'),{'email':'viewer@example.test','role':'activity_viewer'})
        self.assertEqual(CohortInvitation.objects.get(organization=self.company).role,'activity_viewer')
        _,secret=self.invite(password=True)
        with transaction.atomic():replace_roles(self.admin,['security_admin'])
        with self.assertRaises(EnrollmentDenied):accept_password_invitation(secret,'a long enough worker password')
        self.assertFalse(User.objects.filter(email='worker@example.test').exists())
