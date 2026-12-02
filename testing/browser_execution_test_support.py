"""Private synthetic fixture backends for the current browser authority tests."""
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID, uuid4
import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]


class NativeBrowserFixture:
    def __init__(self, config, ca):
        from .postgresql_test_support import PrivateSchemaDatabase
        # `config` and `ca` name the Django test database and its CA; the private database reads the same settings.
        self.private = PrivateSchemaDatabase('browser_execution', 'browser', migrator=True)
        self.params = dict(self.private.params, sslmode='verify-full', sslrootcert=ca, require_auth='scram-sha-256')
        self.private.params = self.params
        self.database, self.owner, self.login, self.runtime = (
            self.private.database, self.private.owner, self.private.migrator, self.private.role)
        self.password, self.migration_password = self.private.password, self.private.migration_password
        self.store, self.identity = str(uuid4()), str(uuid4())
        self.ca = ca

    def setup(self, *, seed=True):
        self.private.create()
        self.private.create_schema()
        self.private.operator.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(
            sql.Identifier(self.database), sql.Identifier(self.runtime)))
        self.environment = self.private.migration_environment('browser-execution', 1,
            DJANGO_SETTINGS_MODULE='schema_authority.settings', SCHEMA_DATABASE_CA=self.ca)
        result = subprocess.run([sys.executable,'-m','django','migrate','--noinput'],cwd=ROOT,env=os.environ|self.environment,capture_output=True,text=True,timeout=30)
        if result.returncode:
            raise AssertionError(result.stdout+result.stderr)
        from workspaces import browser_execution_schema_generated as generated
        self.private.grant_runtime(generated)
        if seed:
            self.private.operator.execute('INSERT INTO browser_execution.configuration(store,database_identity,schema_version,epoch,runtime_role) VALUES(%s,%s,1,1,%s)', (self.store,self.identity,self.runtime))
        return self

    def admin(self):
        return psycopg.connect(**self.params,dbname=self.database,autocommit=True)

    def connect(self):
        return psycopg.connect(**(self.params|dict(user=self.runtime,password=self.password)),dbname=self.database,autocommit=True)

    def backend(self):
        from workspaces.browser_execution_records import PostgreSQLBrowserBackend
        return PostgreSQLBrowserBackend(self.connect,database_identity=self.identity,store=self.store,runtime_role=self.runtime,epoch=1)

    def fingerprint(self):
        from workspaces.browser_execution_schema import SCHEMA_QUERIES
        from workspaces.runtime_postgresql_schema import schema_fingerprint
        with self.admin() as db:
            db.execute('SET search_path=pg_catalog,browser_execution')
            return schema_fingerprint(db,SCHEMA_QUERIES)

    def close(self):
        self.private.close()
