"""Closed launch checks. Root context is a double here; native cases are separate."""
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from .connector_database_delivery import ConnectorDatabaseInput
from .firecracker import ProviderDenied
from . import connector_host


from testing.connector_delivery_exec_fixture import provider_config
from testing.edition_test_support import as_open_edition
from testing.launcher_test_support import launch_parts


class FakeConnectorDatabaseDelivery:
    """Call-shape fake only; it proves no descriptor or process qualification."""
    def __init__(self, providers):
        self.providers = dict(providers)
        self.calls = []
        self.active = False

    @contextmanager
    def turn(self, providers, *, service_uid):
        if self.active or set(providers) != set(self.providers):
            raise ProviderDenied('Exact current connector provider map required.')
        self.calls.append((tuple(sorted(providers)), service_uid))
        self.active = True
        try:
            yield dict(self.providers)
        finally:
            self.active = False


class ConnectorDeliveryTests(TestCase):
    def setUp(self):
        temporary=TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)
        self.state=self.root/'state';self.state.mkdir(mode=0o700)
        self.profile=self.root/'profile';self.profile.write_text('synthetic-profile');self.profile.chmod(0o600)
        # The open connector service is MCP; the suite of an extension gives the input of its own services.
        self.provider='mcp'
        self.binding=dict(database='mcp_db',user='mcp_role',host='127.0.0.1',port=5432,
            database_identity='mcp-identity',store='mcp-store',epoch=1,
            budget_directory='/private/mcp-budget',budget_identity=[[1,2],[3,4],[5,6]])
        self.input=self.delivery_input(self.provider)
        from scripts import connector_database_launcher
        self.launcher=connector_database_launcher

    def delivery_input(self,provider):
        """The trusted input of one ``provider`` with the fixture profile and binding."""
        return ConnectorDatabaseInput(str(self.state),{provider:dict(profile=str(self.profile),
            profile_sha256='a'*64,binding=self.binding)})

    def root_context(self):
        return patch.object(self.launcher,'os',SimpleNamespace(geteuid=lambda:0))

    def test_absence_is_compatible_only_when_current_is_not_required(self):
        self.assertIsNone(self.launcher.configured_connector_delivery(None,owner=self.state))
        with self.assertRaises(ProviderDenied):
            self.launcher.configured_connector_delivery(None,owner=self.state,require_current=True)
        for required in (None,1,'current'):
            with self.assertRaises(ProviderDenied):
                self.launcher.configured_connector_delivery(None,owner=self.state,require_current=required)

    def test_exact_enabled_map_and_parent_lifetime_cover_spawn_failure(self):
        delivery,calls,active,checked,capability=self.spawn_case()
        provider=self.provider
        with self.root_context(),patch.object(self.launcher,'checked_spawn_profile',checked):
            with self.assertRaisesRegex(OSError,'spawn refused'):
                with delivery.turn({provider:provider_config(self.state,provider)},service_uid=103) as selected:
                    self.assertEqual(selected,{provider:capability})
                    self.assertEqual(active,[capability])
                    raise OSError('spawn refused')
        self.assertEqual(active,[])
        self.assertEqual(calls,[(str(self.profile),'a'*64,self.binding)])
        # A map other than the enabled one, or a provider state outside the owner, refuses before a spawn. The suite
        # of an extension checks the spawn of its own services.
        with self.root_context(),patch.object(self.launcher,'checked_spawn_profile',
                                              side_effect=AssertionError('Opened wrong map')):
            with self.assertRaises(ProviderDenied):
                with delivery.turn({'web-search':provider_config(self.state,'web-search')},service_uid=103):pass
            with self.assertRaises(ProviderDenied):
                with delivery.turn({provider:provider_config(self.root,provider)},service_uid=103):pass
            # docs/editions.md: an open tree delivers no other connector service, by the tree, not the environment.
            with as_open_edition(),patch('workspaces.edition.declared_edition',return_value='open'):
                with self.assertRaisesRegex(ProviderDenied,'Exact current connector database delivery required'):
                    self.launcher.ConnectorProfileDelivery(self.delivery_input('google'),owner=self.state)

    def spawn_case(self):
        """``(delivery, calls, active, checked, capability)``: the delivery of the fixture input, and a spawn double
        ``checked`` that records each call and keeps its ``capability`` in ``active`` while it is open."""
        with self.root_context():delivery=self.launcher.ConnectorProfileDelivery(self.input,owner=self.state)
        calls=[];active=[];capability=object()
        @contextmanager
        def checked(path,digest,binding,builder,refusal,*,profile_check=None):
            calls.append((path,digest,deepcopy(binding)));active.append(capability)
            try:yield capability
            finally:active.remove(capability)
        return delivery,calls,active,checked,capability

    def test_actual_chain_start_keeps_provider_capabilities_through_spawn(self):
        # docs/editions.md: the open chain; the suite of an extension checks a chain with its custody.
        with as_open_edition():
            self.chain_start_checks(True,None,'mcp')

    def chain_start_checks(self,open_chain,custody,provider):
        # The process launch and other services are doubles. The actual chain
        # start method must carry the capability only into CON while it is open.
        import importlib
        from unittest.mock import Mock
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
        chain_module=importlib.import_module('connector_demo_fixture')
        chain=chain_module.ConnectorChain.__new__(chain_module.ConnectorChain)
        chain.run=self.root/'run';chain.admission_path=self.root/'admission.db';chain.database={}
        chain.connector_uid=103;chain.registry_uid=104;chain.web_uid=105
        chain.service_identities=None;chain.web_search_enabled=False
        chain.sockets={key:str(chain.run/(key+'.sock')) for key in
            ('admission','lookup','custody','custody-authority','connector-authority','audit',
             'site-login-custody','site-login-custody-authority')}
        chain.open_edition=open_chain;chain.custody=custody
        from testing.controller_admission_test_support import FixtureControllerSource
        # The admission reader needs its selected source; this test opens no admission records.
        controller=FixtureControllerSource(SimpleNamespace(controller_identity=None,controller_store=None),chain.admission_path)
        chain.experiment=SimpleNamespace(root=self.root,state=self.root,controller_source=controller,
            custody_uid=106,audit_uid=107,custody_config={},audit_config={'capacity':16},
            own=Mock(),servers=[],processes={})
        chain.model=SimpleNamespace(python=sys.executable,runtime=str(self.root))
        chain.start_registry_domain=Mock()
        capability=object();providers={provider:provider_config(self.root/'connector',provider)}
        delivery=FakeConnectorDatabaseDelivery({provider:capability})
        chain.database_delivery=delivery
        chain.service_configurations=Mock(return_value=providers)
        starts=[]
        def process(*,target,args,kwargs=None):
            child=Mock()
            def start():
                if target is chain_module.isolated_connector_services:
                    self.assertTrue(delivery.active)
                    # Note: the open chain passes no records database to its connector services.
                    self.assertEqual(set(kwargs),{'log','provider_databases'})
                    self.assertEqual(kwargs['provider_databases'],{provider:capability})
                    self.assertEqual(args,(providers,103,106))
                    starts.append('connector')
                else:
                    self.assertFalse(delivery.active)
                    self.assertNotIn('provider_databases',kwargs or {})
            child.start.side_effect=start
            return child
        with patch.object(chain_module,'os',SimpleNamespace(environ={},chown=lambda *args:None)), \
             patch.object(chain_module,'threading',SimpleNamespace(Thread=Mock())), \
             patch.object(chain_module,'multiprocessing',SimpleNamespace(get_context=lambda _:SimpleNamespace(Process=process))), \
             patch.object(chain_module,'subprocess',SimpleNamespace(Popen=Mock(),DEVNULL=-3)), \
             patch.object(chain_module,'serve',Mock()),patch.object(chain_module,'wait_for',Mock()), \
             patch.object(chain_module,'private_file',Mock()), \
             patch.object(self.launcher,'own_connector_state',Mock()), \
             patch('control_plane.database_profile.service_database_selection',return_value=({},())), \
             launch_parts(spawn_audit_peer=MagicMock(),key_service_start=Mock()),patch('host_support.wait_for',Mock()), \
             patch.object(chain,'start_open_secret_store',Mock()),patch('workspaces.edition.serve_null_audit',Mock()):
            self.assertIs(chain.start(),chain)
        self.assertEqual(starts,['connector'])
        # ... and makes no effect recovery folder or effect journal identity.
        self.assertFalse((self.root/'connector'/'effect-recovery').exists())
        self.assertFalse((self.root/'connector'/'service-identity').exists())
        self.assertFalse(delivery.active)
        self.assertEqual(delivery.calls,[((provider,),103)])

    def test_foreign_root_private_profile_and_reused_provider_domain_refuse(self):
        entry=self.input.providers[self.provider]
        cases=[ConnectorDatabaseInput('/different',self.input.providers),
            ConnectorDatabaseInput(str(self.state),{self.provider:dict(entry,profile=str(self.state/'private-profile'))}),
            ConnectorDatabaseInput(str(self.state),{self.provider:entry,'web-search':entry})]
        (self.state/'private-profile').write_text('synthetic')
        with self.root_context(),patch.object(self.launcher,'checked_spawn_profile',side_effect=AssertionError('Opened invalid input')):
            for value in cases:
                with self.subTest(value=value),self.assertRaises(ProviderDenied):
                    self.launcher.ConnectorProfileDelivery(value,owner=self.state)

    def test_provider_build_failure_closes_each_owned_bookkeeping_handle(self):
        # docs/editions.md: the open edition builds only MCP; the suite of an extension checks its own services.
        failure=OSError('service composition refused')
        self.build_failure_checks('mcp',failure,patch('workspaces.mcp_connector_service.MCPConnectorService',
                                                      side_effect=failure))

    def build_failure_checks(self,provider,failure,failing):
        """A ``failure`` of the service build under the patch ``failing`` closes each owned bookkeeping handle."""
        from unittest.mock import Mock
        config=provider_config(self.state,provider)
        ledger,log=Mock(),Mock()
        with patch.object(connector_host,'QuotaLedger',Mock(from_records=Mock(return_value=ledger))), \
             patch.object(connector_host,'ConnectorCallLog',Mock(from_records=Mock(return_value=log))), \
             patch('workspaces.connector_quota_postgresql.PostgreSQLQuotaRecords',Mock()), \
             patch('workspaces.web_search_cap_selection.require_provider_selection',Mock()), \
             patch('workspaces.connector_endpoint_registry.registry_client',return_value=Mock()), \
             patch('workspaces.connector_endpoint_registry.MCPEndpoints',return_value=Mock()), \
             failing:
            with self.assertRaises(OSError) as caught:
                connector_host.build_service(config,transport=Mock(),
                                             bookkeeping_factory=Mock())
        self.assertIs(caught.exception,failure)
        ledger.close.assert_called_once_with();log.close.assert_called_once_with()

    def test_state_handoff_never_changes_reserved_marker_ownership(self):
        nested=self.state/'nested';nested.mkdir()
        markers=[self.state/'.mcp.postgresql-required',self.state/'web-search.postgresql-required.json',nested/'.mcp.postgresql-required']
        for path in markers:path.write_text('not adopted')
        ordinary=nested/'operation';ordinary.write_text('retained')
        changed=[]
        with patch.object(self.launcher,'os',SimpleNamespace(chown=lambda path,*ids:changed.append(Path(path)))):
            self.launcher.own_connector_state(self.state,103)
        self.assertEqual(set(changed),{self.state,nested,ordinary})
        self.assertTrue(all(path.read_text()=='not adopted' for path in markers))

    def test_admission_reader_refuses_marked_missing_and_foreign_sources(self):
        from .connector_grant_authority import AdmissionDispatches
        from .controller_selection import selected_marker
        path=self.state/'admission.db'
        selected_marker(path).write_text('{}')
        # No SQLite admission reader remains; each source that is not the selected one refuses.
        with patch('sqlite3.connect',side_effect=AssertionError('Opened admission SQLite')):
            with self.assertRaises(ProviderDenied):AdmissionDispatches(path)
            with self.assertRaises(ProviderDenied):AdmissionDispatches(path,controller=SimpleNamespace(path=path))

    def test_marked_missing_capability_refuses_before_uid_drop_or_sqlite(self):
        from .web_search_cap_selection import provider_marker
        config=provider_config(self.state,self.provider)
        provider_marker(config).write_text('retained required selection')
        with patch('sqlite3.connect',side_effect=AssertionError('Opened stale SQLite')), \
             patch.object(connector_host.os,'setgroups',side_effect=AssertionError('Dropped group before refusal')), \
             patch.object(connector_host.os,'setuid',side_effect=AssertionError('Dropped uid before refusal')):
            with self.assertRaises(ProviderDenied):
                connector_host.connector_services_process({self.provider:config},103,103)
            with self.assertRaises(ProviderDenied):
                connector_host.build_service(config,transport=SimpleNamespace())
            with self.assertRaises(ProviderDenied):
                with connector_host.provider_core(config,initialize=False):pass
