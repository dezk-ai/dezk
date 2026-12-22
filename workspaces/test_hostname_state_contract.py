"""Closed hostname child wire checks."""
from contextlib import contextmanager
from unittest import TestCase
from uuid import uuid4

from .firecracker import ProviderDenied
from testing.edition_test_support import as_open_edition


class HostnameChildWireTests(TestCase):
    def selection(self):
        from uuid import uuid4
        from .hostname_state import HOSTNAME_GROUP_SERVICES
        return dict(schema=1,world_root='/tmp/hostname-fixture',bindings={group:dict(schema=2,service=service,database_identity=str(uuid4()),
                    store=str(uuid4()),epoch=1,runtime_role='hostname_'+group)
                    for group,service in HOSTNAME_GROUP_SERVICES.items()},
                    profile_sha256={group:'a'*64 for group in HOSTNAME_GROUP_SERVICES},
                    enrollment=dict(schema=1,namespace='b'*64,request_sha256='c'*64,state='complete'))

    def test_stable_selection_has_no_ephemeral_descriptor_and_is_detached(self):
        from .hostname_state import checked_child_selection
        selection=self.selection()
        result=checked_child_selection(selection)
        result['enrollment']['state']='unknown'
        self.assertEqual(selection['enrollment']['state'],'complete')
        selection['profile_fd']=3
        with self.assertRaises(ProviderDenied):checked_child_selection(selection)


    def test_channel_requires_all_exact_profiles_and_separate_strict_integer_descriptors(self):
        from copy import deepcopy
        from types import SimpleNamespace
        from unittest.mock import patch
        from .edition import open_tree
        from .hostname_state import (HOSTNAME_GROUP_SERVICES, HostnameParent, OPEN_GROUPS, StateGroup, check_factories,
                                     checked_child_selection, checked_launch_channel, hostname_groups,
                                     parent_type, selected_hostname_groups, selected_hostname_parent)
        # The wire of this tree's edition names each of its groups: the state group, then the groups of its extension.
        selection=self.selection()
        groups=selected_hostname_groups()
        channel=dict(schema=1,profiles={group:dict(profile_fd=fd,profile_sha256='a'*64)
                                       for fd,group in enumerate(groups,3)})
        self.assertEqual(checked_launch_channel(selection,channel),channel)
        shared=[('profile_fd',4)] if len(groups)>1 else []
        for field,value in (('profile_fd',True),('profile_fd',2),('profile_sha256','f'*64),*shared):
            bad=deepcopy(channel);bad['profiles']['state'][field]=value
            with self.assertRaises(ProviderDenied):checked_launch_channel(selection,bad)
        bad=deepcopy(channel);del bad['profiles'][groups[-1]]
        with self.assertRaises(ProviderDenied):checked_launch_channel(selection,bad)
        # This module holds the state group alone. The groups of another edition come from its extension, and
        # a tree without the extension refuses to name them. The name that the install tools read has each group.
        self.assertEqual((hostname_groups('open'),groups[:1],list(HOSTNAME_GROUP_SERVICES)),(OPEN_GROUPS,OPEN_GROUPS,list(groups)))
        self.assertEqual(HOSTNAME_GROUP_SERVICES['state'],'hostname-state')
        with self.assertRaises(ProviderDenied):hostname_groups('community')
        if open_tree():
            self.assertEqual(groups,OPEN_GROUPS)
            with self.assertRaises(ProviderDenied):hostname_groups('commercial')
        # The open edition's wire names the state group alone; a part of a set or an unknown group refuses.
        state=deepcopy(selection)
        for field in ('bindings','profile_sha256'):state[field]={'state':state[field]['state']}
        single=dict(schema=1,profiles={'state':channel['profiles']['state']})
        self.assertEqual(checked_launch_channel(checked_child_selection(state),single),single)
        other=dict(schema=1,profiles=single['profiles']|{'other':dict(profile_fd=9,profile_sha256='a'*64)})
        with self.assertRaises(ProviderDenied):checked_launch_channel(state,other)
        unknown=deepcopy(state)
        unknown['bindings']['other']=dict(state['bindings']['state'],service='hostname-other',
            database_identity=str(uuid4()),store=str(uuid4()),runtime_role='hostname_other')
        unknown['profile_sha256']['other']='a'*64
        with self.assertRaises(ProviderDenied):checked_child_selection(unknown)
        # A selection without its last group refuses in each edition.
        partial=deepcopy(selection);del partial['bindings'][groups[-1]];del partial['profile_sha256'][groups[-1]]
        with self.assertRaises(ProviderDenied):checked_child_selection(partial)
        # The root selection must name exactly the edition's groups; it opens nothing when it does not.
        for edition,profiles in (('open',other['profiles']),('commercial',single['profiles'])):
            with self.subTest(edition=edition),patch('os.geteuid',return_value=0), \
                    patch('workspaces.edition.open_tree',return_value=edition=='open'), \
                    patch('workspaces.hostname_state.configured_hostname_factory') as factory, \
                    self.assertRaises(ProviderDenied):
                with selected_hostname_parent(profiles,world_root='/tmp/hostname-fixture'):pass
            factory.assert_not_called()
        # A state-only parent opens the open window store and refuses the database of each other group.
        from .hostname_window_sink import SinkWindowStore
        parent=HostnameParent.__new__(HostnameParent)
        parent.check=lambda:None
        self.assertEqual((parent.groups,parent.services),(OPEN_GROUPS,{'state':'hostname-state'}))
        self.assertIs(type(parent.open_window_store('/tmp/hostname-fixture/window-audit/reservations.sqlite3')),SinkWindowStore)
        with self.assertRaises(ProviderDenied):parent._records('other','other')
        self.assertIs(parent_type(OPEN_GROUPS),HostnameParent)
        self.assertEqual(tuple(parent_type(groups).groups),groups)
        with self.assertRaises(ProviderDenied):parent_type(('state','other'))
        # The state group alone is the open component. Its factory must be the state factory with the state
        # profile type, and a set with a group that the edition does not have refuses.
        profile=object.__new__(StateGroup.policy.profile_type)
        check_factories({'state':SimpleNamespace(group='state',profile=profile)})
        for factories in ({'state':SimpleNamespace(group='other',profile=profile)},
                          {'state':SimpleNamespace(group='state',profile=SimpleNamespace())},
                          {'state':SimpleNamespace(group='state',profile=profile),
                           'other':SimpleNamespace(group='other',profile=profile)}):
            with self.assertRaises(ProviderDenied):check_factories(factories)
        # The open statement table holds the state group alone, and a store accepts only the closed
        # operations of its records. A record of another group gets its operations from its extension.
        from enum import Enum
        from .hostname_state import (HostnameOperation, PostgreSQLHostnameRecords, SelectedStore,
                                     Statement, checked_statement, execute)
        import re
        def named(operations):
            return {(statement.kind if operations is not HostnameOperation else statement.kind in StateGroup.kinds,
                     *sorted(set(re.findall(r'hostname_[a-z_]+\.',statement.current))))
                    for statement in (operation.value for operation in operations)}
        self.assertEqual(named(HostnameOperation),{(True,StateGroup.schema+'.')})
        self.assertEqual(len(HostnameOperation),88)
        class Other(Enum):
            READ=Statement('other','SELECT 1',0,True)
        class Records:
            kind,operations,ran='other',Other,[]
            def require_configuration(self,kind,values):pass
            def command(self,operation,values):self.ran.append(operation)
            @contextmanager
            def transaction(self,*,readonly=False):yield
        bare=lambda operations:next(operation for operation in operations if not operation.value.arguments)
        other,plain=SelectedStore(Records(),'other',(),ProviderDenied),SelectedStore(Records(),'other',(),ProviderDenied)
        plain.operations=HostnameOperation
        execute(other,Other.READ,())
        self.assertEqual((Records.ran,checked_statement(Other.READ,(),Other)),([Other.READ],Other.READ.value))
        for store,operation in ((other,bare(HostnameOperation)),(plain,Other.READ)):
            with self.assertRaises(ProviderDenied):execute(store,operation,())
        with self.assertRaises(ProviderDenied):checked_statement(Other.READ,())
        self.assertEqual(Records.ran,[Other.READ])
        connect=lambda:self.fail('A record of a group without its part must open no connection.')
        binding=dict(database_identity=str(uuid4()),store=str(uuid4()),epoch=1,runtime_role='hostname_other')
        with as_open_edition():
            for kind in ('other','supervisor'):
                with self.subTest(group='other',kind=kind),self.assertRaises(ProviderDenied):
                    PostgreSQLHostnameRecords(connect,group='other',kind=kind,**binding)
        # A state record takes no option of another group, and a group that no part gives refuses.
        for group,options in (('state',dict(kind='supervisor',other_option=1)),('other',dict(kind='supervisor'))):
            with self.subTest(group=group),self.assertRaises(ProviderDenied):
                PostgreSQLHostnameRecords(connect,group=group,**options,**binding)
        from .hostname_state import (_HOSTNAME_STATE_CONFIG_TABLES, _HOSTNAME_STATE_STORE_TABLES, _HOLDS_DETAIL,
                                     _UNIFIED_HOSTNAME_STATE_SPEC, _rewrite_hostname_state_sql)
        self.assertEqual(len(_UNIFIED_HOSTNAME_STATE_SPEC.columns), 20)
        self.assertEqual(len(_UNIFIED_HOSTNAME_STATE_SPEC.policies), 20)
        self.assertEqual(set(_UNIFIED_HOSTNAME_STATE_SPEC.columns),
                         {'hostname_state_configuration', 'hostname_state_store_configuration',
                          *(f'hostname_state_{t}' for t in _HOSTNAME_STATE_STORE_TABLES),
                          *(f'hostname_state_{t}' for t in _HOSTNAME_STATE_CONFIG_TABLES)})
        self.assertIn("WHERE store=%s AND literal='hostname_state.connections' AND ref=node.hostname_state_connections",
                      "WHERE store=%s AND literal='hostname_state.connections' AND ref="
                      + _rewrite_hostname_state_sql('hostname_state.connections'))
        self.assertEqual(_rewrite_hostname_state_sql(
            "SELECT * FROM hostname_state.connections JOIN hostname_state.connection_workspaces "
            "ON greatest(node_network_denials.revision,excluded.revision) > 0 "
            "AND greatest(pruned_generations.generation,excluded.generation) > 0"),
            "SELECT * FROM node.hostname_state_connections JOIN node.hostname_state_connection_workspaces "
            "ON greatest(hostname_state_node_network_denials.revision,excluded.revision) > 0 "
            "AND greatest(hostname_state_pruned_generations.generation,excluded.generation) > 0")
        self.assertIn('node.hostname_state_supervisor.namespace', _rewrite_hostname_state_sql(_HOLDS_DETAIL))
