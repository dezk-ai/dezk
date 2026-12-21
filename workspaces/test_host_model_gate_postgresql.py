"""Real PostgreSQL busy state with the original host file lock."""
from contextlib import contextmanager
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
from .firecracker import ProviderDenied
from testing.postgresql_test_support import PrivateSchemaDatabase, install_service_fixture
from .runtime_postgresql_profile import end_service_connection
from .runtime_postgresql_schema import forget_verified_schemas
from .local_model import HostModelGate
from .model_worker_state import model_quiescent
from .service_schema_current import CurrentHostGateRecords
from control_plane import dezk_env


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql','Requires isolated PostgreSQL.')
class HostGatePostgreSQLTests(SimpleTestCase):
    schema_version = 2
    schema_file = 'host_model_gate_v2.sql'
    records_type = CurrentHostGateRecords
    # The schema version field of a protected profile of this schema.
    profile_fields = {'schema_version': 2}
    databases={'default'}
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        PrivateSchemaDatabase.for_class(cls,'host_model_gate','host_gate')
        cls.identity=str(uuid4());cls.store=str(uuid4())
        install_service_fixture(cls, 'host_model_gate', cls.schema_file)
        cls.operator.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(cls.database),sql.Identifier(cls.role)))
        cls.operator.execute(sql.SQL('GRANT USAGE ON SCHEMA host_model_gate TO {}').format(sql.Identifier(cls.role)))
        cls.operator.execute(sql.SQL('GRANT SELECT,UPDATE(busy) ON host_model_gate.gate TO {}').format(sql.Identifier(cls.role)))
    def setUp(self):
        super().setUp()
        directory=TemporaryDirectory();self.addCleanup(directory.cleanup)
        self.root=Path(directory.name);self.path=self.root/'host.db'
        # The file is only the operating-system lock; no SQLite gate exists.
        os.close(os.open(self.path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600))
        info=self.path.stat();self.device,self.inode=info.st_dev,info.st_ino
        self.operator.execute('DELETE FROM host_model_gate.gate')
        self.operator.execute('INSERT INTO host_model_gate.gate VALUES(true,%s,%s,1,%s,%s,%s,%s,%s,0)',
            (self.identity,self.store,self.schema_version,self.role,os.geteuid(),self.device,self.inode))
    def connect(self):
        params=self.params|dict(user=self.role,password=self.password)
        if ca:=dezk_env.get('DEZK_TEST_POSTGRESQL_CA'):params|=dict(sslmode='verify-full',sslrootcert=ca,require_auth='scram-sha-256')
        return psycopg.connect(**params,dbname=self.database,autocommit=True,connect_timeout=5)
    def records(self):
        # A new store stands for a new process; a warm process does not verify again.
        forget_verified_schemas()
        return self.records_type(self.connect,database_identity=self.identity,store=self.store,
            runtime_role=self.role,service_uid=os.geteuid(),lock_device=self.device,lock_inode=self.inode)
    def gate(self,path=None):
        with patch('sqlite3.connect',side_effect=AssertionError('Selected host gate opened SQLite')):
            gate=HostModelGate(path or self.path,records=self.records())
        self.addCleanup(lambda:gate.close() if gate.fd is not None else None)
        return gate
    def close_gate(self,gate):gate.close();gate.fd=None
    def test_runtime_transaction_arms_its_bound(self):
        from .test_runtime_postgresql_startup import assert_armed_runtime_bound
        records = self.records()
        self.addCleanup(records.close)
        with records._session(readonly=True) as (db, _):
            assert_armed_runtime_bound(self, db)
    def test_original_file_lock_excludes_another_holder_and_close_retains_busy(self):
        first=self.gate();second=self.gate()
        with patch('sqlite3.connect',side_effect=AssertionError('Selected host gate opened SQLite')):
            first.acquire()
            with self.assertRaisesRegex(ProviderDenied,'invocation active'):second.acquire()
            first.attempted();self.close_gate(first)
            with self.assertRaisesRegex(ProviderDenied,'requires reconciliation'):second.acquire()
        self.assertEqual(self.operator.execute('SELECT busy FROM host_model_gate.gate').fetchone(),(1,))
    def test_terminal_clears_postgresql_and_a_gate_without_records_refuses(self):
        gate=self.gate()
        with patch('sqlite3.connect',side_effect=AssertionError('Selected host gate opened SQLite')):
            gate.acquire();gate.attempted();gate.terminal();gate.release()
            self.assertTrue(gate.idle());gate.acquire();gate.release()
        # A clean transaction gives its connection back, and a failed one closes it.
        with patch('workspaces.host_model_gate_postgresql.end_service_connection',wraps=end_service_connection) as ended:
            self.assertTrue(gate.idle())
            self.assertEqual({call.args[2] for call in ended.call_args_list},{True})
            ended.reset_mock()
            with self.assertRaises(ValueError),gate.records._session(readonly=True):raise ValueError
            self.assertEqual([call.args[2] for call in ended.call_args_list],[False])
        with self.assertRaisesRegex(ProviderDenied,'PostgreSQL selection'):HostModelGate(self.path,records=None)
        self.assertEqual((self.path.stat().st_dev,self.path.stat().st_ino),(self.device,self.inode))
    def test_cleanup_uses_postgresql_under_the_existing_shared_lock(self):
        gate=self.gate();worker=self.root/'worker.lock'
        with patch('sqlite3.connect',side_effect=AssertionError('Selected cleanup opened SQLite')):
            self.assertTrue(model_quiescent(worker,self.path,os.geteuid(),gate_records=gate.records))
            gate.acquire();self.assertFalse(model_quiescent(worker,self.path,os.geteuid(),gate_records=gate.records))
            gate.attempted();gate.release()
            self.assertFalse(model_quiescent(worker,self.path,os.geteuid(),gate_records=gate.records))
            with patch.object(gate.records,'connect',side_effect=OSError('synthetic outage')):
                self.assertFalse(model_quiescent(worker,self.path,os.geteuid(),gate_records=gate.records))
    def test_wrong_lock_inode_is_not_authority_to_use_the_global_gate(self):
        other=self.root/'other.db';other.touch(mode=0o600)
        with self.assertRaises(ProviderDenied):self.gate(other)
    def test_missing_state_cannot_recreate_an_idle_gate(self):
        gate=self.gate();gate.acquire();gate.attempted();gate.release()
        self.operator.execute('DELETE FROM host_model_gate.gate')
        with self.assertRaises(ProviderDenied):gate.acquire()
        with self.assertRaises(ProviderDenied):self.records()
        self.assertEqual(self.operator.execute('SELECT count(*) FROM host_model_gate.gate').fetchone(),(0,))
    def test_failed_terminal_write_keeps_crash_quarantine(self):
        gate=self.gate();gate.acquire();gate.attempted()
        def readonly():
            db=self.connect();db.execute('SET default_transaction_read_only=on');return db
        with patch.object(gate.records,'connect',readonly):
            with self.assertRaises(ProviderDenied):gate.terminal()
        gate.release()
        with self.assertRaisesRegex(ProviderDenied,'requires reconciliation'):gate.acquire()
    def test_lost_attempt_commit_reply_never_admits_or_resets_computation(self):
        gate=self.gate();gate.acquire();session=gate.records._session
        @contextmanager
        def lost_reply(*,readonly):
            with session(readonly=readonly) as value:yield value
            if not readonly:raise OSError('synthetic lost durable busy reply')
        with patch.object(gate.records,'_session',lost_reply):
            with self.assertRaises(OSError):gate.attempted()
        gate.release();self.close_gate(gate)
        replacement=self.gate()
        with self.assertRaisesRegex(ProviderDenied,'requires reconciliation'):replacement.acquire()
    def test_runtime_cannot_replace_gate_identity_or_create_an_empty_gate(self):
        for statement in ('DELETE FROM host_model_gate.gate','UPDATE host_model_gate.gate SET epoch=epoch+1',
                'UPDATE host_model_gate.gate SET lock_inode=lock_inode+1','TRUNCATE host_model_gate.gate',
                'CREATE TABLE host_model_gate.untrusted(id integer)'):
            with self.subTest(statement=statement),self.connect() as db:
                with self.assertRaises(psycopg.Error):db.execute(statement)
        self.assertTrue(self.gate().idle())

    @skipUnless(dezk_env.get('DEZK_NATIVE_HOST_GATE_PROFILE')=='1','Separate root-to-service credential qualification.')
    def test_native_service_exit_retains_busy_and_legacy_file_identity(self):
        import json,subprocess
        # Both schemas use the idle gate row from setUp; the file is only the lock.
        payload=dict(database=self.database,user=self.role,password=self.password,port=int(self.params['port']),
            database_identity=self.identity,store=self.store,service_uid=os.geteuid(),lock_device=self.device,lock_inode=self.inode,
            certificate=Path(dezk_env.require('DEZK_TEST_POSTGRESQL_CA')).read_text(),
            root=str(Path(__file__).resolve().parents[1]),source=str(self.path),operator_user=self.params['user'],operator_password=self.params['password'],
            profile_fields=self.profile_fields)
        program=r'''import json,os,sys,tempfile,subprocess
from pathlib import Path
value=json.load(sys.stdin);project=value.pop('root');sys.path.insert(0,project)
from workspaces.host_model_gate_database import host_gate_descriptor_for_service,HostGateConnectionFactory
from scripts.host_model_gate_launcher import configured_host_gate_launcher
from workspaces.alert_selection import profile_binding
from workspaces.operator_records import digest
from workspaces.firecracker import ProviderDenied
import hashlib
from unittest.mock import patch
assert os.geteuid()==0
source=value.pop('source');uid=value['service_uid']
operator_user=value.pop('operator_user');operator_password=value.pop('operator_password')
fields=value.pop('profile_fields')
worker=r"""import os,sys
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
from workspaces.host_model_gate_database import HostGateConnectionFactory
from workspaces.host_model_gate_launch import open_host_model_gate
from workspaces.firecracker import ProviderDenied
assert os.geteuid()==int(sys.argv[4])
try:open(sys.argv[5]).close()
except PermissionError:pass
else:raise AssertionError('Service opened root-private credential path')
fd=int(sys.argv[2])
from workspaces.host_model_gate_launch import protect_host_gate_profile
protect_host_gate_profile(dict(profile_fd=fd,profile_sha256=sys.argv[7]))
assert not os.get_inheritable(fd)
pid=os.fork()
if pid==0:
 try:os.fstat(fd)
 except OSError:os._exit(0)
 os._exit(1)
assert os.waitpid(pid,0)[1]==0
factory=HostGateConnectionFactory(fd,expected_uid=os.geteuid())
with patch('sqlite3.connect',side_effect=AssertionError('Native selected gate opened SQLite')):
 gate=open_host_model_gate(sys.argv[3],dict(profile_fd=fd,profile_sha256=sys.argv[7]))
 if sys.argv[6]=='attempt':
  first=factory();second=factory()
  try:
   try:factory()
   except ProviderDenied:pass
   else:raise AssertionError('Connection budget exceeded')
  finally:first.close();second.close()
  gate.acquire();gate.attempted()
  os._exit(42)
 try:
  try:gate.acquire()
  except ProviderDenied:pass
  else:raise AssertionError('Process loss reset the durable gate')
  assert not gate.locked and not gate.idle()
 finally:gate.close();factory.close();os.close(fd)
print('Native service crash quarantine without SQLite: passed')
"""
with tempfile.TemporaryDirectory(prefix='host-gate-native-profile-') as directory:
 root=Path(directory);root.chmod(0o755)
 ca=root/'ca.crt';ca.write_text(value.pop('certificate'));ca.chmod(0o644)
 private=root/'private';private.mkdir(mode=0o700)
 budget=root/(value['database_identity']+'-'+value['store']+'-1');budget.mkdir(mode=0o700);os.chown(budget,uid,uid)
 for n in ('0','1'):(budget/n).touch(mode=0o600);os.chown(budget/n,uid,uid)
 profile=value|dict(schema=1,service='host-model-gate',host='127.0.0.1',sslrootcert=str(ca),epoch=1,budget_directory=str(budget))|fields
 path=private/'runtime.json';path.write_text(json.dumps(profile));path.chmod(0o600)
 fd=host_gate_descriptor_for_service(path,expected_uid=uid)
 factory=HostGateConnectionFactory(fd,expected_uid=uid)
 records=factory.open_backend()
 try:assert records.read_busy()==0
 finally:records.close()
 binding=profile_binding(factory.profile,uid);factory.close();os.close(fd)
 state=root/'state';state.mkdir(mode=0o700)
 assert configured_host_gate_launcher(state,service_uid=uid) is None
 pins=state/'pins';pins.mkdir(mode=0o700)
 pin=dict(schema=1,service='host-model-gate',runtime_profile=str(path),profile_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),binding=binding,operator='operator:host-gate-fixture')
 launch=pins/'host-model-gate-database.json';launch.write_text(json.dumps(pin));launch.chmod(0o600)
 try:configured_host_gate_launcher(state,service_uid=uid)
 except ProviderDenied:pass
 else:raise AssertionError('Partial launch pin accepted')
 required=state/'host-model-gate.postgresql-required.json'
 required.write_text(json.dumps(dict(schema=1,service='host-model-gate',launch_sha256=digest(pin))));required.chmod(0o600)
 launcher=configured_host_gate_launcher(state,service_uid=uid)
 selected=launcher.turn();channel=selected.__enter__();fd=channel['profile_fd']
 try:
  def run(mode):
   return subprocess.run([sys.executable,'-I','-c',worker,project,str(fd),source,str(uid),str(path),mode,channel['profile_sha256']],
    user=uid,group=uid,extra_groups=(),pass_fds=(fd,),text=True,capture_output=True,timeout=20)
  with patch('sqlite3.connect',side_effect=AssertionError('Selected quiescence opened SQLite')):
   assert launcher.quiescent(Path(source).parent/'worker.lock',source)
  first=run('attempt');assert first.returncode==42,first.stderr
  factory=HostGateConnectionFactory(fd,expected_uid=uid)
  try:
   records=factory.open_backend()
   try:assert records.read_busy()==1
   finally:records.close()
  finally:factory.close()
  with patch('sqlite3.connect',side_effect=AssertionError('Selected quiescence opened SQLite')):
   assert not launcher.quiescent(Path(source).parent/'worker.lock',source)

  second=run('reopen');assert second.returncode==0,second.stderr
  assert 'passed' in second.stdout
  assert (Path(source).stat().st_dev,Path(source).stat().st_ino)==(value['lock_device'],value['lock_inode'])
  path.write_text(json.dumps(profile,indent=2))
  try:
   with launcher.turn():pass
  except ProviderDenied:pass
  else:raise AssertionError('Changed profile hash accepted')
 finally:selected.__exit__(None,None,None)
print('Root profile, verified TLS, service UID, process loss and retained inode: passed')
'''
        from testing.postgresql_test_support import root_python_command
        command, child_env = root_python_command('-I', '-c', program)
        result=subprocess.run(command,input=json.dumps(payload),text=True,capture_output=True,timeout=50,env=child_env)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('passed',result.stdout)
        self.assertEqual(self.operator.execute('SELECT busy FROM host_model_gate.gate').fetchone(),(1,))
        self.assertEqual((self.path.stat().st_dev,self.path.stat().st_ino),(self.device,self.inode))

    def test_disabled_identity_trigger_never_becomes_a_fresh_idle_store(self):
        gate=self.gate();gate.acquire();gate.attempted();gate.release()
        self.operator.execute('ALTER TABLE host_model_gate.gate DISABLE TRIGGER preserve_gate_binding')
        try:
            with self.assertRaises(ProviderDenied):self.records()
            with self.assertRaises(ProviderDenied):gate.idle()
        finally:self.operator.execute('ALTER TABLE host_model_gate.gate ENABLE TRIGGER preserve_gate_binding')
        self.assertFalse(gate.idle())

        # Unified node.host_model_gate verification, detection, and runtime path on an isolated DB.
        from .host_model_gate_database import _host_model_gate_is_unified
        from .service_schema_current import UnifiedHostGateRecords
        from testing.postgresql_test_support import create_database

        self.assertFalse(_host_model_gate_is_unified(self.connect))
        u_db = 'u_hmg_' + uuid4().hex
        u_role = 'u_hmg_' + uuid4().hex[:16]
        u_store = str(uuid4())
        self.admin.execute(create_database(u_db))
        self.admin.execute(
            sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION').format(
                sql.Identifier(u_role), sql.Literal(self.password),
            )
        )
        def _cleanup_u():
            self.admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(u_db)))
            self.admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(u_role)))
        self.addCleanup(_cleanup_u)

        def u_connect():
            params = self.params | dict(user=u_role, password=self.password)
            if ca := dezk_env.get('DEZK_TEST_POSTGRESQL_CA'):
                params |= dict(sslmode='verify-full', sslrootcert=ca, require_auth='scram-sha-256')
            return psycopg.connect(**params, dbname=u_db, autocommit=True, connect_timeout=5)

        with psycopg.connect(**self.params, dbname=u_db, autocommit=True) as setup_db:
            setup_db.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(u_db)))
            setup_db.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
            setup_db.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(u_db), sql.Identifier(u_role)))
            setup_db.execute('CREATE SCHEMA node')
            setup_db.execute('REVOKE ALL ON SCHEMA node FROM PUBLIC')
            setup_db.execute(
                'CREATE TABLE node.host_model_gate ('
                'singleton boolean DEFAULT true NOT NULL, database_identity uuid NOT NULL, '
                'store uuid NOT NULL PRIMARY KEY, epoch bigint NOT NULL, schema_version smallint NOT NULL, '
                'runtime_role text NOT NULL, service_uid bigint NOT NULL, lock_device bigint NOT NULL, '
                'lock_inode bigint NOT NULL, busy bigint NOT NULL CHECK (busy IN (0, 1, 2)))'
            )
            setup_db.execute(
                'CREATE FUNCTION node.preserve_host_model_gate_binding() RETURNS trigger '
                'LANGUAGE plpgsql SET search_path = pg_catalog AS $$ BEGIN RETURN NEW; END; $$'
            )
            setup_db.execute(
                'CREATE TRIGGER preserve_host_model_gate_binding BEFORE UPDATE ON node.host_model_gate '
                'FOR EACH ROW EXECUTE FUNCTION node.preserve_host_model_gate_binding()'
            )
            setup_db.execute('REVOKE ALL ON FUNCTION node.preserve_host_model_gate_binding() FROM PUBLIC')
            setup_db.execute('ALTER TABLE node.host_model_gate ENABLE ROW LEVEL SECURITY')
            setup_db.execute('ALTER TABLE node.host_model_gate FORCE ROW LEVEL SECURITY')
            setup_db.execute(
                'CREATE POLICY host_model_gate_role_isolation ON node.host_model_gate '
                'AS PERMISSIVE FOR ALL USING (runtime_role = current_user) WITH CHECK (runtime_role = current_user)'
            )
            setup_db.execute(sql.SQL('GRANT USAGE ON SCHEMA node TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(sql.SQL('GRANT SELECT, UPDATE(busy) ON node.host_model_gate TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(
                'INSERT INTO node.host_model_gate VALUES(true,%s,%s,1,2,%s,%s,%s,%s,0)',
                (self.identity, u_store, u_role, os.geteuid(), self.device, self.inode),
            )
            with self.assertRaises(ProviderDenied):
                _host_model_gate_is_unified(lambda: psycopg.connect(**(self.params | dict(user=u_role, password=self.password)), dbname=u_db, autocommit=False))

            self.assertTrue(_host_model_gate_is_unified(u_connect))
            forget_verified_schemas()
            u_rec = UnifiedHostGateRecords(
                u_connect, database_identity=self.identity, store=u_store,
                runtime_role=u_role, service_uid=os.geteuid(), lock_device=self.device, lock_inode=self.inode,
            )
            u_gate = HostModelGate(self.path, records=u_rec)
            try:
                self.assertTrue(u_gate.idle())
                u_gate.acquire()
                u_gate.attempted()
                u_gate.release()
                self.assertFalse(u_gate.idle())
            finally:
                u_gate.close()

            # Dual-schema exposure and column/policy tampering fail closed.
            setup_db.execute('CREATE SCHEMA host_model_gate')
            setup_db.execute('REVOKE ALL ON SCHEMA host_model_gate FROM PUBLIC')
            setup_db.execute('CREATE TABLE host_model_gate.gate (singleton boolean)')
            setup_db.execute(sql.SQL('GRANT USAGE ON SCHEMA host_model_gate TO {}').format(sql.Identifier(u_role)))
            setup_db.execute(sql.SQL('GRANT SELECT ON host_model_gate.gate TO {}').format(sql.Identifier(u_role)))
            with self.assertRaises(ProviderDenied):
                _host_model_gate_is_unified(u_connect)
            forget_verified_schemas()
            with self.assertRaises(ProviderDenied):
                UnifiedHostGateRecords(
                    u_connect, database_identity=self.identity, store=u_store,
                    runtime_role=u_role, service_uid=os.geteuid(), lock_device=self.device, lock_inode=self.inode,
                )
            setup_db.execute('DROP SCHEMA host_model_gate CASCADE')
            setup_db.execute('CREATE POLICY evil_hmg_allow ON node.host_model_gate FOR SELECT USING (true)')
            forget_verified_schemas()
            with self.assertRaises(ProviderDenied):
                UnifiedHostGateRecords(
                    u_connect, database_identity=self.identity, store=u_store,
                    runtime_role=u_role, service_uid=os.geteuid(), lock_device=self.device, lock_inode=self.inode,
                )
            setup_db.execute('DROP POLICY evil_hmg_allow ON node.host_model_gate')
            setup_db.execute('ALTER TABLE node.host_model_gate ADD COLUMN extra text')
            forget_verified_schemas()
            with self.assertRaises(ProviderDenied):
                UnifiedHostGateRecords(
                    u_connect, database_identity=self.identity, store=u_store,
                    runtime_role=u_role, service_uid=os.geteuid(), lock_device=self.device, lock_inode=self.inode,
                )
