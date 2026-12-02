"""Connection reuse and query instrumentation for private PostgreSQL tests."""
from contextlib import contextmanager
import os
import sys
import threading
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from control_plane import dezk_env

# A verified-TLS private PostgreSQL is selected for the tests. Read from the environment, not Django settings: fixture
# child processes import this flag too (formerly in testing/effect_journal_test_support.py).
POSTGRESQL = (dezk_env.get('DEZK_DB_ENGINE') == 'postgresql'
              and bool(dezk_env.get('DEZK_TEST_POSTGRESQL_CA')))


def root_python_command(*arguments):
    """Build a protected test Python argv and a fresh minimal child environment.

    The caller keeps its subprocess input, cwd, timeout and assertions.
    This helper does not start a process or qualify a privilege boundary.
    """
    command = [sys.executable, *arguments]
    if os.geteuid() != 0:
        command = ['sudo', '-n', *command]
    return command, {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'}


@contextmanager
def counted_connections(backend):
    queries, connections = [], []
    original = backend.connect

    class CountedCursor(psycopg.Cursor):
        def execute(self, statement, *args, **kwargs):
            queries.append(str(statement))
            return super().execute(statement, *args, **kwargs)

    def connect():
        db = original()
        connections.append(db)
        db.cursor_factory = CountedCursor
        return db

    with patch.object(backend, 'connect', side_effect=connect):
        yield queries, connections


def install_service_fixture(fixture, schema, legacy_file):
    """Install only the named private test database's selected schema artifact. The support creates the private schema
    first, unless the fixture's ``schema_in_file`` (a Q37 hook) says that its schema file creates its own."""
    from pathlib import Path
    from psycopg import sql
    if not getattr(fixture, 'schema_in_file', False):
        fixture.operator.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
        fixture.operator.execute(sql.SQL('REVOKE ALL ON SCHEMA {} FROM PUBLIC').format(sql.Identifier(schema)))
    filename = getattr(fixture, 'schema_file', legacy_file)
    fixture.operator.execute(Path(__file__).resolve().parents[1].joinpath('workspaces', 'sql').joinpath(filename).read_text())


class _KeptConnection(psycopg.Connection):
    """Return an idle test connection once; a child never closes its parent's session."""
    fixture_pool = fixture_key = None
    fixture_idle = False

    def usable(self):
        return (not self.closed and self.autocommit
                and self.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
                and self.cursor_factory is psycopg.Cursor
                and self.row_factory is psycopg.rows.tuple_row
                and not self._notice_handlers and not self._notify_handlers)

    def close(self):
        if self.fixture_pool is None:
            return super().close()
        if os.getpid() == self.fixture_pool.pid:
            self.fixture_pool.release(self)


class FixtureConnections:
    """One class's idle connections, keyed by thread and complete login parameters.

    This test helper is not a credential or tenant boundary.
    Keep at most two idle sessions; class cleanup closes checked-out sessions too.
    Changed cursor/row instrumentation keeps real physical-close observations.
    """
    def __init__(self):
        self.pid = os.getpid()
        self.lock = threading.Lock()
        self.idle, self.connections = {}, set()
        self.closed = False

    def connect(self, **parameters):
        if os.getpid() != self.pid:
            raise RuntimeError('A fixture connection cannot cross a process.')
        key = (threading.current_thread(), tuple(sorted(parameters.items())))
        with self.lock:
            if self.closed:
                raise RuntimeError('The fixture connections are closed.')
            # A finished worker cannot reuse its sessions. The next caller with
            # the same login takes them; other idle slots are closed, so a
            # server that starts one thread per request does not log in each time.
            for ended in tuple(self.idle):
                if not ended[0].is_alive():
                    for connection in self.idle.pop(ended):
                        if ended[1] == key[1]:
                            connection.fixture_key = key
                            self.idle.setdefault(key, []).append(connection)
                        else:
                            self.connections.discard(connection)
                            psycopg.Connection.close(connection)
            retained = self.idle.get(key, [])
            while retained:
                connection = retained.pop()
                connection.fixture_idle = False
                if connection.usable():
                    return connection
                self.connections.discard(connection)
                psycopg.Connection.close(connection)
        connection = _KeptConnection.connect(**parameters)
        connection.fixture_pool, connection.fixture_key = self, key
        with self.lock:
            if self.closed:
                psycopg.Connection.close(connection)
                raise RuntimeError('The fixture connections are closed.')
            self.connections.add(connection)
        return connection

    def release(self, connection):
        with self.lock:
            if connection.fixture_idle:
                return
            if (not self.closed and connection.fixture_key[0] is threading.current_thread()
                    and connection.usable() and sum(map(len, self.idle.values())) < 2):
                connection.isolation_level = connection.read_only = None
                connection.fixture_idle = True
                self.idle.setdefault(connection.fixture_key, []).append(connection)
                return
            self.connections.discard(connection)
        psycopg.Connection.close(connection)

    def close(self):
        if os.getpid() != self.pid:
            return
        with self.lock:
            self.closed = True
            connections = self.connections
            self.connections, self.idle = set(), {}
        for connection in connections:
            psycopg.Connection.close(connection)


class PrivateSchemaDatabase:
    """One private database and runtime role for a test class; test support, not a boundary.

    `create` makes the role, the database and the admin and operator connections, with
    PUBLIC access revoked. The caller then installs its schema, and `grant_runtime` gives
    the runtime role the rights in the schema's generated manifest. `close` drops it all,
    with every role that `login_role` added, and accepts a `create` that stopped part way.
    `owner` adds a NOLOGIN owner role; `migrator` adds a NOINHERIT login that holds it.
    """

    def __init__(self, schema, prefix, *, owner=False, migrator=False, runtime=True, creation=None,
                 params=None, admin_database=None):
        self.schema, self.creation = schema, creation
        if params is None:
            from django.db import connection
            config = connection.settings_dict
            params = dict(user=config['USER'], password=config['PASSWORD'], host=config['HOST'], port=config['PORT'])
            if ca := dezk_env.get('DEZK_TEST_POSTGRESQL_CA'):
                params |= dict(sslmode='verify-full', sslrootcert=ca, require_auth='scram-sha-256')
            admin_database = config['NAME']
        # `params` and `admin_database` serve a process without Django settings, such as a root probe child.
        self.params, self.admin_database = dict(params), admin_database
        self.token = token = uuid4().hex
        self.database = f'{prefix}_{token}'
        self.role = f'{prefix}_r_{token}' if runtime else None
        self.owner = f'{prefix}_o_{token}' if owner or migrator else None
        self.migrator = f'{prefix}_m_{token}' if migrator else None
        self.password = uuid4().hex + uuid4().hex
        self.migration_password = uuid4().hex + uuid4().hex if migrator else None
        self.admin = self.operator = None
        self.extra_roles = []

    @classmethod
    def for_class(cls, test_class, schema, prefix, **options):
        """Create the database for `test_class` and give it params, admin, operator, database, role and password."""
        private = cls(schema, prefix, **options)
        test_class.addClassCleanup(private.close, test_class)
        private.create()
        test_class.private_database = private
        for name in ('params', 'admin', 'operator', 'database', 'role', 'password'):
            setattr(test_class, name, getattr(private, name))
        return private

    def create(self):
        self.admin = psycopg.connect(**self.params, dbname=self.admin_database, autocommit=True)
        if self.owner:
            self.admin.execute(sql.SQL('CREATE ROLE {} NOLOGIN').format(sql.Identifier(self.owner)))
        if self.migrator:
            self.admin.execute(sql.SQL('CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}').format(
                sql.Identifier(self.migrator), sql.Literal(self.migration_password)))
            self.admin.execute(sql.SQL('GRANT {} TO {}').format(sql.Identifier(self.owner), sql.Identifier(self.migrator)))
        if self.role:
            self.admin.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD {}').format(
                sql.Identifier(self.role), sql.Literal(self.password)))
        self.admin.execute(create_database(self.database) + (self.creation or sql.SQL('')))
        self.operator = psycopg.connect(**self.params, dbname=self.database, autocommit=True)
        self.operator.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(self.database)))
        self.operator.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
        if self.migrator:
            self.operator.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(
                sql.Identifier(self.database), sql.Identifier(self.migrator)))
        return self

    def login_role(self, name, password, *, connect=False):
        """One more login role, dropped by `close`; `connect` gives it CONNECT and nothing else."""
        role = f'{name}_{self.token}'
        self.extra_roles.append(role)
        self.admin.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD {}').format(sql.Identifier(role), sql.Literal(password)))
        if connect:
            self.operator.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(
                sql.Identifier(self.database), sql.Identifier(role)))
        return role

    def create_schema(self, name=None):
        """The schema (default: this database's), owned by the owner role when there is one, PUBLIC revoked."""
        schema = sql.Identifier(name or self.schema)
        self.operator.execute(sql.SQL('CREATE SCHEMA {}').format(schema) + (
            sql.SQL(' AUTHORIZATION {}').format(sql.Identifier(self.owner)) if self.owner else sql.SQL('')))
        self.operator.execute(sql.SQL('REVOKE ALL ON SCHEMA {} FROM PUBLIC').format(schema))

    def migration_environment(self, service, version, **extra):
        """The `schema_authority` settings that migrate this database as the migrator."""
        return dict(SCHEMA_SERVICE=service, SCHEMA_VERSION=str(version), SCHEMA_DATABASE_NAME=self.database,
                    SCHEMA_DATABASE_USER=self.migrator, SCHEMA_DATABASE_PASSWORD=self.migration_password,
                    SCHEMA_DATABASE_HOST=self.params['host'], SCHEMA_DATABASE_PORT=str(self.params['port']),
                    SCHEMA_DATABASE_CA=self.params.get('sslrootcert', ''), SCHEMA_DATABASE_ROLE=self.owner) | extra

    def grant_runtime(self, generated=None, *, privileges=None, updates=None, role=None, schema=None):
        """Give `role` (the runtime role) CONNECT, USAGE and the manifest rights with those that an extension adds
        (``runtime_rights``); a table with no rights is skipped."""
        if generated is not None:
            from workspaces.runtime_postgresql_schema import runtime_rights
            added_privileges, added_updates = runtime_rights(generated)
            privileges = added_privileges if privileges is None else privileges
            updates = added_updates if updates is None else updates
        role, schema = role or self.role, schema or self.schema
        self.operator.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(
            sql.Identifier(self.database), sql.Identifier(role)))
        self.operator.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(role)))
        grant_tables(self.operator, schema, role, privileges, updates)

    def close(self, holder=None, names=('admin', 'operator')):
        """Drop it all. `holder` is the test class, and `names` its admin and operator attributes:
        a test can replace or close those connections, and each one is closed here."""
        if self.admin is None:
            return
        admin_name, operator_name = names
        operators = {id(each): each for each in (self.operator, getattr(holder, operator_name, None)) if each is not None}
        admins = {id(each): each for each in (self.admin, getattr(holder, admin_name, None)) if each is not None}
        for connection in operators.values():
            connection.close()
        admin = next((each for each in admins.values() if not each.closed), None)
        if admin is None:
            admin = psycopg.connect(**self.params, dbname=self.admin_database, autocommit=True)
            admins[id(admin)] = admin
        try:
            admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(self.database)))
            for role in filter(None, (*self.extra_roles, self.role, self.migrator, self.owner)):
                admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role)))
        finally:
            for connection in admins.values():
                connection.close()


def grant_tables(operator, schema, role, privileges, updates):
    """Grant `role` each table's rights and updatable columns; a table with no rights is skipped."""
    role, schema = sql.Identifier(role), sql.Identifier(schema)
    for table, rights in privileges.items():
        if rights:
            operator.execute(sql.SQL('GRANT ' + ','.join(sorted(rights)) + ' ON {}.{} TO {}').format(
                schema, sql.Identifier(table), role))
        if updates[table]:
            operator.execute(sql.SQL('GRANT UPDATE({}) ON {}.{} TO {}').format(
                sql.SQL(',').join(map(sql.Identifier, sorted(updates[table]))), schema, sql.Identifier(table), role))


def share_database(target, source, names):
    """Give a hand-built fixture `target` the class database attributes `names` of the running test `source`."""
    for name in names:
        setattr(target, name, getattr(source, name))
    return target


def create_database(name, *, owner=None):
    """The one CREATE DATABASE statement of the private test fixtures."""
    statement = sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name))
    if owner:
        statement += sql.SQL(' OWNER {}').format(sql.Identifier(owner))
    return statement
