"""Creation refusals and actual local TLS/lease proof; no serving qualification."""
import fcntl
import json
import os
from pathlib import Path
import pickle
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from uuid import uuid4

import psycopg
from psycopg import sql
from django.conf import settings

from control_plane import dezk_env
from scripts.current_database_creation import FreshCurrentDatabaseCreation, requested_creation
from workspaces.firecracker import ProviderDenied
from workspaces.fixture_identities import fixture_root_lock

# scripts/demo_runtime.py imports its sibling modules by name (host_support), so this module puts its own folder on the
# path, as the other launcher tests do; it does not rely on an earlier module of the run to do it.
SCRIPTS = str(Path(__file__).resolve().parent)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)


class FakeFreshDatabasePreparation:
    """The fresh preparation call shape (formerly workspaces/current_database_creation.py); the interface
    supplies no writer exclusion. A call-shape fake only: it cannot lend leases or pass a production type check."""
    def borrow_launch_locks(self):
        raise RuntimeError('The call-shape fake has no kernel leases.')

    def register_profile(self, member, profile_path, *, service_uid):
        raise RuntimeError('The call-shape fake has no created database.')

    def selection_lease(self, member, state_root, profile_path, *, service_uid):
        raise RuntimeError('The call-shape fake has no kernel lease.')

    def check_selection(self, member, state_root, profile_path, *, service_uid):
        raise RuntimeError('The call-shape fake has no preparation authority.')


def options(base):
    # The launch services of the tree add their own options with their defaults and their composed features
    # so a named serving profile gets every member's option and the open tree names none.
    from argparse import ArgumentParser
    from scripts.demo_runtime import add_service_options
    from scripts.runtime_composition import composed
    parser = ArgumentParser(add_help=False)
    add_service_options(parser, 'launch')
    values = dict(vars(parser.parse_args([])), model=True, web=True, node_authority=True, alerts=True,
        browser_tools=False, web_search=False, hostname_egress_mode=None)
    values.update(composed(values, {}, profile=None, mode='start'))
    return SimpleNamespace(root=base/'run', state_root=base/'state', control_plane_db='pilot-postgresql', **values)


class FreshCreationRefusalTests(TestCase):
    def test_call_shape_or_json_cannot_request_creation_or_its_kernel_lease(self):
        for value in (FakeFreshDatabasePreparation(), {'state': 'complete'}, True, SimpleNamespace()):
            with self.subTest(value=type(value).__name__), self.assertRaises(ProviderDenied):
                requested_creation(SimpleNamespace(fresh_current_creation=value))
        fake = FakeFreshDatabasePreparation()
        with self.assertRaises(RuntimeError):
            fake.selection_lease('attachment-status', Path('/private/state'), Path('/private/profile'), service_uid=0)
        with self.assertRaises(ProviderDenied):
            FreshCurrentDatabaseCreation({'state': 'complete'})
        # docs/editions.md: only an exact host harness class binds; the open HostExperiment is one of them.
        from scripts.host_experiment import HostExperiment
        from scripts.current_database_creation import _TOKEN
        creation = FreshCurrentDatabaseCreation(_TOKEN)
        creation.root, creation.state_root, creation._root_lease = Path('/private/run'), Path('/private/state'), Mock()
        args = SimpleNamespace(fresh_current_creation=creation)
        def harness(cls):
            value = cls.__new__(cls)
            value.root, value.state, value.args = creation.root, creation.state_root, args
            return value
        with patch.object(FreshCurrentDatabaseCreation, '_check'):
            for cls in (SimpleNamespace, type('Subclass', (HostExperiment,), {})):
                with self.subTest(cls=cls.__name__), self.assertRaises(ProviderDenied):
                    creation._bind_experiment(harness(cls))
            open_experiment = harness(HostExperiment)
            creation._bind_experiment(open_experiment)
            self.assertIs(creation._experiment(), open_experiment)

    def test_normal_run_rejects_forged_creation_before_source_or_constructor(self):
        from workspaces.test_demo_runtime import demo_runtime
        for value in (FakeFreshDatabasePreparation(), {'state': 'complete'}, True):
            with self.subTest(value=type(value).__name__):
                with patch.object(demo_runtime, 'require_state_authority') as authority, \
                        patch.object(demo_runtime, 'experiment_class') as constructor:
                    with self.assertRaises(ProviderDenied):
                        demo_runtime.run(SimpleNamespace(fresh_current_creation=value))
                    authority.assert_not_called()
                    constructor.assert_not_called()

    def test_unprivileged_creation_refuses_before_profile_or_filesystem_access(self):
        with patch('scripts.current_database_creation.os.geteuid', return_value=1000), self.assertRaises(ProviderDenied):
            FreshCurrentDatabaseCreation.create(None, operator_connection=None, database='new_stack',
                operator='operator:test')


class BootstrapCommandTests(TestCase):
    def setUp(self):
        # These command orchestration doubles supply no certificate file.
        guard = patch('scripts.current_database_bootstrap.require_service_ca')
        guard.start()
        self.addCleanup(guard.stop)

    def test_nonroot_bootstrap_refuses_before_parser_profile_or_runtime(self):
        from scripts.current_database_bootstrap import bootstrap_current
        with patch('scripts.current_database_bootstrap.os.geteuid', return_value=1000), \
                patch('control_plane.database_profile.PrivateDatabaseProfileSource.read') as read, \
                patch('agent_platform_runtime.source_runtime') as runtime:
            with self.assertRaises(ProviderDenied):
                bootstrap_current([])
        read.assert_not_called()
        runtime.assert_not_called()

    def test_operator_connection_is_private_and_closed_after_normal_launch_or_failure(self):
        from unittest.mock import Mock
        from scripts.current_database_bootstrap import bootstrap_current
        profile = SimpleNamespace(user='operator', password='synthetic-only', host='127.0.0.1',
            port=5432, sslrootcert='/private/ca.pem')
        command = ['--operator-profile', '/private/operator.json', '--database', 'new_stack',
            '--operator', 'operator:test', '--', '--root', '/private/run']
        for failure in (False, True):
            with self.subTest(failure=failure):
                runtime = Mock()
                args = SimpleNamespace(composition=None)
                runtime.parse_args.return_value = args
                if failure:
                    runtime.launch_prepared.side_effect = RuntimeError('Synthetic launch failure')
                with patch('scripts.current_database_bootstrap.os.geteuid', return_value=0), \
                        patch('control_plane.database_profile.PrivateDatabaseProfileSource.read', return_value=profile), \
                        patch('scripts.current_database_bootstrap.psycopg.connect') as connect, \
                        patch.object(FreshCurrentDatabaseCreation, 'create') as create:
                    if failure:
                        with self.assertRaises(RuntimeError):
                            bootstrap_current(command, runtime=runtime)
                    else:
                        bootstrap_current(command, runtime=runtime)
                    runtime.parse_args.assert_called_once_with(['--root', '/private/run'], demo_mode='start')
                    runtime.launch_prepared.assert_called_once_with(args)
                    self.assertEqual(args.control_plane_db, 'pilot-postgresql')
                    self.assertFalse(hasattr(args, 'operator_profile'))
                    create.assert_called_once_with(args, operator_connection=connect.return_value,
                        database='new_stack', operator='operator:test')
                    # The world of the start learns of the creation.
                    runtime.launch_world.return_value.created.assert_called_once_with(create.return_value)
                    create.return_value.close.assert_called_once_with()
                    self.assertEqual(connect.call_args.kwargs['sslmode'], 'verify-full')
                    self.assertEqual(connect.call_args.kwargs['require_auth'], 'scram-sha-256')

    def test_actual_start_parser_keeps_dev_features_and_selects_current_storage(self):
        from unittest.mock import Mock
        from scripts.current_database_bootstrap import bootstrap_current
        from workspaces.test_demo_runtime import demo_runtime
        runtime = Mock()
        runtime.parse_args.side_effect = demo_runtime.parse_args
        command = ['--operator-profile', '/private/operator.json', '--database', 'new_stack',
            '--operator', 'operator:test', '--', '--root', '/var/bootstrap-example',
            '--state-root', '/var/bootstrap-state']
        with patch('scripts.current_database_bootstrap.os.geteuid', return_value=0), \
                patch.dict(os.environ, {}, clear=True), \
                patch('control_plane.database_profile.PrivateDatabaseProfileSource.read'), \
                patch('scripts.current_database_bootstrap.psycopg.connect'), \
                patch.object(FreshCurrentDatabaseCreation, 'create'):
            bootstrap_current(command, runtime=runtime)
        args = runtime.launch_prepared.call_args.args[0]
        self.assertEqual(args.composition.profile, 'dev')
        self.assertEqual(args.composition.storage.control_plane_db, 'pilot-postgresql')
        self.assertEqual(args.control_plane_db, 'pilot-postgresql')
        self.assertTrue(args.model and args.web and args.node_authority)

    def test_service_and_existing_profile_refuse_before_reading_operator_credentials(self):
        from unittest.mock import Mock
        from scripts.current_database_bootstrap import bootstrap_current
        command = ['--operator-profile', '/private/operator.json', '--database', 'new_stack',
            '--operator', 'operator:test', '--', '--root', '/private/run']
        from workspaces.test_demo_runtime import demo_runtime
        # The world of the start refuses another composition (demo_runtime.LocalWorld.check_bootstrap).
        for values in ({'composition': object()}, {'alert_database_profile': Path('/private/runtime')}):
            with self.subTest(values=values):
                runtime = Mock()
                runtime.launch_world = demo_runtime.launch_world
                runtime.parse_args.return_value = SimpleNamespace(**values)
                with patch('scripts.current_database_bootstrap.os.geteuid', return_value=0), \
                        patch('control_plane.database_profile.PrivateDatabaseProfileSource.read') as read, \
                        patch('scripts.current_database_bootstrap.psycopg.connect') as connect:
                    with self.assertRaises(ProviderDenied):
                        bootstrap_current(command, runtime=runtime)
                read.assert_not_called()
                connect.assert_not_called()
                runtime.launch_prepared.assert_not_called()

    def test_fresh_creation_failure_closes_operator_connection(self):
        from unittest.mock import Mock
        from scripts.current_database_bootstrap import bootstrap_current
        command = ['--operator-profile', '/private/operator.json', '--database', 'new_stack',
            '--operator', 'operator:test', '--', '--root', '/private/run']
        runtime = Mock()
        runtime.parse_args.return_value = SimpleNamespace()
        with patch('scripts.current_database_bootstrap.os.geteuid', return_value=0), \
                patch('control_plane.database_profile.PrivateDatabaseProfileSource.read'), \
                patch('scripts.current_database_bootstrap.psycopg.connect') as connect, \
                patch.object(FreshCurrentDatabaseCreation, 'create', side_effect=ProviderDenied('Synthetic refusal')):
            with self.assertRaises(ProviderDenied):
                bootstrap_current(command, runtime=runtime)
            connect.return_value.close.assert_called_once_with()
            runtime.launch_prepared.assert_not_called()


class BootstrapCAReadabilityTests(TestCase):
    def test_public_certificate_and_private_parent_modes_are_checked_before_bootstrap(self):
        from scripts.current_database_bootstrap import require_service_ca
        # The runner's memory-temp parent is deliberately private.
        with TemporaryDirectory(dir='/tmp') as directory:
            root = Path(directory)
            root.chmod(0o711)
            ca = root / 'ca.pem'
            ca.write_bytes(b'Synthetic public certificate fixture')
            ca.chmod(0o644)
            self.assertIsNone(require_service_ca(str(ca)))
            for mode in (0o600, 0o604):
                ca.chmod(mode)
                with self.subTest(certificate_mode=oct(mode)), self.assertRaises(ProviderDenied):
                    require_service_ca(str(ca))
            ca.chmod(0o644)
            for mode in (0o700, 0o701):
                root.chmod(mode)
                with self.subTest(parent_mode=oct(mode)), self.assertRaises(ProviderDenied):
                    require_service_ca(str(ca))
            root.chmod(0o711)
            self.assertIsNone(require_service_ca(str(ca)))

    def test_unreadable_service_ca_refuses_before_connection_database_or_state_creation(self):
        from unittest.mock import Mock
        from scripts.current_database_bootstrap import bootstrap_current
        with TemporaryDirectory() as directory:
            root = Path(directory)
            ca = root / 'ca.pem'
            ca.write_bytes(b'Synthetic public certificate fixture')
            ca.chmod(0o644)
            profile = SimpleNamespace(sslrootcert=str(ca))
            runtime = Mock()
            runtime.parse_args.return_value = SimpleNamespace()
            command = ['--operator-profile', str(root/'operator.json'), '--database', 'new_stack',
                '--operator', 'operator:test', '--', '--root', str(root/'run')]
            with patch('scripts.current_database_bootstrap.os.geteuid', return_value=0), \
                    patch('control_plane.database_profile.PrivateDatabaseProfileSource.read', return_value=profile), \
                        patch('scripts.current_database_bootstrap.psycopg.connect') as connect, \
                    patch.object(FreshCurrentDatabaseCreation, 'create') as create:
                with self.assertRaisesRegex(ProviderDenied, 'readable by every service UID'):
                    bootstrap_current(command, runtime=runtime)
            connect.assert_not_called()
            create.assert_not_called()
            runtime.launch_prepared.assert_not_called()
            self.assertFalse((root/'run').exists())


NATIVE = (os.geteuid() == 0 and dezk_env.get('DEZK_NATIVE_CURRENT_DATABASE_BUNDLE') == '1'
    and settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'
    and bool(dezk_env.get('DEZK_TEST_POSTGRESQL_CA')))


@skipUnless(NATIVE, 'Explicit root and private verified-TLS creation qualification required.')
class FreshCreationNativeTests(TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix='ap-fresh-creation-', dir='/var/lib')
        self.base = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)
        cfg = settings.DATABASES['default']
        self.params = dict(host=cfg['HOST'], port=cfg['PORT'], user=cfg['USER'], password=cfg['PASSWORD'],
            sslmode='verify-full', require_auth='scram-sha-256', gssencmode='disable', sslcertmode='disable',
            sslrootcert=dezk_env.require('DEZK_TEST_POSTGRESQL_CA'), autocommit=True)
        self.admin = psycopg.connect(dbname=cfg['NAME'], **self.params)
        self.addCleanup(self.admin.close)
        self.created = []
        self.roles = []
        self.addCleanup(self.cleanup_targets)
        # CI's own bootstrap password can be shorter than the protected profile
        # minimum. Supply an actual separate operator with valid private material.
        self.login, password = 'creator_' + uuid4().hex, uuid4().hex + uuid4().hex
        self.admin.execute(sql.SQL('CREATE ROLE {} LOGIN SUPERUSER PASSWORD {}').format(
            sql.Identifier(self.login), sql.Literal(password)))
        self.roles.append(self.login)
        self.credentials = self.base/'credentials'; self.credentials.mkdir(mode=0o700)
        ca = self.base/'ca.crt'
        ca.write_bytes(Path(self.params['sslrootcert']).read_bytes()); ca.chmod(0o644)
        self.ca = ca
        self.creation_parameters = self.params | dict(user=self.login,password=password,sslrootcert=str(ca))
        self.args = options(self.base)

    def cleanup_targets(self):
        for database in reversed(self.created):
            self.admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(database)))
        for role in reversed(self.roles):
            self.admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role)))

    def creator_connection(self):
        connection = psycopg.connect(dbname='postgres', **self.creation_parameters)
        self.addCleanup(connection.close)
        self.assertIsNone(connection.execute("SELECT to_regclass('public.tenancy_controlplanedatabaseidentity')").fetchone()[0])
        return connection

    def create(self):
        database = 'fresh_' + uuid4().hex
        self.created.append(database)
        try:
            result = FreshCurrentDatabaseCreation.create(self.args, operator_connection=self.creator_connection(),
                database=database, operator='operator:private-native-test')
        finally:
            request = self.args.state_root/'fresh-current-creation/request.json'
            if request.exists(): self.roles.append(json.loads(request.read_text())['database_owner'])
        self.addCleanup(result.close)
        return result

    def test_real_creation_holds_both_kernel_leases_and_cannot_supply_a_stopped_fence(self):
        from workspaces.alert_selection import _fresh_exclusion
        value = self.create()
        self.assertIs(requested_creation(self.args), value)
        self.assertTrue(value._allow_uninitialized_state(self.args.state_root))
        for root in (self.args.root, self.args.state_root):
            with self.assertRaises(ProviderDenied): fixture_root_lock(root)
        row = self.admin.execute('SELECT d.oid,r.rolcanlogin FROM pg_database d JOIN pg_roles r '
            'ON r.oid=d.datdba WHERE d.datname=%s', (value.database,)).fetchone()
        self.assertEqual(row, (value._database_identity[0], False))
        self.assertFalse(self.admin.execute('SELECT EXISTS (SELECT 1 FROM pg_database d, aclexplode(d.datacl) a '
            'WHERE d.datname=%s AND a.grantee=0)', (value.database,)).fetchone()[0])
        with self.assertRaises(TypeError): pickle.dumps(value)
        with self.assertRaises(ProviderDenied): _fresh_exclusion(value, self.args.state_root)
        with self.assertRaises(ProviderDenied):
            value._bind_experiment(SimpleNamespace(root=value.root, state=value.state_root, args=self.args))
        with self.assertRaises(ProviderDenied):
            value.register_profile('attachment-status', self.credentials/'unavailable.json', service_uid=0)
        failures = []
        def foreign_thread():
            try: value._check()
            except ProviderDenied: failures.append(True)
        thread = threading.Thread(target=foreign_thread); thread.start(); thread.join(timeout=5)
        self.assertEqual(failures, [True])
        value.close()
        with self.assertRaises(ProviderDenied): value._check()
        for root in (self.args.root, self.args.state_root):
            descriptor = fixture_root_lock(root); os.close(descriptor)

    def test_genuine_fresh_run_defers_source_checks_until_normal_constructor(self):
        from workspaces.test_demo_runtime import demo_runtime
        self.create()
        self.args.protected_storage = True
        class ConstructorReached(Exception):
            pass
        with patch('control_plane.install_database.selected_profile') as selected, \
                patch.object(demo_runtime, 'require_state_authority') as authority, \
                patch.object(demo_runtime, 'experiment_class') as select:
            constructor = select.return_value
            constructor.side_effect = ConstructorReached
            with self.assertRaises(ConstructorReached):
                demo_runtime.run(self.args)
            constructor.assert_called_once_with(self.args)
            authority.assert_not_called()
            selected.assert_not_called()

    def test_normal_launcher_borrows_original_leases_once_before_root_creation(self):
        value = self.create()
        root_fd, state_fd = value.borrow_launch_locks()
        try:
            self.assertFalse(self.args.root.exists())
            for fd in (root_fd, state_fd):
                self.assertTrue(fcntl.fcntl(fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC)
            for root in (self.args.root, self.args.state_root):
                with self.assertRaises(ProviderDenied):
                    fixture_root_lock(root)
            with self.assertRaises(ProviderDenied):
                value.borrow_launch_locks()
        finally:
            os.close(root_fd)
            os.close(state_fd)
        # Closing the launcher's copies does not release the creator's leases.
        for root in (self.args.root, self.args.state_root):
            with self.assertRaises(ProviderDenied):
                fixture_root_lock(root)
        value.close()
        for root in (self.args.root, self.args.state_root):
            fd = fixture_root_lock(root)
            os.close(fd)

    def test_existing_database_and_existing_state_are_not_new_creation_authority(self):
        database = 'existing_' + uuid4().hex
        self.created.append(database)
        self.admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(database)))
        before = self.admin.execute('SELECT oid FROM pg_database WHERE datname=%s', (database,)).fetchone()
        with self.assertRaises(ProviderDenied):
            FreshCurrentDatabaseCreation.create(self.args, operator_connection=self.creator_connection(),
                database=database, operator='operator:private-native-test')
        self.assertEqual(before, self.admin.execute('SELECT oid FROM pg_database WHERE datname=%s', (database,)).fetchone())
        self.assertFalse(hasattr(self.args, 'fresh_current_creation'))
        # The failed attempt retains its state. A second database cannot reuse it.
        with self.assertRaises(ProviderDenied):
            FreshCurrentDatabaseCreation.create(self.args, operator_connection=self.creator_connection(),
                database='new_' + uuid4().hex, operator='operator:private-native-test')

    def test_changed_creation_metadata_or_state_cannot_authorize_preparation(self):
        value = self.create()
        request = value.state_root/'fresh-current-creation/request.json'
        request.write_bytes(request.read_bytes() + b' ')
        with self.assertRaises(ProviderDenied): value._check()
        with self.assertRaises(ProviderDenied): value._allow_uninitialized_state(value.state_root)

    def test_recreated_database_name_is_not_the_original_created_database(self):
        value = self.create()
        self.admin.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(value.database)))
        self.admin.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
            sql.Identifier(value.database), sql.Identifier(value._owner)))
        with self.assertRaises(ProviderDenied): value._check()
