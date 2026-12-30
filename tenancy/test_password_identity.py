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
        duplicate.email = 'other@example.test'
        duplicate.username = 'admin@example.test'
        duplicate.save()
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
            previous = getattr(target, field)
            setattr(target, field, value)
            target.save()
            self.assertEqual(self.login(self.user.email).status_code, 200)
            self.assertNotIn('_auth_user_id', self.client.session)
            setattr(target, field, previous)
            target.save()

    def test_login_and_setup_pages_use_email_and_offer_recovery(self):
        import base64
        import time
        from unittest.mock import patch
        from workspaces.errors import ProviderDenied
        from workspaces.sign_in_seed_contract import matched_step, totp
        from .first_administrator import reset_authenticator
        from .models import MembershipRole, SignInFactor, SignInFailure
        from .sign_in import AUTH_METHOD, CODE_FAILURES
        from .sign_in_step import NEXT, SETUP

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

        # Every second-factor mode names the account, offers CSRF-protected POST sign-out,
        # and keeps an unconfirmed setup key across reloads/second tabs in the same session.
        seeds, creates = {}, []

        def custody(request):
            if request['action'] == 'create':
                creates.append(request['handle'])
                seeds[request['handle']] = base64.b64decode(request['secret'])
            elif request['action'] == 'retire':
                if request['handle'] not in seeds:
                    raise ProviderDenied('Unknown handle.')
                del seeds[request['handle']]
            else:
                return {'step': matched_step(seeds[request['handle']], request['code'], request['after'], time.time())}

        def check_account_and_signout(page, expected_email=self.user.email):
            self.assertContains(page, f'Signing in as <strong>{expected_email}</strong>', status_code=page.status_code)
            self.assertContains(page, f'action="{reverse("logout")}"', status_code=page.status_code)
            self.assertContains(page, 'Not you?', status_code=page.status_code)
            self.assertContains(page, 'Sign out', status_code=page.status_code)

        def current_code():
            return totp(seeds[creates[-1]], time.time())[0]

        with patch('tenancy.sign_in_factor.custody', custody), \
                patch('tenancy.sign_in_step._qr', return_value='data:image/svg+xml;base64,'):
            # Unavailable (503) mode still names the account and offers sign-out.
            self.assertRedirects(self.login(self.user.email), reverse('second-factor'), fetch_redirect_response=False)
            with patch('tenancy.sign_in_factor.custody', side_effect=ProviderDenied('custody down')):
                down = self.client.get(reverse('second-factor'))
            self.assertEqual(down.status_code, 503)
            self.assertEqual(down.context['mode'], 'unavailable')
            check_account_and_signout(down)
            # Clear the half-created row left by the refused custody create so setup proceeds cleanly.
            SignInFactor.objects.filter(user=self.user).delete()

            # Setup (enroll) mode names the account, offers sign-out, and keeps no seed in the session.
            setup_page = self.client.get(reverse('second-factor'))
            self.assertEqual(setup_page.context['mode'], 'enroll')
            self.assertContains(setup_page, 'You are an administrator, so Dezk asks for a code')
            self.assertContains(setup_page, 'if someone gets your password')  # A provider sign-in reads another ending.
            check_account_and_signout(setup_page)
            first_token = setup_page.context['setup_token']
            first_key = setup_page.context['setup_key']
            self.assertTrue(first_token)
            self.assertEqual(len(creates), 1)
            session_blob = str(dict(self.client.session))
            self.assertNotIn(first_key, session_blob)
            self.assertNotIn('otpauth://', session_blob)

            # A second tab or reload in the same session keeps the unconfirmed key instead of replacing it.
            reload_page = self.client.get(reverse('second-factor'))
            self.assertEqual(reload_page.context['mode'], 'retry')
            self.assertTrue(reload_page.context['already_shown'])
            self.assertEqual(len(creates), 1)
            check_account_and_signout(reload_page)

            # A wrong code enters retry mode, names the account, offers sign-out, and keeps the key.
            bad = self.client.post(reverse('second-factor'), {'code': '000000', 'setup': first_token})
            self.assertEqual(bad.context['mode'], 'retry')
            self.assertEqual(bad.context['error'], 'That code was not accepted.')
            self.assertEqual(len(creates), 1)
            check_account_and_signout(bad)

            # Explicit rescan replaces the unconfirmed key, and a stale tab gets a clear notice without a lockout strike.
            rescanned = self.client.post(reverse('second-factor'), {'action': 'rescan'})
            self.assertEqual(rescanned.context['mode'], 'enroll')
            self.assertEqual(len(creates), 2)
            second_token = rescanned.context['setup_token']
            self.assertNotEqual(second_token, first_token)
            failures_before = SignInFailure.objects.count()
            stale = self.client.post(reverse('second-factor'), {'code': current_code(), 'setup': first_token})
            self.assertEqual(stale.context['mode'], 'retry')
            self.assertTrue(stale.context['replaced'])
            self.assertIn('A newer setup page replaced this setup key', stale.context['error'])
            self.assertEqual(SignInFailure.objects.count(), failures_before)
            check_account_and_signout(stale)

            # GET /accounts/logout/ is refused; POST /accounts/logout/ cleanly ends the half-finished sign-in.
            self.assertEqual(self.client.get(reverse('logout')).status_code, 405)
            signed_out = self.client.post(reverse('logout'))
            self.assertEqual(signed_out.status_code, 302)
            self.assertEqual(signed_out['Location'], reverse('login') + '?reason=signed-out')
            self.assertEqual(signed_out['Clear-Site-Data'], '"cache", "storage"')
            self.assertEqual([signed_out.cookies[n]['max-age'] for n in ('sessionid', 'csrftoken')], [0, 0])
            self.assertNotIn('_auth_user_id', self.client.session)

            # Signing in again starts a fresh session, so GET /accounts/second-factor/ shows a fresh QR code.
            self.assertRedirects(self.login(self.user.email), reverse('second-factor'), fetch_redirect_response=False)
            # A member with no administrator role reads the other reason: the policy of the company.
            self.company.refresh_from_db()
            role = MembershipRole.objects.get(membership=self.member)
            MembershipRole.objects.filter(pk=role.pk).update(role='member')
            Organization.objects.filter(pk=self.company.pk).update(sign_in_policy='password_totp')
            fresh_setup = self.client.get(reverse('second-factor'))
            self.assertContains(fresh_setup, 'Your company asks everyone for a code')
            self.assertNotContains(fresh_setup, 'You are an administrator')
            MembershipRole.objects.filter(pk=role.pk).update(role=role.role)
            Organization.objects.filter(pk=self.company.pk).update(sign_in_policy=self.company.sign_in_policy)
            self.assertEqual(fresh_setup.context['mode'], 'enroll')
            self.assertEqual(len(creates), 3)
            # Opening a second tab preserves the unconfirmed key so Tab 1's code confirms enrollment.
            second_tab = self.client.get(reverse('second-factor'))
            self.assertEqual(second_tab.context['mode'], 'retry')
            self.assertTrue(second_tab.context['already_shown'])
            self.assertEqual(len(creates), 3)
            # Confirm enrollment: it upgrades the session, clears SETUP and shows no recovery codes (CASA 1.3.1).
            confirmed = self.client.post(reverse('second-factor'),
                                         {'code': current_code(), 'setup': fresh_setup.context['setup_token']})
            self.assertEqual((confirmed.status_code, confirmed['Location']), (302, reverse('home')))
            self.assertEqual(self.client.session[AUTH_METHOD], 'password_totp')
            self.assertNotIn(SETUP, self.client.session)
            # The first administrator of a new company lands on home (Admin assistant) instead of Admin Overview.
            operator = User.objects.create_user(username='install-operator', is_staff=True)
            _, _, secret = provision(Organization.objects.create(name='New', slug='new'),
                                     email='first@new.example', operator=operator)
            first = self.client_class()
            first.post(reverse('password-invitation'), {'invitation': secret, 'password': PASSWORD, 'confirm': PASSWORD})
            token = first.get(reverse('second-factor')).context['setup_token']
            enrolled = first.post(reverse('second-factor'), {'code': current_code(), 'setup': token})
            self.assertEqual(enrolled['Location'], reverse('home'))
            self.assertNotIn(NEXT, first.session)
            creates.pop()

            # Confirmed user: code mode shows account + sign-out, and rescan cannot replace an active factor.
            self.client.post(reverse('logout'))
            self.assertRedirects(self.login(self.user.email), reverse('second-factor'), fetch_redirect_response=False)
            code_page = self.client.get(reverse('second-factor'))
            self.assertEqual(code_page.context['mode'], 'code')
            check_account_and_signout(code_page)
            creates_before = len(creates)
            rescan_denied = self.client.post(reverse('second-factor'), {'action': 'rescan'})
            self.assertEqual(rescan_denied.context['mode'], 'code')
            self.assertEqual(len(creates), creates_before)
            self.assertIsNotNone(SignInFactor.objects.filter(user=self.user, confirmed_at__isnull=False).first())

            # Root on the host removes the authenticator of an administrator who is alone; the session ends, and the
            # next password sign-in sets up a new one.
            next_step_code = totp(seeds[creates[-1]], time.time() + 30)[0]
            self.assertEqual(self.client.post(reverse('second-factor'), {'code': next_step_code})['Location'], reverse('home'))
            self.assertEqual(self.client.session[AUTH_METHOD], 'password_totp')
            member = Membership.objects.get(user=self.user)
            self.assertEqual([reset_authenticator(member, operator=operator) for _ in range(2)], [True, False])
            self.assertNotIn('_auth_user_id', self.client.session)
            self.assertRedirects(self.login(self.user.email), reverse('second-factor'), fetch_redirect_response=False)
            token = self.client.get(reverse('second-factor')).context['setup_token']
            self.client.post(reverse('second-factor'), {'code': current_code(), 'setup': token})
            self.assertEqual(self.client.session[AUTH_METHOD], 'password_totp')

            # Limited (429) mode names the account and POST sign-out still ends the locked half-session cleanly.
            self.client.post(reverse('logout'))
            self.assertRedirects(self.login(self.user.email), reverse('second-factor'), fetch_redirect_response=False)
            for _ in range(CODE_FAILURES):
                self.client.post(reverse('second-factor'), {'code': '000000'})
            limited = self.client.get(reverse('second-factor'))
            self.assertEqual(limited.status_code, 429)
            self.assertEqual(limited.context['mode'], 'limited')
            check_account_and_signout(limited)
            escaped_out = self.client.post(reverse('logout'))
            self.assertEqual(escaped_out.status_code, 302)
            self.assertEqual(escaped_out['Location'], reverse('login') + '?reason=signed-out')
            self.assertNotIn('_auth_user_id', self.client.session)

            # Account email is HTML-escaped on second-factor pages.
            SignInFailure.objects.all().delete()
            xss_email = '<script>x@example.test'
            User.objects.filter(pk=self.user.pk).update(email=xss_email)
            self.assertRedirects(self.login(self.user.username), reverse('second-factor'), fetch_redirect_response=False)
            escaped_page = self.client.get(reverse('second-factor'))
            self.assertNotContains(escaped_page, '<script>')
            self.assertContains(escaped_page, '&lt;script&gt;x@example.test')

            # The nightly check of the open edition signs in through this page. Its password form follows the
            # redirect, so the session has already seen its setup key when the check reads the page.
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from scripts.qualify_open_edition_turn import Client
            check = object.__new__(Client)
            check.call = lambda path, data=None, form=False: (
                self.client.get(path) if data is None else self.client.post(path, data)).content
            SignInFactor.objects.filter(user=self.user).delete()
            self.client.post(reverse('logout'))
            self.assertRedirects(self.login(self.user.username), reverse('second-factor'))
            with TemporaryDirectory() as root:
                check.second_factor(Path(root))
                self.assertEqual(self.client.session[AUTH_METHOD], 'password_totp')
                self.assertEqual((Path(root) / 'qualifier-authenticator-key').stat().st_mode & 0o777, 0o600)
