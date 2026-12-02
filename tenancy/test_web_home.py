import hashlib
import json
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.urls import reverse
from uuid import uuid4

from publication.desktop import enroll_desktop
from publication.models import DesktopEligibility
from workspaces.firecracker import ProviderDenied
from workspaces.models import Workspace
from .models import Membership, Organization, User
from testing.edition_test_support import open_edition


@override_settings(DESKTOP_AUTHORITY_SOCKET='/private/authority.sock', BOT_CHAT_CONFIGURED=True)
class WebHomeTests(TestCase):
    def setUp(self):
        self.first = User.objects.create_user(username='alice', password='synthetic-test-password')
        self.other = User.objects.create_user(username='bob', password='synthetic-test-password')
        self.company = Organization.objects.create(name='Fixture Company', slug='fixture')
        self.member = Membership.objects.create(user=self.first, organization=self.company)
        self.foreign = Membership.objects.create(user=self.other, organization=self.company)
        self.workspace = Workspace.objects.create(subject=self.member, observed_state=Workspace.State.AWAKE)
        Workspace.objects.create(subject=self.foreign, observed_state=Workspace.State.AWAKE)
        self.client.force_login(self.first)


    @patch('tenancy.views.rpc', return_value={'confirmed': True})
    def test_authorization_uses_authenticated_membership_and_rejects_request_owner(self, publish):
        response = self.client.post(reverse('desktop-authorize'), {}, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        record = publish.call_args.args[1]['record']
        self.assertEqual(record['owner'], {'tenant': str(self.company.pk), 'subject': str(self.member.pk), 'workspace': str(self.workspace.pk)})
        self.assertEqual(record['session_digest'], hashlib.sha256(self.client.session.session_key.encode()).hexdigest())
        self.assertEqual(response.json()['csrf'], record['csrf'])
        self.assertEqual(self.client.post(reverse('desktop-authorize'), {'subject': str(self.foreign.pk)}, content_type='application/json').status_code, 400)
        self.assertEqual(publish.call_count, 1)

    @patch('tenancy.views.rpc')
    def test_foreign_company_selection_and_suspended_membership_fail_closed(self, publish):
        self.assertEqual(self.client.post(reverse('select-company'), {'membership': str(self.foreign.pk)}).status_code, 404)
        self.member.status = Membership.Status.SUSPENDED
        self.member.save()
        self.assertEqual(self.client.post(reverse('desktop-authorize'), {}, content_type='application/json').status_code, 404)
        publish.assert_not_called()

    @patch('tenancy.views.rpc', side_effect=ProviderDenied('Unavailable'))
    def test_unavailable_publisher_grants_nothing_and_logout_reports_uncertainty(self, publish):
        self.assertEqual(self.client.post(reverse('desktop-authorize'), {}, content_type='application/json').status_code, 503)
        signed_out = self.client.post(reverse('logout'))
        self.assertEqual(signed_out.status_code, 503)
        self.assertContains(signed_out, 'id="auth-shell-data"', status_code=503)
        self.assertEqual(signed_out.context['auth_snapshot'], {
            'mode': 'signed-out', 'loginUrl': reverse('login')})
        self.assertNotIn('_auth_user_id', self.client.session)
        # docs/editions.md (M12): an open tree keeps no sign-in activity and asks no part for it.
        from django.test import RequestFactory
        from .activity import record_login
        with patch('workspaces.edition.declared_edition', return_value='open'), \
                patch('workspaces.extensions.provided') as provided:
            record_login(RequestFactory().get('/'), 'login.started', 'password')
        provided.assert_not_called()


    @override_settings(NODE_AUTHORITY_ENABLED=True)
    @patch('tenancy.views.rpc', return_value={'confirmed': False})
    @patch('publication.desktop.restriction_hwm', return_value=2)
    @patch('publication.desktop.revoke_desktop')
    def test_node_logout_does_not_report_unconfirmed_restriction(self, revoke, hwm, publish):
        revoke.return_value = SimpleNamespace(membership=SimpleNamespace(organization_id=self.company.pk))
        self.assertEqual(self.client.post(reverse('logout')).status_code, 503)
        self.assertNotIn('_auth_user_id', self.client.session)

    @patch('tenancy.views.rpc', return_value={'confirmed': True})
    def test_company_switch_retires_old_session_and_rotates_binding(self, publish):
        company = Organization.objects.create(name='Second company', slug='second')
        member = Membership.objects.create(user=self.first, organization=company)
        previous = self.client.session.session_key
        response = self.client.post(reverse('select-company'), {'membership': str(member.pk)})
        self.assertEqual(response.status_code, 302)
        digest = hashlib.sha256(previous.encode()).hexdigest()
        # The retired session's app visits end after its revoke.
        self.assertEqual([call.args[1] for call in publish.call_args_list[-2:]],
                         [{'action': 'revoke', 'session_digest': digest},
                          {'action': 'app.visit.end', 'end': {'by': 'session', 'value': digest}}])
        self.assertNotEqual(self.client.session.session_key, previous)
        self.assertEqual(self.client.session['company_membership'], str(member.pk))


    @patch('publication.desktop.enroll_desktop', wraps=enroll_desktop)
    def test_chat_enrollment_uses_selected_identity_and_rejects_content(self, enroll):
        # The standalone page draws the composer and starting questions when chat is on.
        self.assertTrue(self.client.get(reverse('api-bootstrap')).json()['shell']['chat'])
        response = self.client.post('/chat/authorize', {}, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(enroll.call_args.args[1:3], (self.member, self.workspace))
        self.assertEqual(self.client.post('/chat/authorize', {'text': 'private'}, content_type='application/json').status_code, 400)
        self.assertEqual(enroll.call_count, 1)
        self.assertEqual(self.client.post('/chat/api/submit', {}, content_type='application/json').status_code, 404)
        reopened = self.client.post('/chat/authorize', {}, content_type='application/json')
        self.assertEqual(reopened.json()['csrf'], response.json()['csrf'])
        # The page authorizes from several parts at once. One that read the session
        # before another saved its token made its own and replaced the login's published
        # token, and the chat edge refused every client that held an earlier answer.
        session = self.client.session
        del session['published_csrf']
        session.save()
        parallel = self.client.post('/chat/authorize', {}, content_type='application/json')
        self.assertEqual(parallel.json()['csrf'], response.json()['csrf'])
        self.assertEqual(DesktopEligibility.objects.get().csrf, response.json()['csrf'])
        self.assertEqual(self.client.session['published_csrf'], response.json()['csrf'])
        # The page files its conversation pointers under an opaque per-membership scope.
        from .views import chat_pointer_scope
        scope = response.json()['scope']
        self.assertEqual(scope, chat_pointer_scope(self.member))
        self.assertRegex(scope, r'^[0-9a-f]{24}$')
        self.assertEqual(reopened.json()['scope'], scope)
        self.assertNotIn(str(self.member.pk).replace('-', '')[:8], scope)
        other = Membership.objects.exclude(pk=self.member.pk).first()
        self.assertNotEqual(chat_pointer_scope(other), scope)


    @override_settings(DESKTOP_RENEWAL_ENABLED=True)
    @patch('publication.desktop.enroll_desktop')
    def test_ended_enrollment_asks_for_a_new_sign_in_rather_than_a_retry(self, enroll):
        """A login whose enrollment has ended (thirty-minute limit, revocation) can
        never re-enroll; the page must not wait on it. Anything else stays 503."""
        from publication.services import LeaseDenied
        enroll.side_effect = LeaseDenied('A retired login requires a new login session.')
        for url in ('/chat/authorize', reverse('desktop-authorize')):
            self.client.force_login(self.first)
            response = self.client.post(url, {}, content_type='application/json')
            self.assertEqual((response.status_code, response.json()['signed_out']), (401, True), url)
            # The login itself is ended with the enrollment: a reload is the sign-in page.
            self.assertEqual(self.client.get('/').status_code, 302, url)
        self.client.force_login(self.first)
        enroll.side_effect = LeaseDenied('Enrollment sources unavailable.')
        for url in ('/chat/authorize', reverse('desktop-authorize')):
            self.assertEqual(self.client.post(url, {}, content_type='application/json').status_code, 503, url)

    def test_renderer_contains_no_owner_or_session_and_is_sandboxed(self):
        response = Client().get(reverse('desktop-frame'))
        self.assertEqual(response.status_code, 200)
        self.assertIn("connect-src 'none'", response['Content-Security-Policy'])
        self.assertNotContains(response, str(self.member.pk))
        self.assertNotContains(response, self.client.session.session_key)


    @patch('tenancy.views.rpc')
    def test_lockdown_profile_disables_desktop_without_publishing(self, publish):
        self.company.workspace_profile = Organization.WorkspaceProfile.LOCKDOWN
        self.company.save(update_fields=('workspace_profile',))

        self.assertTrue(self.client.get(reverse('api-bootstrap')).json()['shell']['desktop']['locked_down'])
        response = self.client.post(
            reverse('desktop-authorize'), {}, content_type='application/json'
        )
        self.assertEqual(response.status_code, 403)
        publish.assert_not_called()


    @patch('publication.desktop.enroll_desktop', wraps=enroll_desktop)
    def test_chat_authorization_keeps_the_browsers_zone_and_ignores_an_unknown_one(self, enroll):
        # ADR 0071: the page reports its IANA zone; a known one is kept on the
        # person and shown in the Account drawer, anything else changes nothing.
        response = self.client.post(reverse('chat-authorize'), {'timezone': 'Europe/Berlin'}, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.first.refresh_from_db()
        self.assertEqual(self.first.timezone, 'Europe/Berlin')
        self.assertEqual(self.client.get(reverse('api-bootstrap')).json()['member']['timezone'], 'Europe/Berlin')
        for bad in ({'timezone': 'Mars/Olympus'}, {'timezone': ''}, {'timezone': 7}):
            self.assertEqual(self.client.post(reverse('chat-authorize'), bad, content_type='application/json').status_code, 200)
            self.first.refresh_from_db()
            self.assertEqual(self.first.timezone, 'Europe/Berlin')
        self.assertEqual(self.client.post(reverse('chat-authorize'), {'timezone': 'UTC', 'extra': 1},
                                          content_type='application/json').status_code, 400)
        self.assertEqual(self.client.post(reverse('chat-authorize'), [], content_type='application/json').status_code, 400)


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class TenantAuditViewTests(TestCase):
    # docs/editions.md decision 1: the open security administrator reads the plain call log, and the shell sends no
    # call sources. An extension's suite gives its own values.
    def call_source_checks(self, shell):
        """The call sources that an extension adds to the shell (``shell``), which its suite checks; the open shell
        adds none."""

    def call_log_readers(self, admin):
        """The member who reads the call log and the member it refuses: the security administrator ``admin`` reads,
        and the auditor is refused. An extension's suite gives its own pair."""
        return admin, self.auditor

    def setUp(self):
        self.auditor = User.objects.create_user(username='audra', password='synthetic-test-password')
        self.member_user = User.objects.create_user(username='mallory', password='synthetic-test-password')
        self.company = Organization.objects.create(name='Fixture Company', slug='fixture')
        self.other_company = Organization.objects.create(name='Other Company', slug='other')
        self.auditor_member = Membership.objects.create(user=self.auditor, organization=self.company, role=Membership.Role.AUDITOR)
        self.plain = Membership.objects.create(user=self.member_user, organization=self.company)
        Membership.objects.create(user=User.objects.create_user(username='zed', password='x'), organization=self.other_company)


    @override_settings(CONNECTOR_CALL_LOG_SOCKETS={'example': '/private/example-service.sock'},
                       CONNECTOR_CALL_LOG_UIDS={'example': 4321})
    @patch('tenancy.views.rpc')
    def test_the_call_log_reader_lists_connector_calls_with_member_names_and_members_cannot(self, rpc):
        # The call log reader reads; the other member is refused.
        admin = User.objects.create_user(username='sec', password='synthetic-test-password')
        admin_member = Membership.objects.create(user=admin, organization=self.company, role=Membership.Role.SECURITY_ADMIN)
        reader, refused = self.call_log_readers(admin)
        call = {'id': 3, 'recorded_at': 1_789_000_000.0,
                'owner': {'tenant': str(self.company.pk), 'subject': str(self.plain.pk), 'workspace': str(uuid4())},
                'dispatch': str(uuid4()), 'provider': 'example', 'operation': 'gmail.read',
                'arguments': {'message_id': 'm1'}, 'outcome': 'read', 'failure': None,
                'citation': 'gmail:message/m1@history/9', 'truncated': False,
                'result': {'untrusted': True, 'truncated': False, 'fields': {'subject': 'hello'}},
                'result_sha256': 'a' * 64, 'audit_event': str(uuid4())}
        rpc.return_value = {'records': [call], 'cursor': 3, 'more': False}
        self.client.force_login(refused)
        self.assertEqual(self.client.get(reverse('company-connector-calls'), {'provider': 'example'}).status_code, 404)
        rpc.assert_not_called()
        self.client.force_login(reader)
        self.call_source_checks(self.client.get(reverse('api-bootstrap')).json()['shell'])
        response = self.client.get(reverse('company-connector-calls'), {'provider': 'example', 'after': 0, 'limit': 50})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual((body['provider'], body['cursor'], body['more']), ('example', 3, False))
        self.assertEqual((body['records'][0]['member'], body['records'][0]['arguments'], body['records'][0]['result']['fields']),
                         ('mallory', {'message_id': 'm1'}, {'subject': 'hello'}))
        self.assertEqual(rpc.call_args.kwargs['expected_uid'], 4321)
        socket, request = rpc.call_args.args
        with override_settings(CONNECTOR_CALL_LOG_UIDS={}):
            rpc.reset_mock()
            self.assertEqual(self.client.get(reverse('company-connector-calls'), {'provider': 'example'}).status_code, 503)
            rpc.assert_not_called()
        self.assertEqual((socket, request['action'], request['tenant'], request['after'], request['limit']),
                         ('/private/example-service.sock', 'calls', str(self.company.pk), 0, 50))
        self.assertEqual(set(request['subjects']), {str(self.auditor_member.pk), str(self.plain.pk), str(admin_member.pk)})
        self.assertEqual(self.client.get(reverse('company-connector-calls'), {'provider': 'gitlab'}).status_code, 404)
        rpc.side_effect = ProviderDenied('down')
        self.assertEqual(self.client.get(reverse('company-connector-calls'), {'provider': 'example'}).status_code, 503)
        for user in (self.member_user, User.objects.get(username='zed')):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('company-connector-calls'), {'provider': 'example'}).status_code, 404)
