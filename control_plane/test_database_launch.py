"""Real private launch records; ownership and database probes are doubles.

These checks do not qualify root custody, PostgreSQL, or a complete migration.
"""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import sqlite3
import unittest

from django.db import OperationalError
from django.test import SimpleTestCase

from workspaces.firecracker import ProviderDenied
from workspaces.network_observation_selection import canonical
from workspaces.test_network_observation_database import synthetic_root_metadata
from .database_launch import check_control_plane_launch, select_control_plane_launch, launch_path, REFUSAL, require_no_database_maintenance


class ProbeAliasTests(unittest.TestCase):
    def test_migration_orm_uses_probe_database_and_cleans_alias_on_success_and_failure(self):
        from django.db import connections
        from django.db.migrations.recorder import MigrationRecorder
        from .database_launch import _probe
        with TemporaryDirectory() as temp:
            path=Path(temp)/'selected.sqlite3'
            with sqlite3.connect(path) as database:
                database.execute('CREATE TABLE django_migrations(id integer PRIMARY KEY, app text, name text, applied text)')
                database.execute("INSERT INTO django_migrations VALUES(1,'probe_fixture','selected_only','2026-10-23')")
            profile=SimpleNamespace(database_identity=uuid4(),django=lambda **kwargs:{
                'ENGINE':'django.db.backends.sqlite3','NAME':str(path)})
            before=set(connections.databases);default=connections['default']
            observed=[]
            def migrations(connection):
                observed.append(set(MigrationRecorder(connection).applied_migrations()))
            # Real connection and ORM routing; PostgreSQL identity and grant
            # probes are explicit doubles in this database-alias test.
            with patch('control_plane.database_launch.verify_identity'),patch(
                    'control_plane.database_launch.require_migrated',side_effect=migrations):
                _probe(profile)
            self.assertEqual(observed,[{('probe_fixture','selected_only')}])
            self.assertEqual(set(connections.databases),before)
            self.assertIs(connections['default'],default)
            with patch('control_plane.database_launch.verify_identity',side_effect=OperationalError('fixture')):
                with self.assertRaises(OperationalError):_probe(profile)
            self.assertEqual(set(connections.databases),before)
            self.assertIs(connections['default'],default)


class DatabaseLaunchTests(SimpleTestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.state=self.root/'state';self.state.mkdir(mode=0o700)
        pins=self.state/'pins';pins.mkdir(mode=0o700)
        self.marker=pins/'control-plane-database.json'
        self.document={'schema':1,'database':'demo','user':'demo_app','password':'fixture-private-password-'+'x'*32,
            'host':'127.0.0.1','port':55443,'database_identity':str(uuid4()),'sslrootcert':str(self.root/'ca.crt')}
        self.profile=self.root/'profile.json';self.profile.write_text(json.dumps(self.document));self.profile.chmod(0o600)
        (self.root/'ca.crt').write_text('fixture; no connection is made');(self.root/'ca.crt').chmod(0o644)
        self.marker.write_bytes(canonical({'schema':1,'backend':'postgresql','database':'demo',
            'database_identity':self.document['database_identity']}));self.marker.chmod(0o600)
        original=Path.stat
        def stat(path,*args,**kwargs):
            info=original(path,*args,**kwargs)
            if path.is_relative_to(self.root):
                fields=list(info);fields[4]=0;return os.stat_result(fields)
            return info
        self.enterContext(synthetic_root_metadata(self.root))
        self.enterContext(patch.object(Path,'stat',stat))
        self.enterContext(patch('os.geteuid',return_value=0))
        self.probe=self.enterContext(patch('control_plane.database_launch._probe'))

    def select(self):return select_control_plane_launch(self.state,self.profile,operator='operator:fixture')

    def test_persistent_selection_checks_marker_and_contains_no_password(self):
        before=self.marker.read_bytes();path=self.select();wire=path.read_bytes()
        self.assertNotIn(self.document['password'].encode(),wire)
        self.assertEqual(self.select(),path);self.assertEqual(path.read_bytes(),wire)
        self.assertEqual(check_control_plane_launch(self.state),self.profile)
        self.assertEqual(check_control_plane_launch(self.state,self.profile,probe=True),self.profile)
        self.assertEqual(self.probe.call_count,3)
        self.assertEqual(self.marker.read_bytes(),before)
        with self.assertRaisesMessage(ProviderDenied,REFUSAL):
            check_control_plane_launch(self.state,self.root/'other')

    def test_invalid_marker_profile_and_record_never_fall_back_to_sqlite(self):
        path=self.select();wire=path.read_bytes()
        for change in ({'schema':True},{'extra':1},{'selection_sha256':'0'*64},{'service':'other'}):
            path.write_bytes(canonical(json.loads(wire)|change))
            with self.subTest(change=change),self.assertRaisesMessage(ProviderDenied,REFUSAL):
                check_control_plane_launch(self.state)
        path.write_bytes(wire)
        self.profile.chmod(0o644)
        with self.assertRaisesMessage(ProviderDenied,REFUSAL):check_control_plane_launch(self.state)
        self.profile.chmod(0o600)
        self.document['database_identity']=str(uuid4());self.profile.write_text(json.dumps(self.document))
        with self.assertRaisesMessage(ProviderDenied,REFUSAL):check_control_plane_launch(self.state)
        self.marker.unlink()
        with self.assertRaisesMessage(ProviderDenied,REFUSAL):check_control_plane_launch(self.state)

    def test_probe_failure_is_sanitized_and_cannot_publish_a_launch_record(self):
        self.probe.side_effect=OperationalError(self.document['password'])
        with self.assertRaisesMessage(ProviderDenied,REFUSAL) as error:self.select()
        self.assertNotIn(self.document['password'],str(error.exception))
        from scripts import demo_preflight
        from contextlib import redirect_stdout
        from io import StringIO
        output=StringIO()
        with patch.object(demo_preflight,'preflight',side_effect=OperationalError(self.document['password'])),redirect_stdout(output):
            self.assertEqual(demo_preflight.main(['--state-root',str(self.state),'--hostname-egress-mode','allow-all']),2)
        self.assertNotIn(self.document['password'],output.getvalue())
        self.assertFalse(launch_path(self.state).exists())
        self.assertTrue(self.marker.exists())
        self.probe.side_effect=None;self.select()
        self.probe.side_effect=OperationalError(self.document['password'])
        with self.assertRaisesMessage(ProviderDenied,REFUSAL):check_control_plane_launch(self.state,probe=True)

    def test_incomplete_or_changed_selection_and_symlink_refuse(self):
        with self.assertRaisesMessage(ProviderDenied,REFUSAL):check_control_plane_launch(self.state)
        self.select();path=launch_path(self.state);other=path.with_name('other');path.rename(other);path.symlink_to(other)
        with self.assertRaisesMessage(ProviderDenied,REFUSAL):check_control_plane_launch(self.state)
        path.unlink();other.rename(path)
        value=json.loads(self.marker.read_bytes());value['database_identity']=str(uuid4());self.marker.write_bytes(canonical(value))
        with self.assertRaisesMessage(ProviderDenied,REFUSAL):check_control_plane_launch(self.state)
        with self.assertRaisesMessage(ProviderDenied,REFUSAL):self.select()

    def test_unselected_sqlite_and_change_during_probe_have_no_selection_effect(self):
        marker=self.marker.read_bytes();self.marker.unlink()
        self.assertIsNone(check_control_plane_launch(self.state))
        with self.assertRaisesMessage(ProviderDenied,REFUSAL):self.select()
        with self.assertRaisesMessage(ProviderDenied,REFUSAL):check_control_plane_launch(self.state,self.profile)
        self.marker.write_bytes(marker);self.marker.chmod(0o600)
        def changed(profile):
            value=json.loads(marker);value['database_identity']=str(uuid4());self.marker.write_bytes(canonical(value))
        self.probe.side_effect=changed
        with self.assertRaisesMessage(ProviderDenied,REFUSAL):self.select()
        self.assertFalse(launch_path(self.state).exists())

    def test_demo_start_restores_both_selected_profiles_before_running(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
        self.addCleanup(sys.path.pop,0)
        import demo_runtime
        from runtime_storage import storage_fields
        self.select();observation=self.root/'observation-profile'
        # Each storage selection field of this launch is unset, the fields of an extension's members too.
        args=SimpleNamespace(**dict.fromkeys(storage_fields()),root=self.root/'run',state_root=self.state,web=False,
            interactive_seconds=0,composition=None,alerts=False,protected_storage=True,hostname_egress_mode='allow-all')
        def lock(*a,**kw):return os.open(self.profile,os.O_RDONLY)
        with patch.object(demo_runtime,'parse_args',return_value=args), \
                patch('workspaces.network_observation_launch.check_observation_launch',return_value=observation), \
                patch.object(demo_runtime,'fixture_root_lock',side_effect=lock), \
                patch.object(demo_runtime,'acquire_state_root',side_effect=lock),patch.object(demo_runtime,'run') as run:
            demo_runtime.main([],demo_mode='start')
            run.assert_called_once_with(args)
        self.assertEqual((args.control_plane_db,args.control_plane_database_profile,args.observation_database_profile),
                         ('pilot-postgresql',self.profile,observation))
        pending=self.state/'pins/demo-database-migration.pending';pending.touch(mode=0o600)
        with patch.object(demo_runtime,'parse_args',return_value=args),patch.object(demo_runtime,'run') as run:
            with self.assertRaises(ProviderDenied):demo_runtime.main([],demo_mode='start')
            run.assert_not_called()
        pending.unlink()
        def begin_while_waiting(*a,**kw):
            pending.touch(mode=0o600)
            return lock()
        with patch.object(demo_runtime,'parse_args',return_value=args), \
                patch('workspaces.network_observation_launch.check_observation_launch',return_value=observation), \
                patch.object(demo_runtime,'fixture_root_lock',side_effect=lock), \
                patch.object(demo_runtime,'acquire_state_root',side_effect=begin_while_waiting), \
                patch.object(demo_runtime,'run') as run:
            with self.assertRaises(ProviderDenied):demo_runtime.main([],demo_mode='start')
            run.assert_not_called()


    def test_pending_pair_blocks_start_even_if_one_or_both_profiles_are_valid(self):
        path=self.state/'pins/demo-database-migration.pending'
        for selected in (False,True):
            if selected:self.select()
            path.touch(mode=0o600)
            with self.assertRaises(ProviderDenied):require_no_database_maintenance(self.state)
            path.unlink()
            require_no_database_maintenance(self.state)
        # docs/editions.md (owner decision ND-TB-1): a tree with extensions that gives no database_maintenance or
        # retired_store_custody part refuses; it never takes the open check or skips the custody step. Nor does it
        # take the open world of a start without its launch_world part.
        from workspaces.edition import EditionRefused
        from .install_database import protect_retired_sqlite
        from scripts import demo_runtime
        with patch('workspaces.extensions.launch_part', return_value=None), \
                patch('workspaces.edition.open_tree', return_value=False):
            for refused in (lambda: require_no_database_maintenance(self.state),
                            lambda: protect_retired_sqlite(self.state / 'retired.sqlite3'),
                            lambda: demo_runtime.launch_world(SimpleNamespace())):
                with self.assertRaises(EditionRefused):
                    refused()
        # A malformed entry also blocks; startup does not try to repair it.
        path.mkdir()
        with self.assertRaises(ProviderDenied):require_no_database_maintenance(self.state)
