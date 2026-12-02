"""Returning password sign-in uses one existing identity and its current scope."""
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .enrollment import accept_password_invitation
from .first_administrator import provision
from .models import FederatedIdentity, Membership, Organization, User
from .sign_in import USERNAME_FAILURES

PASSWORD = 'An existing setup password with enough length 731!'


class _PasswordIdentifierFixture:
    """The first administrator of an open install (tenancy.first_administrator, as scripts/open_first_admin.py makes
    it), who set a password through the set-up link; the console tests of the commercial edition share the helpers.
    A password sign-in of this company continues to the code step, which these tests do not take: the custody
    setting only offers that step, and no test reaches the custody."""

    def setUp(self):
        overrides = override_settings(SIGN_IN_FACTOR_CUSTODY_SOCKET='/nonexistent/sign-in-factor.sock')
        overrides.enable()
        self.addCleanup(overrides.disable)
        operator = User.objects.create_user(username='operator', is_staff=True)
        self.company = Organization.objects.create(name='Invited company', slug='invited-company')
        _, _, secret = provision(self.company, email='admin@example.test', operator=operator)
        self.member = accept_password_invitation(secret, PASSWORD).membership
        self.user = self.member.user

    def login(self, identifier, password=PASSWORD):
        return self.client.post(reverse('login'), {'username': identifier, 'password': password})



class PasswordIdentifierTests(_PasswordIdentifierFixture, TestCase):
    def test_ambiguous_email_and_username_collision_fail_closed(self):
        duplicate = User.objects.create_user(username='other', email='ADMIN@example.test', password=PASSWORD)
        self.assertEqual(self.login('admin@example.test').status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)
        duplicate.email = 'other@example.test'; duplicate.username = 'admin@example.test'; duplicate.save()
        self.assertEqual(self.login('admin@example.test').status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertEqual(self.login(self.user.username).status_code, 302)

    def test_federated_duplicate_does_not_block_existing_password_account(self):
        duplicate = User.objects.create_user(username='example_separate', email=self.user.email)
        FederatedIdentity.objects.create(user=duplicate, provider='example', issuer='https://accounts.google.com',
            subject_sha256='a' * 64, email_at_link=self.user.email)
        for identifier in (self.user.email.upper(), self.user.username):
            with self.subTest(identifier=identifier):
                self.client.logout()
                self.assertEqual(self.login(identifier).status_code, 302)
                self.assertEqual(self.client.session['_auth_user_id'], str(self.user.pk))
        duplicate.refresh_from_db()
        self.assertFalse(duplicate.has_usable_password())
        self.assertEqual(FederatedIdentity.objects.get().user_id, duplicate.pk)
        self.assertFalse(Membership.objects.filter(user=duplicate).exists())

    def test_federated_duplicate_does_not_split_password_failure_limit(self):
        User.objects.create_user(username='example_separate', email=self.user.email)
        for i in range(USERNAME_FAILURES):
            self.login(self.user.email if i % 2 else self.user.username, 'wrong password')
        for identifier in (self.user.email, self.user.username):
            self.assertEqual(self.login(identifier).status_code, 200)
            self.assertNotIn('_auth_user_id', self.client.session)

    def test_ineligible_password_duplicate_still_refuses_ambiguous_identifier(self):
        User.objects.create_user(username='inactive_duplicate', email=self.user.email,
                                 password=PASSWORD, is_active=False)
        self.assertEqual(self.login(self.user.email).status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertEqual(self.login(self.user.username).status_code, 302)

    def test_email_and_internal_username_share_the_failed_sign_in_limit(self):
        for i in range(USERNAME_FAILURES):
            self.login(self.user.email if i % 2 else self.user.username, 'wrong password')
        for identifier in (self.user.email, self.user.username):
            self.assertEqual(self.login(identifier).status_code, 200)
            self.assertNotIn('_auth_user_id', self.client.session)

    def test_suspended_federated_only_or_locked_membership_cannot_sign_in(self):
        for field, target, value in (('status', self.member, 'suspended'), ('sign_in_policy', self.company, 'federated_only'),
                                     ('locked_at', self.company, timezone.now())):
            previous = getattr(target, field); setattr(target, field, value); target.save()
            self.assertEqual(self.login(self.user.email).status_code, 200)
            self.assertNotIn('_auth_user_id', self.client.session)
            setattr(target, field, previous); target.save()

    def test_login_and_setup_pages_use_email_and_offer_recovery(self):
        # The page offers recovery only where the install can send a recovery link.
        with override_settings(EMAIL_HOST=''):
            response = self.client.get(reverse('login'))
        self.assertNotContains(response, 'Forgot your password?')
        self.assertEqual(response.context['auth_snapshot']['passwordResetUrl'], '')
        with override_settings(EMAIL_HOST='smtp.example.test', PUBLIC_ORIGIN='https://dezk.example.test'):
            response = self.client.get(reverse('login'))
        self.assertContains(response, 'Email or username')
        self.assertContains(response, 'Forgot your password?')
        self.assertEqual(response.context['auth_snapshot']['passwordResetUrl'], reverse('password-recovery'))
        # docs/editions.md (amendment of 2026-11-26): the page offers the slot entries of the ways to sign in.
        from .bootstrap_view import sign_in_offered
        self.assertEqual(response.context['auth_snapshot']['extensions'], {'offered': sign_in_offered()})
