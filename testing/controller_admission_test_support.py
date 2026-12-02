"""A private PostgreSQL controller admission database per test class.

The class database has the current schema (`controller_execution_v2.sql`).
A fresh store starts from the binding rows that `schema_authority` bootstrap writes.
This is test support, not a boundary qualification.
"""
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql

from workspaces.controller_admission_postgresql import (
    ControllerAdmissionRecords, ControllerPolicyRecords, ControllerRepairAuditRecords, PostgreSQLControllerBackend)
from workspaces.controller_selection import ControllerSource
from workspaces.firecracker import ProviderDenied
from .postgresql_test_support import FixtureConnections, PrivateSchemaDatabase


class ControllerAdmissionPostgreSQLFixture:
    controller_connections = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from workspaces import controller_execution_schema_generated as generated
        cls.controller_identity, cls.controller_store = str(uuid4()), str(uuid4())
        database = cls.controller_private = PrivateSchemaDatabase('controller_execution', 'controller', owner=True)
        cls.addClassCleanup(database.close)
        database.create()
        cls.controller_params, cls.controller_database = database.params, database.database
        cls.controller_owner, cls.controller_role = database.owner, database.role
        cls.controller_password = database.password
        cls.controller_operator = operator = database.operator
        owner = sql.Identifier(database.owner)
        operator.execute(sql.SQL('CREATE SCHEMA controller_execution AUTHORIZATION {}').format(owner))
        operator.execute('REVOKE ALL ON SCHEMA controller_execution FROM PUBLIC')
        operator.execute(sql.SQL('SET ROLE {}').format(owner))
        operator.execute(Path(__file__).resolve().parents[1].joinpath('workspaces', 'sql').joinpath('controller_execution_v2.sql').read_text())
        operator.execute('RESET ROLE')
        database.grant_runtime(generated)

    def reuse_controller_connections(self):
        """Keep idle sessions for one case's repeated controller transactions."""
        self.controller_connections = FixtureConnections()
        self.addCleanup(self.controller_connections.close)

    def controller_connect(self):
        params = self.controller_params | dict(user=self.controller_role, password=self.controller_password)
        connect = self.controller_connections.connect if self.controller_connections else psycopg.connect
        return connect(**params, dbname=self.controller_database, autocommit=True, connect_timeout=5)

    def fresh_controller_admission(self):
        """Empty records and the binding rows, as `schema_authority` bootstrap writes them."""
        from workspaces import controller_execution_schema_generated as generated
        self.controller_fleet = str(uuid4())
        with self.controller_operator.transaction():
            self.controller_operator.execute(sql.SQL('TRUNCATE {}').format(sql.SQL(',').join(
                sql.Identifier('controller_execution', table) for table in generated.COLUMNS)))
            self.controller_operator.execute(
                'INSERT INTO controller_execution.configuration(store,database_identity,schema_version,epoch,'
                'runtime_role) VALUES(%s,%s,2,1,%s)',
                (self.controller_store, self.controller_identity, self.controller_role))
            self.controller_operator.execute(
                'INSERT INTO controller_execution.fleet_admission(store,identity) VALUES(%s,%s)',
                (self.controller_store, self.controller_fleet))

    def controller_execute(self, statement, values=()):
        """Read or change this class database as its operator, for checks and synthetic state."""
        return self.controller_operator.execute(statement, values)

    def controller_backend(self, connect=None):
        return PostgreSQLControllerBackend(connect or self.controller_connect,
            database_identity=self.controller_identity, store=self.controller_store,
            runtime_role=self.controller_role)

    def controller_admission_records(self, connect=None):
        return ControllerAdmissionRecords(self.controller_backend(connect), fleet_identity=self.controller_fleet)

    def controller_policy_records(self):
        return ControllerPolicyRecords(self.controller_backend(), fleet_identity=self.controller_fleet)

    def controller_repair_audit_records(self):
        return ControllerRepairAuditRecords(self.controller_backend(), fleet_identity=self.controller_fleet)

    def admission_queue(self, path, **options):
        """A ``WorkspaceAdmission`` over the class database with the private lock root at ``path``."""
        from workspaces.dispatch_queue import WorkspaceAdmission
        return WorkspaceAdmission(path, records=self.controller_admission_records(), **options)

    def controller_source(self, path):
        """A controller source over the class database for the admission locator ``path``."""
        return FixtureControllerSource(self, path)


class FixtureControllerSource(ControllerSource):
    """The selected source shape over a private test database; it reads no root profile or marker.

    ``selected`` set to False makes each selection check refuse, as a changed marker does.
    """

    def __init__(self, fixture, path):
        self.path, self.fixture, self.selected = Path(path), fixture, True
        self.descriptor = self.factory = None
        self.selection = dict(schema=1, service='controller-admission',
                              database_identity=fixture.controller_identity, store=fixture.controller_store)

    def check_selection(self):
        if not self.selected:
            raise ProviderDenied('Selected controller database capability required.')

    def admission_records(self, path):
        if Path(path) != self.path:
            raise ProviderDenied('Selected controller database capability required.')
        self.check_selection()
        return self.fixture.controller_admission_records()

    def policy(self, path):
        from workspaces.policy_decision import PolicyDecisionStore
        self.check_selection()
        records = self.fixture.controller_policy_records()
        try:
            store = PolicyDecisionStore.from_records(records, capacity=65536)
        except BaseException:
            records.close()
            raise
        store.controller_path = Path(path)
        return store

    def repair_audit(self, path):
        from workspaces.repair_audit import RepairAuditStore
        self.check_selection()
        audit = RepairAuditStore.from_records(self.fixture.controller_repair_audit_records())
        audit.path = Path(path)
        return audit

    def close(self):
        pass
