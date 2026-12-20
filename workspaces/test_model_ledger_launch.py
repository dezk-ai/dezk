"""Real namespace allocation, quota preservation and worker source selection."""
from contextlib import contextmanager
import json
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import SimpleTestCase
import psycopg

from .firecracker import ProviderDenied
from .model_broker import ModelLedger
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture
from . import test_model_input_sources as source_tests
from .model_ledger_database import ModelLedgerConnectionFactory
from .model_ledger_source import ModelLedgerSourceGuard
from .model_ledger_launch import (_attach_namespace,allocate_namespace,failure,ledger_run,open_model_ledger,
    MODEL_ATTEMPT_TOKEN_BUDGET,MODEL_ATTEMPT_LIMIT,publish_record)
from .model_ledger_namespace import namespace_for_run
from .network_observation_database import _BudgetedConnection
from .test_model_ledger_database import ModelProfileFixture
from testing.model_ledger_test_support import ModelLedgerPostgreSQLFixture
from control_plane import dezk_env


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql','Requires isolated PostgreSQL.')
class ModelLedgerLaunchTests(ModelLedgerPostgreSQLFixture,ModelProfileFixture,SimpleTestCase):
    # The current schema that an install runs (ADR 0210 run namespace lifecycle).
    schema_version=2;schema_file='model_ledger_v2.sql'
    def setUp(self):
        super().setUp()
        ca=dezk_env.get('DEZK_TEST_POSTGRESQL_CA')
        if ca:self.ca.write_bytes(Path(ca).read_bytes())
        self.document.update(database=self.database,user=self.role,password=self.password,port=int(self.params['port']))
        self.write_document()
        self.operator.execute('INSERT INTO model_ledger.configuration(store,database_identity,schema_version,epoch,runtime_role) VALUES(%s,%s,%s,1,%s)',(self.store_id,self.identity,self.schema_version,self.role))
        if not ca:
            original=_BudgetedConnection.connect
            def connect(**kwargs):
                return original(**(self.params|dict(user=kwargs['user'],password=kwargs['password'])),dbname=kwargs['dbname'],autocommit=True,connect_timeout=2)
            self.enterContext(patch('workspaces.runtime_postgresql_primitives._BudgetedConnection.connect',side_effect=connect))
        self.factory=ModelLedgerConnectionFactory(self.descriptor(),expected_uid=self.uid);self.addCleanup(self.factory.close)
        self.allocations=self.private/'allocations';self.allocations.mkdir(mode=0o700)
        self.owner={k:str(uuid4()) for k in ('tenant','subject','workspace')};self.run=str(uuid4())
        self.worker=self.root/'worker';self.worker.mkdir(mode=0o700)
        (self.worker/'runs').mkdir(mode=0o700);(self.worker/'runs'/self.run).mkdir(mode=0o700)
        self.source=self.worker/'runs'/self.run/'model.db'
        self.namespace_id=namespace_for_run(self.store_id,self.owner,self.run)
        self.record=self.allocations/self.namespace_id

    def allocate(self,**changes):
        args=dict(owner=self.owner,run=self.run,source_release='a'*40,operator_identity='operator:fixture')|changes
        with patch('os.geteuid',return_value=0):
            return allocate_namespace(self.operator,self.factory,self.allocations,**args)

    def attach(self,allocation,**changes):
        args=dict(owner=self.owner,run=self.run)|changes
        # The attach of prepare_run_namespace under its source guard (no launcher attaches alone).
        with patch('os.geteuid',return_value=0),failure(),ModelLedgerSourceGuard(
                self.source,service_uid=self.factory.expected_uid,exclusive=True,allow_selected=True):
            return _attach_namespace(self.source,self.factory,allocation,**args)

    def open(self,selection_hash):
        result=open_model_ledger(self.worker,dict(owner=self.owner,run=self.run),
            dict(profile_fd=self.descriptor(),selection_sha256=selection_hash))
        self.addCleanup(result.close);return result

    def test_selected_worker_preserves_quota_across_reopen_and_new_root(self):
        allocation=self.allocate();selected=self.attach(allocation)
        ledger=self.open(selected)
        with ledger.transaction():ledger.records.debit_budget((100,))
        remaining=tuple(ledger.records.budget());ledger.close()
        self.assertEqual(remaining,(MODEL_ATTEMPT_TOKEN_BUDGET*MODEL_ATTEMPT_LIMIT-100,MODEL_ATTEMPT_LIMIT-1))
        self.assertEqual(self.allocate(source_release='b'*40),allocation)
        second=self.open(selected);self.assertEqual(tuple(second.records.budget()),remaining);second.close()
        other=self.root/'new-worker';other.mkdir(mode=0o700)
        (other/'runs').mkdir(mode=0o700);(other/'runs'/self.run).mkdir(mode=0o700)
        self.worker=other;self.source=other/'runs'/self.run/'model.db'
        new_selected=self.attach(allocation)
        self.assertEqual(tuple(self.open(new_selected).records.budget()),remaining)
        self.assertTrue(self.source.is_dir())
        # ADR 0316: a later attempt runs under its own run and opens its turn's namespace, budget included.
        from .dispatch_queue import attempt_run
        later=dict(owner=self.owner,run=attempt_run(self.run,2),message=self.run)
        self.assertEqual((ledger_run(later),ledger_run(dict(later,message=str(uuid4())))),(self.run,later['run']))
        resumed=open_model_ledger(self.worker,later,dict(profile_fd=self.descriptor(),selection_sha256=new_selected))
        self.addCleanup(resumed.close);self.assertEqual(tuple(resumed.records.budget()),remaining);resumed.close()
        # It starts only while it can end before the sweep may close the namespace, and never on a namespace that
        # has no completed allocation.
        from .model_protocol import MAX_RUN_SECONDS
        from .run_namespace_cleanup import CLOSE_AFTER_SECONDS,attempt_can_end
        done=(self.record/'outcome.json').lstat().st_mtime
        self.assertEqual([attempt_can_end(self.allocations,namespace,now=done+age) for namespace,age in (
            (self.namespace_id,CLOSE_AFTER_SECONDS-MAX_RUN_SECONDS),(self.namespace_id,CLOSE_AFTER_SECONDS-MAX_RUN_SECONDS+1),
            (str(uuid4()),0))],[True,False,False])
        with self.assertRaisesRegex(ProviderDenied,"PostgreSQL profile required"):open_model_ledger(self.worker,dict(owner=self.owner,run=self.run),None)
        # ADR 0229: an allocation past the longest run deadline is closed
        # by the sweep, and retired once its closure is a day old.
        import shutil,time
        from .namespace_retirement_contract import NamespaceState
        from .run_namespace_cleanup import CLOSE_AFTER_SECONDS,OnlineRetention,sweep
        clear=OnlineRetention(lambda tenant:False);late=time.time()+CLOSE_AFTER_SECONDS
        self.enterContext(patch('os.geteuid',return_value=0))  # the root launcher's sweep
        self.assertEqual(sweep(self.allocations,self.factory,clear,now=time.time()),[])
        self.assertEqual(sweep(self.allocations,self.factory,clear,now=late),[])
        backend=self.factory.open_backend(self.namespace_id);self.addCleanup(backend.close)
        status=backend.lifecycle(owner=self.owner,run=self.run).status()
        self.assertEqual(status.state,NamespaceState.CLOSED)
        with patch('workspaces.namespace_retirement.timestamp',return_value=status.closed_at+86401):
            self.assertEqual(sweep(self.allocations,self.factory,clear,now=late),[self.namespace_id])
        shutil.rmtree(self.record)
        with self.assertRaises(ProviderDenied):self.allocate()

    def test_completed_allocation_cannot_recreate_a_missing_namespace_or_budget(self):
        allocation=self.allocate()
        self.operator.execute('DELETE FROM model_ledger.budget WHERE store=%s',(allocation['namespace'],))
        with self.assertRaises(ProviderDenied):self.allocate()
        self.operator.execute('DELETE FROM model_ledger.worker_configuration WHERE store=%s',(allocation['namespace'],))
        self.operator.execute('DELETE FROM model_ledger.configuration WHERE store=%s',(allocation['namespace'],))
        with self.assertRaises(ProviderDenied):self.allocate(reconcile=True)
        self.assertIsNone(self.operator.execute('SELECT 1 FROM model_ledger.configuration WHERE store=%s',(allocation['namespace'],)).fetchone())

    def test_lost_completion_requires_exact_reconciliation_and_preserves_committed_quota(self):
        def lost(path,value):
            if Path(path).name=='outcome.json':raise OSError('Synthetic acknowledgement failure')
            return publish_record(path,value)
        with patch('workspaces.model_ledger_launch.publish_record',side_effect=lost):
            with self.assertRaises(ProviderDenied):self.allocate()
        self.assertFalse((self.record/'outcome.json').exists())
        with self.assertRaises(ProviderDenied):self.allocate()
        with self.assertRaises(ProviderDenied):self.allocate(reconcile=True,source_release='b'*40)
        allocation=self.allocate(reconcile=True)
        self.assertEqual(self.allocate(),allocation)
        with self.operator.transaction():
            self.operator.execute('UPDATE model_ledger.budget SET available=available-10 WHERE store=%s',(allocation['namespace'],))
        self.assertEqual(self.allocate(reconcile=True),allocation)
        self.assertEqual(self.operator.execute('SELECT available FROM model_ledger.budget WHERE store=%s',(allocation['namespace'],)).fetchone()[0],MODEL_ATTEMPT_TOKEN_BUDGET*MODEL_ATTEMPT_LIMIT-10)

    def test_failed_database_commit_keeps_unknown_and_reconciles_without_quota_reset(self):
        from .model_ledger_launch import target
        @contextmanager
        def interrupted(*args,**kwargs):
            with target(*args,**kwargs) as db:
                yield db
                raise psycopg.OperationalError('Synthetic interrupted allocation')
        with patch('workspaces.model_ledger_launch.target',interrupted):
            with self.assertRaises(ProviderDenied):self.allocate()
        self.assertIsNone(self.operator.execute('SELECT 1 FROM model_ledger.configuration WHERE store=%s',(self.namespace_id,)).fetchone())
        self.assertFalse((self.record/'outcome.json').exists())
        with self.assertRaises(ProviderDenied):self.allocate()
        self.allocate(reconcile=True)
        self.assertEqual(self.operator.execute('SELECT count(*) FROM model_ledger.budget WHERE store=%s',(self.namespace_id,)).fetchone(),(1,))

    def test_existing_unrecorded_namespace_and_missing_reservation_refuse(self):
        with self.operator.transaction():
            self.operator.execute('INSERT INTO model_ledger.configuration(store,database_identity,schema_version,epoch,runtime_role) VALUES(%s,%s,%s,1,%s)',(self.namespace_id,self.identity,self.schema_version,self.role))
            self.operator.execute('INSERT INTO model_ledger.budget VALUES(%s,%s,10,%s,1,1)',(self.namespace_id,self.owner['tenant'],'tokens'))
        with self.assertRaises(ProviderDenied):self.allocate()
        self.assertFalse((self.record/'request.json').exists())
        self.operator.execute('DELETE FROM model_ledger.budget WHERE store=%s',(self.namespace_id,))
        self.operator.execute('DELETE FROM model_ledger.configuration WHERE store=%s',(self.namespace_id,))
        self.allocate();(self.record/'reserved-outcome.json').unlink()
        with self.assertRaises(ProviderDenied):self.allocate()

    def test_launch_pin_pair_and_exact_runtime_profile_are_required_before_runtime_construction(self):
        from types import SimpleNamespace
        from scripts.model_ledger_launcher import configured_model_ledger_launcher
        from .alert_selection import profile_binding
        from .operator_records import digest
        state=self.private/'state';state.mkdir(mode=0o700)
        pins=state/'pins';pins.mkdir(mode=0o700)
        pin=pins/'model-ledger-database.json';required=state/'model-ledger.postgresql-required.json'
        operator_profile=self.private/'operator.json';operator_profile.write_text('{}');operator_profile.chmod(0o600)
        value=dict(schema=1,service='model-ledger',runtime_profile=str(self.profile_path),operator_profile=str(operator_profile),
            allocation_root=str(self.allocations),binding=profile_binding(self.factory.profile,self.uid),operator='operator:fixture')
        def configure():
            with patch('os.geteuid',return_value=0),patch('workspaces.model_ledger_database.require_service_ca_access'),patch('scripts.model_ledger_launcher.subprocess.run',return_value=SimpleNamespace(stdout=b'a'*40,returncode=0)):
                return configured_model_ledger_launcher(state,runtime=Path(__file__).resolve().parents[1],python='unused',service_uid=self.uid)
        self.assertIsNone(configure())
        publish_record(required,dict(schema=1,service='model-ledger',launch_sha256=digest(value)))
        with self.assertRaises(ProviderDenied):configure()
        publish_record(pin,value)
        self.assertIsNotNone(configure())
        changed=value|dict(binding=value['binding']|dict(epoch=True));pin.write_text(json.dumps(changed))
        required.write_text(json.dumps(dict(schema=1,service='model-ledger',launch_sha256=digest(changed))))
        with self.assertRaises(ProviderDenied):configure()
        required.unlink()
        with self.assertRaises(ProviderDenied):configure()

    def test_changed_scope_marker_descriptor_and_database_failure_never_open_sqlite(self):
        selected=self.attach(self.allocate())
        for configuration in (dict(profile_fd=self.descriptor(),selection_sha256='f'*64),dict(selection_sha256=selected),dict(profile_fd=self.descriptor(),selection_sha256=selected,extra=True)):
            with self.subTest(configuration=set(configuration)),self.assertRaises(ProviderDenied):
                open_model_ledger(self.worker,dict(owner=self.owner,run=self.run),configuration)
        with self.assertRaises(ProviderDenied):
            open_model_ledger(self.worker,dict(owner=self.owner|dict(subject=str(uuid4())),run=self.run),dict(profile_fd=self.descriptor(),selection_sha256=selected))
        # The outage also takes the connection that the factory keeps for reuse.
        with patch('workspaces.runtime_postgresql_profile.BoundedServiceConnectionFactory._take_idle',return_value=None),\
             patch('workspaces.runtime_postgresql_primitives._BudgetedConnection.connect',side_effect=psycopg.OperationalError('Synthetic outage')):
            with self.assertRaises(ProviderDenied):self.open(selected)
        marker=Path(str(self.source)+'.postgresql-selected.json');value=json.loads(marker.read_text());value['allocation_sha256']='0'*64;marker.write_text(json.dumps(value))
        with self.assertRaises(ProviderDenied):self.open(selected)
        self.assertTrue(self.source.is_dir())
        self.assertEqual(len(list(self.operator.execute('SELECT * FROM model_ledger.budget WHERE store=%s',(self.namespace_id,)))),1)


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql',
            'Requires isolated PostgreSQL.')
class SelectedInputEvidencePostgreSQLTests(ModelBrokerV2Fixture):
    """Real namespace records through the selected-owner evidence seam."""
    def setUp(self):
        super().setUp()
        self.ledger.close()
        self.store = self.namespace(self.owner['tenant'])
        self.ledger = ModelLedger.from_records(self.backend(), self.owner['tenant'], attempt_limit=10)
        self.addCleanup(self.ledger.close)

    pending_call = source_tests.ModelInputSourceTests.pending_call
    snapshot = source_tests.ModelInputSourceTests.snapshot
    selected_owner = source_tests.ModelInputSourceTests.selected_owner
    test_selected_owner_complete_evidence = source_tests.ModelInputSourceTests.test_selected_ledger_owner_preserves_complete_input_evidence
    test_selected_owner_binding_refusals = source_tests.ModelInputSourceTests.test_selected_owner_keeps_all_identity_and_binding_refusals
    test_selected_owner_body_errors = source_tests.ModelInputSourceTests.test_selected_snapshot_body_errors_keep_the_owner_usable
