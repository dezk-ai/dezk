"""The actual registry-domain launch preserves the endpoint registry's web presence ingress."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

with patch.object(sys, 'path', [str(Path(__file__).resolve().parent), *sys.path]):
    import connector_demo_fixture as fixture
from scripts.demo_service_identities import ServiceIdentities


class RegistryEnvironmentTests(SimpleTestCase):
    def test_the_registry_domain_names_the_edge_publication_socket_and_stops_with_an_instance(self):
        roles = ServiceIdentities(web=510001, publisher=510000, registry=510002, connector=510003)
        for selected in (False, True):
            with self.subTest(postgresql=selected), TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
                root = Path(temporary)
                experiment = SimpleNamespace(root=root, state=root, custody_uid=os.getgid(), processes={},
                    args=SimpleNamespace(web_search=False, public_origin='https://example.test'),
                    audit_config={'capacity': 10})
                model = SimpleNamespace(account=SimpleNamespace(pw_uid=os.getuid()), python=sys.executable,
                    runtime=root, targets={'content': {'uid': 510010}})
                # With the domain table, the registry domain also serves the alert notifier.
                alert = ({'socket': str(root / 'run/alerts/alerts.sock')}, 41, {'ALERT_NOTIFIER_UID': str(roles.registry)})
                chain = fixture.ConnectorChain(experiment, model=model, admission_path=root / 'admission',
                    database=root / 'source.db', publisher_uid=roles.publisher, service_identities=roles,
                    **({'alerts_uid': roles.registry, 'alert_prepare': lambda connectors, *, _alert=alert: _alert} if selected else {}))
                source = ({'database_profile_fd': 37}, (37,)) if selected else ({}, ())
                if selected:  # A log kept from an earlier start is narrowed too.
                    (root / 'registry-domain.log').write_bytes(b'earlier\n'); (root / 'registry-domain.log').chmod(0o644)
                authority = {**source[0], 'sockets': {'lookup': chain.sockets['lookup']}, 'group': os.getgid()}
                with patch.object(fixture, 'private_file', side_effect=lambda path, data: path.write_bytes(data)), \
                        patch.object(fixture, 'wait_for'), patch.object(fixture, 'registry_client') as client, \
                        patch.object(fixture.subprocess, 'Popen') as popen:
                    chain.start_registry_domain(authority, source[1])
                # ADR 0068 amendment 2026-11-01: one registry-uid process
                # serves the authority and the endpoint registry; both entries name it.
                popen.assert_called_once()
                command = popen.call_args.args[0]
                launch = popen.call_args.kwargs
                self.assertEqual(command[1], 'scripts/registry_domain.py')
                # A service log is 0600, so another service identity cannot read it.
                self.assertEqual((root / 'registry-domain.log').stat().st_mode & 0o777, 0o600)
                self.assertEqual(command[command.index('--uid') + 1], str(roles.registry))
                self.assertEqual(launch['env']['DESKTOP_AUTHORITY_SOCKET'], str(root / 'run/desktop-authority.sock'))
                self.assertEqual(launch['pass_fds'], (37, 41) if selected else ())
                self.assertEqual(experiment.processes.get('alert-notifier'), popen.return_value if selected else None)
                self.assertEqual(chain.alert_environment, alert[2] if selected else None)
                self.assertIs(experiment.processes['connector-authority'], popen.return_value)
                self.assertIs(experiment.processes['connector-endpoint-registry'], popen.return_value)
                domain = json.loads((root / 'registry-domain.json').read_text())
                self.assertEqual(domain['connector-authority'], authority)
                self.assertEqual(domain.get('alert-notifier'), alert[0] if selected else None)
                config = domain['connector-endpoint-registry']
                self.assertEqual(set(config['caller_uids']), {os.getuid(), roles.web, roles.connector, 510010})
                self.assertEqual(config.get('database_profile_fd'), 37 if selected else None)
                self.assertFalse({'database', 'database_group'} & set(config))
                client.assert_called_once_with(chain.sockets['endpoint-registry'], roles.registry)
        # The domain process: one Django setup; a serving thread that ends stops every instance.
        from scripts import registry_domain
        from workspaces.firecracker import ProviderDenied
        instance = {'database_profile_fd': 37, 'group': os.getgid(), 'socket': '/run/registry.sock'}
        for refused in ({'connector-authority': dict(instance, database_profile_fd=38), 'connector-endpoint-registry': instance},
                        {'connector-authority': instance, 'connector-endpoint-registry': instance, 'web-workers': {}}):
            with self.assertRaises(ProviderDenied):
                registry_domain.run(refused, roles.registry, os.getgid())
        servers, stop_cleanup = [Mock(), Mock()], Mock()
        ended = Mock(is_alive=Mock(return_value=False)); ended.name = 'connector-authority:lookup.sock'
        serving = Mock(is_alive=Mock(return_value=True))
        with patch('scripts.demo_service_identities.drop_to_registry') as drop, \
                patch('workspaces.service_domain.prefix_instance_lines'), \
                patch('control_plane.database_profile.configure_service_database') as database, \
                patch('django.setup') as setup, \
                patch('scripts.connector_authority.start', return_value=(servers[:1], [ended], stop_cleanup)), \
                patch('scripts.connector_endpoint_registry.core') as core, \
                patch('workspaces.service_rpc.serve', return_value=servers[1]), \
                patch.object(registry_domain.threading, 'Thread', return_value=serving), \
                patch.dict(os.environ, {}, clear=True), self.assertRaises(SystemExit) as stopped:
            registry_domain.run({'connector-authority': instance,
                                 'connector-endpoint-registry': instance,
                                 'alert-notifier': {'socket': '/run/alerts/alerts.sock'}}, roles.registry, os.getgid())
        self.assertEqual(stopped.exception.code, 1)
        drop.assert_called_once_with(instance, roles.registry, os.getgid())
        database.assert_called_once_with(instance, 'connector-registry')
        setup.assert_called_once_with()
        core.assert_called_once_with(instance)
        # The endpoint registry and the alert notifier each start one watched thread.
        self.assertEqual(serving.start.call_count, 2)
        stop_cleanup.assert_called_once_with()
        for server in servers:
            server.shutdown.assert_called_once_with()
