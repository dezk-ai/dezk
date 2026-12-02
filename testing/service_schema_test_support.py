"""Private current service schema fixtures, not operating-system qualification."""
import os
import importlib
from contextlib import contextmanager
from uuid import UUID, uuid4
import psycopg
from psycopg import sql
from control_plane import dezk_env


def run_schema(*args, **kwargs):
    # Imported on use: fixture child processes import this module without Django settings.
    from testing.service_bootstrap_test_support import run_schema as run
    return run(*args, **kwargs)


def bootstrap_without_root(*args, **kwargs):
    from testing.service_bootstrap_test_support import bootstrap_without_root as bootstrap
    return bootstrap(*args, **kwargs)


def create_database(*args, **kwargs):
    from .postgresql_test_support import create_database as statement
    return statement(*args, **kwargs)


def capture_rows(operator, schema, tables):
    """The rows that a fresh bootstrap committed, table by table."""
    rows = []
    for table in tables:
        columns = [name for name, in operator.execute(
            "SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 "
            "AND NOT attisdropped AND attgenerated='' ORDER BY attnum",
            (schema + '.' + table,)).fetchall()]
        values = operator.execute(sql.SQL('SELECT {} FROM {}').format(
            sql.SQL(',').join(map(sql.Identifier, columns)), sql.Identifier(schema, table))).fetchall()
        if values:
            rows.append((sql.Identifier(schema, table), columns, values))
    return rows


def swap_binding(rows, first, current):
    """Put this test's binding values in place of the first test's.
    A cell changes only when its column has the binding field's name and holds the first value."""
    changed = {name: (first[name], value) for name, value in current.items() if first.get(name) != value}
    if set(current) != set(first):
        raise ValueError('A replayed bootstrap needs the same binding fields as the first test.')
    if not changed:
        return rows
    swapped = []
    for table, columns, values in rows:
        places = [(index, changed[name]) for index, name in enumerate(columns) if name in changed]
        if places:
            values = [list(row) for row in values]
            for row in values:
                for index, (old, new) in places:
                    # A uuid column reads back as UUID; the binding holds its text.
                    if row[index] == old or (isinstance(row[index], UUID) and str(row[index]) == old):
                        row[index] = new
            values = [tuple(row) for row in values]
        swapped.append((table, columns, values))
    return swapped


class ServiceDatabaseFixture:
    fixture_service = None
    fixture_schema = None
    fixture_instance = None
    # The further bootstrap fields of the service (``service_binding``).
    fixture_binding = {}
    # A class that sets this reuses idle sessions instead of a login per
    # transaction. A test that patches or closes a session object must leave it off.
    fixture_pooled_connections = False

    @classmethod
    def setUpClass(cls):
        from .postgresql_test_support import FixtureConnections
        cls.service_connections = FixtureConnections() if cls.fixture_pooled_connections else None
        super().setUpClass()
        from schema_authority.registry import CURRENT
        from schema_authority.instances import resolve_instance
        selected=resolve_instance(CURRENT[cls.fixture_service],cls.fixture_instance)
        if selected.target_schema != cls.fixture_schema:
            raise ValueError('The service fixture schema conflicts with its registry entry.')
        from .postgresql_test_support import PrivateSchemaDatabase
        private = cls.private_database = PrivateSchemaDatabase(cls.fixture_schema, 'provider', migrator=True)
        cls.addClassCleanup(cls.cleanup_database)
        private.create()
        cls.params, cls.admin, cls.operator = private.params, private.admin, private.operator
        cls.database, cls.owner_role, cls.login, cls.role = private.database, private.owner, private.migrator, private.role
        cls.password, cls.operator_password = private.password, private.migration_password
        private.create_schema()
        cls.environment = private.migration_environment(cls.fixture_service, CURRENT[cls.fixture_service].version)
        del cls.environment['SCHEMA_SERVICE']
        if cls.fixture_instance is not None:cls.environment['SCHEMA_INSTANCE']=cls.fixture_instance
        cls.install_fixture_schema()
        cls.operator.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(cls.database), sql.Identifier(cls.role)))
        cls.operator.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(cls.fixture_schema), sql.Identifier(cls.role)))
        cls.grant_runtime()
        cls.bootstrapped = None

    @classmethod
    def install_fixture_schema(cls):
        run_schema(cls.fixture_service, 'django', 'migrate', '--noinput', environment=cls.environment)

    @classmethod
    def grant_runtime(cls):
        from workspaces.runtime_postgresql_schema import runtime_rights
        from .postgresql_test_support import grant_tables
        manifest = importlib.import_module('workspaces.' + cls.fixture_schema + '_schema_generated')
        grant_tables(cls.operator, cls.fixture_schema, cls.role, *runtime_rights(manifest))

    @classmethod
    def cleanup_database(cls):
        if cls.service_connections is not None:
            cls.service_connections.close()
        cls.private_database.close(cls)

    def connect(self):
        parameters = self.params | dict(user=self.role, password=self.password,
                                        dbname=self.database, autocommit=True)
        # Forked reader tests open a fresh session and never touch the parent's pool.
        if self.service_connections is None or self.service_connections.pid != os.getpid():
            return psycopg.connect(**parameters)
        return self.service_connections.connect(**parameters)


    def service_binding(self):
        """The bootstrap fields of this service beyond its database login and identity: ``fixture_binding`` of the
        test class, which a service of another edition sets for its own fields."""
        binding = dict(self.fixture_binding)
        if self.fixture_service=='controller-admission':binding['policy_capacity']=65536
        return binding

    def bootstrap_service(self):
        COLUMNS = importlib.import_module('workspaces.' + self.fixture_schema + '_schema_generated').COLUMNS
        tables = [sql.Identifier(self.fixture_schema, table) for table in COLUMNS]
        self.operator.execute(sql.SQL('TRUNCATE {}').format(sql.SQL(',').join(tables)))
        cls = type(self)
        if cls.bootstrapped is not None:
            # The first test of the class ran the real bootstrap and its refusals in a
            # fresh process. Later tests restore exactly the rows it committed.
            self.identity, self.store, rows, first = cls.bootstrapped
            with psycopg.connect(**self.params, dbname=self.database, autocommit=True) as admin, admin.transaction():
                admin.execute("SET LOCAL session_replication_role = 'replica'")
                self.restore_rows(admin, swap_binding(rows, first, self.service_binding()))
            return
        self.identity,self.store=str(uuid4()),str(uuid4())
        binding = self.service_binding()
        document=dict(schema_version=2,database=self.database,user=self.role,password=self.password,
            host=self.params['host'],port=int(self.params['port']),database_identity=self.identity,store=self.store,
            epoch=1)|binding
        if self.fixture_service=='controller-admission':document['fleet_identity']=str(uuid4())
        bootstrap_without_root(self.fixture_service,self.environment,document)
        cls.bootstrapped = (self.identity, self.store, capture_rows(self.operator, self.fixture_schema, COLUMNS), binding)

    @staticmethod
    def restore_rows(admin, rows):
        for table, columns, values in rows:
            statement = sql.SQL('INSERT INTO {} ({}) OVERRIDING SYSTEM VALUE VALUES ({})').format(
                table, sql.SQL(',').join(map(sql.Identifier, columns)),
                sql.SQL(',').join(sql.Placeholder() * len(columns)))
            with admin.cursor() as cursor:
                cursor.executemany(statement, values)

    @contextmanager
    def inactive_copy(self):
        """Copy this private synthetic provider database; never activate a live selector."""
        import subprocess
        import tempfile
        from pathlib import Path
        copied='provider_restore_'+uuid4().hex
        self.admin.execute(create_database(copied,owner=self.owner_role))
        try:
            with tempfile.TemporaryDirectory(prefix='provider-inactive-copy-') as directory:
                dump=Path(directory)/'provider.dump';descriptor=os.open(dump,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                binary=Path(dezk_env.require('DEZK_TEST_POSTGRESQL_BIN'))
                env=os.environ|{'PGPASSWORD':self.params['password'],'PGSSLMODE':'verify-full',
                                'PGSSLROOTCERT':self.params['sslrootcert']}
                arguments=['--host',self.params['host'],'--port',str(self.params['port']),'--username',self.params['user']]
                with os.fdopen(descriptor,'wb') as output:
                    subprocess.run([str(binary/'pg_dump'),*arguments,'--format=custom','--no-owner','--schema='+self.fixture_schema,
                        '--dbname',self.database],env=env,stdout=output,stderr=subprocess.PIPE,check=True,timeout=30)
                subprocess.run([str(binary/'pg_restore'),*arguments,'--exit-on-error','--no-owner','--role',self.owner_role,
                    '--dbname',copied,str(dump)],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=30)
            with psycopg.connect(**self.params,dbname=copied,autocommit=True) as db:
                db.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(copied)))
                db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
                db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(copied),sql.Identifier(self.role)))
            def connect():
                return psycopg.connect(**(self.params|dict(user=self.role,password=self.password)),dbname=copied,autocommit=True)
            yield connect
        finally:self.admin.execute(sql.SQL('DROP DATABASE {} WITH(FORCE)').format(sql.Identifier(copied)))


class ContentServiceFixture(ServiceDatabaseFixture):
    """One private content database per test class, empty at the start of each test.

    The test keeps its own `store` and `identity` names; the content binding has its own.
    A class with this mixin needs isolated verified-TLS PostgreSQL.
    As the runtime connection factory does, the fixture keeps closed idle runtime
    connections for the next transaction, so a test does not pay a TLS and SCRAM handshake
    for each transaction.
    """
    fixture_service, fixture_schema = 'content-service', 'content_service'
    databases = {'default'}
    _migration_replay = None

    @classmethod
    def install_fixture_schema(cls):
        """Migrate one fixture in each test process and verify each replay before copying its history."""
        from pathlib import Path
        from workspaces.content_service_schema_generated import COLUMNS

        replay = ContentServiceFixture._migration_replay
        if replay is None:
            super().install_fixture_schema()
            if capture_rows(cls.operator, cls.fixture_schema, COLUMNS):
                # A migration that leaves application data still runs for each class.
                ContentServiceFixture._migration_replay = False
                return
            history = cls.operator.execute('SELECT app, name, applied FROM content_service.django_migrations '
                                           'ORDER BY id').fetchall()
            ContentServiceFixture._migration_replay = (cls._fixture_catalog(cls.operator), history)
            return
        if replay is False:
            return super().install_fixture_schema()

        fingerprint, history = replay
        version = cls.environment['SCHEMA_VERSION']
        directory = Path(__file__).resolve().parents[1] / 'workspaces' / 'sql'
        login = cls.params | dict(user=cls.login, password=cls.operator_password)
        with psycopg.connect(**login, dbname=cls.database, autocommit=True) as migrator:
            migrator.execute(sql.SQL('SET ROLE {}').format(sql.Identifier(cls.owner_role)))
            migrator.execute((directory / f'{cls.fixture_schema}_v{version}.sql').read_text())
            if cls._fixture_catalog(migrator) != fingerprint:
                raise AssertionError('Generated content fixture schema differs from the migrated catalog.')
            with migrator.cursor() as cursor:
                cursor.executemany('INSERT INTO content_service.django_migrations (app, name, applied) '
                                   'VALUES (%s, %s, %s)', history)

    @staticmethod
    def _fixture_catalog(db):
        from workspaces.content_service_schema_generated import CATALOG_QUERIES
        from workspaces.runtime_postgresql_schema import schema_fingerprint

        with db.transaction():
            db.execute('SET LOCAL search_path=pg_catalog,content_service')
            return schema_fingerprint(db, CATALOG_QUERIES)

    def end_key_windows(self):
        """Make the next key use a custody resolve (ADR 0227 section 1)."""
        self.services['content'].content.key_windows.close()

    fixture_pooled_connections = True
    _content_bootstrap_seed = None

    @classmethod
    def cleanup_database(cls):
        if cls.__dict__.get('resetter') is not None:
            cls.resetter.close()
        super().cleanup_database()

    def bootstrap_service(self):
        """Verify bootstrap once per test process, then restore the rows with each class's binding."""
        cls = type(self)
        state = cls.bootstrapped
        if state is None:
            seed = ContentServiceFixture._content_bootstrap_seed
            if seed is None:
                super().bootstrap_service()
                identity, store, rows, _ = cls.bootstrapped
                binding = dict(database_identity=identity, store=store, runtime_role=cls.role)
                ContentServiceFixture._content_bootstrap_seed = (rows, binding)
                return
            rows, original_binding = seed
            identity, store = str(uuid4()), str(uuid4())
            binding = dict(database_identity=identity, store=store, runtime_role=cls.role)
            state = (identity, store, swap_binding(rows, original_binding, binding), {})
        COLUMNS = importlib.import_module('workspaces.' + self.fixture_schema + '_schema_generated').COLUMNS
        if cls.__dict__.get('resetter') is None:
            cls.resetter = psycopg.connect(**self.params, dbname=self.database, autocommit=True)
        self.identity, self.store, rows, _ = state
        with cls.resetter.transaction():
            cls.resetter.execute(sql.SQL("SET LOCAL session_replication_role = 'replica';{}").format(sql.SQL(';').join(
                sql.SQL('DELETE FROM {}').format(sql.Identifier(self.fixture_schema, table)) for table in COLUMNS)))
            self.restore_rows(cls.resetter, rows)
        cls.bootstrapped = state

    def content_records(self, *, connect=None, **changes):
        from workspaces.content_records_postgresql import PostgreSQLContentRecords
        if '_content_binding' not in self.__dict__:
            kept = {name: self.__dict__.pop(name) for name in ('identity', 'store') if name in self.__dict__}
            self.bootstrap_service()
            self._content_binding = (self.__dict__.pop('identity'), self.__dict__.pop('store'))
            self.__dict__.update(kept)
        identity, store = self._content_binding
        return PostgreSQLContentRecords(connect or self.connect, **(dict(
            database_identity=identity, store=store, runtime_role=self.role) | changes))

    def current_schedules(self, **kwargs):
        from workspaces.schedule_records_postgresql import PostgreSQLScheduleRecords
        from workspaces.schedule_store import ScheduleStore
        schedules = ScheduleStore.from_records(PostgreSQLScheduleRecords(self.content_records(**kwargs)))
        self.addCleanup(schedules.close)
        return schedules

    def current_bots(self, platform_version=None):
        """A bot store on the content database; the caller closes it."""
        from workspaces.bot_records_postgresql import PostgreSQLBotRecords
        from workspaces.bot_store import BotStore
        return BotStore.from_records(PostgreSQLBotRecords(self.content_records()), platform_version=platform_version)

    def current_rooms(self, **kwargs):
        from workspaces.room_records_postgresql import PostgreSQLRoomRecords
        from workspaces.room_store import RoomStore
        rooms = RoomStore.from_records(PostgreSQLRoomRecords(self.content_records(**kwargs)))
        self.addCleanup(rooms.close)
        return rooms

    def current_conversations(self, tenant, *, authorize=lambda *args: True, resolve_key=lambda *args: b'k' * 32,
                              observe=None, connect=None):
        """One tenant's conversation store on the content database; it registers the namespace."""
        from workspaces.conversation_records_postgresql import PostgreSQLConversationRecords
        from workspaces.conversations import ConversationStore
        records = self.content_records(connect=connect)
        self.content_rows('INSERT INTO conversation_namespaces(tenant) VALUES (?) ON CONFLICT DO NOTHING', (tenant,))
        store = ConversationStore.from_records(PostgreSQLConversationRecords(records, tenant), authorize=authorize,
                                               resolve_key=resolve_key, observe=observe)
        self.addCleanup(store.close)
        return store

    def serve_content_database(self, *, shared_factory=False):
        """Return a content capability; the content openers use this database for the rest of the test.

        The protected profile descriptor and service UID checks are not exercised here;
        test_content_database_launcher and the root qualification cover them.
        With ``shared_factory``, each conversation store must take the service's one factory.
        """
        from unittest.mock import patch
        from workspaces.content_database import ContentWake
        from workspaces.conversation_records_postgresql import PostgreSQLConversationRecords
        from workspaces.conversations import ConversationStore
        from workspaces.room_records_postgresql import PostgreSQLRoomRecords
        from workspaces.room_store import RoomStore
        from workspaces.schedule_records_postgresql import PostgreSQLScheduleRecords
        from workspaces.schedule_store import ScheduleStore
        from workspaces.skill_records_postgresql import PostgreSQLSkillRecords
        from workspaces.skill_store import SkillStore
        fixture, capability = self, dict(profile_fd=99, profile_sha256='0' * 64)
        self.content_records()

        class Factory:
            def open_backend(self):
                return fixture.content_records()

            def close(self):
                pass

        def checked(value, uid):
            fixture.assertEqual((value, uid), (capability, os.geteuid()))

        def conversations(value, tenant, *, expected_uid, authorize, resolve_key, observe=None, factory=None):
            checked(value, expected_uid)
            if shared_factory:
                fixture.assertIs(type(factory), Factory)
            return ConversationStore.from_records(PostgreSQLConversationRecords(
                (factory or Factory()).open_backend(), tenant), authorize=authorize, resolve_key=resolve_key,
                observe=observe)

        def register(value, tenant, *, expected_uid):
            checked(value, expected_uid)
            return fixture.content_rows('INSERT INTO conversation_namespaces(tenant) VALUES (?) ON CONFLICT DO NOTHING',
                                        (tenant,)).rowcount == 1

        def opener(build):
            def open_store(value, *, expected_uid, **kwargs):
                checked(value, expected_uid)
                return build(**kwargs)
            return open_store

        openers = dict(open_content_conversations=conversations, register_content_namespace=register,
            open_content_bots=opener(fixture.current_bots),
            open_content_schedules=opener(lambda: ScheduleStore.from_records(
                PostgreSQLScheduleRecords(fixture.content_records()))),
            open_content_skills=opener(lambda: SkillStore.from_records(PostgreSQLSkillRecords(fixture.content_records()))),
            open_content_rooms=opener(lambda: RoomStore.from_records(PostgreSQLRoomRecords(fixture.content_records()))),
            open_content_wake=opener(lambda: ContentWake(Factory())), open_content_factory=opener(Factory))
        for name, callback in openers.items():
            patcher = patch('workspaces.content_database.' + name, callback)
            patcher.start()
            self.addCleanup(patcher.stop)
        # docs/editions.md: the commercial test support serves its own readers of this database too.
        from testing.edition_test_support import commercial_support
        support = commercial_support()
        if support is not None:
            support.serve_content_extensions(self, Factory, checked)
        # A stream wake goes at once, so a service close does not wait for the 0.1 s coalescing sleep.
        patcher = patch('workspaces.stream_wake.WakeSender.delay', 0)
        patcher.start()
        self.addCleanup(patcher.stop)
        return capability

    def content_rows(self, statement, values=()):
        """Read or change content rows as the database owner; `?` marks a value."""
        from workspaces.content_operation_records import ContentRow, ContentRows
        self.operator.execute('SET search_path=content_service')
        cursor = self.operator.execute(statement.replace('?', '%s'), values)
        names = [column.name for column in cursor.description] if cursor.description else []
        return ContentRows([ContentRow(names, row) for row in cursor.fetchall()] if names else [], cursor.rowcount)


def content_database(case, kind=None):
    """The private content database of a test class that cannot take ContentServiceFixture.

    It skips the test without isolated verified-TLS PostgreSQL.
    The tests of one class share one database, which is empty at the start of each test
    and is dropped after the class.
    With ``kind``, a ContentServiceFixture test class, the result is a case of that class
    on this database, for a test that borrows the fixture of another test class.
    """
    import unittest
    if not dezk_env.get('DEZK_TEST_POSTGRESQL_CA'):
        case.skipTest('Requires isolated verified-TLS PostgreSQL.')
    owner = type(case)
    holders = owner.__dict__.get('_content_database_holders')
    if holders is None:
        holders = owner._content_database_holders = {}
        def drop():
            del owner._content_database_holders
            for holder in holders.values():
                holder.doClassCleanups()
        owner.addClassCleanup(drop)
    holder = holders.get(kind)
    if holder is None:
        holder = type('ContentDatabase', (kind or ContentServiceFixture, unittest.TestCase), {})
        holder.setUpClass()
        holders[kind] = holder
    database = holder()
    case.addCleanup(database.doCleanups)
    return database
