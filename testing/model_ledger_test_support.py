"""PostgreSQL model token ledger for broker tests (ADR 0198).

Not collected by the test runner. Each test class gets one private database.
Each test gets its own ledger namespace (store), as one serving process does.
"""
import os
from uuid import uuid4

import psycopg
from psycopg import sql

from workspaces import model_ledger_schema_generated
from workspaces.model_protocol import DEFAULT_TURN_ROUNDS
from .postgresql_test_support import FixtureConnections, PrivateSchemaDatabase, install_service_fixture, share_database
from workspaces.runtime_postgresql_schema import forget_verified_schemas
from workspaces.service_schema_current import CurrentModelLedgerRecords
from control_plane import dezk_env


class ModelLedgerPostgreSQLFixture:
    model_attempts = DEFAULT_TURN_ROUNDS + 2
    schema_version = 2
    schema_file = 'model_ledger_v2.sql'
    namespace_write_checks = 1
    records_type = CurrentModelLedgerRecords
    databases = {'default'}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ledger_connections = FixtureConnections()
        cls.identity = str(uuid4())
        database = cls.ledger_database = PrivateSchemaDatabase(
            'model_ledger', 'ledger', creation=getattr(cls, 'database_creation_options', None))
        cls.addClassCleanup(cls.cleanup_database)
        database.create()
        cls.params, cls.admin, cls.operator = database.params, database.admin, database.operator
        cls.database, cls.role, cls.password = database.database, database.role, database.password
        install_service_fixture(cls, 'model_ledger', 'model_ledger_v2.sql')
        database.grant_runtime(model_ledger_schema_generated)

    @classmethod
    def cleanup_database(cls):
        cls.ledger_connections.close()
        cls.ledger_database.close()

    def namespace(self, tenant, *, budget=100000, attempts=10):
        store = str(uuid4())
        with self.operator.transaction():
            self.operator.execute('INSERT INTO model_ledger.configuration(store,database_identity,schema_version,epoch,'
                                  'runtime_role) VALUES(%s,%s,%s,1,%s)', (store, self.identity, self.schema_version, self.role))
            self.operator.execute('INSERT INTO model_ledger.budget VALUES(%s,%s,%s,%s,%s,%s)',
                                  (store, tenant, budget, 'tokens', attempts, attempts))
        return store

    def backend(self, store=None, **changes):
        # A new store stands for a new process; a warm process does not verify again.
        forget_verified_schemas()

        def connect():
            params = self.params | dict(user=self.role, password=self.password)
            if ca := dezk_env.get('DEZK_TEST_POSTGRESQL_CA'):
                params |= dict(sslmode='verify-full', sslrootcert=ca, require_auth='scram-sha-256')
            return self.ledger_connections.connect(**params, dbname=self.database, autocommit=True, connect_timeout=5)
        result = self.records_type(connect, **(dict(database_identity=self.identity, store=store or self.store,
                                                    runtime_role=self.role) | changes))
        self.addCleanup(result.close)
        return result

    def clear_ledger(self):
        """Remove every namespace, so the operator view sees only this test's rows."""
        tables = [name for name, in self.operator.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname='model_ledger'").fetchall()]
        self.operator.execute(sql.SQL('TRUNCATE {}').format(
            sql.SQL(',').join(sql.Identifier('model_ledger', name) for name in tables)))

    def model_ledger(self, *, tenant=None, budget=100000, attempts=None):
        """A ledger over a new namespace; with the same store it stands for a restarted process."""
        from workspaces.model_broker import ModelLedger
        tenant = self.owner['tenant'] if tenant is None else tenant
        self.ledger_attempts = self.model_attempts if attempts is None else attempts
        self.ledger_namespace = self.namespace(tenant, budget=budget, attempts=self.ledger_attempts)
        self.ledger_tenant = tenant
        return ModelLedger.from_records(self.backend(self.ledger_namespace), tenant, attempt_limit=self.ledger_attempts)

    def reopen_ledger(self, *, attempts=None):
        """The same namespace, opened again as a restarted process opens it."""
        from workspaces.model_broker import ModelLedger
        return ModelLedger.from_records(self.backend(self.ledger_namespace), self.ledger_tenant,
                                        attempt_limit=self.ledger_attempts if attempts is None else attempts)


def share_ledger_database(target, source):
    """Give a hand-built fixture instance the ledger database of the running test `source`."""
    return share_database(target, source, ('params', 'database', 'role', 'password', 'identity', 'operator',
                                            'schema_version', 'records_type', 'ledger_connections'))


class LedgerRow(tuple):
    """A result row read by position or by column name."""

    def __new__(cls, names, values):
        row = super().__new__(cls, values)
        row._names = names
        return row

    def keys(self):
        return list(self._names)

    def __getitem__(self, key):
        if isinstance(key, str):
            return tuple.__getitem__(self, self._names.index(key))
        return tuple.__getitem__(self, key)


class LedgerResult:
    def __init__(self, rows, rowcount, description):
        self.rows, self.rowcount, self.description = rows, rowcount, description

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)

    def __iter__(self):
        return iter(self.rows)


class LedgerTables:
    """The operator's view of the model ledger tables, for test assertions and fault injection.

    It reads and changes rows as the database owner, outside the runtime role and its checks.
    Row triggers are off by default, as a direct change of an old SQLite file had none.
    """

    def __init__(self, operator, *, triggers=False, schema='model_ledger'):
        self.operator, self.triggers, self.schema = operator, triggers, schema

    def execute(self, query, values=()):
        query = query.replace('%', '%%').replace('?', '%s')
        with self.operator.transaction():
            self.operator.execute(sql.SQL('SET LOCAL search_path={}').format(sql.Identifier(self.schema)))
            if not self.triggers:
                self.operator.execute('SET LOCAL session_replication_role=replica')
            cursor = self.operator.execute(query, tuple(values))
            description = cursor.description
            rows = []
            if description:
                names = [column.name for column in description]
                rows = [LedgerRow(names, values) for values in cursor.fetchall()]
            return LedgerResult(rows, cursor.rowcount, description)

    def commit(self):
        """Each statement commits at once."""


class CurrentLedgerSchema:
    """The current ledger schema that the installs run."""
    schema_version = 2
    schema_file = 'model_ledger_v2.sql'
    namespace_write_checks = 1
    records_type = CurrentModelLedgerRecords
