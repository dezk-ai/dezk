"""Read-only demo status never acquires chat, desktop or lifecycle authority."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import socket
import signal
import ssl
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from scripts.demo_status import ACCESS_LIMIT, MAX_PRINCIPALS, status, https_probe


class DemoStatusTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.access = {'origin': 'https://127.0.0.1:8443', 'username': 'secret-user',
            'password': 'secret-password', 'expires_at': 2000, 'synthetic_only': True,
            'model_attempt_limit': 10, 'desktop_verified': True, 'chat_verified': True,
            'qualification_performed': True,
            'principals': {'secret-user': {
                key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}}}
        self.write_access()
        (self.root/'ca.pem').write_text('synthetic public certificate')
        (self.root/'ca.pem').chmod(0o644)
        self.probe = Mock(return_value={'state': 'responsive', 'status_code': 302, 'seconds': .1})

    def write_access(self):
        path = self.root/'interactive.json'
        path.write_text(json.dumps(self.access))
        path.chmod(0o600)

    def test_present_expired_and_unqualified_reachability_are_distinct_without_secrets(self):
        before = {path.name: path.read_bytes() for path in self.root.iterdir()}
        result = status(self.root, wall=lambda: 1000, probe=self.probe)
        self.assertEqual(result['access_file'], {'state': 'present', 'expires_at': 2000, 'expired': False})
        self.assertEqual(result['https']['status_code'], 302)
        self.assertEqual(result['qualification'], {'chat': 'not-checked', 'desktop': 'not-checked'})
        self.assertNotIn('secret', json.dumps(result))
        self.probe.assert_called_once_with('127.0.0.1', 8443, b'synthetic public certificate')
        self.assertTrue(status(self.root, wall=lambda: 2000, probe=self.probe)['access_file']['expired'])
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.root.iterdir()})

    def test_live_optional_fields_are_accepted_without_exporting_them(self):
        # docs/editions.md: a further field is a launch service's (its part ``access_checks``), with that service's check;
        # an edition without the part refuses an access file that holds it. The suite of an extension checks its own.
        from testing.launcher_test_support import launch_parts
        checks = {'extension_flag': lambda value: type(value) is bool}
        with launch_parts(access_checks=lambda: checks):
            for selected in (False, True):
                self.access.update(web_load_users=['private-reader'], extension_flag=selected)
                self.write_access()
                result = status(self.root, wall=lambda: 1000, probe=self.probe)
                self.assertEqual(result['access_file']['state'], 'present')
                self.assertNotIn('private-reader', json.dumps(result))
            for changes in ({'extension_flag': 1}, {'web_load_users': 'reader'},
                            {'web_load_users': ['x'] * 1001}, {'web_load_users': [1]}):
                self.access.update(web_load_users=[], extension_flag=True)
                self.access.update(changes)
                self.write_access()
                self.assertEqual(status(self.root, probe=self.probe)['access_file']['state'], 'invalid')
        self.access.update(web_load_users=[], extension_flag=True)
        self.write_access()
        with launch_parts(access_checks=None):
            self.assertEqual(status(self.root, probe=self.probe)['access_file']['state'], 'invalid')

    def test_missing_private_invalid_or_foreign_origin_never_probes(self):
        for origin in ('https://example.com:443', 'http://127.0.0.1:80', 'https://127.0.0.1:0',
                       'https://user:password@127.0.0.1:443', 'https://127.0.0.1:443/?token=secret'):
            self.access['origin'] = origin
            self.write_access()
            self.assertEqual(status(self.root, probe=self.probe)['access_file']['state'], 'invalid')
        path = self.root/'interactive.json'
        path.write_text('{"password":"secret","password":"duplicate"}')
        self.assertEqual(status(self.root, probe=self.probe)['access_file']['state'], 'invalid')
        path.write_bytes(b'x'*(ACCESS_LIMIT + 1))
        self.assertEqual(status(self.root, probe=self.probe)['access_file']['state'], 'invalid')
        path.unlink()
        self.assertEqual(status(self.root, probe=self.probe)['access_file']['state'], 'missing')
        path.symlink_to(self.root/'ca.pem')
        self.assertEqual(status(self.root, probe=self.probe)['https']['state'], 'not-checked')
        self.probe.assert_not_called()

    def test_principal_manifest_is_closed_and_owner_shaped(self):
        for principals in ({}, {'other': self.access['principals']['secret-user']},
                {'secret-user': {'tenant': str(uuid4())}},
                {'secret-user': {key: 'not-a-uuid' for key in ('tenant', 'subject', 'workspace')}}):
            self.access['principals'] = principals
            self.write_access()
            self.assertEqual(status(self.root, probe=self.probe)['access_file']['state'], 'invalid')
        self.probe.assert_not_called()


    def test_unsafe_access_and_ca_modes_are_rejected(self):
        (self.root/'interactive.json').chmod(0o644)
        self.assertEqual(status(self.root, probe=self.probe)['access_file']['state'], 'invalid')
        (self.root/'interactive.json').chmod(0o600)
        (self.root/'ca.pem').chmod(0o666)
        self.assertEqual(status(self.root, probe=self.probe)['https']['state'], 'trust-unavailable')
        self.probe.assert_not_called()

    def test_cli_dispatch_does_not_start_or_qualify_or_change_signals(self):
        import chat_demo
        output = StringIO()
        with patch.object(chat_demo, 'run') as run, patch.object(signal, 'signal') as signals, redirect_stdout(output):
            chat_demo.main(['status', '--root', str(self.root/'missing')])
        run.assert_not_called()
        signals.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())['qualification']['chat'], 'not-checked')

    def test_https_uses_verified_tls_and_only_bounded_unauthenticated_head(self):
        tls = Mock()
        tls.__enter__ = Mock(return_value=tls)
        tls.__exit__ = Mock(return_value=False)
        tls.recv.return_value = b'HTTP/1.1 302 Found\r\nSecret: hidden\r\n'
        connection = Mock()
        connection.__enter__ = Mock(return_value=connection)
        connection.__exit__ = Mock(return_value=False)
        context = Mock()
        context.wrap_socket.return_value = tls
        with patch('scripts.demo_status.ssl.create_default_context', return_value=context) as trusted, \
                patch('scripts.demo_status.socket.create_connection', return_value=connection):
            result = https_probe('127.0.0.1', 8443, b'CERT')
        self.assertEqual(result['state'], 'responsive')
        self.assertEqual(result['status_code'], 302)
        trusted.assert_called_once_with(cadata='CERT')
        self.assertEqual(tls.sendall.call_args.args[0],
            b'HEAD / HTTP/1.1\r\nHost: 127.0.0.1:8443\r\nConnection: close\r\n\r\n')
        self.assertNotIn('hidden', json.dumps(result))

    def test_tls_timeout_and_connect_denial_are_closed_results(self):
        for error, expected in ((ssl.SSLError('private tls details'), 'tls-error'),
                                (TimeoutError('private timeout'), 'timeout'),
                                (ConnectionRefusedError('private socket'), 'unreachable')):
            with patch('scripts.demo_status.ssl.create_default_context', return_value=Mock()), \
                    patch('scripts.demo_status.socket.create_connection', side_effect=error):
                result = https_probe('127.0.0.1', 8443, b'CERT')
            self.assertEqual(result['state'], expected)
            self.assertNotIn('private', json.dumps(result))

    def test_slow_status_line_cannot_extend_total_probe_deadline(self):
        tls = Mock()
        tls.__enter__, tls.__exit__ = Mock(return_value=tls), Mock(return_value=False)
        tls.recv.return_value = b'H'
        connection = Mock()
        connection.__enter__, connection.__exit__ = Mock(return_value=connection), Mock(return_value=False)
        context = Mock()
        context.wrap_socket.return_value = tls
        clock = [0.0]
        def monotonic():
            clock[0] += .25
            return clock[0]
        with patch('scripts.demo_status.ssl.create_default_context', return_value=context), \
                patch('scripts.demo_status.socket.create_connection', return_value=connection):
            result = https_probe('127.0.0.1', 8443, b'CERT', monotonic=monotonic)
        self.assertEqual(result['state'], 'timeout')
        self.assertLess(tls.recv.call_count, 8)
        self.assertTrue(all(0 < call.args[0] <= 2 for call in tls.settimeout.call_args_list))

    def test_oversized_status_line_stops_after_512_bytes(self):
        tls = Mock()
        tls.__enter__, tls.__exit__ = Mock(return_value=tls), Mock(return_value=False)
        tls.recv.return_value = b'x'*128
        connection = Mock()
        connection.__enter__, connection.__exit__ = Mock(return_value=connection), Mock(return_value=False)
        context = Mock()
        context.wrap_socket.return_value = tls
        with patch('scripts.demo_status.ssl.create_default_context', return_value=context), \
                patch('scripts.demo_status.socket.create_connection', return_value=connection):
            result = https_probe('127.0.0.1', 8443, b'CERT')
        self.assertEqual(result['state'], 'invalid-response')
        self.assertEqual(tls.recv.call_count, 4)

    def test_symlink_root_and_foreign_owned_access_fail_before_connection(self):
        import os
        from types import SimpleNamespace
        link = self.root/'linked-root'
        link.symlink_to(self.root, target_is_directory=True)
        self.assertEqual(status(link, probe=self.probe)['access_file']['state'], 'invalid')
        with patch('scripts.demo_status.os.fstat', return_value=SimpleNamespace(
                st_mode=0o100600, st_uid=max(os.geteuid(), 0)+12345, st_nlink=1, st_size=100)):
            self.assertEqual(status(self.root, probe=self.probe)['access_file']['state'], 'invalid')
        self.probe.assert_not_called()
