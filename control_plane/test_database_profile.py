"""Profile, source selection and real connection identity refusal checks."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4
from unittest.mock import patch
from datetime import datetime, timezone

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
        app.close()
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
                self.assertEqual(privileges('INSERT'), (moved, 4))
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


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
# The release-skills traceback of Community round 14; the last 300 characters start inside a frame line.
NOT_FOUND = "FileNotFoundError: [Errno 2] No such file or directory: '/var/lib/dezk/state/skills/seeds'"
TRACEBACK = ('Traceback (most recent call last):\n' + ''.join(
    f'  File "/usr/lib/python3.14/pathlib/__init__.py", line {836 + n}, in iterdir\n    with os.scandir(root) as it:\n'
    for n in range(6)) + NOT_FOUND + '\n')


def shell_function(text, name):
    """One shell function of a script, with its closing line."""
    return text[text.index(f'{name}() {{'):text.index('\n}\n', text.index(f'{name}() {{')) + 3]


class CommunityUpgradeTests(SimpleTestCase):
    """The Community Edition upgrade (scripts/dezk_open_upgrade.py, scripts/upgrade_steps.py) and the upgrade and rerun
    steps of its installer (scripts/dezk_community_install.sh). Each host and database command is a fake: these tests
    change no database, service or host file. The public tree holds them (Community hardening X2)."""

    def test_rollback_restores_into_a_fresh_database(self):
        # A rollback restores into a fresh database, then swaps names; a failure before the
        # swap leaves the real database and drops the scratch copy.
        import contextlib
        import fcntl
        import hashlib
        import io
        import re
        import signal
        import subprocess
        import sys
        from types import SimpleNamespace
        self.enterContext(patch.object(sys, 'path', [str(SCRIPTS), *sys.path]))
        from scripts import upgrade_steps
        from scripts.upgrade_steps import StepRefused, restore_fresh
        # docs/editions.md: the open upgrade records only the open steps, and the open journal refuses another one.
        community_steps = set(re.findall(r"(?:journal\.record|note)\('([^']+)'", (SCRIPTS / 'dezk_open_upgrade.py').read_text()))
        self.assertEqual(community_steps, set(upgrade_steps.STEPS + upgrade_steps.PHASES))
        with self.assertRaisesRegex(StepRefused, 'Unknown upgrade journal step'):
            upgrade_steps.Journal(Path(self.enterContext(TemporaryDirectory())) / 'journal.jsonl').record('rehearse', 'succeeded')
        calls, fail, existing = [], {}, set()

        def client(tool, *arguments, stdin=None):
            calls.append((tool, arguments[-1]))
            code = 1 if fail.get(tool) and fail[tool] in arguments[-1] else 0
            name = re.search("datname = '([a-z0-9_]+)'", arguments[-1])
            out = (b'1' if name and name[1] in existing else b'0') if 'count(*)' in arguments[-1] else b'owner_x'
            return SimpleNamespace(returncode=code, stdout=out, stderr=b'refused')
        dump = Path(self.enterContext(TemporaryDirectory())) / 'capture.dump'
        dump.write_bytes(b'dump')
        self.assertEqual(restore_fresh(database='cp', scratch='cp_restore', kept='cp_replaced', client=client,
                                       dump_path=dump), 'cp_replaced')
        renames = [statement for tool, statement in calls if tool == 'psql' and 'RENAME' in statement]
        self.assertEqual(renames, ['ALTER DATABASE cp RENAME TO cp_replaced', 'ALTER DATABASE cp_restore RENAME TO cp'])
        self.assertIn(('createdb', 'cp_restore'), calls)
        self.assertNotIn('dropdb', [tool for tool, _ in calls])
        for broken in ({'pg_restore': 'cp_restore'}, {'psql': 'cp_restore RENAME TO cp'}):
            calls.clear(); fail.clear(); fail.update(broken)
            with self.subTest(broken=broken), self.assertRaises(StepRefused):
                restore_fresh(database='cp', scratch='cp_restore', kept='cp_replaced', client=client, dump_path=dump)
            self.assertEqual(calls[-1], ('dropdb', 'cp_restore'))
            if 'psql' in broken:  # the real database got its name back
                self.assertIn(('psql', 'ALTER DATABASE cp_replaced RENAME TO cp'), calls)
        # Community hardening B6: a database that has the scratch or the kept name refuses the restore, and the restore
        # drops only the scratch database that it created: not one that createdb refused.
        for name, broken in (('cp_restore', {}), ('cp_replaced', {}), (None, {'createdb': 'cp_restore'})):
            calls.clear(); fail.clear(); fail.update(broken); existing.clear(); existing.add(name)
            with self.subTest(existing=name, broken=broken), self.assertRaisesRegex(
                    StepRefused, f'The database {name} already exists' if name else 'could not be created'):
                restore_fresh(database='cp', scratch='cp_restore', kept='cp_replaced', client=client, dump_path=dump)
            self.assertNotIn('dropdb', [tool for tool, _ in calls])
        # A Community Edition upgrade captures, migrates and switches community.env to the new release;
        # a failed migration restores the capture into a fresh database and the previous release serves again.
        import json
        import shutil
        import dezk_open_upgrade as community
        from workspaces.volume_space import SpaceRefused
        root = Path(self.enterContext(TemporaryDirectory()))
        for commit in ('a' * 40, 'b' * 40):
            (root / commit / 'source/.venv/bin').mkdir(parents=True)
            (root / commit / 'source/.venv/bin/python').touch()
            (root / commit / '.ready').write_text(commit[0] * 64 + '\n')
        state = root / 'state'
        (state / 'profiles').mkdir(parents=True)
        (state / 'pins').mkdir()
        identity = str(uuid4())
        control = {'database': 'dezk_community', 'user': 'runtime_x', 'port': 55432,
                   'host': '127.0.0.1', 'database_identity': identity}
        from workspaces import runtime_postgresql_primitives as primitives, runtime_postgresql_profile as profiles
        from scripts.connector_database_launcher import SELECTION_MARKERS
        from dezk_open import open_start_arguments
        from workspaces.firecracker import ProviderDenied
        from workspaces.network_observation_selection import canonical
        from workspaces.web_search_cap_selection import FIELDS as connector_fields
        service_uid = os.getuid() or 50231
        private = primitives._private
        def fixture_private(info, *, directory=False, owner_uid=0):
            self.assertIn(owner_uid, (0, service_uid))
            return private(info, directory=directory, owner_uid=os.getuid())
        self.enterContext(patch.object(primitives, '_private', fixture_private))
        self.enterContext(patch.object(profiles, '_private', fixture_private))
        self.enterContext(patch.object(profiles, '_ca', side_effect=str))
        self.enterContext(patch('os.geteuid', return_value=0))
        connectors = state / 'connector'
        connectors.mkdir()
        connector_ids = {name: (str(uuid4()), str(uuid4())) for name in SELECTION_MARKERS}

        def write_record(path, value):
            path.write_bytes(canonical(value))
            path.chmod(0o600)

        def connector_pins():
            for provider, marker in SELECTION_MARKERS.items():
                identity, store = connector_ids[provider]
                budget = root / 'budgets' / f'{identity}-{store}-1'
                budget.mkdir(mode=0o700, parents=True, exist_ok=True)
                slots = [budget / str(slot) for slot in range(2)]
                for slot in slots:
                    slot.touch(mode=0o600)
                path = state / 'profiles' / f'connector-{provider}.json'
                document = dict(schema=1, service='connector-call-log', schema_version=2,
                                database='dezk_community', user=provider.replace('-', '_') + '_role',
                                host='127.0.0.1', port=55432, password=provider * 12, sslrootcert=str(root / 'ca'),
                                database_identity=identity, store=store, epoch=1, budget_directory=str(budget))
                write_record(path, document)
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                selected = {key: document[key] for key in connector_fields}
                binding = dict(selected, budget_directory=str(budget),
                               budget_identity=[[p.stat().st_dev, p.stat().st_ino] for p in [budget, *slots]])
                write_record(state / 'pins' / f'connector-{provider}-launch.json',
                             dict(schema=1, service='connector-call-log', provider=provider, operator='test',
                                  runtime_profile=str(path), profile_sha256=digest, binding=binding))
                state_paths = dict(quota=str(connectors / ('quota-mcp.db' if provider == 'mcp' else 'web-search-cap.db')),
                                   call_log=str(connectors / f'connector-calls-{provider}.db'))
                if provider == 'mcp':
                    state_paths['operations'] = str(connectors / 'mcp-write-approvals/mcp-writes.db')
                    marker_fields = dict(service='connector-bookkeeping', provider=provider, paths=state_paths)
                else:
                    marker_fields = dict(service=provider, **state_paths)
                write_record(connectors / marker, dict(schema=1, service_uid=service_uid, profile_sha256=digest,
                                                       binding=selected, **marker_fields))

        def world(**changes):
            """The state root's selected profiles and pins; B7 reads only these. `changes` breaks one of them."""
            shutil.rmtree(state / 'profiles'); shutil.rmtree(state / 'pins')
            (state / 'profiles').mkdir(); (state / 'pins').mkdir()
            controller = {'database': 'dezk_community', 'user': 'controller_x', 'port': 55432, 'host': '127.0.0.1'}
            for name, document, pin in (('control-plane', control, 'control-plane-baseline.json'),
                                        ('controller-admission', controller, 'controller-admission-launch.json')):
                path = state / 'profiles' / f'{name}.json'
                (state / 'pins' / pin).write_text(json.dumps({
                    'schema': 1, 'service': name, 'runtime_profile': str(path),
                    'profile_sha256': hashlib.sha256(json.dumps(document).encode()).hexdigest()}))
            (state / 'profiles/control-plane.json').write_text(json.dumps({**control, **changes.get('control', {})}))
            if changes.get('controller', '') is not None:
                (state / 'profiles/controller-admission.json').write_text(changes.get('controller') or json.dumps(controller))
            connector_pins()
            if changes.get('connector'):
                connector = state / 'profiles/connector-mcp.json'
                connector.write_text(json.dumps({'database': 'dezk_other', 'user': 'connector_x', 'port': 55432, 'host': '127.0.0.1'}))
            # The former upgrade added each profile of the folder with the same port.
            (state / 'profiles/stray.json').write_text(json.dumps({'database': 'someone_else', 'user': 'x', 'port': 55432}))
            (state / 'profiles/broken.json').write_text('{')
            (state / 'world.postgresql-selected').write_text('previous selection')
            (state / 'pins/control-plane-database.json').write_text(json.dumps(
                {'schema': 1, 'backend': 'postgresql', 'database': 'dezk_community', 'database_identity': identity}))
        config = root / 'community.env'
        before = (f'DEZK_RELEASE={root}/{"a" * 40}/source\nDEZK_RUN_PARENT=/var/lib/dezk/run\n'
                  f'DEZK_OPTIONS="--state-root {state} --desktop-artifacts {root}/{"a" * 40}/artifacts --port 18443"\n')
        host, kept, run_root = root / 'host', root / 'kept', root / 'run-root'
        steps, broken, live, at_start, starts = [], set(), {}, [], iter(range(1000))

        def run(argv, **_):
            text = ' '.join(map(str, argv))
            step = str(argv[-1]) if argv[-1] in ('plan', 'grant') else next((word for word in (
                'pg_dump', 'classify_release_migrations', ' migrate --noinput', 'grant-runtime', 'check-staged',
                'release-skills') if word in text), None)
            if argv[0] == 'systemctl' and argv[1] in ('start', 'stop', 'daemon-reload', 'enable', 'disable'):
                step = ' '.join(argv[:2]) + ('' if argv[-1] in (community.UNIT, 'daemon-reload') else ' ' + argv[-1])
                if '--now' in argv:
                    self.assertTrue(live.get('activated'))
            if step == 'pg_dump':
                _.get('stdout').write(b'captured database')
                live['dump_file'] = os.fstat(_['stdout'].fileno())
            if argv[0] == '/usr/bin/sync':
                step = 'persist capture'
                folder = Path(argv[-1])
                self.assertEqual(argv[1], '--file-system')
                self.assertEqual((folder / 'dezk_community.dump').read_bytes(), b'captured database')
                self.assertTrue((folder / 'run.json').is_file())
                self.assertEqual((folder / 'community.env').read_text(), before)
                markers = json.loads((folder / 'markers/manifest.json').read_text())
                self.assertEqual((folder / 'markers' / markers['world.postgresql-selected']['copy']).read_text(), 'previous selection')
            if step:
                steps.append(step.strip())
            if step == ' migrate --noinput':
                (state / 'pins/run.json').write_text('{"run": "migrated"}')
            if step in live.get('signals', {}):  # X1: a stop signal arrives during this step
                os.kill(os.getpid(), live['signals'].pop(step))
                if step == 'pg_dump':
                    steps.append('pg_dump returned')
            if step == 'systemctl start':
                # The start script writes the run root of the start. The previous release prints the former ready
                # line, so its run root holds the access file (S4).
                run = root / 'runs' / str(next(starts))
                run.mkdir(parents=True)
                run_root.write_text(f'{run}\n')
                if 'b' * 40 not in config.read_text():
                    (run / 'interactive.json').touch()
                at_start.append(sorted((path.name, path.read_text()) for path in host.iterdir()))
            out = {'classify_release_migrations': json.dumps({'format': 'agent-platform.release-migration-class.v1',
                                                              'dropped_rows': [], 'added_rows': []}),
                   'plan': '[]', 'grant': '[]', 'grant-runtime': '{"granted": 0, "role": "runtime_x"}',
                   'release-skills': '{"kept": 3, "left_out": [], "published": ["agent-todo"]}'}.get(step, '')
            if 'journalctl' in text:
                self.assertIn('_UID=0', argv)
                out = (f'Dezk is ready. Run root: {run_root.read_text().strip()}' if 'b' * 40 in config.read_text()
                       else 'Chat demo is ready.')
            elif 'ActiveState' in text:
                out = 'ActiveState=active\nNRestarts=0' if steps[-1] == 'systemctl start' else 'ActiveState=inactive\nNRestarts=0'
            elif community.IDENTITY_SQL in text:
                out = live.get('identity', identity)
            elif 'pg_database_size' in text:
                out = '1048576'
            elif 'data_directory' in text:
                out = str(root)
            binary = 'runuser' in text
            # A failed release-skills prints a traceback; its last line is the reason.
            error = (TRACEBACK if step == 'release-skills' else 'refused')
            return SimpleNamespace(returncode=1 if step in broken else 0, stdout=out.encode() if binary else out,
                                   stderr=error.encode() if binary else error)
        guard = SimpleNamespace(configuration=lambda rule: {}, configuration_check=lambda value: {})
        record = community.Journal.record
        real_fsync = os.fsync
        original_unlink = Path.unlink

        def unlink(path, *args, **kwargs):
            if live.get('activated') and path.name.startswith('.dezk-upgrade-'):
                if 'target removal' in broken:
                    raise OSError(5, 'temporary target removal failed')
                if 'target signal' in broken:
                    os.kill(os.getpid(), signal.SIGTERM)
            return original_unlink(path, *args, **kwargs)

        real_directory_sync = community.sync_directory
        def directory_sync(folder):
            journal = folder / 'journal.jsonl'
            if ('terminal directory sync' in broken and journal.is_file() and not (folder / 'pending').exists()
                    and ('activate', 'succeeded') in [(r['step'], r['outcome']) for r in community.Journal(journal).rows()]):
                raise OSError(5, 'terminal directory sync failed')
            return real_directory_sync(folder)

        def fsync(fd):
            if 'dump writeback' in broken and 'dump_file' in live and os.path.samestat(os.fstat(fd), live['dump_file']):
                raise OSError(28, 'No space left on device')
            return real_fsync(fd)

        def journal(self, step, outcome, **detail):
            if outcome == 'failed' and 'journal' in broken:  # B11: the journal volume is full
                raise OSError(28, 'No space left on device')
            if (step, outcome) == ('activate', 'succeeded') and 'activation journal' in broken:
                raise OSError(28, 'No space left on device')
            result = record(self, step, outcome, **detail)
            if (step, outcome) == ('activate', 'succeeded'):
                live['activated'] = True
            if (step, outcome) == ('activate', 'succeeded') and 'commit signal' in broken:
                os.kill(os.getpid(), signal.SIGTERM)
            return result

        ticks = iter(range(1_800_000_000, 1_900_000_000, 10))  # A new operation folder name for each upgrade.

        def upgrade(name, **options):
            return community.Upgrade(source=root / ('b' * 40) / 'source', config=config, upgrades=root / ('upgrades-' + name),
                                     sleep=lambda _: None, now=lambda: next(ticks), lock=root / 'lock',
                                     postgres_home=root, host_files=kept, run_root=run_root,
                                     **{'space': lambda *_: None, 'run': run, **options})

        def execute(name, failing=(), *, console=None, new_timer=False, **options):
            """One upgrade with the host files that the installer kept: the previous start script, and no timer."""
            shutil.rmtree(host, ignore_errors=True); shutil.rmtree(kept, ignore_errors=True)
            host.mkdir(); kept.mkdir()
            (host / 'start').write_text('new start\n'); (host / 'expiry.timer').write_text('new timer\n')
            (kept / '0').write_text('previous start\n')
            timer_state = 'absent\tinactive' if new_timer else 'absent'
            (kept / 'manifest').write_text(f'unit\tdezk-community.service\tenabled\nunit\tdezk-community-expiry.timer\t{timer_state}\n'
                                           f'file\t{host}/start\t0\nabsent\t{host}/expiry.timer\n')
            config.write_text(before)
            live.pop('activated', None)
            (state / 'pins/run.json').write_text('{"run": "before"}')
            steps.clear(); broken.clear(); broken.update(failing); at_start.clear()
            item = upgrade(name, **options)
            warning = io.StringIO()
            with patch('os.geteuid', return_value=0), patch('shutil.chown'), \
                    patch('os.fsync', side_effect=fsync), patch.object(Path, 'unlink', unlink), \
                    patch.object(community, 'sync_directory', directory_sync), \
                    patch.object(community, 'ConfigurationGuard', return_value=guard), \
                    patch.object(community.Journal, 'record', journal), \
                    patch.object(community, 'restore_fresh', side_effect=lambda **kw: steps.append('restore') or kw['kept']), \
                    contextlib.redirect_stderr(warning), contextlib.redirect_stdout(console or io.StringIO()):
                status = item.execute()
            rows = [(row['step'], row['outcome']) for row in community.Journal(item.root / 'journal.jsonl').rows()]
            return item, status, rows, warning.getvalue()
        world()
        checks = ['check-staged', 'check-staged']
        put_back = ['systemctl disable dezk-community-expiry.timer', 'systemctl stop dezk-community-expiry.timer',
                    'systemctl daemon-reload', 'systemctl enable']
        previous_files = [('start', 'previous start\n')]
        for failing in ((), (' migrate --noinput',), ('classify_release_migrations',), ('release-skills',),
                        ('check-staged',), (' migrate --noinput', 'journal'), ('SIGTERM',),
                        ('dump writeback',), ('persist capture',)):
            if 'SIGTERM' in failing:
                # X1: SIGTERM in the capture rolls back, and a SIGINT in the rollback does not stop it.
                live['signals'] = {'pg_dump': signal.SIGTERM, 'systemctl daemon-reload': signal.SIGINT}
            item, status, rows, warning = execute(''.join(failing).replace(' ', '-'), failing)
            with self.subTest(failing=failing):
                if failing == ('release-skills',):
                    # The release serves, but the upgrade says that its skills are not published, and how to
                    # publish them, and exits 3; it does not roll back.
                    self.assertEqual(status, community.EXIT_SKILLS_NOT_PUBLISHED)
                    self.assertEqual(rows[-2:], [('activate', 'succeeded'), ('release-skills', 'failed')])
                    self.assertIn(f'DEZK_RELEASE={root}/{"b" * 40}/source', config.read_text())
                    self.assertIn('WARNING: the release skills were not published: ' + NOT_FOUND + '\n', warning)
                    self.assertEqual(community.Journal(item.root / 'journal.jsonl').rows()[-1]['reason'], NOT_FOUND)
                    self.assertIn('scripts/dezk_open.py release-skills --state-root', warning)
                    continue
                self.assertEqual(status, 1 if failing else 0, warning)
                self.assertNotIn('WARNING', warning)
                if not failing:
                    self.assertEqual((item.root / 'dezk_community.dump').stat().st_mode & 0o777, 0o600)
                    self.assertEqual(steps, [*checks, 'systemctl stop', 'pg_dump', 'persist capture', 'classify_release_migrations',
                                             'migrate --noinput', 'plan', 'plan', 'grant', 'grant-runtime',
                                             'systemctl start', 'release-skills'])
                    # After the activation the new release holds its platform skill seeds, as an install does.
                    self.assertEqual(rows[-2:], [('activate', 'succeeded'), ('release-skills', 'succeeded')])
                    self.assertIn(f'--desktop-artifacts {root}/{"b" * 40}/artifacts', config.read_text())
                    self.assertIn(f'DEZK_RELEASE={root}/{"b" * 40}/source', config.read_text())
                    # B7: only the databases of the selected profiles; S4: the ready line names this start's run root.
                    self.assertEqual(community.Journal(item.root / 'journal.jsonl').rows()[0]['databases'], ['dezk_community'])
                    self.assertEqual(sorted(path.name for path in host.iterdir()), ['expiry.timer', 'start'])
                    continue
                self.assertEqual(config.read_text(), before)
                self.assertEqual((state / 'pins/run.json').read_text(), '{"run": "before"}')
                # B5: the previous host files and their enablement are back, and systemd reloaded, before the start.
                self.assertEqual(sorted(path.name for path in host.iterdir()), ['start'])
                self.assertEqual(rows[-1], ('rollback', 'succeeded'))
                if failing == ('check-staged',):
                    # S7: a staged release that fails its check refuses in the preflight; the service never stopped.
                    self.assertEqual(steps, ['check-staged', *put_back])
                    self.assertEqual(rows, [('preflight', 'failed'), ('activate', 'failed'), ('rollback', 'succeeded')])
                    self.assertIn('The service was not stopped', warning)
                    continue
                self.assertEqual(at_start[-1], previous_files)
                self.assertEqual(steps[-len(put_back) - 1:], [*put_back, 'systemctl start'])
                if failing == ('classify_release_migrations',):
                    # S2: a review refusal only read, so no database is restored.
                    self.assertNotIn('restore', steps)
                    self.assertEqual(rows[-3:], [('migrate', 'failed'), ('activate', 'failed'), ('rollback', 'succeeded')])
                elif failing in (('dump writeback',), ('persist capture',)):
                    self.assertNotIn('classify_release_migrations', steps)
                    self.assertNotIn('migrate --noinput', steps)
                    self.assertNotIn('restore', steps)
                    self.assertNotIn(('capture', 'succeeded'), rows)
                    self.assertEqual(rows[-3:], [('capture', 'failed'), ('activate', 'failed'), ('rollback', 'succeeded')])
                    self.assertIn('The upgrade failed at capture', warning)
                elif failing == ('SIGTERM',):
                    self.assertEqual(steps[2:6], ['systemctl stop', 'pg_dump', 'pg_dump returned', 'systemctl stop'])
                    self.assertEqual(rows[-3:], [('capture', 'failed'), ('activate', 'failed'), ('rollback', 'succeeded')])
                    self.assertIn('The upgrade failed at capture: The upgrade received SIGTERM.', warning)
                    self.assertEqual(live['signals'], {})
                else:
                    self.assertEqual(steps[-8:], ['migrate --noinput', 'systemctl stop', 'restore', *put_back, 'systemctl start'])
                    if 'journal' in failing:
                        # B11: the failure rows could not be written; the rollback ran all the same and said so.
                        self.assertNotIn(('migrate', 'failed'), rows)
                        self.assertIn('The journal could not record migrate failed', warning)
                        self.assertIn('The previous release ' + 'a' * 40 + ' serves again', warning)
                    else:
                        self.assertEqual(rows[-3:], [('migrate', 'failed'), ('activate', 'failed'), ('rollback', 'succeeded')])
        # B7, B11: each refusal of the preflight comes before the stop: a missing or malformed selected profile, a
        # connector profile that differs from its pin, another database or identity than the install pinned, and too
        # little space for the capture.
        def full(*_):
            raise SpaceRefused('The database capture needs 9.0 GiB and must leave 2.0 GiB free, but the volume has 1.0 GiB free.')
        def shared_space(path, needed, action):
            if needed > 1048576:
                raise SpaceRefused('The shared volume cannot hold both copies.')

        for case, changes, options, refusal in (
                ('no controller profile', {'controller': None}, {}, 'controller-admission.json is missing or malformed'),
                ('malformed controller profile', {'controller': '{"database": 1}'}, {}, 'controller-admission.json is malformed'),
                ('connector profile changed', {'connector': True}, {}, 'differs from its pin'),
                ('other pinned database', {'control': {'database': 'dezk_old'}}, {}, 'names another database than the install pinned'),
                ('other role', {'control': {'user': 'another_login'}}, {}, 'differs from its pin'),
                ('other controller database', {'controller': json.dumps(
                    {'database': 'other_database', 'user': 'controller_x', 'port': 55432, 'host': '127.0.0.1'})}, {}, 'differs from its pin'),
                ('same filesystem', {}, {'space': shared_space}, 'shared volume cannot hold both copies'),
                ('other identity', {'identity': str(uuid4())}, {}, 'has another identity than the install pinned'),
                ('no space', {}, {'space': full}, 'The database capture needs 9.0 GiB')):
            world(**{key: value for key, value in changes.items() if key != 'identity'})
            live['identity'] = changes.get('identity', identity)
            item, status, rows, warning = execute(case.replace(' ', '-'), **options)
            with self.subTest(case=case):
                self.assertEqual((status, rows[0]), (1, ('preflight', 'failed')), warning)
                self.assertIn(refusal, warning)
                self.assertEqual(steps, put_back)
        world()
        live.pop('identity')
        # The optional members may select a second local database. An edited profile is refused before it is used.
        inspect = upgrade('profile-pins')
        inspect.state = state
        for member, filename in (('browser-execution', 'browser-execution-database.json'),
                                 ('network-observation', 'network-observation-launch.json'), ('alert-notifier', 'alert-database.json')):
            world()
            profile = state / 'profiles' / f'{member}.json'
            value = {'database': 'dezk_service', 'user': 'service_role', 'host': '127.0.0.1', 'port': 55432}
            profile.write_text(json.dumps(value))
            digest = hashlib.sha256(profile.read_bytes()).hexdigest()
            receipt = {'fresh': {'profile_sha256': digest}}
            pin = ({'profile_path': str(profile), 'selection_sha256': hashlib.sha256(canonical(receipt)).hexdigest()}
                   if member == 'alert-notifier' else {'runtime_profile': str(profile), 'profile_sha256': digest})
            (state / 'pins' / filename).write_text(json.dumps({'service': member, **pin}))
            with self.subTest(profile=member), patch('workspaces.alert_selection.selection', return_value=receipt):
                inspect.select_databases()
                self.assertEqual(inspect.databases, ['dezk_community', 'dezk_service'])
                profile.write_text(json.dumps({**value, 'database': 'other_world'}))
                with self.assertRaisesRegex(community.UpgradeFailed, 'differs from its pin'):
                    inspect.select_databases()
        world()
        with self.subTest(case='activation journal is full'):
            item, status, rows, _ = execute('terminal-journal', ('activation journal',))
            self.assertEqual((status, rows[-1], config.read_text()), (1, ('rollback', 'succeeded'), before))
            self.assertEqual(at_start[-1], previous_files)
        for fault in ('terminal directory sync', 'commit signal', 'target signal', 'target removal'):
            with self.subTest(committed=fault):
                item, status, rows, warning = execute('committed-' + fault.replace(' ', '-'), (fault, 'journal'))
                self.assertIn(('activate', 'succeeded'), rows)
                self.assertNotIn('restore', steps)
                self.assertFalse(any(step == 'rollback' for step, _ in rows))
                self.assertIn(f'DEZK_RELEASE={root}/{"b" * 40}/source', config.read_text())
                self.assertEqual(status, 0 if fault == 'commit signal' else 4)
                if fault != 'commit signal':
                    self.assertIn('serves', warning)
                    self.assertEqual(community.unfinished_upgrade(item.upgrades), item.root)
        for timer_failure in (False, True):
            timer_step = 'systemctl enable dezk-community-expiry.timer'
            with self.subTest(new_timer_failure=timer_failure):
                item, status, rows, _ = execute('new-timer-' + str(timer_failure),
                                                (timer_step,) if timer_failure else (), new_timer=True)
                self.assertIn(('activate', 'succeeded'), rows)
                self.assertIn(timer_step, steps)
                self.assertNotIn('restore', steps)
                self.assertEqual((status, (item.root / 'pending').exists()), (4 if timer_failure else 0, timer_failure))
                self.assertEqual(community.unfinished_upgrade(item.upgrades), item.root if timer_failure else None)
        for fault in ('duplicate', 'unknown', 'missing', 'provider', 'extra-key', 'marker', 'marker-bytes', 'budget',
                      'flattened-budget', 'stale'):
            world()
            pin = state / 'pins/connector-mcp-launch.json'
            value = json.loads(pin.read_text())
            if fault in ('duplicate', 'unknown'):
                write_record(state / 'pins/connector-other-launch.json', value if fault == 'duplicate' else
                             {**value, 'provider': 'other'})
            elif fault == 'missing':
                pin.unlink()
            elif fault == 'marker':
                (connectors / SELECTION_MARKERS['mcp']).unlink()
            elif fault == 'marker-bytes':
                path = connectors / SELECTION_MARKERS['mcp']
                path.write_bytes(path.read_bytes() + b'\n')
            elif fault == 'provider':
                write_record(pin, {**value, 'provider': 'web-search'})
            elif fault == 'extra-key':
                write_record(pin, {**value, 'another_selection': True})
            elif fault in ('budget', 'flattened-budget'):
                identity_pairs = value['binding']['budget_identity']
                if fault == 'budget':
                    identity_pairs[0][1] += 1
                else:
                    value['binding']['budget_identity'] = [inode for _, inode in identity_pairs]
                write_record(pin, value)
            else:
                path = Path(value['runtime_profile'])
                write_record(path, {**json.loads(path.read_text()), 'database': 'another_install'})
                value['binding']['database'] = 'another_install'
                write_record(pin, {**value, 'profile_sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
            with self.subTest(connector=fault):
                with self.assertRaises(ProviderDenied):
                    open_start_arguments(SimpleNamespace(), state)
                item, status, rows, warning = execute('damaged-connector-' + fault)
                self.assertEqual((status, rows[0]), (1, ('preflight', 'failed')), warning)
                self.assertEqual(steps, put_back)
        world()
        selection = open_start_arguments(SimpleNamespace(), state).connector_databases
        self.assertEqual(set(selection.providers), {'mcp', 'web-search'})
        self.assertEqual({entry['binding']['database'] for entry in selection.providers.values()}, {'dezk_community'})
        with self.subTest(case='stdout closes after activation is durable'):
            class ClosedTerminal(io.StringIO):
                def write(self, line):
                    if 'activate: succeeded' in line:
                        raise BrokenPipeError
                    return super().write(line)
            item, status, rows, _ = execute('closed-console', console=ClosedTerminal())
            self.assertEqual((status, rows[-2], (item.root / 'pending').exists()), (0, ('activate', 'succeeded'), False))
        timer = 'dezk-community-expiry.timer'
        for enabled in ('enabled', 'disabled'):
            for active in ('active', 'inactive'):
                (kept / 'manifest').write_text(f'unit\t{timer}\t{enabled}\t{active}\n')
                actions = []
                def systemctl(argv, **kwargs):
                    self.assertNotEqual(kwargs.get('check'), False)
                    actions.append(argv[1])
                restore = upgrade('expiry-state')
                with self.subTest(python_timer=(enabled, active)), patch.object(restore, 'command', systemctl):
                    restore.restore_host_files()
                    self.assertIn('enable' if enabled == 'enabled' else 'disable', actions)
                    self.assertIn('start' if active == 'active' else 'stop', actions)
                    self.assertNotIn('start' if active == 'inactive' else 'stop', actions)
        # Put back the legacy manifest for the remaining downgrade scenarios.
        (kept / 'manifest').write_text(f'unit\t{timer}\tabsent\n')
        with self.subTest(case='host replacement began before preflight'):
            operation = root / 'pending-upgrades' / 'existing'
            operation.mkdir(parents=True)
            (operation / 'pending').write_text(str(kept) + '\n')
            self.assertEqual(community.unfinished_upgrade(operation.parent), operation)
            (operation / 'resolved').touch()
            self.assertIsNone(community.unfinished_upgrade(operation.parent))
        # S-f of an internal merge request: after a failed rollback (exit 2), a further upgrade refuses with a plain message until the
        # operator marks that upgrade as resolved; then it runs.
        with patch.object(community, 'ConfigurationGuard', return_value=guard), patch('os.geteuid', return_value=0), \
                patch('shutil.chown'), \
                patch.object(community, 'restore_fresh', side_effect=community.UpgradeFailed('The restore failed.')), \
                contextlib.redirect_stderr(io.StringIO()) as warning, contextlib.redirect_stdout(io.StringIO()):
            config.write_text(before); steps.clear(); broken.clear(); broken.add(' migrate --noinput')
            failed = upgrade('rerun')
            self.assertEqual(failed.execute(), 2)
            self.assertIn(f'sudo touch {failed.root}/resolved', warning.getvalue())
            broken.clear()
            with self.assertRaisesRegex(community.UpgradeFailed, f'An earlier upgrade did not finish: {failed.root}. '
                                        'Its rollback failed'):
                upgrade('rerun').execute()
            (failed.root / 'resolved').touch()
            config.write_text(before); (state / 'pins/run.json').write_text('{"run": "before"}')
            self.assertEqual(upgrade('rerun').execute(), 0)
            # B4: another holder of the host lock refuses the upgrade; the installer's open lock (--lock-fd) is the lock,
            # and an open file of another name is not.
            with (root / 'lock').open('w') as held, (root / 'other').open('w') as other:
                fcntl.flock(held, fcntl.LOCK_EX)
                for options, refusal in (({}, 'Another upgrade or install runs'),
                                         ({'lock_fd': other.fileno()}, '--lock-fd is not the open file')):
                    with self.subTest(lock=options), self.assertRaisesRegex(community.UpgradeFailed, refusal):
                        upgrade('locked', **options).execute()
                config.write_text(before)
                self.assertEqual(upgrade('given', lock_fd=held.fileno()).execute(), 0)
        # S4: a ready line counts only for this start's run root; a former line without a run root counts when that run
        # root holds the access file; a ready line before an active unit fails the wait.
        ready = upgrade('ready').ready
        this_run = root / 'runs/x'
        this_run.mkdir(parents=True)
        access = this_run / 'interactive.json'
        modern = f'Dezk is ready. Run root: {this_run}'
        # Both readers use these cases, with and without this run's access file.
        ready_cases = ((modern, True, True), ('unrelated\n' + modern + '\nmore output', True, True),
                       (modern + '0', False, False), ('Dezk is ready. Run root: /other', False, False),
                       ('diagnostic: ' + modern, False, False), (modern + ' trailing text', False, False),
                       ('Dezk is ready', False, False), ('previous: Chat demo is ready.', False, False),
                       ('Dezk is ready.\nother output', False, True), ('Chat demo is ready.', False, True))
        for present in (False, True):
            if present:
                access.touch()
            for log, without_file, with_file in ready_cases:
                with self.subTest(reader='upgrade', log=log, present=present):
                    self.assertIs(ready(log, str(this_run)), with_file if present else without_file)

        def activating(argv, **_):
            if argv[:2] == ['systemctl', 'start']:
                run_root.write_text(f'{root}/runs/x\n')
            out = ('ActiveState=activating\nNRestarts=0' if 'ActiveState' in argv
                   else f'Dezk is ready. Run root: {root}/runs/x' if argv[0] == 'journalctl' else '')
            return SimpleNamespace(returncode=0, stdout=out, stderr='')
        with self.assertRaisesRegex(community.UpgradeFailed, 'The service stopped before it was ready'):
            upgrade('waiting', run=activating).start_and_wait()
        def incomplete_journal(argv, **kwargs):
            result = activating(argv, **kwargs)
            if argv[0] == 'journalctl':
                result.returncode = 1
            if 'ActiveState' in argv:
                result.stdout = 'ActiveState=active\nNRestarts=0'
            return result
        with self.subTest(reader='upgrade', journal_failed=True), self.assertRaisesRegex(community.UpgradeFailed, 'was not ready'):
            upgrade('journal-read', run=incomplete_journal, ready_seconds=30).start_and_wait()
        config.write_text(before)
        # Dezk-manage runs manage.py of the release that community.env names, as root, with the open
        # edition and the world's control-plane profile, and gives it the arguments unchanged.
        tools = root / 'tools'
        tools.mkdir()
        manage = root / 'dezk-manage'
        manage.write_text((SCRIPTS / 'dezk-manage').read_text().replace('CONFIG=/etc/dezk/community.env', f'CONFIG={config}'))
        source = root / ('a' * 40) / 'source'
        (source / 'manage.py').touch()
        # Both names, so a release from before the DEZK_* names (after a rollback) also finds them.
        (source / '.venv/bin/python').write_text('#!/bin/sh\nprintf "%s\\n" "$PWD" "$DEZK_EDITION" "$DEZK_DB_CLIENT" '
                                                 '"$AGENT_PLATFORM_DB_CLIENT" "$DEZK_DB_PROFILE" "$AGENT_PLATFORM_DB_PROFILE" "$@"\n')
        (source / '.venv/bin/python').chmod(0o755)

        def dezk_manage(*argv, uid=0):
            (tools / 'id').write_text(f'#!/bin/sh\necho {uid}\n')
            (tools / 'id').chmod(0o755)
            return subprocess.run(['bash', str(manage), *argv], capture_output=True, text=True, timeout=30,
                                  env={'PATH': f'{tools}:/usr/bin:/bin'})
        argv = ('company_lock', 'my co', 'lock', '--reason', ' two  spaces "q" $(id) * ;')
        result = dezk_manage(*argv)
        self.assertEqual((result.returncode, result.stdout.splitlines()),
                         (0, [str(source), 'open', 'operator', 'operator', f'{state}/profiles/control-plane.json',
                              f'{state}/profiles/control-plane.json', '-B', '-E', '-s', 'manage.py', *argv]))
        self.assertIn('Run as root', dezk_manage(*argv, uid=1000).stderr)
        for text, refusal in ((None, 'No Community Edition install'), (before.replace(f'DEZK_RELEASE={source}', 'DEZK_RELEASE=/x'), 'no staged release'),
                              (before.replace(f'--state-root {state}', f'--state-root {root}/x'), 'no control-plane profile')):
            config.unlink(missing_ok=True)
            if text:
                config.write_text(text)
            result = dezk_manage(*argv)
            with self.subTest(refusal=refusal):
                self.assertEqual((result.returncode, result.stdout), (1, ''))
                self.assertIn(refusal, result.stderr)
        # An internal issue, Community hardening B4 and B5: before the first host file changes, the installer keeps the enablement
        # of the unit and the timer, the wrapper, start scripts and units, and each guest tool file that it replaces, in
        # a folder of this upgrade. The exit trap puts them back when the upgrade did not switch (failed or rolled back):
        # the timer of a release that had none goes off and its file goes. A switch drops the copies; a failed rollback
        # (exit 2) keeps them. The upgrade program gets the open host lock, the folder and the manifest digest.
        installer = (SCRIPTS / 'dezk_community_install.sh').read_text()
        installed = root / 'installed'
        installed.mkdir()
        files = {name: installed / name for name in ('start', 'stop-post', 'dezk-manage', 'dezk-community.service',
                                                     'dezk-community-expiry.timer')}
        guest = installed / 'firecracker'
        (tools / 'systemctl').write_text('#!/bin/sh\necho "systemctl $*" >> "$LOG"\n[ "$1" != is-active ] || exit "${ACTIVE:-0}"\n'
                                         'if [ "$1" = show ]; then printf "LoadState=%s\\nUnitFileState=%s\\nActiveState=%s\\n" '
                                         '"${LOAD:-not-found}" "${ENABLED:-}" "${TIMER_ACTIVE:-inactive}"; exit 0; fi\n'
                                         '[ "$1 $2" != "is-enabled dezk-community.service" ] || echo enabled\n')
        (tools / 'systemctl').chmod(0o755)
        (tools / 'id').write_text('#!/bin/sh\necho 0\n')
        new_source = root / ('b' * 40) / 'source'
        for status, switched in ((1, False), (0, True), (3, True), (2, False), (4, True), (143, True)):
            for name, path in files.items():
                path.write_text(f'previous {name}\n')
            files['dezk-community-expiry.timer'].unlink()
            guest.write_text('previous firecracker\n')
            config.write_text(before)
            (root / 'systemctl.log').unlink(missing_ok=True)
            upgrade_python = (f'#!/bin/sh\necho "$@" > {root}/upgrade-arguments\n'
                              'while [ "$#" -gt 0 ]; do if [ "$1" = --operation ]; then '
                              f'case {status} in 2|4|143) ;; *) rm -f "$2/pending";; esac; break; fi; shift; done\n'
                              f'[ "{int(switched)}" = 1 ] && sed -i "s#{"a" * 40}#{"b" * 40}#" "{config}"\n'
                              f'[ {status} != 143 ] || kill -TERM "$$"\nexit {status}\n')
            (new_source / '.venv/bin/python').write_text(upgrade_python)
            (new_source / '.venv/bin/python').chmod(0o755)
            stubs = ('host_settings() { :; }\nstage_release() { :; }\nlog() { :; }\n'
                     f'install_guest_tools() {{ unfinished_upgrade > {root}/before-host-file; '
                     f'keep_host_file {guest}; echo new > {guest}; }}\n'
                     'write_unit() { for f in "${HOST_FILES[@]}"; do echo new > "$f"; done; }\n')
            script = (f'set -euo pipefail\nCONFIG={config}\nSTATE_ROOT={state}\nPRIVATE={root}/private\nDEZK={root}\n'
                      f'UPGRADES={root}/no-upgrades\nUNIT=dezk-community.service\nEXPIRY_TIMER=dezk-community-expiry.timer\n'
                      f'source={new_source}\ncommit={"b" * 40}\nmanifest={"m" * 64}\nbackup= copy=\n'
                      f'HOST_FILES=({" ".join(str(path) for path in files.values())})\n'
                      + ''.join(shell_function(installer, name) for name in (
                          'on_exit', 'unfinished_upgrade', 'start_host_files', 'keep_host_file', 'restore_host_files',
                          'finish_host_files', 'upgrade_install'))
                      + stubs)
            if status in (0, 4):
                # The parent receives TERM in wait. The child completes before the parent handles it.
                # Bash keeps the child's status for a second wait even after its process has gone.
                script += ('interrupted_wait=0\nwait() { if [ "$interrupted_wait" = 0 ]; then interrupted_wait=1; '
                           'builtin wait "$1" || :; kill -TERM "$BASHPID"; return 143; fi; builtin wait "$1"; }\n')
                # Deliver another TERM after on_exit has read the result, before it masks signals itself.
                bundle_copy = root / f'copy-{status}'
                signal_receipt = root / f'exit-signal-{status}'
                bundle_copy.mkdir()
                script += (f'copy={bundle_copy}\nset() {{ if [[ ${{FUNCNAME[1]:-}} == on_exit && "$*" == +e ]]; then '
                           f'echo delivered > {signal_receipt}; kill -TERM "$BASHPID"; fi; builtin set "$@"; }}\n')
            script += 'trap on_exit EXIT\nupgrade_install\nexit\n'
            result = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=30,
                                    env={'PATH': f'{tools}:/usr/bin:/bin', 'LOG': str(root / 'systemctl.log')})
            with self.subTest(status=status, switched=switched):
                self.assertEqual(result.returncode, status, result.stderr)
                if status in (0, 4):
                    self.assertTrue(signal_receipt.is_file())
                    self.assertFalse(bundle_copy.exists())
                expected = {name: 'new\n' if switched else f'previous {name}\n' for name in files}
                if not switched:
                    del expected['dezk-community-expiry.timer']
                self.assertEqual({name: path.read_text() for name, path in files.items() if path.exists()}, expected)
                self.assertEqual(guest.read_text(), 'new\n' if switched else 'previous firecracker\n')
                arguments = (root / 'upgrade-arguments').read_text().split()
                kept_files = Path(arguments[arguments.index('--host-files') + 1])
                operation = Path((root / 'before-host-file').read_text().strip())
                self.assertIn('--operation', arguments)
                self.assertEqual(str(operation), arguments[arguments.index('--operation') + 1])
                self.assertEqual((operation / 'pending').exists(), status in (2, 4, 143))
                self.assertEqual(arguments[3:6] + arguments[-2:], ['upgrade', '--lock-fd', '9', '--manifest-sha256', 'm' * 64])
                self.assertEqual((kept_files.parent, kept_files.exists()), (root / 'private', status in (2, 4, 143)))
                log = (root / 'systemctl.log').read_text().splitlines()
                self.assertEqual(log[0], 'systemctl is-enabled dezk-community.service')
                self.assertIn('show', log[1])
                self.assertIn(timer, log[1])
                self.assertEqual(log[2:], [] if switched else [
                    'systemctl show -p LoadState --value dezk-community-expiry.timer',
                    'systemctl disable -q dezk-community-expiry.timer', 'systemctl stop dezk-community-expiry.timer',
                    'systemctl daemon-reload', 'systemctl enable -q dezk-community.service'])
                self.assertEqual('the previous host files stay in' in result.stderr, status in (2, 4, 143))
                (operation / 'pending').unlink(missing_ok=True)
        # The child owns the switch. An exit trap after a committed/no-op child or an interrupted child
        # must not restore old files just because the serving config can no longer be read.
        for trapped, child, retain in ((4, '4', True), (1, '4', True), (1, '0', False), (143, '', True)):
            backup = root / f'host-files-{trapped}-{child}'
            backup.mkdir()
            decision = (f'CONFIG={root}/unavailable source={new_source} backup={backup} upgrade_started=1 '
                        f'upgrade_result={child}\n' + shell_function(installer, 'finish_host_files') + shell_function(installer, 'on_exit')
                        + f'\nunfinished_upgrade() {{ :; }}\nrestore_host_files() {{ touch {backup}/reversed; return 1; }}\n'
                        + 'trap on_exit EXIT\ntrap "exit 1" TERM\n'
                        + ('kill -TERM "$BASHPID"\n' if trapped == 1 else f'exit {trapped}\n'))
            with self.subTest(exit_trap=(trapped, child)):
                result = subprocess.run(['bash', '-c', decision], capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, int(child) if child else trapped, result.stderr)
                self.assertFalse((backup / 'reversed').exists())
                self.assertEqual(backup.exists(), retain)
        # Stage the real unit writer in a disposable layout. An existing expiry timer keeps its previous schedule.
        unit_writer = shell_function(installer, 'write_unit').replace('/etc/systemd/system/', str(installed) + '/')
        for enabled in ('enabled', 'disabled'):
            for active in ('active', 'inactive'):
                matrix = root / f'timer-{enabled}-{active}'
                matrix.mkdir()
                log_path = matrix / 'services'
                setup = (f'set -euo pipefail\nPRIVATE={matrix}/private UPGRADES={matrix}/upgrades backup= commit=x\n'
                         f'UNIT=dezk-community.service EXPIRY_TIMER={timer} EXPIRY_UNIT=expiry.service\n'
                         f'START={matrix}/start STOP_POST={matrix}/stop-post EXPIRE={matrix}/expire '
                         f'CONFIG={config} STATE_ROOT={state} DEZK={matrix} MANAGE={matrix}/dezk-manage '
                         f'PG_UNIT=postgresql.service source={SCRIPTS.parent}\n'
                         'HOST_FILES=()\ninstall() { [ "$1" = -d ] || cp "$source/scripts/dezk-manage" "$MANAGE.new"; }\n')
                case = setup + ''.join(shell_function(installer, name) for name in
                                       ('start_host_files', 'keep_host_file', 'restore_host_files', 'expire_text')) + unit_writer
                case += (f'\nmkdir -p "$PRIVATE" "$UPGRADES"\nstart_host_files\ncp "$backup/manifest" {matrix}/manifest\n'
                         f'write_unit\ncp "$LOG" {matrix}/staged\nrestore_host_files\n')
                with self.subTest(shell_timer=(enabled, active)):
                    result = subprocess.run(['bash', '-c', case], capture_output=True, text=True, timeout=20,
                                            env={'PATH': f'{tools}:/usr/bin:/bin', 'LOG': str(log_path),
                                                 'LOAD': 'loaded', 'ENABLED': enabled, 'TIMER_ACTIVE': active})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f'unit\t{timer}\t{enabled}\t{active}', (matrix / 'manifest').read_text().splitlines())
                    commands = (matrix / 'staged').read_text().splitlines()
                    self.assertFalse(any(timer in line and line.split()[1] in ('start','enable','stop','disable')
                                         for line in commands))
                    restored = log_path.read_text().splitlines()[len(commands):]
                    self.assertIn('systemctl ' + ('enable' if enabled == 'enabled' else 'disable') + ' -q ' + timer, restored)
                    self.assertIn('systemctl ' + ('start' if active == 'active' else 'stop') + ' ' + timer, restored)
        # The expiry wrapper runs `expire` of the release that community.env names. A manual return to a release
        # from before the expiry keeps the timer, and that release has no such command: the run expires nothing and
        # exits 0 with one line. A release that cannot list its commands fails the run.
        text = subprocess.run(['bash', '-c', f'STATE_ROOT={state}\n' + shell_function(installer, 'expire_text') + 'expire_text\n'],
                              capture_output=True, text=True, timeout=30, check=True).stdout
        expire = root / 'dezk-community-expire'
        expire.write_text(text.replace('/etc/dezk/community.env', str(config)))
        config.write_text(before)
        expire_argv = [str(source), '-I', '-B', '-u', 'scripts/dezk_open.py', 'expire', '--state-root', str(state)]
        usage = 'echo "usage: dezk_open.py [-h] {%s} ..."; exit 0'
        for listing, run, status, output in (
                (usage % 'install,start,release-skills,expire', 'printf "%s\\n" "$PWD" "$@"', 0, expire_argv),
                (usage % 'install,start,release-skills', 'echo "invalid choice: $5" >&2; exit 2', 0,
                 [f'The release {source} has no expire command, so no record expired. Disable dezk-community-expiry.timer.']),
                ('exit 1', 'exit 0', 1, [])):
            (source / '.venv/bin/python').write_text(f'#!/bin/sh\nif [ "$4" = --help ]; then {listing}; fi\n{run}\n')
            result = subprocess.run(['bash', str(expire)], capture_output=True, text=True, timeout=30,
                                    env={'PATH': '/usr/bin:/bin'})
            with self.subTest(listing=listing):
                self.assertEqual((result.returncode, result.stdout.splitlines()), (status, output), result.stderr)
        # Community release hardening (owner, 2026-12-01). Each check below runs before the first package or host change.
        import shutil
        prelude = ('set -euo pipefail\nlog() { echo "log: $*"; }\nfail() { echo "fail: $*" >&2; exit 1; }\n'
                   + installer[installer.index('BUNDLE_NAMES='):installer.index('\n', installer.index('BUNDLE_NAMES='))] + '\n')

        def shell(body, *functions, replace=(), env=None):
            text = prelude + ''.join(shell_function(installer, name) for name in functions) + body
            for old, new in replace:
                text = text.replace(old, new)
            return subprocess.run(['bash', '-c', text], capture_output=True, text=True, timeout=60,
                                  env={'PATH': '/usr/bin:/bin', **(env or {})})
        # Only Noble uses the bundled PGDG packages. Resolute gets PostgreSQL 18
        # from Ubuntu. Unsupported hosts refuse before apt or any host change.
        host_bundle = root / 'host-package-fixture'
        host_debs = host_bundle / 'community/debs'
        host_debs.mkdir(parents=True)
        (host_debs / 'noble.deb').touch()
        (host_bundle / 'community.json').write_text('{}')
        apt_log = root / 'apt-invocations'
        os_release = root / 'os-release'
        for distro, version, expected in (
                ('ubuntu', '24.04', str(host_debs / 'noble.deb')),
                ('ubuntu', '26.04', 'postgresql-18 postgresql-client-18'),
                ('ubuntu', '25.10', None), ('debian', '26.04', None)):
            with self.subTest(host=(distro, version)):
                apt_log.unlink(missing_ok=True)
                os_release.write_text(f'ID={distro}\nVERSION_ID={version}\n')
                result = shell(
                    f'bundle={host_bundle}\nPG_VERSION=18\n'
                    'id() { echo 0; }\nuname() { echo x86_64; }\nstat() { echo cgroup2fs; }\n'
                    'getent() { return 0; }\napt_sources() { echo sources; }\n'
                    f'apt-get() {{ echo "$*" >> {apt_log}; }}\n'
                    'systemctl() { :; }\ndpkg-query() { echo 18; }\ncheck_host\ninstall_packages\n',
                    'check_host', 'install_packages', replace=(
                        ('/etc/os-release', str(os_release)), ('/dev/kvm', '/dev/null'),
                        ('/etc/postgresql-common', str(host_bundle / 'postgresql-common'))))
                if expected is None:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('supports Ubuntu', result.stderr)
                    self.assertFalse(apt_log.exists())
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(apt_log.read_text().splitlines()[-1],
                                     f'install -y -q --no-install-recommends {expected}')
        # A failed snapshot must prevent replacement even inside the conditional used by install_guest_tools.
        with self.subTest(case='host copy failed'):
            evidence = root / 'backup-check'
            evidence.mkdir()
            (evidence / 'manifest').touch()
            result = shell(f'backup={evidence}\ncp() {{ return 1; }}\n'
                           f'if keep_host_file {guest}; then touch {evidence}/replaced; fi\n', 'keep_host_file')
            self.assertEqual((result.returncode, (evidence / 'replaced').exists(),
                              (evidence / 'manifest').read_text()), (0, False, ''), result.stderr)
        # Exercise the real guest-tool caller. A failed snapshot of a binary, link, or image stops the installer.
        guest_source, guest_bundle = evidence / 'source', evidence / 'bundle'
        (guest_source / 'workspaces').mkdir(parents=True)
        payloads = {'firecracker/firecracker': ('FC_SHA', b'#!/bin/sh\necho fixture\n'),
                    'firecracker/jailer': ('JAILER_SHA', b'jailer'), 'smoke/ubuntu-24.04.squashfs': ('ROOT_SHA', b'image'),
                    'smoke/vmlinux-6.18.44': ('KERNEL_SHA', b'kernel')}
        pins = []
        for name, (constant, data) in payloads.items():
            destination = guest_bundle / 'community' / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            pins.append(f'{constant} = "{hashlib.sha256(data).hexdigest()}"\n')
        (guest_source / 'workspaces/firecracker.py').write_text(''.join(pins))
        for index, name in enumerate(('fc/firecracker', 'bin/firecracker', 'images/ubuntu-24.04.squashfs')):
            folder = evidence / str(index)
            (folder / 'images').mkdir(parents=True)
            failed = folder / name
            result = shell(f'source={guest_source}\nbundle={guest_bundle}\nSMOKE={folder}/images\n'
                           f'keep_host_file() {{ echo "$1" >> {folder}/copies; [ "$1" != "{failed}" ]; }}\n'
                           f'log() {{ :; }}\ninstall_guest_tools\ntouch {folder}/activated\n', 'install_guest_tools',
                           replace=(('/usr/local/lib/firecracker/v1.17.0', str(folder / 'fc')),
                                    ('/usr/local/bin', str(folder / 'bin'))))
            with self.subTest(failed_backup=name):
                self.assertEqual((result.returncode, failed.exists(), (folder / 'activated').exists()), (1, False, False))
                self.assertEqual((folder / 'copies').read_text().splitlines()[-1], str(failed))
        with self.subTest(case='admin link uses the installed address'):
            path = root / 'setup-origin-state'
            (path / 'operator').mkdir(parents=True)
            (path / 'pins').mkdir()
            (path / 'pins/first-administrator').write_text('administrator')
            link = path / 'operator/first-administrator-link'
            for origin, address in (('', 'https://127.0.0.1:18443'),
                                    ('https://dezk.example.test', 'https://dezk.example.test')):
                import dezk_open
                for action in ('install', 'start'):
                    argv = [action, '--state-root', '/var/lib/agent-platform/state/community',
                            '--root', '/var/tmp/setup-origin-run']
                    if action == 'install':
                        argv.extend(['--synthetic-member', '--operator-profile', str(root / 'profile'),
                                     '--database', 'dezk_community'])
                    if origin:
                        argv.extend(['--public-origin', origin])
                    with patch.object(dezk_open.os, 'geteuid', return_value=0), patch.object(
                            dezk_open, action, side_effect=dezk_open.world_options):
                        options = dezk_open.main(argv)
                    self.assertEqual('--public-origin' in options, bool(origin))
                    if origin:
                        self.assertEqual(options[options.index('--public-origin') + 1], origin)
                first_path = '/accounts/invitation/password/?invitation=first-test-token'
                second_path = '/accounts/invitation/password/?invitation=reissued-test-token'
                link.write_text(first_path)
                result = shell(
                    f'STATE_ROOT={path}\nCONFIG={path}/community.env\nRUN_PARENT={root}\n'
                    f'source={root}/source\nrelease={root}/release\nSMOKE={root}/smoke\n'
                    f'port=18443 reserve=4 public_origin={origin!r}\n'
                    f'RUN_ROOT_FILE={root}/run-root\nUNIT=fixture\n'
                    'id() { echo 0; }\ntake_lock() { :; }\nunfinished_upgrade() { :; }\n'
                    f'systemctl() {{ :; }}\nwait_ready() {{ echo "{second_path}" > "{link}"; }}\n'
                    'write_config\nprint_admin_link\npublic_origin=\nreissue_link\n',
                    'world_options', 'write_config', 'installed_option', 'print_admin_link', 'reissue_link',
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(address + first_path, result.stdout)
                self.assertIn(address + second_path, result.stdout)
                self.assertEqual('quick-setup/#remote-access' in result.stdout, not origin)
                self.assertFalse(link.exists())
        with self.subTest(case='admin link after failed rollback'):
            admin_state = root / 'admin-state'
            (admin_state / 'pins').mkdir(parents=True)
            (admin_state / 'pins/first-administrator').write_text('set')
            op = admin_state / 'upgrades' / 'in-progress'
            op.mkdir(parents=True)
            (op / 'pending').touch()
            result = shell(f'STATE_ROOT={admin_state}\nUPGRADES={op.parent}\nCONFIG={config}\n'
                           f'RUN_ROOT_FILE={run_root}\nUNIT=dummy\nid() {{ echo 0; }}\ntake_lock() {{ :; }}\n'
                           f'systemctl() {{ touch {admin_state}/restarted; }}\nwait_ready() {{ :; }}\n'
                           'print_admin_link() { :; }\nreissue_link\n', 'unfinished_upgrade', 'reissue_link')
            self.assertEqual((result.returncode, (admin_state / 'restarted').exists(),
                              (admin_state / 'operator/reissue-first-administrator').exists()), (1, False, False))
            self.assertIn(str(op), result.stderr)
        with self.subTest(case='signal sent to the installer alone'):
            source_stub = root / 'signal-worker'
            worker = source_stub / '.venv/bin/python'
            worker.parent.mkdir(parents=True)
            worker.write_text(f'#!{sys.executable}\nimport os, signal, sys, time\nfrom pathlib import Path\n'
                              f'def stop(*_):\n    Path({str(source_stub / "stopped")!r}).touch()\n    sys.exit(42)\n'
                              'signal.signal(signal.SIGTERM, stop)\nos.kill(os.getppid(), signal.SIGTERM)\n'
                              'time.sleep(1)\n')
            worker.chmod(0o755)
            result = shell(f'source={source_stub}\nUPGRADES={root}\ncommit=x manifest=x backup=x operation=x\n'
                           'host_settings() { :; }\nstage_release() { :; }\nstart_host_files() { :; }\n'
                           'install_guest_tools() { :; }\nwrite_unit() { :; }\nlog() { :; }\n'
                           "trap 'exit 1' TERM\nupgrade_install\n", 'upgrade_install')
            self.assertEqual((result.returncode, (source_stub / 'stopped').exists()), (42, True), result.stderr)
        # B1: the script copies every file of release.json and community.json into a root-only folder, checks each copy
        # (a regular file reached with no link, its size and SHA-256), and uses only the copy. A changed release archive
        # stops it before an extraction; the copy goes at exit.
        hard = root / 'hardening'
        given = hard / 'bundle'
        (given / 'community/debs').mkdir(parents=True)
        payload = {'source.tar.gz': b'source', 'operations.json': b'{}', 'community/debs/pg.deb': b'deb'}
        for name, data in payload.items():
            (given / name).write_bytes(data)

        def record(data):
            return {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
        release = {'release_commit': 'c' * 40, 'files': {name: record(data) for name, data in payload.items() if '/' not in name}}
        (given / 'release.json').write_text(json.dumps(release))
        (given / 'community.json').write_text(json.dumps({
            'schema': 1, 'release_manifest_sha256': hashlib.sha256((given / 'release.json').read_bytes()).hexdigest(),
            'files': {'community/debs/pg.deb': record(b'deb')}}))
        (given / 'community/debs/unlisted.deb').write_bytes(b'not named')
        digest = hashlib.sha256((given / 'community.json').read_bytes()).hexdigest()

        def verify(expected=''):
            return shell(f'DEZK={hard}/dezk\nBUNDLES=$DEZK/bundles\nbundle={given}\nmanifest_expected={expected}\n'
                         'verify_bundle\necho "$bundle $commit"; find "$bundle" -type f -printf "%P %m\\n" | sort\n',
                         'on_exit', 'verify_bundle', replace=(('-o root -g root ', ''),))
        result = verify(digest)
        self.assertEqual(result.returncode, 0, result.stderr)
        copy, commit = result.stdout.splitlines()[1].split()
        self.assertEqual((Path(copy).parent, commit), (hard / 'dezk/bundles', 'c' * 40))
        self.assertEqual(result.stdout.splitlines()[2:], ['community.json 600', 'community/debs/pg.deb 600',
                                                          'operations.json 600', 'release.json 600', 'source.tar.gz 600'])
        self.assertFalse(Path(copy).exists())
        self.assertEqual((hard / 'dezk/bundles').stat().st_mode & 0o777, 0o700)
        (given / 'source.tar.gz').write_bytes(b'sourcE')
        community_files = {'community/debs/pg.deb': record(b'deb')}

        def manifests(release_files, community_files=community_files, follow=True):
            """Write release.json, and community.json with its digest unless `follow` is false."""
            (given / 'release.json').write_text(json.dumps({**release, 'files': release_files}))
            if follow:
                (given / 'community.json').write_text(json.dumps({
                    'schema': 1, 'files': community_files,
                    'release_manifest_sha256': hashlib.sha256((given / 'release.json').read_bytes()).hexdigest()}))
        # Each case keeps the changes of the cases before it.
        for change, refusal in (('', 'source.tar.gz differs from release.json'),
                                ('larger', 'source.tar.gz differs from release.json'),
                                ('link', 'source.tar.gz, or a link on its path'),
                                ('folder', 'community/debs/pg.deb, or a link on its path'),
                                ('digest', 'The community.json digest differs from --manifest-sha256'),
                                ('release only', 'release.json differs from community.json'),
                                ('itself', 'The release manifest names an unknown file: release.json'),
                                ('traversal', 'community.json names an unknown file: community/debs/../../x'),
                                ('space', 'The bundle copy needs 1073741824 MiB'),
                                ('unknown', 'The release manifest names an unknown file: x.py')):
            if change == 'larger':
                (given / 'source.tar.gz').write_bytes(b'source' + b'x' * (3 << 20))
            elif change == 'link':
                (hard / 'elsewhere').write_bytes(b'source')
                (given / 'source.tar.gz').unlink()
                (given / 'source.tar.gz').symlink_to(hard / 'elsewhere')
            elif change == 'folder':
                (given / 'source.tar.gz').unlink()
                (given / 'source.tar.gz').write_bytes(b'source')
                (given / 'community').rename(hard / 'community')
                (given / 'community').symlink_to(hard / 'community')
            elif change == 'release only':
                manifests({**release['files'], 'operations.json': record(b'{}')} | {'source.tar.gz': record(b'other')},
                          follow=False)
            elif change == 'itself':
                manifests({'release.json': record(b'{}')})
            elif change == 'traversal':
                manifests(release['files'], {'community/debs/../../x': record(b'deb')})
            elif change == 'space':
                manifests({**release['files'], 'source.tar.gz': {**record(b'source'), 'bytes': 1 << 50}})
            elif change == 'unknown':
                manifests({'x.py': record(b'x')})
            result = verify('d' * 64 if change == 'digest' else '')
            with self.subTest(change=change):
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(refusal, result.stderr)
                self.assertIn('the script stopped before any package or host change', result.stderr)
                self.assertEqual(list((hard / 'dezk/bundles').iterdir()), [])
                self.assertFalse((hard / 'dezk/x').exists() or (hard / 'x').exists())
        # S14: the digest of the apt sources needs no sources.list and no file in sources.list.d; with no source at all
        # the script says so.
        apt = hard / 'apt'
        (apt / 'sources.list.d').mkdir(parents=True)
        for files, status in (({'sources.list.d/ubuntu.sources': 'Types: deb'}, 0), ({'sources.list': 'deb x'}, 0), ({}, 1)):
            for path in [*apt.glob('*'), *apt.glob('*/*')]:
                if path.is_file():
                    path.unlink()
            for name, text in files.items():
                (apt / name).write_text(text)
            result = shell('apt_sources\n', 'apt_sources', replace=(('/etc/apt', str(apt)),))
            with self.subTest(apt=files):
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertRegex(result.stdout if status == 0 else result.stderr,
                                 '^[0-9a-f]{64}\n$' if status == 0 else 'The host has no apt source')
        # B2: an installed host that serves another release needs --upgrade; one that serves this release keeps its port
        # and memory reserve; an incomplete install stops the script; a new install needs its administrator.
        layout = hard / 'layout'
        installed = (f'DEZK_RELEASE={layout}/runtime/releases/{"c" * 40}/source\nDEZK_RUN_PARENT=/var/lib/dezk/run\n'
                     f'DEZK_OPTIONS="--state-root {layout}/state --port 18500 --host-memory-reserve-gib 6 --duration 86400"\n')
        other = installed.replace('c' * 40, 'e' * 40)
        for case, options, files, status, expected in (
                ('fresh', 'admin_email=a@b', {}, 0, 'world=\n'),
                ('fresh without an administrator', '', {}, 1, 'A new install needs --admin-email'),
                ('fresh upgrade', 'upgrade=1', {}, 1, 'No install to upgrade'),
                ('same release', '', {'config': installed}, 0, 'port=18500 reserve=6 world=1'),
                ('same release, same port', 'port=18500 port_given=1', {'config': installed}, 0, 'port=18500 reserve=6 world=1'),
                ('same release, other port', 'port=18443 port_given=1', {'config': installed}, 1, 'This install uses --port 18500'),
                ('same release, other reserve', 'reserve=4 reserve_given=1', {'config': installed}, 1,
                 'This install uses --memory-reserve-gib 6'),
                ('same release, other manifest', '', {'config': installed, 'ready': 'z' * 64}, 1,
                 f'This host serves release {"c" * 40} from another release manifest than the one of this bundle'),
                ('same release, no stage', '', {'config': installed, 'ready': None}, 1, 'or its stage is not complete'),
                ('other release', '', {'config': other}, 1,
                 f'This host serves release {"e" * 40}. To change it to release {"c" * 40}, run the script again with --upgrade.'),
                ('other release, upgrade', 'upgrade=1', {'config': other}, 0, 'world=1'),
                ('configuration only', 'admin_email=a@b', {'config': installed, 'world': False}, 1, 'This host holds an incomplete install'),
                ('world only', 'admin_email=a@b', {}, 1, 'This host holds an incomplete install'),
                # S-f of an internal merge request: an earlier upgrade with no end in its journal stops a rerun and an upgrade, until the
                # operator marks it as resolved.
                ('unfinished upgrade', '', {'config': installed, 'upgrade': 'unfinished'}, 1,
                 f'An earlier upgrade did not finish: {layout}/upgrades/1-x. Its rollback failed'),
                ('unfinished upgrade, upgrade', 'upgrade=1', {'config': other, 'upgrade': 'unfinished'}, 1,
                 'mark that upgrade as resolved with: sudo touch'),
                ('resolved upgrade', '', {'config': installed, 'upgrade': 'resolved'}, 0, 'port=18500 reserve=6 world=1')):
            shutil.rmtree(layout, ignore_errors=True)
            (layout / 'etc').mkdir(parents=True)
            if 'config' in files:
                (layout / 'etc/community.env').write_text(files['config'])
            if files.get('world', True) and (files or case == 'world only'):
                (layout / 'state/profiles').mkdir(parents=True)
                (layout / 'state/profiles/control-plane.json').write_text('{}')
            if 'upgrade' in files:
                (layout / 'upgrades/1-x').mkdir(parents=True)
                (layout / 'upgrades/1-x/journal.jsonl').write_text(''.join(json.dumps(dict(step=step, outcome=outcome, **detail)) + '\n' for step, outcome, detail in (
                    ('preflight', 'succeeded', {'previous': 'e', 'release': 'c'}), ('migrate', 'failed', {}),
                    ('activate', 'failed', {}), ('rollback', 'failed', {}))))
                if files['upgrade'] == 'resolved':
                    (layout / 'upgrades/1-x/resolved').touch()
            if files.get('ready', 'm' * 64):
                (layout / f'runtime/releases/{"c" * 40}').mkdir(parents=True)
                (layout / f'runtime/releases/{"c" * 40}/.ready').write_text(files.get('ready', 'm' * 64))
            result = shell(f'CONFIG={layout}/etc/community.env\nSTATE_ROOT={layout}/state\nRUNTIME_ROOT={layout}/runtime\n'
                           f'UPGRADES={layout}/upgrades\nPG_DATABASE=dezk_community\ncommit={"c" * 40}\nmanifest={"m" * 64}\nport=18443 reserve=4 port_given= reserve_given=\n'
                           f'upgrade= admin_email= synthetic=0 key_file= model=() world_exists=\n{options}\n'
                           'check_layout\necho "port=$port reserve=$reserve world=$world_exists"\n',
                           'unfinished_upgrade', 'installed_option', 'check_layout')
            with self.subTest(case=case):
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn(expected, result.stdout if status == 0 else result.stderr)
        # S1: every option is checked before the host check, so before a change; a model key file is a root-only regular
        # file in a folder that only root can write, read with no link followed, and kept until the install succeeds.
        for argv, refusal in ((['--model-base-url', 'http://m'], 'Give --model-base-url and --model together'),
                              (['--model', 'm'], 'Give --model-base-url and --model together'),
                              (['--loopback-model', '--model-base-url', 'http://m', '--model', 'm'], 'not both'),
                              (['--model-kind', 'openai'], '--model-kind needs --model-base-url'),
                              (['--model-base-url', 'http://m', '--model', 'm', '--model-kind', 'x'], '--model-kind is ollama'),
                              (['--model-base-url', 'm', '--model', 'm'], 'an http:// or https:// address'),
                              (['--model-key-file', '/k'], '--model-key-file needs --model-key-env'),
                              (['--upgrade', '--port', '18500'], 'An upgrade keeps the port'),
                              (['--port', '70000'], 'from 1 to 65535'),
                              (['--public-origin', 'http://dezk.example.test'], 'an HTTPS address'),
                              (['--public-origin', 'https://user@dezk.example.test'], 'an HTTPS address'),
                              (['--public-origin', 'https://dezk.example.test/path'], 'an HTTPS address'),
                              (['--public-origin', 'https://dezk.example.test:65536'], 'from 1 to 65535'),
                              (['--upgrade', '--public-origin', 'https://dezk.example.test'], 'keeps the installed'),
                              (['--manifest-sha256', 'abc'], '64 lowercase hex digits'),
                              (['--model-base-url', 'http://m', '--model', 'm', '--model-key-env', 'PATH'],
                               '--model-key-env PATH is a name that the script or a command uses'),
                              (['--model-base-url', 'http://m', '--model', 'm', '--model-key-env', 'KEY'],
                               'Run as root|supports Ubuntu|No /dev/kvm|No bundle directory')):
            result = subprocess.run(['bash', str(SCRIPTS / 'dezk_community_install.sh'), str(hard / 'none'), *argv],
                                    capture_output=True, text=True, timeout=30, env={'PATH': '/usr/bin:/bin', 'KEY': 'k'})
            with self.subTest(argv=argv):
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertRegex(result.stderr, refusal)
        keys = hard / 'keys'
        keys.mkdir()
        (keys / 'link').symlink_to(keys / 'key')
        for change, status, expected in (('', 0, 'key=secret-key'), ('mode', 1, 'mode 0600'), ('link', 1, 'or a link'),
                                         ('folder', 1, f'only root can write; {keys} is not'),
                                         ('ancestor', 1, f'only root can write; {hard} is not'),
                                         ('no folder', 1, f'The folder {keys}/none of --model-key-file does not exist'),
                                         ('empty', 1, 'at most 64 KiB'), ('replaced', 0, 'is not the file that the script read')):
            (keys / 'key').write_text('\n' if change == 'empty' else 'secret-key\n')
            (keys / 'key').chmod(0o644 if change == 'mode' else 0o600)
            keys.chmod(0o770 if change == 'folder' else 0o700)
            hard.chmod(0o777 if change == 'ancestor' else 0o755)
            path = keys / {'link': 'link', 'no folder': 'none/key'}.get(change, 'key')
            # After the read, a writer puts another file at the name; the script then keeps it.
            replace_file = f'mv {keys}/other {keys}/key\n' if change == 'replaced' else ''
            (keys / 'other').write_text('other\n')
            result = shell(f'key_env=KEY key_file={path} key= key_id= world_exists=\nread_model_key\necho "key=$key"\n'
                           f'{replace_file}remove_key_file\n', 'read_model_key', 'remove_key_file',
                           replace=(('st_uid != 0', 'st_uid != os.getuid()'), ("if folder == '/':", f"if folder == '{root}':")))
            with self.subTest(key=change):
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertIn(expected, result.stdout if status == 0 else result.stderr)
                # The script deletes the key file only after a read, and only the file that it read.
                self.assertEqual((keys / 'key').exists(), change != '', change)
        hard.chmod(0o755)
        # B4: one host lock for each run, taken after the host check and before the bundle copy, the first change; a
        # second run refuses while the first one holds it.
        lock = hard / 'run/upgrade.lock'
        self.assertEqual(shell(f'LOCK={lock}\ntake_lock\necho locked\n', 'take_lock').stdout, 'locked\n')
        with lock.open('w') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            result = shell(f'LOCK={lock}\ntake_lock\necho locked\n', 'take_lock')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Another install or upgrade runs on this host', result.stderr)
        main = installer[installer.rindex('\ncheck_host\n'):]
        self.assertLess(main.index('take_lock'), main.index('verify_bundle'))
        # S4: the installer waits for a ready line of a root process that names the run root of the new start, and then
        # for an active unit; a stale line, an unchanged run root or a stopped unit is not ready.
        (tools / 'journalctl').write_text('#!/bin/sh\necho "journalctl $*" >> "$LOG"\nprintf "%s\\n" "$LINES"\n'
                                         'exit "${JOURNAL_STATUS:-0}"\n')
        (tools / 'journalctl').chmod(0o755)
        for present in (False, True):
            if present:
                access.touch()
            else:
                access.unlink(missing_ok=True)
            for lines, without_file, with_file in ready_cases:
                result = shell(f'ready_line "{this_run}" 0\n', 'ready_line',
                               env={'PATH': f'{tools}:/usr/bin:/bin', 'LINES': lines, 'LOG': str(root / 'systemctl.log')})
                with self.subTest(reader='installer', lines=lines, present=present):
                    self.assertEqual(result.returncode, 0 if (with_file if present else without_file) else 1)
        result = shell(f'ready_line "{this_run}" 0\n', 'ready_line',
                       env={'PATH': f'{tools}:/usr/bin:/bin', 'LINES': modern, 'LOG': str(root / 'systemctl.log'), 'JOURNAL_STATUS': '1'})
        self.assertEqual(result.returncode, 1)
        (hard / 'run-root').write_text('/r/1\n')
        for lines, before, active, status in (('Dezk is ready. Run root: /r/1', '/r/0', 0, 0),
                                              ('Dezk is ready. Run root: /r/0', '/r/0', 0, 1),
                                              ('Dezk is ready. Run root: /r/1', '/r/1', 0, 1),
                                              ('Dezk is ready. Run root: /r/1', '/r/0', 3, 1)):
            (root / 'systemctl.log').unlink(missing_ok=True)
            result = shell(f'RUN_ROOT_FILE={hard}/run-root\nUNIT=u\nwait_ready {before} 0\necho "ready $ready_run"\n',
                           'ready_line', 'wait_ready', replace=(('seq 1 180', 'seq 1 2'), ('sleep 5', ':')),
                           env={'PATH': f'{tools}:/usr/bin:/bin', 'LINES': lines, 'ACTIVE': str(active),
                                'LOG': str(root / 'systemctl.log')})
            with self.subTest(lines=lines, before=before, active=active):
                self.assertEqual((result.returncode, result.stdout), (status, 'ready /r/1\n' if status == 0 else ''),
                                 result.stderr)
                journal = [line for line in (root / 'systemctl.log').read_text().splitlines() if line.startswith('journalctl -q')]
                self.assertTrue(all('_UID=0' in line.split() for line in journal))
                self.assertEqual(bool(journal), before != '/r/1')
