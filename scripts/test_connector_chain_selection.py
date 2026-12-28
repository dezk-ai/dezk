"""The shared connector configuration of the open connector chain."""
from contextlib import redirect_stderr as quiet
from io import StringIO
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from testing.edition_test_support import as_open_edition
from workspaces.firecracker import ProviderDenied

with patch.object(sys, 'path', [str(Path(__file__).resolve().parent), *sys.path]):
    from connector_demo_fixture import ConnectorChain, chain_class

# The connector settings of the web process that the open chain gives: only its call-log readers.
CALL_LOG_SETTINGS = {'CONNECTOR_CALL_LOG_SOCKETS', 'CONNECTOR_CALL_LOG_UIDS'}


def chain_of(root, *, search=True, service_identities=None):
    """A connector chain of the class that this process's launch services give (``chain_class``)."""
    # An open chain's page gets its sign-in factor custody uid, which a launcher always has.
    experiment = SimpleNamespace(root=root, state=root, custody_uid=os.getuid(), args=SimpleNamespace(
        web_search=search), audit_config={'capacity': 10}, own=lambda path, uid: None)
    return chain_class()(experiment, model=SimpleNamespace(account=SimpleNamespace(pw_uid=os.getuid())),
                         admission_path=root / 'admission', database=root / 'db',
                         publisher_uid=os.getuid() if service_identities is None else service_identities.publisher,
                         service_identities=service_identities, alerts_uid=os.getuid())


class ConnectorSelectionTests(TestCase):
    def chain(self, root, **options):
        # docs/editions.md: the chain class of the open edition in both editions: the open chain, as no launch service
        # gives a subclass. The suite of an extension checks the chain that its launch service gives.
        with as_open_edition():
            return chain_of(root, **options)

    def test_separated_service_configuration_keeps_export_and_registry_peers_distinct(self):
        from scripts.demo_service_identities import ServiceIdentities
        roles = ServiceIdentities(web=510001, publisher=510000, registry=510002, connector=510003)
        with TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            root = Path(directory)
            chain = self.chain(root, service_identities=roles)
            providers = chain.service_configurations(root, None)
            for config in providers.values():
                self.assertEqual(config['call_log_export_uid'], roles.web)
                self.assertEqual(config['endpoints']['registry_uid'], roles.registry)
            self.assertEqual(chain.django_environment()['CONNECTOR_CALL_LOG_UIDS'],
                             'mcp=510003,web-search=510003')
            self.assertTrue(all(row['uid'] == roles.connector for row in chain.alert_sources()))

    def test_open_chain_keeps_mcp_search_and_open_stores(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            root = Path(directory)
            chain = self.chain(root)
            configs = chain.service_configurations(root, None)
            self.assertEqual(set(configs), {'mcp', 'web-search'})
            # The open edition's route proxy serves beside the MCP provider.
            self.assertIn('proxy', configs['mcp'])
            for config in configs.values():
                self.assertEqual(config['allowed_uid'], os.getuid())
                self.assertIn('authority', config)
                self.assertIn('audit', config)
                self.assertIn('custody', config)
            environment = chain.django_environment()
            # An open chain keeps a member's pasted MCP key in its open store, and offers no grant flow: its
            # page gets no provider service or delegated-token custody setting.
            self.assertEqual({key for key in environment if key.startswith('CONNECTOR_')}, CALL_LOG_SETTINGS)
            self.assertEqual(environment['MCP_TOKEN_CUSTODY_SOCKET'], chain.sockets['custody'])
            self.assertIn('mcp=', environment['CONNECTOR_CALL_LOG_SOCKETS'])
            self.assertIn('web-search=', environment['CONNECTOR_CALL_LOG_SOCKETS'])
            self.assertNotIn('google=', environment['CONNECTOR_CALL_LOG_SOCKETS'])
            self.assertEqual([(source['provider'], source['sources']) for source in chain.alert_sources()],
                             [('mcp', ['reconnects', 'write-approvals'])])
            self.assertNotIn('searxng', configs['web-search'])
            self.assertEqual(environment['WEB_SEARCH_SEARXNG_ORIGIN'], '')
            # docs/editions.md: the chain takes the launcher's host objects as opaque inputs; only an extension reads
            # them, so the open chain names no such input.
            import inspect
            self.assertFalse([name for name in inspect.signature(ConnectorChain).parameters if 'vpn' in name])
            self.assertEqual(chain.host_inputs, {})
        # The install's checked SearXNG entry reaches the service; Django gets only the origin.
        instance = {'DEZK_INSTALL_SEARXNG_ORIGIN': 'https://search.internal',
                    'DEZK_INSTALL_SEARXNG_ADDRESSES': '10.0.0.6 10.0.0.5'}
        with TemporaryDirectory() as directory, patch.dict(os.environ, instance, clear=True):
            root = Path(directory)
            configs = self.chain(root).service_configurations(root, None)
            self.assertEqual(configs['web-search']['searxng'],
                             {'origin': 'https://search.internal', 'pinned': ['10.0.0.5', '10.0.0.6']})
            self.assertEqual(self.chain(root).django_environment()['WEB_SEARCH_SEARXNG_ORIGIN'],
                             'https://search.internal')
        with TemporaryDirectory() as directory, patch.dict(os.environ, {**instance,
                'DEZK_INSTALL_SEARXNG_ADDRESSES': 'search.internal'}, clear=True), quiet(StringIO()):
            root = Path(directory)
            configs = self.chain(root).service_configurations(root, None)
            self.assertNotIn('searxng', configs['web-search'])

    def test_open_chain_starts_no_provider_service_or_grant_store(self):
        node = {'socket': 'node'}, {'socket': 'dispatch'}
        # docs/editions.md decision 2b: an open launch with Google OAuth, Microsoft 365 and MCP sign-in settings
        # starts no Google or Microsoft connector, no MCP sign-in and no delegated-token or MCP client secret store.
        settings = {'GOOGLE_OAUTH_CLIENT_ID': 'synthetic-client', 'GOOGLE_OAUTH_CLIENT_SECRET': 'synthetic-secret',
                    'MICROSOFT_OIDC_CLIENT_ID': 'c', 'MICROSOFT_OIDC_CLIENT_SECRET': 's'}
        with TemporaryDirectory() as directory, patch.dict(os.environ, settings, clear=True):
            root = Path(directory)
            (root / 'pins').mkdir()
            (root / 'run').mkdir()
            (root / 'pins/mcp-client-secret-key-custody-database.json').touch()
            chain = self.chain(root)
            chain.model.node_sessions, chain.model.node_dispatch = node
            self.assertIs(type(chain), ConnectorChain)  # The open chain: no provider service.
            # The open chain has no custody part and no client secret part.
            self.assertFalse({'custody', 'secret_launch', 'client_secret_socket', 'tool_client_service'}
                             & set(dir(chain)))
            configs = chain.service_configurations(root, None)
            self.assertEqual(set(configs), {'mcp', 'web-search'})
            self.assertNotIn('client_secrets', configs['mcp'])
            # The route proxy (ADR 0230) serves beside the MCP provider, with no Google section.
            from workspaces.connector_proxy_service import proxy_configuration
            self.assertEqual(proxy_configuration(configs['mcp']),
                             {'socket': chain.sockets['proxy'], 'gateway_uid': 0, 'workers': 4})
            # Its MCP writes bind the node authority of the run's dispatch.
            self.assertEqual((configs['mcp']['approvals']['node'], configs['mcp']['approvals']['dispatch']), node)
            experiment = chain.experiment
            experiment.custody_uid = experiment.audit_uid = os.getuid()
            environment = chain.django_environment()
            self.assertEqual({key for key in environment if key.startswith('CONNECTOR_')}, CALL_LOG_SETTINGS)
            self.assertEqual(environment['MCP_TOKEN_CUSTODY_SOCKET'], chain.sockets['custody'])
            self.assertNotIn('MCP_CLIENT_CUSTODY_SOCKET', environment)
            self.assertNotIn('google=', environment['CONNECTOR_CALL_LOG_SOCKETS'])
            # The sign-in authenticator seeds are in the open `site-login` store; there are no site logins.
            self.assertFalse({'SITE_LOGIN_CUSTODY_SOCKET', 'VAULT_CUSTODY_SOCKET'} & set(environment))
            self.assertEqual(environment['SIGN_IN_FACTOR_CUSTODY_SOCKET'], chain.sockets['site-login-custody'])
            experiment.processes, experiment.servers = {}, []
            chain.start_registry_domain = Mock()
            reached = RuntimeError('Reached the provider services')
            module = sys.modules[ConnectorChain.__module__]
            from contextlib import ExitStack
            with ExitStack() as patches:
                patches.enter_context(patch.object(sys, 'path', [str(Path(__file__).resolve().parent), *sys.path]))
                for name in ('serve', 'wait_for', 'AdmissionQuery', 'AdmissionDispatches'):
                    patches.enter_context(patch.object(module, name))
                patches.enter_context(patch.object(module.os, 'chown'))
                patches.enter_context(patch.object(module.threading, 'Thread'))
                patches.enter_context(patch('control_plane.database_profile.service_database_selection', return_value=({}, ())))
                patches.enter_context(patch('workspaces.edition.serve_null_audit'))
                stores = patches.enter_context(patch.object(chain, 'start_open_secret_store'))
                patches.enter_context(patch.object(chain, 'service_configurations', side_effect=reached))
                with self.assertRaises(RuntimeError) as caught:
                    chain.start()
                self.assertIs(caught.exception, reached)
            # The open store keeps members' pasted MCP keys under the delegated-token class.
            # The sign-in authenticator seeds are in the open `site-login` store.
            self.assertEqual([call.args[0] for call in stores.call_args_list],
                             ['delegated-token', 'site-login', 'search-provider-key'])
            self.assertIs(chain.start_registry_domain.call_args.args[0]['mcp_keys_only'], True)
            self.assertEqual(stores.call_args_list[1].kwargs, {'registrar': True, 'resolver_uid': 0})
            self.assertEqual(chain.start_registry_domain.call_args.args[0]['sockets']['sign-in-custody'],
                             chain.sockets['site-login-custody-authority'])
            # docs/editions.md: the open edition has no member VPN, so an open chain refuses an operator VPN policy file (an
            # environment marker of a launch service that the open edition does not offer).
            with patch.dict(os.environ, {'CONNECTOR_MEMBER_VPN_REVIEW_FILE': '/synthetic/review'}), as_open_edition(), \
                    self.assertRaisesRegex(ProviderDenied, 'not offered in this edition'):
                chain.start()
            from workspaces.secret_store import secret_store_config
            with self.assertRaises(ProviderDenied):
                secret_store_config('mcp-client-secret', root=root / 's', socket=root / 's.sock',
                                    authority=root / 'a.sock', resolver_uid=os.getuid())

    def test_mcp_only_configuration_and_native_routes(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            root = Path(directory)
            chain = self.chain(root, search=False)
            self.assertEqual(set(chain.service_configurations(root, None)), {'mcp'})
            # ADR 0230: only an offered direct-host registration the member holds a
            # grant for, or that needs none, goes to the guest's own MCP client through the proxy.
            offered = {label: {'route': route, 'credential_mode': mode}
                       for label, route, mode in (('docs', 'direct_host', 'none'), ('other', 'other_route', 'none'),
                                                  ('team', 'direct_host', 'team'), ('gone', 'direct_host', 'none'))}
            owner = {'tenant': 't', 'subject': 's', 'workspace': 'w'}
            with patch.object(chain, 'mcp_offered', return_value=offered), patch.object(
                    chain, 'grants', return_value={'docs': {}, 'other': {}, 'team': {}}):
                self.assertEqual(chain.native_mcp_labels({'owner': owner}), ['docs'])
                # A registration on another native route of the chain goes native too (owner 2026-10-31).
                chain.native_routes = ('direct_host', 'other_route')
                self.assertEqual(chain.native_mcp_labels({'owner': owner}), ['docs', 'other'])
