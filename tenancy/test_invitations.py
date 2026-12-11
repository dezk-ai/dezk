"""List and revoke pending invitations from the People tab."""
from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .audit_sink import composed, records
from .enrollment import EnrollmentDenied, issue_invitation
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
        later = timezone.now() + timedelta(hours=47)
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
        import json
        from urllib.parse import parse_qs, urlsplit
        from django.test import Client
        from publication.models import AuthorityRecord
        from workspaces.models import Workspace
        from .enrollment import EnrollmentDenied, accept_password_invitation
        from .groups import active_memberships, save_group
        from .models import SIGN_IN_PASSWORD_TOTP, Team
        from . import password_identity

        rows = pending_rows(self.company.pk)
        self.assertEqual([row['email'] for row in rows], ['new@inv.example'])
        self.assertEqual(rows[0]['roles'], ['Member'])
        self.assertEqual(rows[0]['groups'], [])
        self.assertEqual(rows[0]['invited_by'], 'admin@inv.example')
        self.assertNotIn('token_sha256', rows[0])
        # CASA 1.1.2: an invitation expires within 48 hours; a longer life is refused.
        now = timezone.now()
        with self.assertRaises(EnrollmentDenied):
            issue_invitation(organization=self.company, actor=self.admin_user, email='late@inv.example',
                             expires_at=now + timedelta(hours=48, seconds=1), now=now)
        # Owner 2026-12-11: migration 0255 caps an open invitation of the former 7-day rule at 48 hours from the
        # migration and leaves a shorter one as it is.
        from importlib import import_module
        from django.apps import apps
        from django.db import connection
        CohortInvitation.objects.filter(pk=self.invitation.pk).update(expires_at=now + timedelta(days=7))
        shorter = CohortInvitation.objects.get(pk=self.foreign.pk).expires_at
        import_module('tenancy.migrations.0256_cap_open_codes').cap_open_codes(
            apps, connection.schema_editor(atomic=False), now=now)
        self.assertEqual([CohortInvitation.objects.get(pk=row.pk).expires_at for row in (self.invitation, self.foreign)],
                         [now + timedelta(hours=48), shorter])

        # Group assignment at invite time + repeated invite/accept/login/delete/re-invite stress loop.
        from .sign_in import AUTH_METHOD
        self.company.sign_in_policy = SIGN_IN_PASSWORD_TOTP
        self.company.save(update_fields=['sign_in_policy'])
        admin_session = self.client.session
        admin_session[AUTH_METHOD] = SIGN_IN_PASSWORD_TOTP
        admin_session.save()
        tailscale_group = save_group(self.admin, name='Tailscale Users', subjects=[])
        foreign_group = Team.objects.create(organization=self.other, name='Foreign Group', revision=1)
        # Foreign group and non-security inviter are refused fail-closed.
        later = timezone.now() + timedelta(days=1)
        with self.assertRaises(EnrollmentDenied):
            issue_invitation(organization=self.company, actor=self.admin_user, email='bad@inv.example',
                             expires_at=later, groups=[str(foreign_group.pk)], password=True)
        people_only_user = User.objects.create_user(username='people-only', password='x', email='po@inv.example')
        Membership.objects.create(user=people_only_user, organization=self.company, roles=[Membership.Role.COMPANY_ADMIN])
        # A company administrator (has C.PEOPLE without C.SECURITY) can issue a groupless member invitation...
        plain_inv, _ = issue_invitation(organization=self.company, actor=people_only_user, email='po-ok@inv.example',
                                        expires_at=later, password=True)
        plain_inv.delete()
        # ...but is refused BEFORE querying Team when initial groups are supplied.
        with self.assertRaisesRegex(EnrollmentDenied, 'security administration permission'):
            issue_invitation(organization=self.company, actor=people_only_user, email='po2@inv.example',
                             expires_at=later, groups=[str(tailscale_group.pk)], password=True)
        with self.assertRaisesRegex(EnrollmentDenied, 'security administration permission'):
            issue_invitation(organization=self.company, actor=people_only_user, email='po3@inv.example',
                             expires_at=later, groups=['00000000-0000-0000-0000-000000000001'], password=True)

        # Repeated onboarding cycles (both fresh addresses and re-inviting the same deleted address).
        invitee_browser = Client()
        for cycle in range(6):
            email = 'repeat@inv.example' if cycle % 2 == 0 else f'fresh-{cycle}@inv.example'
            # Issuing twice for the same pending address expires the first pending invite.
            for attempt in range(2):
                resp = self.client.post(reverse('people-invite'), {
                    'email': email, 'roles': json.dumps(['member']),
                    'groups': json.dumps([str(tailscale_group.pk)]),
                })
                self.assertEqual(resp.status_code, 200)
                link = resp.context['invitation_url']
            pending_for_email = [r for r in pending_rows(self.company.pk) if r['email'] == email]
            self.assertEqual(len(pending_for_email), 1)
            self.assertEqual(pending_for_email[0]['groups'], ['Tailscale Users'])

            secret = parse_qs(urlsplit(link).query)['invitation'][0]

            # Accept via Password+TOTP invitation endpoint.
            pw = f'StrongPass-{cycle}-9876!'
            accept = invitee_browser.post(reverse('password-invitation'), {
                'invitation': secret, 'password': pw, 'confirm': pw,
            })
            self.assertEqual(accept.status_code, 302)
            self.assertEqual(accept['Location'], reverse('second-factor'))

            # Membership is ACTIVE, Workspace exists, initial group + AuthorityRecord exist immediately.
            membership = Membership.objects.get(
                organization=self.company, user__email=email, status=Membership.Status.ACTIVE)
            self.assertEqual(invitee_browser.session['company_membership'], str(membership.pk))
            self.assertTrue(Workspace.objects.filter(subject=membership).exists())
            self.assertTrue(active_memberships(tailscale_group).filter(subject=membership).exists())
            self.assertTrue(AuthorityRecord.objects.filter(
                organization=self.company, kind=AuthorityRecord.Kind.RESTRICTION).exists())

            # Double-submitting or refreshing the accepted link redirects forward instead of 403.
            expected_next = (reverse('second-factor')
                             if password_identity.factor_required(membership.user) else reverse('home'))
            for method in (invitee_browser.get, invitee_browser.post):
                again = method(reverse('password-invitation') + f'?invitation={secret}',
                               {'invitation': secret, 'password': pw, 'confirm': pw})
                self.assertEqual(again.status_code, 302)
                self.assertEqual(again['Location'], expected_next)

            # Password identity resolves unambiguously to the current active account.
            self.assertEqual(password_identity.resolve(email), membership.user)

            # Re-inviting an already-active member returns a clean notice and creates no pending invite.
            dup = self.client.post(reverse('people-invite'), {'email': email, 'roles': json.dumps(['member'])})
            self.assertEqual(dup.status_code, 302)
            self.assertIn('is already a member of this company', self.notice())
            self.assertEqual([r for r in pending_rows(self.company.pk) if r['email'] == email], [])

            # Suspend and delete the member so the next repeat cycle re-invites the exact same email.
            if cycle % 2 == 0:
                membership.status = Membership.Status.DELETED
                membership.save(update_fields=['status'])
                # Also verify a stale session holding the deleted membership id still accepts next invite cleanly.
                invitee_browser.logout()
                s = invitee_browser.session
                s['company_membership'] = str(membership.pk)
                s.save()
        # Revoking inviter's security capability before acceptance blocks a grouped invitation.
        revoked_inv, revoked_secret = issue_invitation(
            organization=self.company, actor=self.admin_user, email='drift@inv.example',
            expires_at=timezone.now() + timedelta(days=1), groups=[str(tailscale_group.pk)], password=True)
        self.admin.role_revision += 1
        self.admin.save(update_fields=['role_revision'])
        with self.assertRaises(EnrollmentDenied):
            accept_password_invitation(revoked_secret, 'AnotherStrongPass-1234!')
        self.assertIsNone(CohortInvitation.objects.get(pk=revoked_inv.pk).accepted_at)
        # Retiring an initial group after issuing fails closed instead of silently dropping the group.
        retiring_group = save_group(self.admin, name='Retiring Group', subjects=[])
        retired_inv, retired_secret = issue_invitation(
            organization=self.company, actor=self.admin_user, email='retired-grp@inv.example',
            expires_at=timezone.now() + timedelta(days=1), groups=[str(retiring_group.pk)], password=True)
        retiring_group.active = False
        retiring_group.save(update_fields=['active'])
        with self.assertRaisesRegex(EnrollmentDenied, 'no longer active'):
            accept_password_invitation(retired_secret, 'RetiredGroupPass-1234!')
        self.assertIsNone(CohortInvitation.objects.get(pk=retired_inv.pk).accepted_at)
        self.assertFalse(Membership.objects.filter(
            organization=self.company, user__email='retired-grp@inv.example').exists())
        # Accepting a grouped invitation when an active membership already exists still applies and validates groups.
        from .enrollment import _join
        existing_group = save_group(self.admin, name='Existing Member Group', subjects=[])
        existing_user = User.objects.create_user(username='already-joined', password='x', email='already@inv.example')
        existing_member = Membership.objects.create(
            organization=self.company, user=existing_user, status=Membership.Status.ACTIVE)
        existing_inv, _ = issue_invitation(
            organization=self.company, actor=self.admin_user, email='already@inv.example',
            expires_at=timezone.now() + timedelta(days=1), groups=[str(existing_group.pk)], password=True)
        _join(existing_inv, existing_user, timezone.now())
        self.assertTrue(active_memberships(existing_group).filter(subject=existing_member).exists())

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
