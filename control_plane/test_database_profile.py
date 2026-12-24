"""Profile, source selection and real connection identity refusal checks."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from .database_profile import PrivateDatabaseProfileSource, from_environment
from .install_database import selected_profile
from control_plane import dezk_env


class DatabaseProfileTests(SimpleTestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.ca = self.root / 'ca.crt'
        self.ca.write_text('fixture certificate; no connection is made in this class')
        self.ca.chmod(0o644)
        self.path = self.root / 'profile.json'
        self.value = {'schema': 1, 'database': 'pilot', 'user': 'pilot_app', 'password': 'fixture-secret-' + 'x' * 40,
                      'host': '127.0.0.1', 'port': 55442, 'sslrootcert': str(self.ca),
                      'database_identity': str(uuid4())}
        self.write()

    def write(self, value=None):
        self.path.write_text(json.dumps(self.value if value is None else value))
        self.path.chmod(0o600)


    def test_bad_schema_ownership_modes_and_links_refuse_without_secret_diagnostics(self):
        source = PrivateDatabaseProfileSource()
        for change in ({'host': '192.0.2.1'}, {'extra': self.value['password']}, {'database_identity': None},
                       {'port': True}, {'schema': True}, {'sslrootcert': '../relative'}):
            with self.subTest(change=list(change)):
                self.write({**self.value, **change})
                with self.assertRaises(ImproperlyConfigured) as refused:
                    source.read(self.path)
                self.assertNotIn(self.value['password'], str(refused.exception))
        self.write()
        self.path.chmod(0o644)
        with self.assertRaises(ImproperlyConfigured):
            source.read(self.path)
        self.path.chmod(0o600)
        alias = self.root / 'alias'
        alias.symlink_to(self.path)
        with self.assertRaises(ImproperlyConfigured):
            source.read(alias)
        alias.unlink()
        os.link(self.path, alias)
        with self.assertRaises(ImproperlyConfigured):
            source.read(self.path)
        alias.unlink()
        self.path.unlink()
        os.mkfifo(self.path, 0o600)
        with self.assertRaises(ImproperlyConfigured):
            source.read(self.path)
        self.path.unlink()
        # Duplicate JSON keys refuse too.
        self.path.write_text('{"schema":1,"schema":1}')
        with self.assertRaises(ImproperlyConfigured):
            PrivateDatabaseProfileSource().read(self.path)

    def test_conflicting_or_unavailable_descriptors_never_fall_back_to_a_file(self):
        with self.assertRaises(ImproperlyConfigured):
            from_environment({'DEZK_DB_PROFILE': str(self.path), 'DEZK_DB_PROFILE_FD': '3'})
        for value in ('-1', 'not-a-descriptor', '0', '2147483647'):
            with self.subTest(value=value), self.assertRaises(ImproperlyConfigured):
                from_environment({'DEZK_DB_PROFILE_FD': value})
        read, write = os.pipe()
        try:
            with self.assertRaises(ImproperlyConfigured):
                PrivateDatabaseProfileSource().read_descriptor(read)
        finally:
            os.close(read)
            os.close(write)

    def test_connector_clients_use_the_checked_descriptor_without_a_sqlite_selector(self):
        from .database_profile import configure_service_database, service_database_selection
        profile = PrivateDatabaseProfileSource().read(self.path)
        environment = {'DEZK_DB_PROFILE_FD': '17', 'DEZK_DISPOSABLE_DATABASE': '1',
                       'DEZK_EMAIL_HOST': 'smtp.example.test',
                       'DEZK_EMAIL_PASSWORD_FILE': '/web-only/smtp-password',
                       'DEZK_SIGNUP_EMAIL_CONFIRMATION': '1'}
        with patch.object(PrivateDatabaseProfileSource, 'read_descriptor', return_value=profile):
            self.assertEqual(service_database_selection({}), ({}, ()))
            selector, descriptors = service_database_selection(environment)
            self.assertEqual(descriptors, (17,))
            self.assertEqual(selector, {'database_profile_fd': 17})
            for client in ('connector-authority', 'connector-registry'):
                child = dict(environment)
                configure_service_database(selector, client, child)
                self.assertEqual(dezk_env.require('DEZK_DB_CLIENT', environ=child), client)
                self.assertNotIn('DEZK_DB_PATH', child)
                self.assertNotIn(profile.password, repr(child))
                self.assertNotIn('DEZK_DISPOSABLE_DATABASE', child)
                self.assertFalse(any(key.startswith(dezk_env.prefixes('DEZK_EMAIL_')) for key in child))
                self.assertEqual(dezk_env.require('DEZK_SIGNUP_EMAIL_CONFIRMATION', environ=child), '1')
                options = profile.django(client=client)['OPTIONS']
                self.assertEqual(options['application_name'], 'agent-platform-' + client)
                self.assertEqual(options['sslmode'], 'verify-full')
                self.assertEqual(options['sslrootcert'], str(self.ca))
                self.assertEqual(options['sslcertmode'], 'disable')

    def test_connector_clients_refuse_mixed_missing_or_conflicting_sources(self):
        from .database_profile import configure_service_database, service_database_selection
        for config, environment in (
            ({'database_profile_fd': 17, 'database': '/old.db'}, {}),
            ({'database_profile_fd': True}, {}),
            ({'database_profile_fd': 2}, {}),
            ({'database_profile_fd': 17}, {'DEZK_DB_PROFILE_FD': '18'}),
            ({'database_profile_fd': 17}, {'DEZK_DB_PROFILE': str(self.path)}),
            ({'database_profile_fd': 17}, {'DEZK_DB_PATH': '/old.db'}),
            ({'database': '/old.db'}, {'DEZK_DB_PROFILE_FD': '17'}),
            # A fixture child without the inherited PostgreSQL fixture has no database.
            ({'database': '/old.db'}, {}),
            ({}, {}),
            # A stale SQLite selector is refused with the fixture database too.
            ({'database': '/old.db'}, {'DEZK_DB_ENGINE': 'postgresql'}),
            ({'source_database': '/old.db'}, {'DEZK_DB_ENGINE': 'postgresql'}),
        ):
            with self.subTest(config=config, environment=environment):
                with self.assertRaises(ImproperlyConfigured):
                    configure_service_database(config, 'connector-authority', dict(environment))
        with self.assertRaises(ImproperlyConfigured):
            service_database_selection({'DEZK_DB_PROFILE': str(self.path)})
        with self.assertRaises(ImproperlyConfigured):
            configure_service_database({'database_profile_fd': 2147483647}, 'connector-registry', {})


    def test_postgresql_source_marker_prevents_sqlite_or_wrong_database_selection(self):
        self.assertIsNone(selected_profile(self.root, 'sqlite'))
        with self.assertRaises(ImproperlyConfigured):
            selected_profile(self.root, 'pilot-postgresql', self.path)
        pins = self.root / 'pins'
        pins.mkdir(mode=0o700)
        marker = pins / 'control-plane-database.json'
        marker.write_text(json.dumps({'schema': 1, 'backend': 'postgresql', 'database': self.value['database'],
                                      'database_identity': self.value['database_identity']}))
        marker.chmod(0o600)
        self.assertEqual(selected_profile(self.root, 'pilot-postgresql', self.path).database, 'pilot')
        with self.assertRaises(ImproperlyConfigured):
            selected_profile(self.root, 'sqlite')
        self.write({**self.value, 'database_identity': str(uuid4())})
        with self.assertRaises(ImproperlyConfigured):
            selected_profile(self.root, 'pilot-postgresql', self.path)


@unittest.skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql', 'PostgreSQL required.')
class DatabaseConnectionIdentityTests(SimpleTestCase):
    databases = {'default'}

    def test_new_connection_checks_identity_before_queries_and_refuses_another_copy(self):
        from tenancy.models import ControlPlaneDatabaseIdentity
        record, _ = ControlPlaneDatabaseIdentity.objects.get_or_create(id=1)
        checked = connection.copy(alias='default')
        try:
            with override_settings(CONTROL_PLANE_DATABASE_IDENTITY=str(record.identity)):
                with checked.cursor() as cursor:
                    cursor.execute('SELECT current_database()')
                    self.assertEqual(cursor.fetchone()[0], connection.settings_dict['NAME'])
            checked.close()
            with override_settings(CONTROL_PLANE_DATABASE_IDENTITY=str(uuid4())):
                with self.assertRaisesMessage(ImproperlyConfigured, 'identity is unavailable or conflicts'):
                    checked.cursor()
            self.assertIsNone(checked.connection)
        finally:
            checked.close()


@unittest.skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql', 'PostgreSQL required.')
class RuntimeDatabaseGrantTests(TransactionTestCase):
    """New release objects and actual PostgreSQL role enforcement, not a SQL fake."""

    def setUp(self):
        from tenancy.models import ControlPlaneDatabaseIdentity, User
        from .database_grants import runtime_grants
        self.role = 'ap155_app_' + uuid4().hex
        self.password = 'isolated-test-only-' + uuid4().hex
        self.database = connection.settings_dict['NAME']
        self.identity, _ = ControlPlaneDatabaseIdentity.objects.get_or_create(id=1)
        User.objects.bulk_create([User(username='grant-operator', is_staff=True, is_active=True, password='!')])
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE ROLE {quote(self.role)} LOGIN PASSWORD %s', [self.password])
            cursor.execute("SELECT EXISTS (SELECT FROM pg_database d, "
                           "aclexplode(COALESCE(d.datacl, acldefault('d', d.datdba))) a "
                           "WHERE d.datname=current_database() AND a.grantee=0 AND a.privilege_type='TEMPORARY')")
            self.public_temp = cursor.fetchone()[0]
            cursor.execute(f'REVOKE TEMP ON DATABASE {quote(self.database)} FROM PUBLIC')
        self.addCleanup(self.clean_role)
        self.options = {'role': self.role, 'database': self.database, 'database_identity': self.identity.identity}
        runtime_grants(connection, **self.options, apply=True, operator='grant-operator', reason='Private database fixture.')

    def clean_role(self):
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute(f'DROP OWNED BY {quote(self.role)}')
            cursor.execute(f'DROP ROLE {quote(self.role)}')
            if self.public_temp:
                cursor.execute(f'GRANT TEMP ON DATABASE {quote(self.database)} TO PUBLIC')

    def application(self):
        import psycopg
        params = connection.get_connection_params()
        params.update(user=self.role, password=self.password)
        result = psycopg.connect(**params, autocommit=True)
        self.addCleanup(result.close)
        return result

    def test_new_table_blocks_startup_until_scoped_grants_and_protected_objects_stay_protected(self):
        from .database_grants import runtime_grants, table_rules, inspect_grants
        from .database_profile import require_migrated
        from django.db import ProgrammingError
        probe = 'ap155_new_' + uuid4().hex
        unrelated = 'ap155_other_' + uuid4().hex
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE TABLE public.{quote(probe)} (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, value text)')
            cursor.execute(f'CREATE TABLE public.{quote(unrelated)} (value text)')
        def drop_tables():
            with connection.cursor() as cursor:
                cursor.execute(f'DROP TABLE public.{quote(probe)}, public.{quote(unrelated)}')
        self.addCleanup(drop_tables)
        checked = connection.copy(alias='default')
        self.addCleanup(checked.close)
        rules = {**table_rules(), probe: ('SELECT', 'INSERT', 'UPDATE', 'DELETE')}
        with patch('control_plane.database_grants.table_rules', return_value=rules):
            with checked.cursor() as cursor:
                cursor.execute(f'SET ROLE {quote(self.role)}')
            with self.assertRaisesMessage(ImproperlyConfigured, 'Runtime database privileges'):
                require_migrated(checked)
            with checked.cursor() as cursor:
                cursor.execute('RESET ROLE')
            report = runtime_grants(connection, **self.options)
            self.assertTrue(any(row['object'] == probe for row in report['missing']))
            self.assertTrue(any(row['kind'] == 'sequence' for row in report['missing']))
            runtime_grants(connection, **self.options, apply=True, operator='grant-operator', reason='New release objects.')
            self.assertEqual(inspect_grants(connection, self.role), [])
            with checked.cursor() as cursor:
                cursor.execute(f'SET ROLE {quote(self.role)}')
            require_migrated(checked)
            with checked.cursor() as cursor:
                cursor.execute(f'INSERT INTO public.{quote(probe)} (value) VALUES (%s) RETURNING id', ['fixture'])
                self.assertEqual(cursor.fetchone()[0], 1)
                cursor.execute(f'UPDATE public.{quote(probe)} SET value=%s', ['changed'])
                cursor.execute(f'SELECT value FROM public.{quote(probe)}')
                self.assertEqual(cursor.fetchone()[0], 'changed')
                cursor.execute(f'DELETE FROM public.{quote(probe)}')
            for sql in ('UPDATE tenancy_controlplanedatabaseidentity SET identity=identity',
                        'DELETE FROM django_migrations WHERE false',
                        'CREATE TABLE public.ap155_forbidden (id integer)',
                        'CREATE TEMP TABLE ap155_forbidden (id integer)',
                        f'SELECT * FROM public.{quote(unrelated)}',
                        f'TRUNCATE public.{quote(probe)}'):
                with self.subTest(sql=sql), self.assertRaises(ProgrammingError), checked.cursor() as cursor:
                    cursor.execute(sql)
            with checked.cursor() as cursor:
                cursor.execute('RESET ROLE')
            again = runtime_grants(connection, **self.options, apply=True, operator='grant-operator', reason='Idempotent repeat.')
            self.assertEqual(again['missing'], [])

    def test_wrong_targets_pending_migrations_and_active_runtime_refuse_without_changes(self):
        from django.core.management import CommandError, call_command
        from .database_grants import runtime_grants
        from testing.edition_test_support import operator_history
        history = self.enterContext(operator_history())
        for change in ({'database': 'another_database'}, {'database_identity': uuid4()}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                runtime_grants(connection, **{**self.options, **change}, apply=True,
                               operator='grant-operator', reason='Wrong target.')
        with patch('control_plane.database_grants.MigrationExecutor') as executor:
            executor.return_value.migration_plan.return_value = [object()]
            with self.assertRaisesMessage(ImproperlyConfigured, 'Apply control-plane migrations'):
                runtime_grants(connection, **self.options, apply=True, operator='grant-operator', reason='Pending schema.')
        app = self.application()
        with self.assertRaisesMessage(ValueError, 'Stop application sessions'):
            runtime_grants(connection, **self.options, apply=True, operator='grant-operator', reason='Active application.')
        with self.assertRaises(CommandError) as cmd_err:
            call_command('runtime_database_grants', '--role', self.role, '--database', self.database,
                         '--database-identity', str(self.options['database_identity']),
                         '--apply', '--operator', 'grant-operator', '--reason', 'Active application.')
        self.assertIn('Stop application sessions', str(cmd_err.exception))
        self.assertIn('open sessions', str(cmd_err.exception))
        self.assertNotIn(self.role, str(cmd_err.exception))
        self.assertNotIn(self.database, str(cmd_err.exception))
        app.close()
        with patch('tenancy.management.commands.runtime_database_grants.runtime_grants',
                   side_effect=RuntimeError('host=127.0.0.1 password=secret')):
            with self.assertRaises(CommandError) as masked_err:
                call_command('runtime_database_grants', '--role', self.role, '--database', self.database,
                             '--database-identity', str(self.options['database_identity']))
        self.assertEqual(str(masked_err.exception),
                         'Runtime database grant check failed (RuntimeError); keep the application stopped.')
        self.assertEqual(history, [])

    def test_a_late_verification_failure_rolls_back_grants(self):
        from .database_grants import runtime_grants, inspect_grants
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute(f'REVOKE INSERT ON public.tenancy_organization FROM {quote(self.role)}')
        missing = inspect_grants(connection, self.role)
        self.assertEqual(missing, [('table', 'tenancy_organization', 'INSERT')])
        with patch('control_plane.database_grants.inspect_grants', side_effect=[missing, missing]):
            with self.assertRaisesMessage(ValueError, 'verification failed'):
                runtime_grants(connection, **self.options, apply=True, operator='grant-operator', reason='Failed final check.')
        self.assertEqual(inspect_grants(connection, self.role), missing)

    def test_excessive_permissions_are_refused_and_not_silently_revoked(self):
        from .database_grants import runtime_grants
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute(f'GRANT UPDATE ON public.tenancy_controlplanedatabaseidentity TO {quote(self.role)}')
        with self.assertRaisesMessage(ValueError, 'excessive table privileges'):
            runtime_grants(connection, **self.options, apply=True, operator='grant-operator', reason='Excess privileges.')
        with connection.cursor() as cursor:
            cursor.execute("SELECT has_table_privilege(%s, 'public.tenancy_controlplanedatabaseidentity', 'UPDATE')", [self.role])
            self.assertTrue(cursor.fetchone()[0])

    def test_role_schema_and_database_administration_privileges_refuse(self):
        from .database_grants import runtime_grants
        quote = connection.ops.quote_name
        changes = (
            (f'ALTER ROLE {quote(self.role)} CREATEDB', f'ALTER ROLE {quote(self.role)} NOCREATEDB'),
            (f'GRANT CREATE ON SCHEMA public TO {quote(self.role)}', f'REVOKE CREATE ON SCHEMA public FROM {quote(self.role)}'),
            (f'GRANT TEMP ON DATABASE {quote(self.database)} TO {quote(self.role)}',
             f'REVOKE TEMP ON DATABASE {quote(self.database)} FROM {quote(self.role)}'),
        )
        for grant, revoke in changes:
            with self.subTest(grant=grant):
                with connection.cursor() as cursor:
                    cursor.execute(grant)
                try:
                    with self.assertRaises(ValueError):
                        runtime_grants(connection, **self.options)
                finally:
                    with connection.cursor() as cursor:
                        cursor.execute(revoke)

    def test_column_only_privileges_refuse_operator_apply_and_runtime_startup(self):
        from .database_grants import runtime_grants, require_runtime_grants
        from testing.edition_test_support import operator_history
        quote = connection.ops.quote_name
        table = 'public.tenancy_controlplanedatabaseidentity'
        history = self.enterContext(operator_history())
        for right, column, option in (
                ('UPDATE', 'identity', ''), ('INSERT', 'identity', ''),
                ('REFERENCES', 'id', ''), ('SELECT', 'identity', ' WITH GRANT OPTION')):
            with self.subTest(right=right, option=option):
                with connection.cursor() as cursor:
                    cursor.execute(f'GRANT {right} ({column}) ON {table} TO {quote(self.role)}{option}')
                try:
                    with self.assertRaisesMessage(ValueError, 'excessive table privileges'):
                        runtime_grants(connection, **self.options, apply=True,
                                       operator='grant-operator', reason='Refuse column privileges.')
                    checked = connection.copy(alias='default')
                    try:
                        with checked.cursor() as cursor:
                            cursor.execute(f'SET ROLE {quote(self.role)}')
                        with self.assertRaisesMessage(ImproperlyConfigured, 'Runtime database privileges'):
                            require_runtime_grants(checked)
                    finally:
                        checked.close()
                    self.assertEqual(history, [])
                    with connection.cursor() as cursor:
                        cursor.execute('SELECT has_column_privilege(%s, %s, %s, %s)',
                                       [self.role, table, column, right + (' WITH GRANT OPTION' if option else '')])
                        self.assertTrue(cursor.fetchone()[0])
                finally:
                    with connection.cursor() as cursor:
                        cursor.execute(f'REVOKE {right} ({column}) ON {table} FROM {quote(self.role)}')

    def test_predefined_operational_role_memberships_are_refused(self):
        from .database_grants import runtime_grants, require_runtime_grants
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute("SELECT rolname FROM pg_roles WHERE left(rolname, 3)='pg_' "
                           "AND rolname<>'pg_database_owner' ORDER BY rolname")
            roles = [row[0] for row in cursor.fetchall()]
        self.assertIn('pg_execute_server_program', roles)
        self.assertIn('pg_read_all_data', roles)
        for role in roles:
            with self.subTest(role=role):
                with connection.cursor() as cursor:
                    cursor.execute(f'GRANT {quote(role)} TO {quote(self.role)}')
                try:
                    with self.assertRaisesMessage(ValueError, 'privileged role'):
                        runtime_grants(connection, **self.options)
                    checked = connection.copy(alias='default')
                    try:
                        with checked.cursor() as cursor:
                            cursor.execute(f'SET ROLE {quote(self.role)}')
                        with self.assertRaisesMessage(ImproperlyConfigured, 'Runtime database privileges'):
                            require_runtime_grants(checked)
                    finally:
                        checked.close()
                finally:
                    with connection.cursor() as cursor:
                        cursor.execute(f'REVOKE {quote(role)} FROM {quote(self.role)}')

    def test_indirect_noninherited_predefined_role_membership_is_refused(self):
        from .database_grants import runtime_grants
        quote = connection.ops.quote_name
        parent = 'ap178_parent_' + uuid4().hex
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE ROLE {quote(parent)} NOLOGIN')
            cursor.execute(f'GRANT pg_execute_server_program TO {quote(parent)}')
            cursor.execute(f'GRANT {quote(parent)} TO {quote(self.role)} WITH INHERIT FALSE')
        try:
            with self.assertRaisesMessage(ValueError, 'privileged role'):
                runtime_grants(connection, **self.options)
        finally:
            with connection.cursor() as cursor:
                cursor.execute(f'REVOKE {quote(parent)} FROM {quote(self.role)}')
                cursor.execute(f'DROP ROLE {quote(parent)}')

    def assert_inventory_refused(self):
        from .database_grants import runtime_grants, require_runtime_grants
        from testing.edition_test_support import operator_history
        history = self.enterContext(operator_history())
        with self.assertRaises(ValueError):
            runtime_grants(connection, **self.options, apply=True,
                           operator='grant-operator', reason='Refuse unrelated database access.')
        checked = connection.copy(alias='default')
        try:
            with checked.cursor() as cursor:
                cursor.execute(f'SET ROLE {connection.ops.quote_name(self.role)}')
            with self.assertRaisesMessage(ImproperlyConfigured, 'Runtime database privileges'):
                require_runtime_grants(checked)
        finally:
            checked.close()
        self.assertEqual(history, [])

    def inventory_schema(self):
        name = 'ap178_scope_' + uuid4().hex
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE SCHEMA {quote(name)}')
        def drop():
            with connection.cursor() as cursor:
                cursor.execute(f'DROP SCHEMA {quote(name)} CASCADE')
        self.addCleanup(drop)
        return name

    def test_unlisted_relations_refuse_without_changing_their_grants(self):
        from .database_grants import inspect_grants
        quote = connection.ops.quote_name
        wrapper, server = 'ap178_fdw_' + uuid4().hex, 'ap178_server_' + uuid4().hex
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE FOREIGN DATA WRAPPER {quote(wrapper)}')
            cursor.execute(f'CREATE SERVER {quote(server)} FOREIGN DATA WRAPPER {quote(wrapper)}')
        def drop_wrapper():
            with connection.cursor() as cursor:
                cursor.execute(f'DROP SERVER {quote(server)} CASCADE')
                cursor.execute(f'DROP FOREIGN DATA WRAPPER {quote(wrapper)}')
        self.addCleanup(drop_wrapper)
        for schema in ('public', self.inventory_schema()):
            for kind, create, drop in (
                    ('table', 'TABLE {target} (id integer, value text)', 'TABLE'),
                    ('partitioned', 'TABLE {target} (id integer) PARTITION BY RANGE (id)', 'TABLE'),
                    ('view', 'VIEW {target} AS SELECT 1 AS id', 'VIEW'),
                    ('materialized', 'MATERIALIZED VIEW {target} AS SELECT 1 AS id', 'MATERIALIZED VIEW'),
                    ('foreign', 'FOREIGN TABLE {target} (id integer) SERVER ' + quote(server), 'FOREIGN TABLE'),
                    ('sequence', 'SEQUENCE {target}', 'SEQUENCE')):
                name = 'tenancy_controlplanedatabaseidentity' if kind == 'table' and schema != 'public' else 'ap178_relation_' + uuid4().hex
                target = quote(schema) + '.' + quote(name)
                with connection.cursor() as cursor:
                    cursor.execute('CREATE ' + create.format(target=target))
                try:
                    # Unrelated objects with no grants are permitted to exist.
                    self.assertEqual(inspect_grants(connection, self.role), [])
                    grants = [('USAGE', '')] if kind == 'sequence' else [('SELECT', '')]
                    if kind == 'table':
                        grants += [(right, '') for right in ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER', 'MAINTAIN')]
                        grants += [('SELECT', ' (value)')]
                    for right, column in grants:
                        with self.subTest(schema=schema, kind=kind, right=right, column=column):
                            object_type = 'SEQUENCE' if kind == 'sequence' else 'TABLE'
                            with connection.cursor() as cursor:
                                cursor.execute(f'GRANT {right}{column} ON {object_type} {target} TO {quote(self.role)}')
                            try:
                                self.assert_inventory_refused()
                                with connection.cursor() as cursor:
                                    if column:
                                        cursor.execute('SELECT has_column_privilege(%s, %s, %s, %s)', [self.role, target, 'value', right])
                                    else:
                                        function = 'has_sequence_privilege' if kind == 'sequence' else 'has_table_privilege'
                                        cursor.execute(f'SELECT {function}(%s, %s, %s)', [self.role, target, right])
                                    self.assertTrue(cursor.fetchone()[0])
                            finally:
                                with connection.cursor() as cursor:
                                    cursor.execute(f'REVOKE {right}{column} ON {object_type} {target} FROM {quote(self.role)}')
                finally:
                    with connection.cursor() as cursor:
                        cursor.execute(f'DROP {drop} {target}')
        # docs/editions.md (amendment of 2026-11-24): an open install from a release with the operator site keeps the admin
        # log with its runtime grants. The open upgrade revokes them on a retired relation that the rules do not
        # list, keeps the table and its rows, and changes no listed relation (the commercial admin log).
        from unittest import mock
        from . import database_grants
        retired, listed = 'ap178_retired_' + uuid4().hex, 'tenancy_organization'
        target = 'public.' + quote(retired)
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE TABLE {target} (id integer GENERATED BY DEFAULT AS IDENTITY, value text)')
            cursor.execute(f"INSERT INTO {target} (value) VALUES ('kept')")
            cursor.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {target} TO {quote(self.role)}')
            cursor.execute("SELECT pg_get_serial_sequence(%s, 'id')", [target])
            sequence = cursor.fetchone()[0]
            cursor.execute(f'GRANT USAGE, SELECT ON SEQUENCE {sequence} TO {quote(self.role)}')
        self.addCleanup(lambda: connection.cursor().execute(f'DROP TABLE IF EXISTS {target}'))
        self.assert_inventory_refused()
        with mock.patch.object(database_grants, 'RETIRED_RELATIONS', (listed, retired, 'ap178_absent')):
            self.assertEqual(database_grants.revoke_retired_relations(connection, self.role), [retired])
        self.assertEqual(inspect_grants(connection, self.role), [])
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT value FROM {target}')
            self.assertEqual(cursor.fetchall(), [('kept',)])
            cursor.execute('SELECT has_table_privilege(%s, %s, %s)', [self.role, 'public.' + listed, 'SELECT'])
            self.assertTrue(cursor.fetchone()[0])
        # Owner decision of 2026-12-01: the open rules give only SELECT on the tables that no open code writes.
        # An open install from a release that gave every write right keeps them, and its sequence rights. The check
        # refuses them as excess. The operator grant step, and after the rollback the Community upgrade's grants step,
        # revoke exactly those rights before the check, and the check passes. A rollback's grant step (the former
        # rules) grants them again, and the grant step of this tree's own edition gives its own rules (a tree with
        # extensions adds them back).
        from testing.edition_test_support import as_open_edition
        from scripts.dezk_open_upgrade import runtime_grant_step
        moved = sorted(database_grants.EXTENSION_WRITE_TABLES)
        former = {name: database_grants.TABLE_RIGHTS for name in database_grants.table_rules()}
        former.update({name: ('SELECT',) for name in database_grants.READ_ONLY})
        def privileges(right):
            with connection.cursor() as cursor:
                cursor.execute('SELECT c.relname FROM pg_class c WHERE c.relname=ANY(%s) '
                               'AND has_table_privilege(%s, c.oid, %s)', [moved, self.role, right])
                tables = sorted(row[0] for row in cursor.fetchall())
                cursor.execute("SELECT count(*) FROM pg_class s JOIN pg_depend d ON d.objid=s.oid "
                               "AND d.refclassid='pg_class'::regclass JOIN pg_class t ON t.oid=d.refobjid "
                               "WHERE t.relname=ANY(%s) AND CASE WHEN s.relkind='S' THEN has_sequence_privilege(%s, s.oid, 'USAGE') END",
                               [moved, self.role])
                return tables, cursor.fetchone()[0]
        with as_open_edition():
            rules = database_grants.table_rules()
            self.assertEqual({name for name, rights in rules.items() if rights == ('SELECT',)},
                             database_grants.READ_ONLY | database_grants.EXTENSION_WRITE_TABLES)
            self.assertFalse({name for name in moved if name.startswith(('auth_', 'django_'))})
            for step in ('install', 'rollback'):
                with patch.object(database_grants, 'table_rules', return_value=former):
                    report = database_grants.runtime_grants(connection, **self.options, apply=True,
                                                            operator='grant-operator', reason=f'Former {step}.')
                    self.assertNotIn('revoked', report)
                    self.assertEqual(inspect_grants(connection, self.role), [])
                self.assertEqual(privileges('INSERT'), (moved, 3))
                with self.assertRaisesMessage(ValueError, 'excessive table privileges'):
                    inspect_grants(connection, self.role)
                if step == 'install':
                    report = database_grants.runtime_grants(connection, **self.options, apply=True,
                                                            operator='grant-operator', reason=f'Upgrade after {step}.')
                    self.assertEqual((report['revoked'], report['missing']), (moved, []))
                else:
                    # The grants step of the Community upgrade (scripts/dezk_open_upgrade.py grant-runtime).
                    report = runtime_grant_step(connection, self.role, self.database)
                    self.assertEqual(report, {'granted': 0, 'revoked': [], 'revoked_writes': moved})
                self.assertEqual(inspect_grants(connection, self.role), [])
                self.assertEqual((privileges('INSERT'), privileges('UPDATE'), privileges('DELETE')), (([], 0),) * 3)
                self.assertEqual(privileges('SELECT')[0], moved)
        database_grants.runtime_grants(connection, **self.options, apply=True, operator='grant-operator',
                                       reason='This edition.')
        self.assertEqual(inspect_grants(connection, self.role), [])

    def test_foreign_routine_public_and_direct_execute_refuse_without_repair(self):
        from .database_grants import inspect_grants
        quote = connection.ops.quote_name
        schema = self.inventory_schema()
        with connection.cursor() as cursor:
            cursor.execute('SELECT has_schema_privilege(%s, %s, %s)', [self.role, schema, 'USAGE'])
            self.assertFalse(cursor.fetchone()[0])
        for kind, definition in (
                ('FUNCTION', "() RETURNS integer LANGUAGE sql AS 'SELECT 1'"),
                ('PROCEDURE', "() LANGUAGE plpgsql AS 'BEGIN NULL; END'")):
            target = quote(schema) + '.' + quote('ap415_routine_' + uuid4().hex)
            with self.subTest(kind=kind):
                with connection.cursor() as cursor:
                    cursor.execute(f'CREATE {kind} {target}{definition}')
                # PostgreSQL defaults to PUBLIC EXECUTE, even without schema USAGE.
                with self.assertRaisesMessage(ValueError, 'foreign user routine'):
                    inspect_grants(connection, self.role)
                self.assert_inventory_refused()
                with connection.cursor() as cursor:
                    cursor.execute('SELECT has_function_privilege(%s, %s, %s)', [self.role, target + '()', 'EXECUTE'])
                    self.assertTrue(cursor.fetchone()[0])
                    cursor.execute(f'REVOKE EXECUTE ON {kind} {target}() FROM PUBLIC')
                self.assertEqual(inspect_grants(connection, self.role), [])
                with connection.cursor() as cursor:
                    cursor.execute(f'GRANT EXECUTE ON {kind} {target}() TO {quote(self.role)}')
                self.assert_inventory_refused()
                with connection.cursor() as cursor:
                    cursor.execute('SELECT has_function_privilege(%s, %s, %s)', [self.role, target + '()', 'EXECUTE'])
                    self.assertTrue(cursor.fetchone()[0])
                    cursor.execute(f'REVOKE EXECUTE ON {kind} {target}() FROM {quote(self.role)}')
                self.assertEqual(inspect_grants(connection, self.role), [])

    def test_foreign_routine_execute_through_inherited_or_noninherited_membership_refuses(self):
        from .database_grants import inspect_grants
        quote = connection.ops.quote_name
        schema = self.inventory_schema()
        target = quote(schema) + '.' + quote('ap415_routine_' + uuid4().hex)
        parent = 'ap415_parent_' + uuid4().hex
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE FUNCTION {target}() RETURNS integer LANGUAGE sql AS \'SELECT 1\'')
            cursor.execute(f'REVOKE EXECUTE ON FUNCTION {target}() FROM PUBLIC')
            cursor.execute(f'CREATE ROLE {quote(parent)} NOLOGIN')
            cursor.execute(f'GRANT EXECUTE ON FUNCTION {target}() TO {quote(parent)}')
        try:
            self.assertEqual(inspect_grants(connection, self.role), [])
            for inherited in (True, False):
                with self.subTest(inherited=inherited):
                    with connection.cursor() as cursor:
                        cursor.execute(f'GRANT {quote(parent)} TO {quote(self.role)} WITH INHERIT {str(inherited).upper()}')
                        cursor.execute('SELECT has_function_privilege(%s, %s, %s)', [self.role, target + '()', 'EXECUTE'])
                        self.assertEqual(cursor.fetchone()[0], inherited)
                    self.assert_inventory_refused()
                    with connection.cursor() as cursor:
                        cursor.execute('SELECT has_function_privilege(%s, %s, %s)', [parent, target + '()', 'EXECUTE'])
                        self.assertTrue(cursor.fetchone()[0])
                        cursor.execute(f'REVOKE {quote(parent)} FROM {quote(self.role)}')
            self.assertEqual(inspect_grants(connection, self.role), [])
        finally:
            with connection.cursor() as cursor:
                cursor.execute(f'DROP OWNED BY {quote(parent)}')
                cursor.execute(f'DROP ROLE {quote(parent)}')

    def test_inaccessible_foreign_routine_allows_public_and_builtin_calls(self):
        from .database_grants import inspect_grants, require_runtime_grants
        quote = connection.ops.quote_name
        schema = self.inventory_schema()
        name = 'ap415_routine_' + uuid4().hex
        own = 'public.' + quote(name)
        foreign = quote(schema) + '.' + quote(name)
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE FUNCTION {own}() RETURNS integer LANGUAGE sql AS \'SELECT 7\'')
            cursor.execute(f'CREATE FUNCTION {foreign}() RETURNS integer LANGUAGE sql AS \'SELECT 8\'')
            cursor.execute(f'REVOKE EXECUTE ON FUNCTION {foreign}() FROM PUBLIC')
        def drop_own():
            with connection.cursor() as cursor:
                cursor.execute(f'DROP FUNCTION {own}()')
        self.addCleanup(drop_own)
        self.assertEqual(inspect_grants(connection, self.role), [])
        checked = connection.copy(alias='default')
        try:
            with checked.cursor() as cursor:
                cursor.execute(f'SET ROLE {quote(self.role)}')
            require_runtime_grants(checked)
            with checked.cursor() as cursor:
                cursor.execute(f'SELECT {own}(), pg_catalog.abs(-3)')
                self.assertEqual(cursor.fetchone(), (7, 3))
        finally:
            checked.close()

    def test_other_schema_privileges_and_ownership_refuse(self):
        from .database_grants import inspect_grants
        schema = self.inventory_schema()
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_user')
            owner = cursor.fetchone()[0]
        for grantee in (self.role, 'PUBLIC'):
            for right in ('USAGE', 'CREATE'):
                with self.subTest(grantee=grantee, right=right):
                    target_role = 'PUBLIC' if grantee == 'PUBLIC' else quote(grantee)
                    with connection.cursor() as cursor:
                        cursor.execute(f'GRANT {right} ON SCHEMA {quote(schema)} TO {target_role}')
                    try:
                        self.assert_inventory_refused()
                        with connection.cursor() as cursor:
                            cursor.execute('SELECT has_schema_privilege(%s, %s, %s)', [self.role, schema, right])
                            self.assertTrue(cursor.fetchone()[0])
                    finally:
                        with connection.cursor() as cursor:
                            cursor.execute(f'REVOKE {right} ON SCHEMA {quote(schema)} FROM {target_role}')
        with connection.cursor() as cursor:
            cursor.execute(f'ALTER SCHEMA {quote(schema)} OWNER TO {quote(self.role)}')
        try:
            self.assert_inventory_refused()
        finally:
            with connection.cursor() as cursor:
                cursor.execute(f'ALTER SCHEMA {quote(schema)} OWNER TO {quote(owner)}')
        self.assertEqual(inspect_grants(connection, self.role), [])

    def test_unlisted_ownership_public_and_role_membership_access_refuse(self):
        from .database_grants import inspect_grants
        quote = connection.ops.quote_name
        parent = 'ap178_parent_' + uuid4().hex
        target = 'public.' + quote('ap178_other_' + uuid4().hex)
        schema = self.inventory_schema()
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_user')
            owner = cursor.fetchone()[0]
            cursor.execute(f'CREATE ROLE {quote(parent)} NOLOGIN')
            cursor.execute(f'CREATE TABLE {target} (value text)')
        try:
            for inherit in (True, False):
                with self.subTest(inherit=inherit):
                    with connection.cursor() as cursor:
                        cursor.execute(f'GRANT {quote(parent)} TO {quote(self.role)} WITH INHERIT {str(inherit).upper()}')
                        cursor.execute(f'GRANT SELECT ON {target} TO {quote(parent)}')
                    try:
                        self.assert_inventory_refused()
                        with connection.cursor() as cursor:
                            cursor.execute('SELECT has_table_privilege(%s, %s, %s)', [parent, target, 'SELECT'])
                            self.assertTrue(cursor.fetchone()[0])
                            cursor.execute(f'REVOKE SELECT ON {target} FROM {quote(parent)}')
                            cursor.execute(f'GRANT CREATE ON SCHEMA {quote(schema)} TO {quote(parent)}')
                        self.assert_inventory_refused()
                    finally:
                        with connection.cursor() as cursor:
                            cursor.execute(f'REVOKE SELECT ON {target} FROM {quote(parent)}')
                            cursor.execute(f'REVOKE CREATE ON SCHEMA {quote(schema)} FROM {quote(parent)}')
                            cursor.execute(f'REVOKE {quote(parent)} FROM {quote(self.role)}')
            with connection.cursor() as cursor:
                cursor.execute(f'GRANT SELECT ON {target} TO PUBLIC')
            try:
                self.assert_inventory_refused()
            finally:
                with connection.cursor() as cursor:
                    cursor.execute(f'REVOKE SELECT ON {target} FROM PUBLIC')
            with connection.cursor() as cursor:
                cursor.execute(f'ALTER TABLE {target} OWNER TO {quote(self.role)}')
            try:
                self.assert_inventory_refused()
            finally:
                with connection.cursor() as cursor:
                    cursor.execute(f'ALTER TABLE {target} OWNER TO {quote(owner)}')
            self.assertEqual(inspect_grants(connection, self.role), [])
            app = self.application()
            self.assertTrue(app.execute('SELECT current_database(), count(*) FROM pg_catalog.pg_class').fetchone()[1])
            app.close()
        finally:
            with connection.cursor() as cursor:
                cursor.execute(f'DROP TABLE {target}')
                cursor.execute(f'DROP OWNED BY {quote(parent)}')
                cursor.execute(f'DROP ROLE {quote(parent)}')
