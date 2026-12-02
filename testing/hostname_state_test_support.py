"""Private hostname migration/bootstrap helpers; no live selection."""
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import os

from workspaces.hostname_state import group_parts
from testing.service_bootstrap_test_support import bootstrap_without_root

# The groups of this tree's edition by their schema (docs/editions.md: the state group, then each group of the extension).
GROUPS={part.schema:group for group,part in group_parts().items()}


def _extension_groups():
    """The hostname groups of the dezk.test_support plugin (``HOSTNAME_GROUPS``), or None: the open edition has only
    the state group (docs/editions.md)."""
    from testing.edition_test_support import commercial_support
    support=commercial_support()
    return None if support is None else support.HOSTNAME_GROUPS


def _group_kinds():
    """{group: record kind} of the groups of the dezk.test_support plugin; the state group's kind is ``supervisor``."""
    groups=_extension_groups()
    return {} if groups is None else dict(groups.KINDS)


def document(group,*,database,role,password,params,identity=None,store=None,epoch=1,shared=None):
    value=dict(schema_version=2,database=database,user=role,password=password,host=params['host'],
        port=int(params['port']),database_identity=identity or str(uuid4()),store=store or str(uuid4()),epoch=epoch)
    if group!='state':
        # The configuration of a group of an extension; `shared` is a value that its groups of one test share.
        value.update(_extension_groups().document(group,shared))
    return value


def bootstrap(group,environment,value):
    with TemporaryDirectory(prefix='hostname-bootstrap-') as directory:
        lock=Path(directory)/'serving.lock';lock.touch(mode=0o600);info=lock.stat()
        bootstrap_without_root(group_parts()[group].schema.replace('_','-'),environment,value|dict(
            process_lock=str(lock),lock_device=info.st_dev,lock_inode=info.st_ino))


# Constructor name in a test module -> (product module, selected record kind).
SELECTED_CONSTRUCTORS={
    'HostnamePolicyBindingStore':('hostname_policy_binding','bindings'),
    'GenerationHostnamePolicyStore':('hostname_egress_generation_policy','policy'),
    'HostnameMappingStore':('hostname_mapping','mapping'),
    'HostnameConnectionStore':('hostname_gateway','connections'),
    'HostnameGatewayCoordinator':('hostname_gateway','gateway'),
    'HostnameGatewayAuditStore':('hostname_gateway','gateway-audit'),
    'SyntheticAddressAllocator':('hostname_mapping','allocator'),
    'HostnamePassthroughDialer':('hostname_passthrough','passthrough-dialer'),
    'AddressEgressAuditStore':('address_egress','address-audit'),
}


def selected_constructors():
    """SELECTED_CONSTRUCTORS and the stores of the groups of the dezk.test_support plugin (docs/editions.md)."""
    groups=_extension_groups()
    return {**SELECTED_CONSTRUCTORS,**(groups.CONSTRUCTORS if groups is not None else {})}


class SelectedHostnameStores:
    """Test mixin: each hostname store a case opens by path uses private PostgreSQL groups.

    The case module's store constructors are wrapped for each test.
    A path selects one state scope, as one store file did; the world kinds and
    the groups of an extension are shared by every path of one test.
    This is an application test double and qualifies no isolation boundary.
    """
    selected_modules=()
    reuse_hostname_connections = False

    @classmethod
    def setUpClass(cls):
        from unittest import SkipTest
        from testing.hostname_postgresql_test_support import POSTGRES, GeneratedHostnameGroupFixture, group_fixtures
        if not POSTGRES:raise SkipTest('Requires private verified-TLS PostgreSQL.')
        super().setUpClass()
        cls.hostname_groups=group_fixtures(cls,'Selected'+cls.__name__,fixture=GeneratedHostnameGroupFixture)

    def _callSetUp(self):
        import sys
        from unittest.mock import patch
        from testing.edition_test_support import open_tree_audit
        groups=self.hostname_groups;identity=str(uuid4())
        if self.reuse_hostname_connections:
            for fixture in groups.values():
                fixture.reuse_test_connections(self)
        groups['state'].seed()
        open_tree_audit(self)  # The open window store sends its events to NullAudit
        extension=_extension_groups()
        if extension is not None:
            extension.seed(groups,identity)
        modules=[*dict.fromkeys(sys.modules[cls.__module__] for cls in type(self).__mro__ if cls.__module__ in sys.modules),*(import_module(name if '.' in name else 'workspaces.'+name) for name in self.selected_modules)]
        for module in modules:
            for name in selected_constructors():
                if hasattr(module,name):
                    self.enterContext(patch.object(module,name,self.selected_constructor(name)))
        super()._callSetUp()

    def selected_records(self,path,kind,options=None):
        group={record:name for name,record in _group_kinds().items()}.get(kind,'state')
        return self.hostname_groups[group].records(path,kind,options or {})

    def selected_constructor(self,name):
        product,kind=selected_constructors()[name]
        original=getattr(import_module('workspaces.'+product),name)
        def construct(path,*args,**options):
            if options.get('records') is not None:return original(path,*args,**options)
            options.pop('initialize',None)
            extension=_extension_groups()
            if extension is not None:
                extension.construct_options(self,path,kind,options)
            options['records']=self.selected_records(path,kind,options)
            return original(path,*args,**options)
        return construct

    def selected_factory(self,capacity=4096):
        """A records factory double for one generation child; it enrolls nothing and selects no root."""
        case=self
        class Factory:
            hostname_records=None
            def current_enrollment(self,context):return 'fixture-enrollment-'+context['context_digest']
            recent_enrollment=current_enrollment
            def world_records(self,kind):return case.selected_records('',kind)
            def open_window_store(self,path,**options):
                return case.window_store(path,**options)
            def generation_records(self,enrollment,context,kind):
                options=dict(capacity=capacity)
                if kind=='allocator':options['context_digest']=context['context_digest']
                return case.selected_records(enrollment+'/'+kind,kind,options)
            def child_selection(self,context):return case.selected_child(getattr(case,'root','/'),context)
            def launch_channel(self,context):
                return dict(schema=1,profiles={group:dict(profile_fd=fd,profile_sha256='b'*64)
                                               for fd,group in enumerate(case.hostname_groups,3)})
            def retired_unenrolled_generation(self,context):return False
            def pending_enrollment(self,context):return False
        return Factory()

    def window_store(self,path,**options):
        """The window store of the edition, as the hostname parent opens it: an extension's window store on this
        case's groups, or in the open edition the sink store on the exact bindings of the state group."""
        extension=_extension_groups()
        store=None if extension is None else extension.window_store(self,path,options)
        if store is not None:
            return store
        from workspaces.hostname_window_sink import SinkWindowStore
        from workspaces.edition import OPEN, audit_sink
        from workspaces.hostname_policy_binding import HostnamePolicyBindingStore
        path=Path(path)
        return SinkWindowStore(path,sink=audit_sink(None,edition=OPEN),clock=options.get('clock'),
            bindings=lambda:HostnamePolicyBindingStore(path.with_name(path.name+'.bindings'),
                                                       records=self.selected_records('','bindings')))

    def selected_sql(self,store,sql,args=(),*,replica=False,raw=False):
        """Run a case's inspection or corruption SQL on the store's own rows, as the schema operator.

        Unqualified table names read only this store's scope; a write names its rows itself.
        A replica write bypasses the schema triggers, as a corrupting writer could; raw SQL is not rewritten.
        """
        import re
        from workspaces.hostname_window_sink import SinkWindowStore
        from workspaces.hostname_state import Rows
        # The sink window store keeps no window record.
        assert not isinstance(store,SinkWindowStore),'the sink window store keeps no window record: use window_checks'
        records=getattr(store,'records',None) or getattr(store,'db',None) or store.database
        records=getattr(records,'records',records)
        operator=self.hostname_groups[records.group].operator
        if raw:
            cursor=operator.execute(sql,tuple(args))
            return Rows(cursor.fetchall() if cursor.description else (),cursor.rowcount)
        manifest=import_module('workspaces.'+records.schema+'_schema_generated')
        column='store' if records.kind in ('policy','bindings','supervisor',*_group_kinds().values()) else 'configuration'
        tables=[t for t in manifest.COLUMNS if re.search(r'\b'+t+r'\b',sql)]
        sql=re.sub(r'\bwindow\b','"window"',sql).replace('?','%s')
        values=tuple(args)
        if re.match(r'\s*(SELECT|WITH)\b',sql,re.I):
            scoped=[t for t in tables if any(c[0]==column for c in manifest.COLUMNS[t])]
            if scoped:
                sql='WITH '+','.join(f'{t} AS (SELECT * FROM {records.schema}.{t} WHERE {column}=%s)' for t in scoped)+' '+sql
                values=(records._scope_value,)*len(scoped)+values
            sql=re.sub(r'\b('+'|'.join(t for t in tables if t not in scoped)+r')\b',records.schema+r'.\1',sql) if len(scoped)<len(tables) else sql
        else:
            sql=re.sub(r'\b('+'|'.join(tables)+r')\b',records.schema+r'.\1',sql)
        with operator.transaction():
            if replica:operator.execute("SET LOCAL session_replication_role='replica'")
            cursor=operator.execute(sql,values)
            return Rows(cursor.fetchall() if cursor.description else (),cursor.rowcount)

    def selected_child(self,world_root,context):
        """The closed child selection wire for this case's groups and one fixture enrollment."""
        from hashlib import sha256
        from workspaces.hostname_state import HOSTNAME_GROUP_SERVICES
        return dict(schema=1,world_root=str(world_root),
            bindings={group:dict(schema=2,service=HOSTNAME_GROUP_SERVICES[group],**self.hostname_groups[group].binding)
                      for group in self.hostname_groups},
            profile_sha256={group:'b'*64 for group in self.hostname_groups},
            enrollment=dict(schema=1,namespace=sha256(context['context_digest'].encode()).hexdigest(),
                            request_sha256='c'*64,state='complete'))
