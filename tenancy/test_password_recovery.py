"""Password recovery through public forms and their supported mail adapter."""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.db import close_old_connections, connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from workspaces.models import Workspace
from . import password_recovery as recovery
from .models import FederatedIdentity, Membership, Organization, PasswordRecoveryThrottle, User
from .sign_in import AUTH_AT, AUTH_SEEN

OLD = 'The old setup password is sufficiently long 673!'
NEW = 'A replacement password with different content 842!'


class RecoveryFixture:
    def setUp(self):
        self.client.defaults['REMOTE_ADDR'] = '198.51.100.10'
        self.company = Organization.objects.create(name='Recovery company', slug='recovery-company')
        self.user = User.objects.create_user(username='setup_existing_internal', email='admin@example.test', password=OLD)
        self.member = Membership.objects.create(organization=self.company, user=self.user)

    def link(self, user=None):
        user = user or self.user
        user.refresh_from_db()
        return reverse('password-recovery-confirm', kwargs={'uidb64': urlsafe_base64_encode(force_bytes(user.pk)),
            'token': default_token_generator.make_token(user)})

    def open_link(self, client=None, link=None):
        client = client or self.client
        response = client.get(link or self.link())
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(default_token_generator.make_token(self.user), response['Location'])
        response = client.get(response['Location'])
        self.assertTrue(response.context['validlink'])
        return response.request['PATH_INFO']


@override_settings(EMAIL_HOST='smtp.example.test', EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   PUBLIC_ORIGIN='https://product.example.test')
class PasswordRecoveryTests(RecoveryFixture, TestCase):
    def test_application_request_logs_do_not_expose_recovery_tokens(self):
        import logging
        link = self.link()
        uid, token = link.rstrip('/').split('/')[-2:]
        for name in ('django.server', 'django.request', 'tenancy.audit_sink'):
            with self.assertLogs(name, level='WARNING') as captured:
                logging.getLogger(name).warning('"GET %s HTTP/1.1" 302 0', link)
            self.assertIn('/accounts/password/recovery/[redacted]/', captured.output[0])
            self.assertNotIn(token, captured.output[0])
            self.assertNotIn(uid, captured.output[0])
            for path in ('/accounts/invitation/?invitation=one-time-secret&next=/home',
                         '/accounts/google/callback?state=one-time-secret&code=one-time-secret'):
                with self.assertLogs(name, level='WARNING') as captured:
                    logging.getLogger(name).warning('"GET %s HTTP/1.1" 302 0', path)
                self.assertIn(f'"GET {path.split("?")[0]} HTTP/1.1" 302 0', captured.output[0])
                self.assertNotIn('one-time-secret', captured.output[0])

    def test_mail_uses_only_canonical_account_email_and_pinned_origin(self):
        recovery.deliver_mail(' ADMIN@example.test ')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['admin@example.test'])
        self.assertEqual(mail.outbox[0].subject, 'Reset your Dezk password')
        self.assertIn('choose a new Dezk password:', mail.outbox[0].body)
        self.assertIn('https://product.example.test' + reverse('password-recovery'), mail.outbox[0].body)
        self.assertNotIn(self.user.username, mail.outbox[0].body)
        self.assertIn('one hour', mail.outbox[0].body)

    @override_settings(PRODUCT_NAME='Example Work')
    def test_recovery_email_uses_configured_product_name(self):
        recovery.deliver_mail(self.user.email)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        self.assertEqual(mail.outbox[0].subject, 'Reset your Example Work password')
        self.assertIn('choose a new Example Work password:', mail.outbox[0].body)
        self.assertIn('https://product.example.test' + reverse('password-recovery'), mail.outbox[0].body)

    def test_federated_duplicate_does_not_block_password_mail_or_reset(self):
        duplicate = User.objects.create_user(username='example_separate', email=self.user.email.upper())
        binding = FederatedIdentity.objects.create(user=duplicate, provider='example',
            issuer='https://accounts.google.com', subject_sha256='a' * 64, email_at_link=duplicate.email)
        recovery.deliver_mail(self.user.email)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        link = re.search(r'https://product.example.test([^\s]+)', mail.outbox[0].body).group(1)
        endpoint = self.open_link(link=link)
        response = self.client.post(endpoint, {'new_password1': NEW, 'new_password2': NEW})
        self.assertRedirects(response, reverse('password-recovery-complete'))
        self.user.refresh_from_db(); duplicate.refresh_from_db(); binding.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW))
        self.assertFalse(duplicate.has_usable_password())
        self.assertEqual(binding.user_id, duplicate.pk)
        self.assertFalse(Membership.objects.filter(user=duplicate).exists())

    def test_duplicate_gaining_password_refuses_existing_reset_and_further_mail(self):
        duplicate = User.objects.create_user(username='example_separate', email=self.user.email)
        endpoint = self.open_link()
        duplicate.set_password(OLD); duplicate.save()
        recovery.deliver_mail(self.user.email)
        self.assertEqual(len(mail.outbox), 0)
        response = self.client.post(endpoint, {'new_password1': NEW, 'new_password2': NEW})
        self.assertFalse(response.context['validlink'])
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD))

    def test_valid_unknown_ambiguous_and_ineligible_requests_have_the_same_response_and_queue_path(self):
        User.objects.create_user(username='duplicate1', email='duplicate@example.test', password=OLD)
        User.objects.create_user(username='duplicate2', email='duplicate@example.test', password=OLD)
        staff = User.objects.create_user(username='operator', email='operator@example.test', password=OLD, is_staff=True)
        replies = []
        with patch.object(recovery, 'schedule_mail') as scheduled:
            for email in (self.user.email, 'missing@example.test', 'duplicate@example.test', staff.email):
                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.post(reverse('password-recovery'), {'email': email}, follow=True)
                replies.append((response.status_code, response.content))
            self.assertEqual(scheduled.call_count, 4)
        self.assertTrue(all(reply == replies[0] for reply in replies))
        self.assertFalse(FederatedIdentity.objects.exists())

    def test_mail_never_uses_an_ambiguous_federated_expired_inactive_or_operator_account(self):
        scenarios = [('is_active', False), ('is_staff', True), ('is_superuser', True)]
        for field, value in scenarios:
            original = getattr(self.user, field); setattr(self.user, field, value); self.user.save()
            recovery.deliver_mail(self.user.email)
            setattr(self.user, field, original); self.user.save()
        self.company.sign_in_policy = 'federated_only'; self.company.save()
        recovery.deliver_mail(self.user.email)
        self.company.sign_in_policy = 'password_allowed'; self.company.save()
        self.member.status = Membership.Status.SUSPENDED; self.member.save()
        recovery.deliver_mail(self.user.email)
        self.assertEqual(len(mail.outbox), 0)

    def test_reset_preserves_identity_roles_and_scope_and_is_single_use(self):
        before = (self.member.organization_id, self.member.assigned_roles, self.member.status)
        link = self.link(); endpoint = self.open_link(link=link)
        response = self.client.post(endpoint, {'new_password1': NEW, 'new_password2': NEW})
        self.assertRedirects(response, reverse('password-recovery-complete'))
        self.user.refresh_from_db(); self.member.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW))
        self.assertEqual(self.user.username, 'setup_existing_internal')
        self.assertEqual(before, (self.member.organization_id, self.member.assigned_roles, self.member.status))
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertFalse(self.client.get(link).context['validlink'])
        self.assertFalse(Workspace.objects.filter(subject=self.member).exists())
        self.assertFalse(FederatedIdentity.objects.exists())
        self.assertEqual(self.client.post(reverse('login'), {'username': self.user.email, 'password': NEW}).status_code, 302)

    def test_password_change_ends_previous_password_sessions(self):
        from django.contrib.sessions.models import Session
        from workspaces.connector_grant_authority import _active_grant
        from .member_deletion import revoke_deleted_grants
        from .models import ConnectorGrant
        first, second = Client(), Client()
        for client in (first, second):
            self.assertEqual(client.post(reverse('login'), {'username': self.user.email, 'password': OLD}).status_code, 302)
            client.get(reverse('home'))  # The session binds its company.
        keys = [client.session.session_key for client in (first, second)]
        other_user = User.objects.create_user(username='other_member', email='other@example.test', password=OLD)
        other_member = Membership.objects.create(organization=self.company, user=other_user)
        other_grant = ConnectorGrant.objects.create(organization=self.company, subject=other_member, provider='research')
        failing_grant = ConnectorGrant.objects.create(organization=self.company, subject=self.member, provider='research',
                                                      grant_version=1)
        ok_grant = ConnectorGrant.objects.create(organization=self.company, subject=self.member, provider='docs',
                                                 grant_version=1)
        ordered = sorted([failing_grant, ok_grant], key=lambda row: row.pk)
        first_grant, second_grant = ordered
        endpoint = self.open_link()
        seen_statuses = {}

        def partial_retire(record):
            seen_statuses[record.pk] = ConnectorGrant.objects.get(pk=record.pk).status
            if record.pk == first_grant.pk:
                raise RuntimeError('custody unavailable')
            ConnectorGrant.objects.filter(pk=record.pk).update(status=ConnectorGrant.Status.REVOKED)
            return True
        with patch('tenancy.views.revoke_token_grant', side_effect=partial_retire) as revoke, \
                self.captureOnCommitCallbacks(execute=True):
            self.client.post(endpoint, {'new_password1': NEW, 'new_password2': NEW})
        # CASA 2.2.2: sessions end at once, every grant is persisted as revoking before commit, and an error on one
        # grant does not stop later grants from retiring.
        self.assertFalse(Session.objects.filter(session_key__in=keys).exists())
        self.assertEqual([call.args[0].pk for call in revoke.call_args_list], [first_grant.pk, second_grant.pk])
        self.assertEqual(seen_statuses, {first_grant.pk: ConnectorGrant.Status.REVOKING,
                                         second_grant.pk: ConnectorGrant.Status.REVOKING})
        first_grant.refresh_from_db(); second_grant.refresh_from_db(); other_grant.refresh_from_db()
        self.assertEqual(first_grant.status, ConnectorGrant.Status.REVOKING)
        self.assertIsNotNone(first_grant.revoked_at)
        self.assertEqual(second_grant.status, ConnectorGrant.Status.REVOKED)
        self.assertEqual(other_grant.status, ConnectorGrant.Status.ACTIVE)
        # While retirement is pending, the grant is already denied by grant authority.
        owner = {'tenant': str(self.company.pk), 'subject': str(self.member.pk)}
        self.assertIsNone(_active_grant(owner, first_grant.provider))
        # The sweep retries pending revoking grants until custody retirement is confirmed.
        def confirm_retire(record):
            ConnectorGrant.objects.filter(pk=record.pk).update(status=ConnectorGrant.Status.REVOKED)
            return True
        with patch('tenancy.views.revoke_token_grant', side_effect=confirm_retire) as retry_revoke:
            self.assertEqual(revoke_deleted_grants(), {'grants_revoked': 1, 'grants_pending': 0})
            self.assertEqual(revoke_deleted_grants(), {'grants_revoked': 0, 'grants_pending': 0})
        self.assertEqual([call.args[0].pk for call in retry_revoke.call_args_list], [first_grant.pk])
        first_grant.refresh_from_db(); other_grant.refresh_from_db()
        self.assertEqual(first_grant.status, ConnectorGrant.Status.REVOKED)
        self.assertEqual(other_grant.status, ConnectorGrant.Status.ACTIVE)
        for client in (first, second):
            client.get(reverse('security'))
            self.assertNotIn('_auth_user_id', client.session)

    def test_https_recovery_forms_keep_same_origin_csrf_without_token_referrers(self):
        client = Client(enforce_csrf_checks=True)
        response = client.get(reverse('password-recovery'), secure=True)
        self.assertEqual(response['Referrer-Policy'], 'same-origin')
        csrf = client.cookies['csrftoken'].value
        response = client.post(reverse('password-recovery'), {'email': self.user.email},
            secure=True, HTTP_ORIGIN='https://testserver', HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(response.status_code, 302)
        response = client.get(self.link(), secure=True)
        self.assertEqual(response['Referrer-Policy'], 'no-referrer')
        endpoint = response['Location']
        response = client.get(endpoint, secure=True)
        self.assertEqual(response['Referrer-Policy'], 'same-origin')
        csrf = client.cookies['csrftoken'].value
        response = client.post(endpoint, {'new_password1': NEW, 'new_password2': NEW},
            secure=True, HTTP_ORIGIN='https://testserver', HTTP_REFERER='https://testserver' + endpoint,
            HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW))

    def test_password_validation_and_csrf_are_required(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post(reverse('password-recovery'), {'email': self.user.email}).status_code, 403)
        endpoint = self.open_link(client)
        self.assertEqual(client.post(endpoint, {'new_password1': NEW, 'new_password2': NEW}).status_code, 403)
        csrf = client.cookies['csrftoken'].value
        response = client.post(endpoint, {'new_password1': 'short', 'new_password2': 'short'}, HTTP_X_CSRFTOKEN=csrf)
        self.assertTrue(response.context['form'].errors)
        self.user.refresh_from_db(); self.assertTrue(self.user.check_password(OLD))
        response = client.post(endpoint, {'new_password1': NEW, 'new_password2': NEW}, HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(response.status_code, 302)

    def test_expired_tampered_or_foreign_user_token_does_not_change_a_password(self):
        link = self.link()
        with patch.object(default_token_generator, '_now', return_value=datetime.now() + timedelta(hours=1, seconds=2)):
            self.assertFalse(self.client.get(link).context['validlink'])
        self.assertFalse(self.client.get(link[:-2] + 'x/').context['validlink'])
        other = User.objects.create_user(username='another', email='another@example.test', password=OLD)
        foreign = link.replace(urlsafe_base64_encode(force_bytes(self.user.pk)), urlsafe_base64_encode(force_bytes(other.pk)))
        self.assertFalse(self.client.get(foreign).context['validlink'])
        self.user.refresh_from_db(); self.assertTrue(self.user.check_password(OLD))

    def test_federated_policy_suspension_or_duplicate_after_opening_the_link_refuses_reset(self):
        for change in ('federated', 'suspended', 'duplicate'):
            with self.subTest(change=change):
                client = Client(); endpoint = self.open_link(client)
                if change == 'federated':
                    self.company.sign_in_policy = 'federated_only'; self.company.save()
                elif change == 'suspended':
                    self.member.status = Membership.Status.SUSPENDED; self.member.save()
                else:
                    duplicate = User.objects.create_user(username='duplicate', email=self.user.email, password=OLD)
                response = client.post(endpoint, {'new_password1': NEW, 'new_password2': NEW})
                self.assertFalse(response.context['validlink'])
                self.user.refresh_from_db(); self.assertTrue(self.user.check_password(OLD))
                self.company.sign_in_policy = 'password_allowed'; self.company.save()
                self.member.status = Membership.Status.ACTIVE; self.member.save()
                if change == 'duplicate': duplicate.delete()

    @override_settings(SECURITY_AUDIT_SOCKET='/synthetic/audit', SECURITY_AUDIT_UID=123)
    def test_expired_password_session_can_still_open_recovery(self):
        self.client.force_login(self.user)
        session = self.client.session; session[AUTH_AT] = 1; session[AUTH_SEEN] = 1; session.save()
        self.assertEqual(self.client.get(reverse('password-recovery')).status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)

    @override_settings(ALLOWED_HOSTS=['testserver', 'hostile.example.test'])
    def test_request_address_does_not_control_the_email_link_origin(self):
        with patch.object(recovery, 'schedule_mail') as scheduled, self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('password-recovery'), {'email': self.user.email}, HTTP_HOST='hostile.example.test')
        scheduled.assert_called_once_with(self.user.email)
        recovery.deliver_mail(self.user.email)
        self.assertNotIn('hostile.example.test', mail.outbox[0].body)

    def test_email_cooldown_hourly_limits_and_key_privacy(self):
        now = timezone.now()
        for i in range(recovery.EMAIL_LIMIT):
            self.assertTrue(recovery.reserve_request(self.user.email, '198.51.100.10', now=now + timedelta(minutes=i)))
            self.assertFalse(recovery.reserve_request(self.user.email.upper(), '198.51.100.11', now=now + timedelta(minutes=i, seconds=1)))
        self.assertFalse(recovery.reserve_request(self.user.email, '198.51.100.12', now=now + timedelta(minutes=6)))
        self.assertTrue(recovery.reserve_request(self.user.email, '198.51.100.12', now=now + timedelta(hours=1, seconds=1)))
        keys = ''.join(PasswordRecoveryThrottle.objects.values_list('key', flat=True))
        self.assertNotIn('admin', keys); self.assertNotIn('198.51.100', keys)

    def test_address_and_global_limits_bound_distinct_email_requests(self):
        now = timezone.now()
        for i in range(recovery.ADDRESS_LIMIT):
            self.assertTrue(recovery.reserve_request(f'user{i}@example.test', '198.51.100.20', now=now))
        self.assertFalse(recovery.reserve_request('next@example.test', '198.51.100.20', now=now))
        PasswordRecoveryThrottle.objects.all().delete()
        for i in range(recovery.GLOBAL_LIMIT):
            address = f'198.51.100.{i // recovery.ADDRESS_LIMIT + 1}'
            self.assertTrue(recovery.reserve_request(f'user{i}@example.test', address, now=now))
        self.assertFalse(recovery.reserve_request('next@example.test', '198.51.100.99', now=now))

    def test_refused_address_requests_cannot_exhaust_global_allowance(self):
        now = timezone.now()
        for i in range(recovery.ADDRESS_LIMIT):
            self.assertTrue(recovery.reserve_request(f'first{i}@example.test', '198.51.100.20', now=now))
        for i in range(recovery.GLOBAL_LIMIT):
            self.assertFalse(recovery.reserve_request(f'refused{i}@example.test', '198.51.100.20', now=now))
        row = PasswordRecoveryThrottle.objects.get(pk=recovery._digest('global'))
        self.assertEqual(row.count, recovery.ADDRESS_LIMIT)
        self.assertTrue(recovery.reserve_request(self.user.email, '198.51.100.21', now=now))

    def test_refused_email_requests_consume_no_other_allowance(self):
        now = timezone.now()
        self.assertTrue(recovery.reserve_request(self.user.email, '198.51.100.20', now=now))
        for i in range(recovery.GLOBAL_LIMIT):
            self.assertFalse(recovery.reserve_request(self.user.email, '198.51.100.20', now=now))
        for key in ('global', 'address:198.51.100.20', 'email:' + self.user.email):
            self.assertEqual(PasswordRecoveryThrottle.objects.get(pk=recovery._digest(key)).count, 1)

    def test_invalid_email_never_reserves_allowance(self):
        with patch.object(recovery, 'reserve_request') as reserve:
            for email in ('not-an-email', '', 'x' * 255 + '@example.test'):
                response = self.client.post(reverse('password-recovery'), {'email': email})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['form'].errors)
        reserve.assert_not_called()
        self.assertFalse(PasswordRecoveryThrottle.objects.exists())

    def test_missing_client_identity_cannot_consume_shared_allowance(self):
        now = timezone.now()
        for address in ('', '127.0.0.1', '::1', 'bad-address'):
            for i in range(recovery.GLOBAL_LIMIT):
                self.assertFalse(recovery.reserve_request(f'user{i}@example.test', address, now=now))
        self.assertFalse(PasswordRecoveryThrottle.objects.exists())
        self.assertTrue(recovery.reserve_request(self.user.email, '198.51.100.20', now=now))

    def test_loopback_without_trusted_client_keeps_the_opaque_response(self):
        with patch.object(recovery, 'schedule_mail') as scheduled, self.captureOnCommitCallbacks(execute=True):
            denied = self.client.post(reverse('password-recovery'), {'email': self.user.email},
                                      REMOTE_ADDR='127.0.0.1', follow=True)
            admitted = self.client.post(reverse('password-recovery'), {'email': self.user.email}, follow=True)
        self.assertEqual((denied.status_code, denied.content), (admitted.status_code, admitted.content))
        scheduled.assert_called_once_with(self.user.email)

    def test_forwarded_address_requires_trusted_edge_and_loopback_peer(self):
        cases = ((False, '127.0.0.1', '198.51.100.40', ''),
                 (True, '127.0.0.1', '198.51.100.40', '198.51.100.40'),
                 (True, '::1', '2001:db8:0:0::7', '2001:db8::7'),
                 (True, '198.51.100.41', '198.51.100.40', '198.51.100.41'),
                 (True, '127.0.0.1', 'bad-address', ''),
                 (True, '127.0.0.1', '198.51.100.1, 198.51.100.2', ''),
                 (True, 'invalid-peer', '198.51.100.40', ''))
        for trusted, peer, forwarded, expected in cases:
            with self.subTest(trusted=trusted, peer=peer, forwarded=forwarded), \
                    override_settings(PASSWORD_RECOVERY_TRUSTED_EDGE=trusted), \
                    patch.object(recovery, 'reserve_request', return_value=False) as reserve:
                self.client.post(reverse('password-recovery'), {'email': self.user.email}, REMOTE_ADDR=peer,
                                 HTTP_X_DEZK_CLIENT_ADDRESS=forwarded,
                                 HTTP_X_FORWARDED_FOR='198.51.100.99', HTTP_CF_CONNECTING_IP='198.51.100.98')
                reserve.assert_called_once_with(self.user.email, expected)

    @override_settings(PASSWORD_RECOVERY_TRUSTED_EDGE=True)
    def test_trusted_edge_clients_have_independent_shares(self):
        with patch.object(recovery, 'schedule_mail') as scheduled, self.captureOnCommitCallbacks(execute=True):
            for i in range(recovery.GLOBAL_LIMIT):
                response = self.client.post(reverse('password-recovery'), {'email': f'user{i}@example.test'},
                    REMOTE_ADDR='127.0.0.1', HTTP_X_DEZK_CLIENT_ADDRESS='198.51.100.20')
                self.assertEqual(response.status_code, 302)
            self.client.post(reverse('password-recovery'), {'email': self.user.email},
                REMOTE_ADDR='127.0.0.1', HTTP_X_DEZK_CLIENT_ADDRESS='198.51.100.21')
        self.assertEqual(scheduled.call_count, recovery.ADDRESS_LIMIT + 1)
        self.assertEqual(PasswordRecoveryThrottle.objects.get(pk=recovery._digest('global')).count,
                         recovery.ADDRESS_LIMIT + 1)

    def test_ipv4_mapped_and_ipv6_spellings_share_the_same_client_quota(self):
        now = timezone.now()
        for first, equivalent in (('198.51.100.20', '::ffff:198.51.100.20'),
                                   ('2001:db8::7', '2001:db8:0:0::7')):
            for i in range(recovery.ADDRESS_LIMIT):
                self.assertTrue(recovery.reserve_request(f'{first}-{i}@example.test', first, now=now))
            self.assertFalse(recovery.reserve_request('next@example.test', equivalent, now=now))

    def test_unavailable_limit_store_and_full_mail_queue_keep_generic_response(self):
        from django.db import OperationalError
        with patch.object(recovery, 'reserve_request', side_effect=OperationalError), patch.object(recovery, 'schedule_mail') as scheduled:
            response = self.client.post(reverse('password-recovery'), {'email': self.user.email})
            self.assertRedirects(response, reverse('password-recovery-sent'))
            scheduled.assert_not_called()
        with patch.object(recovery._pending, 'acquire', return_value=False), patch.object(recovery, '_executor') as executor:
            recovery.schedule_mail(self.user.email)
            executor.submit.assert_not_called()


@skipUnless(connection.vendor == 'postgresql', 'Real PostgreSQL row locks are required.')
class PasswordRecoveryConcurrencyTests(RecoveryFixture, TransactionTestCase):
    def test_concurrent_clients_share_the_global_limit(self):
        barrier = Barrier(2)

        def reserve(number):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return recovery.reserve_request(f'client{number}@example.test', f'198.51.100.{number}')
            finally:
                close_old_connections()

        with patch.object(recovery, 'GLOBAL_LIMIT', 1), ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, [1, 2]))
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(PasswordRecoveryThrottle.objects.get(pk=recovery._digest('global')).count, 1)

    def test_concurrent_clients_cannot_exceed_the_address_share(self):
        barrier = Barrier(2)
        now = timezone.now()
        for i in range(recovery.ADDRESS_LIMIT - 1):
            self.assertTrue(recovery.reserve_request(f'initial{i}@example.test', '198.51.100.20', now=now))

        def reserve(number):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return recovery.reserve_request(f'concurrent{number}@example.test', '198.51.100.20', now=now)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, [1, 2]))
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(PasswordRecoveryThrottle.objects.get(pk=recovery._digest('global')).count,
                         recovery.ADDRESS_LIMIT)
        self.assertTrue(recovery.reserve_request('another@example.test', '198.51.100.21', now=now))

    def test_concurrent_requests_share_the_email_cooldown(self):
        barrier = Barrier(2)
        email = self.user.email
        def reserve(number):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return recovery.reserve_request(email, f'198.51.100.{number + 1}')
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, [1, 2]))
        self.assertEqual(sorted(results), [False, True])
        row = PasswordRecoveryThrottle.objects.get(pk=recovery._digest('email:' + email))
        self.assertEqual(row.count, 1)

    def test_two_pending_requests_cannot_both_change_the_same_password(self):
        barrier = Barrier(2)
        link = self.link()
        def reset(number):
            close_old_connections()
            try:
                client = Client()
                response = client.get(link); endpoint = response['Location']; client.get(endpoint)
                barrier.wait(timeout=10)
                response = client.post(endpoint, {'new_password1': NEW + str(number), 'new_password2': NEW + str(number)})
                return response.status_code
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(reset, [1, 2]))
        self.assertEqual(sorted(statuses), [200, 302])
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW + '1') or self.user.check_password(NEW + '2'))
