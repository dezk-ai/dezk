"""Actual selected records on the owner thread; credential delivery is a test double."""
import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from django.conf import settings
from django.test import SimpleTestCase

from .async_host_gate import SelectedAsyncHostGate, gate_value
from .firecracker import ProviderDenied
from .local_model import HostModelGate
from testing.postgresql_test_support import PrivateSchemaDatabase, install_service_fixture
from .service_schema_current import CurrentHostGateRecords
from control_plane import dezk_env


@skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql',
            'Requires isolated PostgreSQL.')
class AsyncGatePostgreSQLTests(SimpleTestCase):
    databases = {'default'}
    schema_version = 2
    schema_file = 'host_model_gate_v2.sql'
    records_type = CurrentHostGateRecords

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        PrivateSchemaDatabase.for_class(cls, 'host_model_gate', 'async_gate')
        cls.identity, cls.store = str(uuid4()), str(uuid4())
        install_service_fixture(cls, 'host_model_gate', cls.schema_file)
        cls.operator.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(
            sql.Identifier(cls.database), sql.Identifier(cls.role)))
        cls.operator.execute(sql.SQL('GRANT USAGE ON SCHEMA host_model_gate TO {}').format(sql.Identifier(cls.role)))
        cls.operator.execute(sql.SQL('GRANT SELECT,UPDATE(busy) ON host_model_gate.gate TO {}').format(sql.Identifier(cls.role)))

    def setUp(self):
        super().setUp()
        temporary = TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'gate.db'
        # The file is only the operating-system lock; no SQLite gate exists.
        os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        info = self.path.stat(); self.device, self.inode = info.st_dev, info.st_ino
        self.operator.execute('DELETE FROM host_model_gate.gate')
        self.operator.execute('INSERT INTO host_model_gate.gate VALUES(true,%s,%s,1,%s,%s,%s,%s,%s,0)',
            (self.identity, self.store, self.schema_version, self.role, os.geteuid(), self.device, self.inode))
        self.connections = []

    def connect(self):
        parameters = self.params | dict(user=self.role, password=self.password)
        if ca := dezk_env.get('DEZK_TEST_POSTGRESQL_CA'):
            parameters |= dict(sslmode='verify-full', sslrootcert=ca, require_auth='scram-sha-256')
        db = psycopg.connect(**parameters, dbname=self.database, autocommit=True, connect_timeout=5)
        self.connections.append(db)
        return db

    def opener(self, path, configuration):
        records = self.records_type(self.connect, database_identity=self.identity, store=self.store,
            runtime_role=self.role, service_uid=os.geteuid(), lock_device=self.device, lock_inode=self.inode)
        return HostModelGate(path, records=records)

    def owner(self):
        return SelectedAsyncHostGate(self.path, dict(profile_fd=100, profile_sha256='a'*64),
            owner={name: str(uuid4()) for name in ('tenant', 'subject', 'workspace')}, run=str(uuid4()))

    def test_real_records_keep_fresh_sessions_and_creator_thread_for_the_complete_lifecycle(self):
        async def exercise():
            gate = self.owner()
            try:
                for operation in ('open', 'acquire', 'attempted', 'terminal', 'release'):
                    gate_value(await getattr(gate, operation)(), operation)
                self.assertTrue(gate_value(await gate.idle(), 'idle'))
            finally:
                gate_value(await gate.close(), 'close')
        with patch('workspaces.async_host_gate._open_selected', side_effect=self.opener), patch(
                'sqlite3.connect', side_effect=AssertionError('Selected async gate opened SQLite')):
            asyncio.run(exercise())
        self.assertEqual(self.operator.execute('SELECT busy FROM host_model_gate.gate').fetchone(), (0,))
        self.assertEqual(len(self.connections), 5)
        self.assertTrue(all(db.closed for db in self.connections))
        self.assertEqual((self.path.stat().st_dev, self.path.stat().st_ino), (self.device, self.inode))

    def test_actual_failed_terminal_keeps_busy_and_refuses_the_next_acquire(self):
        async def exercise():
            gate = self.owner()
            try:
                gate_value(await gate.open(), 'open'); gate_value(await gate.acquire(), 'acquire')
                gate_value(await gate.attempted(), 'attempted')
                with patch.object(self, 'connect', side_effect=readonly):
                    terminal = await gate.terminal()
                self.assertIsInstance(terminal.error, ProviderDenied)
                gate_value(await gate.release(), 'release')
                self.assertIsInstance((await gate.acquire()).error, ProviderDenied)
            finally:
                gate_value(await gate.close(), 'close')
        # The record factory captures the connection callable on its owner thread.
        original = self.connect
        def selected(path, configuration):
            records = self.records_type(lambda: self.connect(), database_identity=self.identity, store=self.store,
                runtime_role=self.role, service_uid=os.geteuid(), lock_device=self.device, lock_inode=self.inode)
            return HostModelGate(path, records=records)
        def readonly():
            db = original(); db.execute('SET default_transaction_read_only=on'); return db
        with patch('workspaces.async_host_gate._open_selected', side_effect=selected):
            asyncio.run(exercise())
        self.assertEqual(self.operator.execute('SELECT busy FROM host_model_gate.gate').fetchone(), (1,))
        self.assertTrue(all(db.closed for db in self.connections))
