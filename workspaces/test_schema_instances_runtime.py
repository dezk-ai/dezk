"""Closed runtime binding component tests with explicit generated-artifact doubles.

No fake digest is PostgreSQL qualification or written to a source artifact.
"""
from contextlib import contextmanager
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from .connector_call_postgresql import (SCHEMA_POLICY as CONNECTOR,connector_schema_policy,
    connector_member,require_connector_member)
from .schema_instance_policy import fixed_alias_policy
from .firecracker import ProviderDenied


def artifact(schema,canonical,version=2):
    # Explicit component double; actual generated artifacts and pins are operator-owned. Its rights are those of the
    # canonical contract, not of the canonical runtime policy (#1712: runtime_rights narrows them per instance).
    contract=import_module('workspaces.'+canonical.schema+'_schema_generated')
    return SimpleNamespace(SCHEMA_NAME=schema,SCHEMA_VERSION=version,COLUMNS=canonical.columns,
        TABLE_PRIVILEGES=contract.TABLE_PRIVILEGES,UPDATES=contract.UPDATES,
        CATALOG_QUERIES={key:'SELECT explicit_component_double' for key in canonical.queries},TRIGGERS=canonical.triggers)


@contextmanager
def aliases(plugin=None):
    """``plugin`` adds {schema: (policy, version)} for the instances of a dezk.schema_profiles member. The
    instances of the doubles are the fixed names; a canonical schema is the real generated module."""
    known={'connector_calls_web_search':(CONNECTOR,2)}|(plugin or {})
    def load(name,package):
        if name=='.schema_instance_fingerprints':
            return SimpleNamespace(INSTANCES=frozenset(known),FINGERPRINTS={key:'a'*64 for key in known})
        schema=name[1:-len('_schema_generated')]
        return artifact(schema,*known[schema]) if schema in known else import_module(name,package)
    with patch('workspaces.schema_instance_policy.import_module',side_effect=load):yield


class RuntimeInstanceBindingTests(TestCase):

    def test_finite_classes_services_and_provider_members_select_exact_names(self):
        # The custody audit members come from an extension (docs/editions.md): its suite checks their schema names.
        # The connector effect journal instance comes from an extension: its suite checks its schema name.
        with aliases():
            # docs/editions.md: an extension adds the call-log members of its providers (its call_members).
            for provider,target in [('mcp','connector_calls'),('web-search','connector_calls_web_search')]:
                self.assertEqual(connector_schema_policy(connector_member(provider)).schema,target)
            # #1712: each member's role keeps only its own writes; both keep SELECT.
            mcp,web=(connector_schema_policy(connector_member(provider)) for provider in ('mcp','web-search'))
            self.assertEqual((mcp.table_privileges['web_search_usage'],mcp.updates['web_search_usage'],
                              mcp.table_privileges['provider_operations'],mcp.updates['provider_operations']),
                             ({'SELECT'},set(),{'SELECT','INSERT'},{'state','decision','outcome'}))
            self.assertEqual((web.table_privileges['provider_operations'],web.updates['provider_operations'],
                              web.table_privileges['web_search_usage'],web.updates['web_search_usage']),
                             ({'SELECT'},set(),{'SELECT','INSERT','DELETE'},{'units'}))
        for value in ('unknown',None,'connector_calls_google'):
            with self.assertRaises(ProviderDenied):connector_schema_policy(value)
        # Note: the fixed instance names are the open ones and those of the topology part of an extension; the
        # open edition has only its own, so the policy refuses another name before it loads any module.
        from . import schema_instance_fingerprints as pins
        with patch('workspaces.extensions.provided',return_value=None):
            self.assertEqual(pins._instances(),set(pins.OPEN_INSTANCES))
        with patch('workspaces.schema_instance_policy.import_module',side_effect=[SimpleNamespace(
                INSTANCES=frozenset(pins.OPEN_INSTANCES),FINGERPRINTS={})]) as loaded,self.assertRaises(ProviderDenied):
            fixed_alias_policy('connector_calls_other',CONNECTOR)
        self.assertEqual(loaded.call_count,1)

    def test_missing_artifact_missing_pin_and_conflicting_metadata_never_use_canonical(self):
        with patch('workspaces.schema_instance_policy.import_module',side_effect=ModuleNotFoundError):
            with self.assertRaises(ProviderDenied):connector_schema_policy('connector-google')
        generated=artifact('connector_calls_web_search',CONNECTOR)
        def pins(fingerprints):
            return SimpleNamespace(INSTANCES=frozenset({'connector_calls_web_search'}),FINGERPRINTS=fingerprints)
        canonical=import_module('workspaces.connector_calls_schema_generated')
        for fingerprints in ({},{'connector_calls_web_search':'unmeasured'}):
            with patch('workspaces.schema_instance_policy.import_module',
                       side_effect=[pins(fingerprints),generated,canonical]):
                with self.assertRaises(ProviderDenied):connector_schema_policy('connector-web-search')
        generated.COLUMNS={}
        with patch('workspaces.schema_instance_policy.import_module',
                   side_effect=[pins({'connector_calls_web_search':'a'*64}),generated,canonical]):
            with self.assertRaises(ProviderDenied):connector_schema_policy('connector-web-search')
        with self.assertRaises(ProviderDenied):fixed_alias_policy('public',CONNECTOR)

    def test_provider_wrappers_share_exact_namespace_transaction_and_budget_backend(self):
        from .mcp_approval_postgresql import PostgreSQLMCPRecords
        from .web_search_cap_store import PostgreSQLWebSearchCapRecords
        # The write records of an extension's call log members are checked in the suite of that extension.
        self.wrapper_checks([('connector-mcp',PostgreSQLMCPRecords,'provider_operations'),
                             ('connector-web-search',PostgreSQLWebSearchCapRecords,'web_search_usage')])

    def wrapper_checks(self,wrappers,records_check=lambda records,backend:None,instances=None):
        """Each ``(member, wrapper, table)`` shares the exact namespace, transaction and budget backend of its member;
        ``records_check`` checks the records of each member, and ``instances`` adds the doubles of an extension's
        instances to :func:`aliases`."""
        from .connector_quota_postgresql import PostgreSQLQuotaRecords
        @contextmanager
        def transaction(**kwargs):yield
        with aliases(instances):
            for member,wrapper,table in wrappers:
                backend=SimpleNamespace(connector_member=member,schema_policy=connector_schema_policy(member),
                    transaction=transaction,_execute=Mock(),close=Mock())
                records=wrapper(backend);quota=PostgreSQLQuotaRecords(backend)
                self.assertIs(records._records,backend);self.assertIs(quota._records,backend)
                self.assertEqual(records.table,backend.schema_policy.schema+'.'+table)
                self.assertEqual(quota.table,backend.schema_policy.schema+'.usage')
                with records.transaction():pass
                records_check(records,backend)
                for other in ('connector-mcp','connector-google','connector-web-search'):
                    if other!=member:
                        with self.assertRaises(ProviderDenied):require_connector_member(backend,other)
                backend.schema_policy=replace(backend.schema_policy,schema='foreign_schema')
                with self.assertRaises(ProviderDenied):quota=PostgreSQLQuotaRecords(backend)

    def test_same_database_profiles_still_require_separate_member_role_secret_copy_store_and_budget(self):
        from .connector_call_database import require_distinct_connector_profiles
        with TemporaryDirectory()as directory,aliases():
            profiles=[]
            for index,member in enumerate(('connector-mcp','connector-web-search')):
                budget=Path(directory)/str(index);budget.mkdir()
                profiles.append((member,SimpleNamespace(host='127.0.0.1',port=5432,database='shared_stack',
                    user='role_'+str(index),password=str(index)*32,database_identity=str(uuid4()),
                    store=str(uuid4()),budget_directory=str(budget))))
            require_distinct_connector_profiles(profiles)
            for field in ('user','password','database_identity','store','budget_directory'):
                original=getattr(profiles[1][1],field)
                setattr(profiles[1][1],field,getattr(profiles[0][1],field))
                with self.subTest(field=field),self.assertRaises(ProviderDenied):
                    require_distinct_connector_profiles(profiles)
                setattr(profiles[1][1],field,original)
            with self.assertRaises(ProviderDenied):
                require_distinct_connector_profiles([profiles[0],('connector-mcp',profiles[1][1])])

    def test_launcher_preflight_binds_the_same_closed_member_as_provider_delivery(self):
        # docs/editions.md: the open call log members other than MCP are web search; the suite of an extension checks
        # its own members.
        self.preflight_checks(('web-search','mcp'))

    def preflight_checks(self,pair):
        """The launcher preflight of the providers ``pair`` binds the same closed member as the provider delivery."""
        from scripts import connector_database_launcher as launcher
        from .connector_database_delivery import ConnectorDatabaseInput
        from testing.connector_delivery_exec_fixture import provider_config
        with TemporaryDirectory()as directory:
            root=Path(directory);owner=root/'state';owner.mkdir()
            entries={};profiles={};calls=[]
            for index,provider in enumerate(pair):
                path=root/(provider+'.json');path.write_text('explicit component profile double')
                budget=root/(provider+'-budget');budget.mkdir()
                profiles[provider]=SimpleNamespace(host='127.0.0.1',port=5432,database='shared_stack',
                    user=provider+'_role',password=provider*32,database_identity=str(uuid4()),
                    store=str(uuid4()),budget_directory=str(budget))
                p=profiles[provider]
                entries[provider]=dict(profile=str(path),profile_sha256=str(index)*64,
                    binding=dict(host=p.host,port=p.port,database=p.database,user=p.user,
                        database_identity=p.database_identity,store=p.store,budget_directory=p.budget_directory))
            @contextmanager
            def checked(path,digest,binding,builder,refusal,*,profile_check):
                provider=Path(path).stem
                with patch.object(launcher,'ConnectorCallConnectionFactory')as factory:
                    builder(17)
                    factory.assert_called_once_with(17,expected_uid=12345,member=connector_member(provider))
                self.assertTrue(profile_check(profiles[provider]))
                calls.append(provider)
                yield provider+'-capability'
            with patch.object(launcher,'os',SimpleNamespace(geteuid=lambda:0)):
                delivery=launcher.ConnectorProfileDelivery(ConnectorDatabaseInput(str(owner),entries),owner=owner)
                with patch.object(launcher,'checked_spawn_profile',checked):
                    configs={p:provider_config(owner/p,p)for p in entries}
                    if 'web-search' in configs:configs['web-search']['custody']='/unused/search-custody'
                    with delivery.turn(configs,service_uid=12345)as result:
                        self.assertEqual(result,{p:p+'-capability'for p in entries})
            self.assertEqual(calls,sorted(pair))
