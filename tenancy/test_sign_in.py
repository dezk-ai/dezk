"""ADR 0098 sign-in hardening through the supported web interfaces.

docs/editions.md: the federated-only and operator factor reset cases are in test_sso.py of the extension package,
on this module's test case.
"""

import os
import subprocess
import sys
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import login
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from testing.edition_test_support import open_edition
from workspaces.extensions import NOT_OFFERED
from .models import (Membership, Organization, SignInFailure, User)
from .sign_in import (AUTH_AT, AUTH_SEEN, USERNAME_FAILURES,
                      client_address)

PASSWORD = 'correct horse battery staple'


class SignInTestCase(TestCase):
    def setUp(self):
        self.open = Organization.objects.create(name='Open', slug='open')
        self.federated = Organization.objects.create(
            name='Federated', slug='federated', sign_in_policy=Organization.SignInPolicy.FEDERATED_ONLY)

    def member(self, username, *organizations, role=Membership.Role.MEMBER):
        user = User.objects.create_user(username=username, password=PASSWORD)
        for organization in organizations:
            Membership.objects.create(organization=organization, user=user, role=role)
        return user

    def sign_in(self, username):
        response = self.client.post(reverse('login'), {'username': username, 'password': PASSWORD})
        return response

    def age(self, *, signed_in=0, seen=0):
        session = self.client.session
        session[AUTH_AT] -= signed_in
        session[AUTH_SEEN] -= seen
        session.save()


class SessionLimitTests(SignInTestCase):
    def setUp(self):
        super().setUp()
        self.member('worker', self.open)
        self.sign_in('worker')

    def signed_in(self):
        return '_auth_user_id' in self.client.session


    @override_settings(SIGN_IN_IDLE_CEILING=None, SIGN_IN_ABSOLUTE_CEILING=None)
    def test_company_session_limits_and_an_old_sign_in_saves_company_settings(self):
        from datetime import timedelta
        from urllib.parse import parse_qs, urlsplit
        from django.utils import timezone
        # A session takes its company's limits, the platform defaults when the company
        # chose none; a saved change rewrites live sessions; an ended session says why.
        import json
        from .session_limits import AUTH_LIMITS
        worker = Membership.objects.get(user__username='worker')
        self.sign_in('worker')
        self.assertEqual(self.client.get(reverse('session-limits')).json()['idle_limit'], 8 * 3600)
        self.assertEqual(self.client.session[AUTH_LIMITS], [str(worker.pk), 8 * 3600, 7 * 86400])
        self.assertEqual(self.client.get(reverse('session-limits-api')).status_code, 404)
        admin = self.member('sessions-admin', self.open, role=Membership.Role.SECURITY_ADMIN)
        browser = self.client_class()
        browser.post(reverse('login'), {'username': 'sessions-admin', 'password': PASSWORD})
        api = reverse('session-limits-api')
        snapshot = browser.get(api).json()
        # Without an operator ceiling a company may also choose "Off" (None), beside the 48-hour inactivity choice.
        self.assertEqual((snapshot['revision'], snapshot['idle_seconds'], snapshot['idle_choices'][0],
                          snapshot['idle_choices'][-1], snapshot['absolute_choices'][0]),
                         (None, 8 * 3600, None, 48 * 3600, None))
        # ADR 0098 amendment, 2026-10-30: a live session signed in hours ago still saves company settings.
        session = browser.session
        session[AUTH_AT] -= 5 * 3600
        session.save()
        def post_limits(idle, absolute, rev):
            return browser.post(api, json.dumps({'idle_seconds': idle, 'absolute_seconds': absolute,
                                                 'expected_revision': rev}), content_type='application/json')
        for idle, absolute, status in ((999, 43200, 409), (86400, 43200, 409), (1800, 43200, 200)):
            with self.captureOnCommitCallbacks(execute=True):
                answer = post_limits(idle, absolute, None)
            self.assertEqual(answer.status_code, status, (idle, absolute))
        self.assertEqual((answer.json()['revision'], answer.json()['idle_seconds']), (1, 1800))
        # Combinations of None ("Off") and finite values save cleanly; an operator ceiling rejects None.
        revision = 1
        for idle, absolute in ((None, 43200), (1800, None), (None, None), (1800, 43200)):
            with self.captureOnCommitCallbacks(execute=True):
                answer = post_limits(idle, absolute, revision)
            self.assertEqual(answer.status_code, 200, (idle, absolute))
            self.assertEqual((answer.json()['idle_seconds'], answer.json()['absolute_seconds']), (idle, absolute))
            revision = answer.json()['revision']
            if (idle, absolute) == (None, None):
                # With both limits off, an old session stays signed in and slides its expiry forward.
                self.assertEqual(self.client.session[AUTH_LIMITS], [str(worker.pk), None, None])
                self.age(signed_in=40 * 86400, seen=40 * 86400)
                aged = self.client.session
                aged.set_expiry(timezone.now() + timedelta(days=5))
                aged.save()
                self.assertEqual(self.client.get(reverse('session-limits')).json(),
                                 {'idle_limit': None, 'idle_remaining': None, 'maximum_remaining': None})
                self.assertGreater(self.client.session.get_expiry_date(), timezone.now() + timedelta(days=20))
                self.sign_in('worker')
        with override_settings(SIGN_IN_IDLE_CEILING=3600, SIGN_IN_ABSOLUTE_CEILING=86400):
            self.assertEqual(post_limits(None, 43200, revision).status_code, 409)
            self.assertEqual(post_limits(1800, None, revision).status_code, 409)
            self.assertNotIn(None, browser.get(api).json()['idle_choices'])
            self.assertNotIn(None, browser.get(api).json()['absolute_choices'])
        # A ceiling that bounds the saved value to an unlisted one shows that value, and saving it unchanged works.
        with override_settings(SIGN_IN_IDLE_CEILING=1000):
            bounded_view = browser.get(api).json()
            self.assertEqual(bounded_view['idle_seconds'], 1000)
            self.assertIn(1000, bounded_view['idle_choices'])
            with self.captureOnCommitCallbacks(execute=True):
                kept = post_limits(1000, 43200, revision)
            self.assertEqual(kept.status_code, 200)
            revision = kept.json()['revision']
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(post_limits(1800, 43200, revision).status_code, 200)
        session = self.client.session
        self.assertEqual(session[AUTH_LIMITS], [str(worker.pk), 1800, 43200])
        self.assertAlmostEqual(session.get_expiry_date().timestamp(), session[AUTH_AT] + 43200, delta=2)
        self.age(seen=1801)
        ended = self.client.get(reverse('session-limits'))
        self.assertEqual((ended.status_code, ended.json()['reason']), (401, 'idle'))
        # CASA 6.6.1: a session-end answer asks the browser to delete this site's cache and storage, and it expires
        # each cookie of this site by name; never "cookies", which reaches every host of the registrable domain.
        self.assertEqual(ended['Clear-Site-Data'], '"cache", "storage"')
        self.assertEqual([ended.cookies[name]['max-age'] for name in ('sessionid', 'csrftoken')], [0, 0])
        self.assertFalse(self.signed_in())
        self.sign_in('worker')
        self.client.get(reverse('session-limits'))
        self.age(signed_in=43201)
        ended = self.client.get(reverse('home'))
        self.assertEqual(parse_qs(urlsplit(ended['Location']).query)['reason'], ['maximum'])
        self.assertEqual((ended['Clear-Site-Data'], ended.cookies['sessionid']['max-age']), ('"cache", "storage"', 0))
        self.assertContains(self.client.get(ended['Location']), 'maximum length')
        # Second-factor completion binds the company policy and absolute expiry immediately.
        from types import SimpleNamespace
        from django.http import HttpResponse
        from .sign_in import SessionLimitMiddleware, is_sign_in_path
        from .sign_in_step import _finish
        self.sign_in('worker')
        second_factor = RequestFactory().post('/accounts/second-factor/')
        second_factor.user = worker.user
        second_factor.session = self.client.session
        second_factor.session['company_membership'] = str(worker.pk)
        with patch('tenancy.activity.record_login'), patch('tenancy.security_setup.security_part', return_value=None):
            _finish(second_factor)
        self.assertEqual(second_factor.session[AUTH_LIMITS], [str(worker.pk), 1800, 43200])
        self.assertAlmostEqual(
            second_factor.session.get_expiry_date().timestamp(),
            second_factor.session[AUTH_AT] + 43200,
            delta=2,
        )
        # Invitation and extension sign-in paths are served when a session has expired, and callback flow keys survive.
        self.assertTrue(is_sign_in_path('/accounts/invitation/password/'))
        self.sign_in('worker')
        self.age(seen=8 * 3600 + 1)
        ended = self.client.get(reverse('password-invitation'), {'invitation': 'x' * 43})
        self.assertEqual(ended.status_code, 403)
        self.assertNotIn('_auth_user_id', self.client.session)
        ext = SimpleNamespace(
            METHODS=frozenset(),
            TENANTLESS_METHODS=frozenset(),
            is_sign_in_path=lambda path: path in ('/accounts/ext/start', '/accounts/ext/callback'),
            callback_flow_keys=lambda path: ('ext_flow',) if path == '/accounts/ext/callback' else (),
        )
        with patch('tenancy.sign_in.extension_methods', return_value=ext), \
                patch('tenancy.sign_in.end_session', side_effect=lambda req: req.session.flush()):
            self.assertTrue(is_sign_in_path('/accounts/ext/start'))
            self.assertTrue(is_sign_in_path('/accounts/ext/callback'))
            self.sign_in('worker')
            session = self.client.session
            session['ext_flow'] = {'state': 'keep-me'}
            session['secret_data'] = 'drop-me'
            session[AUTH_SEEN] -= 8 * 3600 + 1
            session.save()
            request = RequestFactory().get('/accounts/ext/callback')
            request.session = session
            request.user = User.objects.get(username='worker')
            middleware = SessionLimitMiddleware(lambda req: HttpResponse('ok'))
            response = middleware(request)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(request.session.get('ext_flow'), {'state': 'keep-me'})
            self.assertNotIn('secret_data', request.session)
        # Concurrent session limit saves in SessionLimitPolicy and evicts the oldest session on sign-in.
        from django.contrib.sessions.models import Session
        concurrent_bad = browser.post(
            api,
            json.dumps({'idle_seconds': 1800, 'absolute_seconds': 43200,
                        'max_concurrent_sessions': 4, 'expected_revision': revision + 1}),
            content_type='application/json',
        )
        self.assertEqual(concurrent_bad.status_code, 409)
        with self.captureOnCommitCallbacks(execute=True):
            concurrent_ok = browser.post(
                api,
                json.dumps({'idle_seconds': 1800, 'absolute_seconds': 43200,
                            'max_concurrent_sessions': 1, 'expected_revision': revision + 1}),
                content_type='application/json',
            )
        self.assertEqual(concurrent_ok.status_code, 200)
        self.assertEqual(concurrent_ok.json()['max_concurrent_sessions'], 1)
        self.assertEqual(concurrent_ok.json()['concurrent_choices'], [None, 1, 2, 3, 5, 10])
        first_worker = self.client_class()
        self.assertEqual(first_worker.post(reverse('login'), {'username': 'worker', 'password': PASSWORD}).status_code, 302)
        first_key = first_worker.session.session_key
        self.assertTrue(Session.objects.filter(session_key=first_key).exists())
        second_worker = self.client_class()
        with patch('tenancy.sign_in.extension_marks', return_value=None):
            self.assertEqual(second_worker.post(reverse('login'), {'username': 'worker', 'password': PASSWORD}).status_code, 302)
        self.assertFalse(Session.objects.filter(session_key=first_key).exists())
        self.assertTrue(Session.objects.filter(session_key=second_worker.session.session_key).exists())
        # Switching company enforces the destination company's concurrent session limit.
        from .models import SessionLimitPolicy, SessionMembership
        target_org = Organization.objects.create(
            name='Target', slug='target', sign_in_policy=Organization.SignInPolicy.PASSWORD_ALLOWED)
        target_admin = Membership.objects.create(
            organization=target_org,
            user=User.objects.create_user(username='target-admin', password=PASSWORD),
            role=Membership.Role.SECURITY_ADMIN,
        )
        SessionLimitPolicy.objects.create(
            organization=target_org,
            revision=1,
            idle_seconds=1800,
            absolute_seconds=43200,
            max_concurrent_sessions=1,
            created_by=target_admin,
        )
        worker_user = User.objects.get(username='worker')
        target_member = Membership.objects.create(organization=target_org, user=worker_user)
        with patch('tenancy.sign_in.extension_marks', return_value=None):
            sw1 = self.client_class()
            self.assertEqual(sw1.post(reverse('login'), {'username': 'worker', 'password': PASSWORD}).status_code, 302)
            self.assertEqual(
                sw1.post(reverse('select-company'), {'membership': str(target_member.pk)}).status_code, 302)
            sw1_key = sw1.session.session_key
            sw2 = self.client_class()
            self.assertEqual(sw2.post(reverse('login'), {'username': 'worker', 'password': PASSWORD}).status_code, 302)
            self.assertEqual(
                sw2.post(reverse('select-company'), {'membership': str(target_member.pk)}).status_code, 302)
            sw2_key = sw2.session.session_key
        self.assertFalse(Session.objects.filter(session_key=sw1_key).exists())
        self.assertTrue(Session.objects.filter(session_key=sw2_key).exists())
        self.assertEqual(SessionMembership.objects.filter(membership=str(target_member.pk)).count(), 1)
        del admin

    def test_a_wrong_password_or_another_user_never_refreshes_the_session(self):
        self.member('other', self.open)
        self.age(signed_in=5 * 3600)
        stale, key = self.client.session[AUTH_AT], self.client.session.session_key
        self.client.post(reverse('login'), {'username': 'worker', 'password': 'wrong-password-1'})
        self.assertEqual((self.client.session[AUTH_AT], self.client.session.session_key), (stale, key))
        # CASA 2.3.3: a sign-in again as the same user restarts the sign-in time under a new session key
        # and extends the session expiry to the new absolute limit.
        from datetime import timedelta
        from django.utils import timezone
        aged = self.client.session
        aged.set_expiry(timezone.now() + timedelta(hours=1))
        aged.save()
        self.sign_in('worker')
        self.assertGreater(self.client.session[AUTH_AT], stale)
        self.assertNotEqual(self.client.session.session_key, key)
        self.assertAlmostEqual(
            self.client.session.get_expiry_date().timestamp(),
            self.client.session[AUTH_AT] + 7 * 86400,
            delta=2,
        )
        key = self.client.session.session_key
        self.sign_in('other')
        self.assertNotEqual(self.client.session.session_key, key)
        self.assertEqual(self.client.session['_auth_user_id'], str(User.objects.get(username='other').pk))
        # A flow that calls Django ``login`` in a session of the same user also leaves with a new key: Django alone
        # keeps the key there. The session data stays, and the old key no longer names a session.
        key, request = self.client.session.session_key, RequestFactory().get('/')
        request.COOKIES[settings.SESSION_COOKIE_NAME], request.session = key, self.client.session
        request.user = User.objects.get(username='other')
        login(request, request.user, backend='django.contrib.auth.backends.ModelBackend')
        self.assertNotEqual(request.session.session_key, key)
        self.assertEqual(request.session['_auth_user_id'], str(request.user.pk))
        self.assertFalse(request.session.exists(key))
        # Restored cross-site sessions without a session cookie also cycle on stamp().
        key = self.client.session.session_key
        request = RequestFactory().post('/accounts/ext/acs')
        request.session = self.client.session
        request._restored_session_key = key
        request.user = User.objects.get(username='other')
        login(request, request.user, backend='django.contrib.auth.backends.ModelBackend')
        self.assertNotEqual(request.session.session_key, key)
        self.assertFalse(request.session.exists(key))


class ThrottleTests(SignInTestCase):
    def test_limits_count_usernames_and_the_edge_client_address(self):
        self.member('worker', self.open)
        for _ in range(USERNAME_FAILURES):
            self.client.post(reverse('login'), {'username': 'attacker-target', 'password': 'wrong'})
        self.assertEqual(self.sign_in('worker').status_code, 302)
        self.client.logout()
        # The edge address counts only from a loopback peer in the trusted edge mode.
        cases = ((False, '127.0.0.1', '198.51.100.7', ''),
                 (True, '127.0.0.1', '198.51.100.7', '198.51.100.7'),
                 (True, '::1', '2001:db8:0:0::7', '2001:db8::7'),
                 (True, '127.0.0.1', '::ffff:198.51.100.9', '198.51.100.9'),
                 (True, '198.51.100.8', '198.51.100.7', '198.51.100.8'),
                 (True, '127.0.0.1', '', ''),
                 (True, '127.0.0.1', 'not-an-address', ''),
                 (True, '127.0.0.1', '198.51.100.1, 198.51.100.2', ''),
                 (True, '127.0.0.1', '127.0.0.2', ''),
                 (True, '127.0.0.1', '2001:db8::' + '1' * 40, ''))
        for trusted, peer, forwarded, expected in cases:
            with self.subTest(trusted=trusted, peer=peer, forwarded=forwarded), \
                    override_settings(PASSWORD_RECOVERY_TRUSTED_EDGE=trusted):
                request = RequestFactory().post('/accounts/login/', REMOTE_ADDR=peer,
                                                HTTP_X_DEZK_CLIENT_ADDRESS=forwarded)
                self.assertEqual(client_address(request), expected)
        with override_settings(PASSWORD_RECOVERY_TRUSTED_EDGE=True), patch('tenancy.sign_in.ADDRESS_FAILURES', 3):
            def attempt(username, address, password='wrong'):
                return self.client.post(reverse('login'), {'username': username, 'password': password},
                                        REMOTE_ADDR='127.0.0.1', HTTP_X_DEZK_CLIENT_ADDRESS=address)
            for index in range(5):
                attempt(f'rotated-{index}', '198.51.100.30')
            # Every refused attempt is recorded, so it keeps counting toward the limits (owner, 2026-11-02).
            self.assertEqual(SignInFailure.objects.filter(address='198.51.100.30').count(), 5)
            self.assertEqual(attempt('worker', '198.51.100.30', PASSWORD).status_code, 200)
            self.assertEqual(attempt('worker', '198.51.100.31', PASSWORD).status_code, 302)
        self.client.logout()
        SignInFailure.objects.all().delete()
        with override_settings(PASSWORD_RECOVERY_TRUSTED_EDGE=True), \
                patch('tenancy.sign_in.USERNAME_FAILURES', 2), \
                patch('tenancy.sign_in.USERNAME_GLOBAL_FAILURES', 4):
            for _ in range(6):
                self.client.post(reverse('login'), {'username': 'worker', 'password': 'wrong'},
                                 REMOTE_ADDR='127.0.0.1', HTTP_X_DEZK_CLIENT_ADDRESS='198.51.100.40')
            self.assertEqual(self.client.post(
                reverse('login'), {'username': 'worker', 'password': PASSWORD},
                REMOTE_ADDR='127.0.0.1', HTTP_X_DEZK_CLIENT_ADDRESS='198.51.100.40').status_code, 200)
            self.assertEqual(self.client.post(
                reverse('login'), {'username': 'worker', 'password': PASSWORD},
                REMOTE_ADDR='127.0.0.1', HTTP_X_DEZK_CLIENT_ADDRESS='198.51.100.41').status_code, 302)
            self.client.logout()
            for _ in range(2):
                self.client.post(reverse('login'), {'username': 'worker', 'password': 'wrong'},
                                 REMOTE_ADDR='127.0.0.1', HTTP_X_DEZK_CLIENT_ADDRESS='198.51.100.42')
            self.assertEqual(self.client.post(
                reverse('login'), {'username': 'worker', 'password': PASSWORD},
                REMOTE_ADDR='127.0.0.1', HTTP_X_DEZK_CLIENT_ADDRESS='198.51.100.43').status_code, 200)


class SecretKeyTests(SimpleTestCase):
    def serve(self, key, probe='', **given):
        environment = {k: v for k, v in os.environ.items() if k != 'DJANGO_SECRET_KEY'}
        environment.update({'DEZK_SERVING': '1', 'DJANGO_SETTINGS_MODULE': 'control_plane.settings',
                            'DEZK_DISPOSABLE_DATABASE': '1', **given})
        if key is not None:
            environment['DJANGO_SECRET_KEY'] = key
        return subprocess.run([sys.executable, '-c', 'import django; django.setup()' + probe], env=environment,
                              cwd=Path(settings.BASE_DIR), capture_output=True, text=True, timeout=60)

    def test_serving_refuses_missing_prototype_and_short_keys(self):
        for key in (None, 'x' * 49):  # None: the settings default, prototype-only-secret-key
            result = self.serve(key)
            self.assertNotEqual(result.returncode, 0, key)
            self.assertIn('DJANGO_SECRET_KEY', result.stderr)
        # R3-SEC: the open edition offers no sign-up, so a request for sign-up in its environment leaves
        # each active administrator on a second factor. This test runner pins the setting on for every test.
        # A tree with extensions decides its own sign-up.
        from workspaces.edition import open_tree
        if open_tree():
            served = self.serve('k' * 50, '; from django.conf import settings as s; print(s.ADMIN_PASSWORD_SIGN_IN)',
                                DEZK_SELF_SERVICE_SIGNUP='1')
            self.assertEqual((served.returncode, served.stdout.strip()), (0, 'False'), served.stderr[-2000:])


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own refusal')
class SignInPolicyCommandTests(TestCase):
    # The open edition does not offer provider-only sign-in, so the command does not accept the policy and the
    # operator action refuses it. An extension's suite gives the refusals of its own edition.
    FEDERATED_REFUSAL = 'invalid choice'
    ACTION_REFUSAL = NOT_OFFERED

    def test_operator_change_is_recorded_with_reason(self):
        from io import StringIO
        from django.core.management import call_command
        from django.core.management.base import CommandError
        from .models import SignInPolicyChange
        organization = Organization.objects.create(name='Harbor', slug='harbor', sign_in_policy='password_totp')
        member = User.objects.create_user(username='member', password='a long enough company password')
        Membership.objects.create(organization=organization, user=member)
        User.objects.create_user(username='operator', is_staff=True)
        with self.assertRaises(CommandError):
            call_command('set_sign_in_policy', 'harbor', 'password_allowed', operator='nobody', reason='why')
        # The command refuses provider-only sign-in here, and no password ends, so the company is never
        # locked out.
        refused = 'federated_only'
        with self.assertRaisesMessage(CommandError, self.FEDERATED_REFUSAL):
            call_command('set_sign_in_policy', 'harbor', refused, operator='operator',
                         reason='provider live', stdout=StringIO())
        from .operator_actions import ConsoleDenied, set_sign_in_policy
        with self.assertRaisesMessage(ConsoleDenied, self.ACTION_REFUSAL):
            set_sign_in_policy(organization=organization, policy=refused, operator='operator', reason='provider live')
        organization.refresh_from_db()
        member.refresh_from_db()
        self.assertEqual(organization.sign_in_policy, 'password_totp')
        self.assertTrue(member.has_usable_password())
        self.assertFalse(SignInPolicyChange.objects.exists())
        call_command('set_sign_in_policy', 'harbor', 'password_allowed', operator='operator',
                     reason='provider live', stdout=StringIO())
        organization.refresh_from_db()
        self.assertEqual(organization.sign_in_policy, Organization.SignInPolicy.PASSWORD_ALLOWED)
        change = SignInPolicyChange.objects.get()
        self.assertEqual((change.operator, change.previous, change.current, change.reason),
                         ('operator', 'password_totp', 'password_allowed', 'provider live'))
