"""Test support: the hostname state PostgreSQL fixtures, shared by the hostname and egress tests."""
from contextlib import contextmanager
from hashlib import sha256
from importlib import import_module
import os
from pathlib import Path
import threading
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID, uuid4
import psycopg
from psycopg import sql
from django.conf import settings
from workspaces.firecracker import ProviderDenied
from workspaces.hostname_egress_runtime import generation_context
from workspaces.hostname_state import (enrollment_configurations as configurations, PostgreSQLHostnameRecords,
    group_parts, parent_type, selected_hostname_groups)
from testing.hostname_state_test_support import _extension_groups, _group_kinds, document, SelectedHostnameStores
from testing.edition_test_support import open_tree_audit
from testing.postgresql_test_support import FixtureConnections
from testing.service_schema_test_support import ServiceDatabaseFixture
from control_plane import dezk_env


POSTGRES=settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql' and bool(dezk_env.get('DEZK_TEST_POSTGRESQL_CA'))
# The record kinds whose store has one configuration row and no scope; a group of the plugin adds its own kind.
UNSCOPED_KINDS=('policy','bindings','supervisor')


class _SingleConnection:
    """A group connect that fails loudly when a thread opens a hostname
    transaction inside its own open transaction of the group (ADR 0198)."""
    def __init__(self,connect):self.connect,self.local=connect,threading.local()

    def __call__(self):
        held=getattr(self.local,'connection',None)
        if held is not None and not (held.closed or getattr(held, 'fixture_idle', False)):
            raise AssertionError('A hostname transaction opened inside its own open transaction.')
        self.local.connection=connection=self.connect()
        return connection


class GroupFixture(ServiceDatabaseFixture):
    def reuse_test_connections(self, case):
        connections = FixtureConnections()
        case.addCleanup(connections.close)
        case.enterContext(patch.object(self, 'service_connections', connections))

    @property
    def single_connect(self):
        if '_single_connect' not in self.__dict__:self._single_connect=_SingleConnection(self.connect)
        return self._single_connect

    def seed(self,*,store=None,epoch=1,shared=None,**configuration):
        group=self.group
        tables=[sql.Identifier(self.fixture_schema,t) for t in import_module('workspaces.'+self.fixture_schema+'_schema_generated').COLUMNS]
        self.operator.execute(sql.SQL('TRUNCATE {}').format(sql.SQL(',').join(tables)))
        self.value=document(group,database=self.database,role=self.role,password=self.password,params=self.params,store=store,epoch=epoch,shared=shared)
        self.value.update(configuration)
        fields=['singleton','database_identity','store','epoch','schema_version','runtime_role']
        values=[True,UUID(self.value['database_identity']),UUID(self.value['store']),epoch,2,self.role]
        # The further configuration of a group of the dezk.test_support plugin (its profile document's fields).
        extras={} if group=='state' else {key:self.value[key] for key in _extension_groups().document(group,None)}
        fields.extend(extras);values.extend(extras.values())
        self.operator.execute(sql.SQL('INSERT INTO {}.configuration({}) VALUES({})').format(sql.Identifier(self.fixture_schema),sql.SQL(',').join(map(sql.Identifier,fields)),sql.SQL(',').join(sql.Placeholder()*len(values))),values)
        self.binding=dict(database_identity=self.value['database_identity'],store=self.value['store'],epoch=epoch,runtime_role=self.role)
        self.scopes={}

    def records(self,path,kind,options):
        scope=sha256((str(Path(path).absolute())+'\0'+kind).encode()).hexdigest()
        if kind not in UNSCOPED_KINDS+tuple(_group_kinds().values()) and scope not in self.scopes:
            self.operator.execute("INSERT INTO hostname_state.supervisor(namespace,workspace,generation,context,digest,enrollment_digest,state,store) VALUES(%s,%s,1,%s,%s,%s,'absent',%s)",
                (scope,scope,'{}','a'*64,'b'*64,UUID(self.binding['store'])))
            networks=(options.get('synthetic_ipv4_network','198.18.0.0/15'),options.get('synthetic_ipv6_network','fd76:6167:656e:7400::/56')) if kind=='mapping' else ((options.get('ipv4_network','198.18.0.0/15'),options.get('ipv6_network','fd76:6167:656e:7400::/56')) if kind=='allocator' else (None,None))
            self.operator.execute('INSERT INTO hostname_state.store_configuration(identity,namespace,kind,capacity,ipv4_network,ipv6_network,allocator_context_digest,next_position) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                (scope,scope,kind,options.get('capacity',4096),*networks,options.get('context_digest') if kind=='allocator' else None,1 if kind=='address-audit' else None))
            self.scopes[scope]=kind
        return PostgreSQLHostnameRecords(self.single_connect,group=self.group,kind=kind,
            scope=scope if kind not in UNSCOPED_KINDS+tuple(_group_kinds().values()) else None,**self.binding)


class Lease:
    """Application-test lease double; it makes no process-exclusion claim."""
    stopped=False
    def check(self):pass


class Audit:
    """Synthetic acknowledgements; native cases use the actual audit service."""
    def __init__(self):
        self.records=[];self.refuse=False

    def append(self,record):
        if self.refuse:raise ProviderDenied('Fixture capacity refused')
        self.records.append(dict(record))
        return dict(tenant='platform',sequence=len(self.records),hash='a'*64)


class Factory:
    """Opens one seeded group with a fixture-only lost commit acknowledgement."""
    def __init__(self,fixture):
        self.fixture,self.group=fixture,fixture.group
        self.profile=SimpleNamespace(**fixture.binding,user=fixture.binding['runtime_role'])
        self.writes=0;self.lose_write=None

    def open_records(self,kind,scope=None):
        factory=self
        class Records(PostgreSQLHostnameRecords):
            @contextmanager
            def transaction(self,*,readonly=False):
                with super().transaction(readonly=readonly):yield
                if not readonly:
                    factory.writes+=1
                    if factory.writes==factory.lose_write:
                        raise ProviderDenied('Fixture committed SQL acknowledgement lost')
        return Records(self.fixture.single_connect,group=self.group,kind=kind,scope=scope,**self.fixture.binding)


class GeneratedHostnameGroupFixture(GroupFixture):
    """Install the generated catalog for tests that use hostname records."""

    @classmethod
    def install_fixture_schema(cls):
        schema = Path(__file__).resolve().parents[1] / 'workspaces' / 'sql' / f'{cls.fixture_schema}_v2.sql'
        login = cls.params | dict(user=cls.login, password=cls.operator_password)
        with psycopg.connect(**login, dbname=cls.database, autocommit=True) as connection:
            connection.execute(sql.SQL('SET ROLE {}').format(sql.Identifier(cls.owner_role)))
            connection.execute(schema.read_text())


def group_fixtures(case,label,groups=None,*,fixture=GroupFixture):
    """Private group databases with separate runtime roles; by default the groups of the edition."""
    result={}
    for group in selected_hostname_groups() if groups is None else groups:
        schema=group_parts()[group].schema
        cls=type(label+group.title(),(fixture,TestCase),dict(group=group,fixture_schema=schema,fixture_service=schema.replace('_','-')))
        cls.setUpClass();case.addClassCleanup(cls.doClassCleanups)
        result[group]=cls()
    return result


class _RootOS:
    """The parent double's modules see root; private host roots keep the real owner."""
    geteuid=staticmethod(lambda:0)
    def __getattr__(self,name):return getattr(os,name)


class HostnameParentFixture:
    reuse_hostname_connections = False
    selected_sql=SelectedHostnameStores.selected_sql

    def window_checks(self,store,step,**values):
        """Q37 hook: the checks of the window records after ``step``, which an extension of the dezk.test_support plugin
        gives with its window store. The open sink window store keeps no window record, so the open edition
        has none."""
        groups=_extension_groups()
        if groups is not None:
            groups.window_checks(self,store,step,values)

    @property
    def hostname_groups(self):return self.groups

    def hostname_parent(self,world_root):
        """A parent double on freshly seeded groups and its synthetic enrollment audit."""
        identity=str(uuid4())
        for group,fixture in self.groups.items():
            fixture.seed(shared=None if group=='state' else identity)
        factories={group:Factory(fixture) for group,fixture in self.groups.items()}
        groups=_extension_groups()
        if groups is not None:
            # The seeded configurations of the plugin's groups, as their runtime profiles name them, and the modules of
            # its stopped copy.
            groups.parent_profiles(factories)
        for name in ('hostname_state',)+(() if groups is None else groups.root_modules(factories)):
            self.enterContext(patch('workspaces.'+name+'.os',_RootOS()))
        open_tree_audit(self)  # The open window store sends its events to NullAudit
        parent=parent_type(factories)(factories,{g:Lease() for g in factories},
            {g:dict(profile_fd=fd,profile_sha256='b'*64) for fd,g in enumerate(factories,3)},
            world_root=world_root,enrollment_enabled=True)
        self.addCleanup(parent.close)
        return parent,Audit()

    def selected_world(self,root,*,parent=None,**options):
        """Build the egress world on a parent; each generation it starts is enrolled first."""
        from workspaces.hostname_egress_world import build_hostname_egress
        audit=self.audit
        if parent is None:parent=self.parent
        else:parent,audit=parent
        parent.world_root=str(Path(root).resolve())
        options.setdefault('enroll',True)
        return build_hostname_egress(root,records_parent=parent,**options)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.groups=group_fixtures(cls,'HostnameSource')

    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        if self.reuse_hostname_connections:
            for fixture in self.groups.values():
                connections = FixtureConnections()
                self.addCleanup(connections.close)
                self.enterContext(patch.object(fixture, 'service_connections', connections))
        self.parent,self.audit=self.hostname_parent(self.root)
        self.context=generation_context(dict(owner={k:str(uuid4()) for k in ('tenant','subject','workspace')},generation=1),'allow-all')
        self.value=dict(schema=1,run_owner=dict(kind='host-service',service='hostname-egress-parent',
            world=self.parent.bindings['state']['store'],context_digest=self.context['context_digest']),
            attempt=str(uuid4()),context=self.context,configurations=configurations(self.context,8))
