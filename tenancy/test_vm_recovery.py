"""The web adapter derives recovery ownership from the signed-in member."""

from unittest.mock import patch
from uuid import uuid4

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from workspaces.firecracker import ProviderDenied
from workspaces.models import Workspace

from .models import Membership, Organization, User


@override_settings(DESKTOP_AUTHORITY_SOCKET='/private/authority.sock')
class MemberVmRecoveryViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='owner', password='synthetic-password')
        self.other = User.objects.create_user(username='other', password='synthetic-password')
        self.company = Organization.objects.create(name='Synthetic Company', slug='synthetic')
        self.member = Membership.objects.create(user=self.user, organization=self.company)
        foreign = Membership.objects.create(user=self.other, organization=self.company)
        self.workspace = Workspace.objects.create(subject=self.member)
        self.foreign_workspace = Workspace.objects.create(subject=foreign)
        self.client.force_login(self.user)
        self.url = reverse('workspace-recover')

    def command(self, mode='reset', **extra):
        return {'mode': mode, 'command': str(uuid4()), 'confirmation': mode.upper(), **extra}

    @patch('tenancy.vm_recovery.rpc')
    def test_exact_member_owner_reaches_host_without_client_identity(self, host):
        command = self.command()
        host.return_value = {'status': 'completed', 'mode': 'reset', 'command': command['command']}
        response = self.client.post(self.url, command, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(host.call_args.kwargs['wait'], 90)
        operation = host.call_args.args[1]
        self.assertEqual(operation['owner'], {'tenant': str(self.company.pk),
            'subject': str(self.member.pk), 'workspace': str(self.workspace.pk)})
        self.assertEqual(operation['actor'], {'kind': 'customer', 'id': str(self.user.pk)})
        self.assertEqual(operation['command'], command)
        self.assertNotEqual(operation['owner']['workspace'], str(self.foreign_workspace.pk))
        # Admin with People resets another member's computer with confirmation, hold check, and audit.
        from . import audit_sink
        from .models import MembershipRole
        self.other.email = 'other@example.test'
        self.other.save(update_fields=['email'])
        self.user.email = 'owner@example.test'
        self.user.save(update_fields=['email'])
        MembershipRole.objects.create(membership=self.member, role=Membership.Role.COMPANY_OWNER)
        other_member = self.foreign_workspace.subject
        reset_url = reverse('people-computer-reset')
        host.reset_mock()
        emitted = []
        with patch('tenancy.vm_recovery.audit_sink.emit', side_effect=lambda rec, **kw: emitted.append((rec['outcome'], kw.get('required', False)))):
            host.side_effect = lambda _sock, op, **kw: {'status': 'completed', 'mode': 'reset', 'command': op['command']['command']}
            fixed_cmd = str(uuid4())
            from uuid import UUID, uuid5
            expected_cmd = str(uuid5(UUID(fixed_cmd), f'people-reset/{other_member.organization_id}/{other_member.pk}/{self.foreign_workspace.pk}'))
            res = self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'OTHER@example.test', 'command': fixed_cmd})
            self.assertEqual(res.status_code, 302)
            self.assertIn('was reset', self.client.session['settings_notice'])
            self.assertEqual(emitted, [('reserved', True), ('succeeded', False)])
            self.assertEqual(host.call_args.args[1]['owner']['workspace'], str(self.foreign_workspace.pk))
            self.assertEqual(host.call_args.args[1]['actor'], {'kind': 'customer', 'id': str(self.user.pk)})
            self.assertEqual(host.call_args.args[1]['command']['command'], expected_cmd)
            self.assertNotIn(str(other_member.pk), self.client.session.get('pending_computer_resets', {}))
            # Retry after "could not be confirmed" reuses the exact same target-bound command UUID
            # even when a reopened dialog submits a new UUID, and clears it once completed.
            emitted.clear()
            first_cmd = str(uuid4())
            retry_cmd = str(uuid4())
            expected_retry = str(uuid5(UUID(first_cmd), f'people-reset/{other_member.organization_id}/{other_member.pk}/{self.foreign_workspace.pk}'))
            host.side_effect = TimeoutError('lost reply')
            res = self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'other@example.test', 'command': first_cmd})
            self.assertIn('could not be confirmed', self.client.session['settings_notice'])
            self.assertEqual(host.call_args.args[1]['command']['command'], expected_retry)
            self.assertEqual(self.client.session['pending_computer_resets'][str(other_member.pk)]['command'], first_cmd)
            host.side_effect = lambda _sock, op, **kw: {'status': 'completed', 'mode': 'reset', 'command': op['command']['command']}
            res = self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'other@example.test', 'command': retry_cmd})
            self.assertIn('was reset', self.client.session['settings_notice'])
            self.assertEqual(host.call_args.args[1]['command']['command'], expected_retry)
            self.assertNotIn(str(other_member.pk), self.client.session.get('pending_computer_resets', {}))
            # The pending entry expires: a reset after the window sends a new command, not the old one.
            import time as real_time
            from workspaces.firecracker import ProviderDenied
            from .vm_recovery import PENDING_RESET_SECONDS
            host.side_effect = TimeoutError('lost reply')
            self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'other@example.test', 'command': first_cmd})
            self.assertEqual(host.call_args.args[1]['command']['command'], expected_retry)
            host.side_effect = lambda _sock, op, **kw: {'status': 'completed', 'mode': 'reset', 'command': op['command']['command']}
            later = real_time.time() + PENDING_RESET_SECONDS + 1
            with patch('tenancy.vm_recovery.time.time', return_value=later):
                self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'other@example.test', 'command': retry_cmd})
            self.assertEqual(host.call_args.args[1]['command']['command'],
                             str(uuid5(UUID(retry_cmd), f'people-reset/{other_member.organization_id}/{other_member.pk}/{self.foreign_workspace.pk}')))
            # A final host denial clears the entry, so the next reset sends a new command.
            def _final_denial(_sock, op, **kw):
                denied = ProviderDenied('Host service denied the operation.')
                denied.rpc_phase = 'response'
                raise denied
            host.side_effect = _final_denial
            emitted.clear()
            self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'other@example.test', 'command': first_cmd})
            self.assertIn('could not be reset now', self.client.session['settings_notice'])
            self.assertEqual(emitted, [('reserved', True), ('refused', False)])
            self.assertNotIn(str(other_member.pk), self.client.session.get('pending_computer_resets', {}))
            host.side_effect = lambda _sock, op, **kw: {'status': 'completed', 'mode': 'reset', 'command': op['command']['command']}
            self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'other@example.test', 'command': retry_cmd})
            self.assertNotEqual(host.call_args.args[1]['command']['command'], expected_retry)
            # Suspended target can still be reset by a People admin.
            other_member.status = Membership.Status.SUSPENDED
            other_member.save(update_fields=['status'])
            res = self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'other@example.test'})
            self.assertEqual(res.status_code, 302)
            self.assertIn('was reset', self.client.session['settings_notice'])
            other_member.status = Membership.Status.ACTIVE
            other_member.save(update_fields=['status'])
            # Wrong confirmation, invalid command, hold, and self-reset refuse without calling host.
            host.reset_mock()
            res = self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'wrong@example.test'})
            self.assertEqual(res.status_code, 302)
            self.assertIn('confirm the reset', self.client.session['settings_notice'])
            res = self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'other@example.test', 'command': 'not-a-uuid'})
            self.assertIn('Invalid reset', self.client.session['settings_notice'])
            with patch('tenancy.member_deletion.hold_reason', return_value='A hold covers this member.'):
                res = self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'other@example.test'})
                self.assertIn('hold covers', self.client.session['settings_notice'])
            res = self.client.post(reset_url, {'membership': str(self.member.pk), 'confirm': 'owner@example.test'})
            self.assertEqual(res.status_code, 302)
            host.assert_not_called()
            # A busy reply and a final host refusal with a closed diagnostic code record a refused outcome.
            emitted.clear()
            host.side_effect = lambda _sock, op, **kw: {'status': 'busy', 'mode': 'reset', 'command': op['command']['command']}
            res = self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'other@example.test'})
            self.assertEqual(res.status_code, 302)
            self.assertIn('busy', self.client.session['settings_notice'])
            self.assertEqual(emitted, [('reserved', True), ('refused', False)])
            # A real refusal over service_rpc carries its closed diagnostic code; a code that is not a reset refusal
            # (here a member's own computer code) gives the reset's own text.
            import tempfile, threading
            from pathlib import Path
            from workspaces.denials import diagnostic
            from workspaces.service_rpc import rpc as real_rpc, serve as serve_rpc
            emitted.clear()
            class _RefusingCore:
                def handle(self, _req, _uid):
                    denied = ProviderDenied('Refused.')
                    denied.diagnostic = diagnostic('computer-recovery-required')
                    raise denied
            with tempfile.TemporaryDirectory() as tmpdir:
                sock_path = Path(tmpdir) / 'authority.sock'
                server = serve_rpc(sock_path, _RefusingCore())
                thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
                thread.start()
                try:
                    host.side_effect = lambda _sock, op, **kw: real_rpc(sock_path, op, wait=5)
                    res = self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'other@example.test'})
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)
            self.assertIn('could not be reset now', self.client.session['settings_notice'])
            self.assertEqual(emitted, [('reserved', True), ('refused', False)])
            # A non-owner Security admin cannot reset a Company owner's computer.
            MembershipRole.objects.create(membership=other_member, role=Membership.Role.SECURITY_ADMIN)
            sec = Client()
            sec.force_login(self.other)
            host.reset_mock()
            res = sec.post(reset_url, {'membership': str(self.member.pk), 'confirm': 'owner@example.test'})
            self.assertEqual(res.status_code, 302)
            self.assertIn('owner', sec.session['settings_notice'].lower())
            host.assert_not_called()
            MembershipRole.objects.filter(membership=other_member, role=Membership.Role.SECURITY_ADMIN).delete()
        # Audit reservation failure refuses before calling host.
        host.reset_mock()
        with patch('tenancy.vm_recovery.audit_sink.emit', side_effect=audit_sink.AuditUnavailable):
            res = self.client.post(reset_url, {'membership': str(other_member.pk), 'confirm': 'other@example.test'})
            self.assertEqual(res.status_code, 503)
        host.assert_not_called()
        # Cross-tenant target and non-People actor get 404.
        other_co = Organization.objects.create(name='Other Co', slug='other-co')
        outsider_user = User.objects.create_user(username='outsider', email='out@example.test', password='synthetic-password')
        outsider = Membership.objects.create(user=outsider_user, organization=other_co)
        self.assertEqual(self.client.post(reset_url, {'membership': str(outsider.pk), 'confirm': 'out@example.test'}).status_code, 404)
        plain = Client()
        plain.force_login(self.other)
        self.assertEqual(plain.post(reset_url, {'membership': str(self.member.pk), 'confirm': 'owner@example.test'}).status_code, 404)
        host.assert_not_called()

    @patch('tenancy.vm_recovery.rpc')
    def test_foreign_target_missing_confirmation_and_suspended_member_do_not_call_host(self, host):
        command = self.command(workspace=str(self.foreign_workspace.pk))
        self.assertEqual(self.client.post(self.url, command, content_type='application/json').status_code, 400)
        command = self.command(confirmation='')
        self.assertEqual(self.client.post(self.url, command, content_type='application/json').status_code, 400)
        self.member.status = Membership.Status.SUSPENDED
        self.member.save(update_fields=['status'])
        self.assertEqual(self.client.post(self.url, self.command(), content_type='application/json').status_code, 404)
        host.assert_not_called()

    @patch('tenancy.vm_recovery.rpc', side_effect=ProviderDenied('Audit capacity unavailable.'))
    def test_host_uncertainty_is_not_reported_as_success(self, host):
        response = self.client.post(self.url, self.command(), content_type='application/json')
        self.assertEqual(response.status_code, 503)
        self.assertIn('not confirmed', response.json()['error'])


    @patch('tenancy.vm_recovery.rpc')
    def test_restart_uses_same_owner_binding_and_requires_confirmation(self, host):
        command = self.command('restart')
        host.return_value = {'status': 'completed', 'mode': 'restart', 'command': command['command']}
        self.assertEqual(self.client.post(self.url, command, content_type='application/json').status_code, 200)
        self.assertEqual(host.call_args.args[1]['owner']['workspace'], str(self.workspace.pk))
        host.reset_mock()
        for bad in ({**command, 'confirmation': ''}, {**command, 'tenant': str(uuid4())}):
            self.assertEqual(self.client.post(self.url, bad, content_type='application/json').status_code, 400)
        host.assert_not_called()
