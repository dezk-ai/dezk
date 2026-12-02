"""List and revoke pending invitations from the People tab."""
from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .audit_sink import composed, records
from .enrollment import issue_invitation
from .invitations import pending_rows
from .models import Membership, Organization, CohortInvitation, User


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class PendingInvitationTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_user(username='inv-admin', password='x', email='admin@inv.example')
        self.company = Organization.objects.create(name='Invite Co', slug='invite-co')
        self.other = Organization.objects.create(name='Other Co', slug='other-inv')
        self.admin = Membership.objects.create(user=self.admin_user, organization=self.company,
                                               role=Membership.Role.SECURITY_ADMIN)
        other_admin = User.objects.create_user(username='other-admin', password='x')
        Membership.objects.create(user=other_admin, organization=self.other, role=Membership.Role.SECURITY_ADMIN)
        later = timezone.now() + timedelta(days=7)
        self.invitation, _ = issue_invitation(organization=self.company, actor=self.admin_user,
                                              email='new@inv.example', expires_at=later)
        self.foreign, _ = issue_invitation(organization=self.other, actor=other_admin,
                                           email='them@inv.example', expires_at=later)
        self.client.login(username='inv-admin', password='x')

    def revoke(self, invitation):
        self.client.post(reverse('people-invitation-revoke'), {'invitation': str(invitation)}, follow=True)
        return self.notice()

    def notice(self):
        # ADR 0084 step 4b: the standalone page's bootstrap carries the one-time notice.
        return self.client.get(reverse('api-bootstrap')).json()['notices']['settings']

    def test_pending_rows_list_the_companys_invitations_without_secrets(self):
        rows = pending_rows(self.company.pk)
        self.assertEqual([row['email'] for row in rows], ['new@inv.example'])
        self.assertEqual(rows[0]['roles'], ['Member'])
        self.assertEqual(rows[0]['invited_by'], 'admin@inv.example')
        self.assertNotIn('token_sha256', rows[0])

    def test_revoke_ends_the_invitation_and_is_audited(self):
        with mock.patch('tenancy.audit_sink.reserve_then_record') as record:
            response = self.revoke(self.invitation.pk)
        self.assertIn('Revoked the invitation for new@inv.example', response)
        self.invitation.refresh_from_db()
        self.assertLessEqual(self.invitation.expires_at, timezone.now())
        self.assertEqual(pending_rows(self.company.pk), [])
        # The record that this tree makes of the outcome fields (audit_sink.composed).
        fields = {'tenant': str(self.company.pk), 'member': str(self.admin.pk), 'invitation': str(self.invitation.pk)}
        self.assertEqual(record.call_args.args[0], composed('invitation.revoke', fields, records()))
        again = self.revoke(self.invitation.pk)
        self.assertIn('no longer pending', again)

    def test_a_foreign_or_unknown_invitation_appears_not_to_exist(self):
        before = CohortInvitation.objects.get(pk=self.foreign.pk).expires_at
        for target in (self.foreign.pk, 'not-a-uuid', '00000000-0000-0000-0000-000000000000'):
            self.assertIn('no longer pending', self.revoke(target))
        self.assertEqual(CohortInvitation.objects.get(pk=self.foreign.pk).expires_at, before)


    def test_extra_fields_are_refused(self):
        self.client.post(reverse('people-invitation-revoke'),
                         {'invitation': str(self.invitation.pk), 'organization': 'x'}, follow=True)
        self.assertIn('Invalid invitation fields', self.notice())
        self.assertEqual(len(pending_rows(self.company.pk)), 1)
