"""Bounded same-worker read regression; synthetic providers, real admission.

The retained original measurement records the refusal before this fix.
These checks are not live worker or UID-isolation qualification.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import json
import os
from pathlib import Path
from threading import Barrier, Lock
import time
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import SimpleTestCase

from .firecracker import ProviderDenied
from .model_broker import ModelLedger
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture
from .model_ledger_database import ModelLedgerConnectionFactory
from .model_ledger_launch import allocate_namespace, MODEL_ATTEMPT_LIMIT
from .service_schema_current import CurrentPolicyRecords
from .policy_decision import PolicyDecisionStore
from . import test_model_input_sources as source_cases
from .test_model_ledger_database import ModelProfileFixture
from testing.edition_test_support import model_audit_support
from testing.model_ledger_test_support import ModelLedgerPostgreSQLFixture
from control_plane import dezk_env

# docs/editions.md: the model audit of the tree; the open edition uses NullAudit.
ModelAuditFixture = model_audit_support()[0]


@skipUnless(settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'
            and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'),
            'Requires a private verified-TLS PostgreSQL fixture.')
class ModelInputPolicySessionTests(ModelLedgerPostgreSQLFixture, ModelAuditFixture, ModelProfileFixture,
                                   SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.ca.write_bytes(Path(dezk_env.require('DEZK_TEST_POSTGRESQL_CA')).read_bytes())
        self.document.update(database=self.database, user=self.role, password=self.password,
                             port=int(self.params['port']))
        self.write_document()
        self.operator.execute('INSERT INTO model_ledger.configuration'
            '(store,database_identity,schema_version,epoch,runtime_role) VALUES(%s,%s,%s,1,%s)',
            (self.store_id, self.identity, self.schema_version, self.role))
        self.factory = ModelLedgerConnectionFactory(self.descriptor(), expected_uid=self.uid)
        self.addCleanup(self.factory.close)
        self.allocations = self.private / 'allocations'
        self.allocations.mkdir(mode=0o700)

    def _allocation(self):
        owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        run = str(uuid4())
        # The existing operator fixture does not qualify root UID isolation.
        with patch('os.geteuid', return_value=0):
            allocation = allocate_namespace(self.operator, self.factory, self.allocations,
                owner=owner, run=run, source_release='a' * 40, operator_identity='operator:fixture')
        return owner, run, allocation['namespace']

    def _worker(self, configuration, preparation, ready, acquired):
        owner, run, namespace = configuration
        fixture = ModelBrokerV2Fixture.sharing(self)
        report = {'owner': deepcopy(owner), 'run': run, 'namespace': namespace,
                  'factory': str(uuid4()), 'acquisitions': []}
        try:
            # Serialize fixture preparation only. No slot is held at ready.
            with preparation:
                fixture.setUp()
                fixture.ledger.close()
                fixture.policy_store.close()
                fixture.owner = deepcopy(owner)
                fixture.grant.update(owner=fixture.owner, run=run)
                descriptor = os.open(self.profile_path, os.O_RDONLY | os.O_CLOEXEC)
                try:
                    factory = ModelLedgerConnectionFactory(descriptor, expected_uid=self.uid)
                finally:
                    os.close(descriptor)
                fixture.addCleanup(factory.close)
                fixture.ledger = ModelLedger.from_records(factory.open_backend(namespace),
                    owner['tenant'], attempt_limit=MODEL_ATTEMPT_LIMIT)
                fixture.addCleanup(fixture.ledger.close)
                policy_type = CurrentPolicyRecords
                capacity = 8 * MODEL_ATTEMPT_LIMIT
                policy_records = policy_type(factory, owner=owner, run=run, capacity=capacity,
                    database_identity=self.identity, store=namespace, admission_store=self.store_id,
                    runtime_role=self.role, epoch=1)
                fixture.policy_store = PolicyDecisionStore.from_records(policy_records, capacity=capacity)
                fixture.addCleanup(fixture.policy_store.close)
                report['budget_identity'] = factory.budget.identities
                asyncio.run(source_cases.ModelInputSourceTests.pending_call(fixture))
                baseline = source_cases.ModelInputSourceTests.snapshot(fixture)
                self.assertTrue(baseline['complete'])
                self.assertTrue(all(row['owner'] == owner and row['access'] == {'kind': 'unknown-access'}
                                    for row in baseline['sources']))
                before = tuple(fixture.ledger.records.budget())
                marker = RuntimeError('Synthetic independent quota rollback control.')
                with self.assertRaises(RuntimeError) as interrupted:
                    with fixture.ledger.transaction():
                        fixture.ledger.records.debit_budget((1,))
                        raise marker
                self.assertIs(interrupted.exception, marker)
                self.assertEqual(tuple(fixture.ledger.records.budget()), before)
                report['rollback_control'] = True
                report['baseline'] = baseline
                budget_acquire = factory.budget.acquire
                def observed_acquire():
                    event = {'started': time.monotonic(), 'phase': report['phase']}
                    report['acquisitions'].append(event)
                    try:
                        descriptor = budget_acquire()
                    except ProviderDenied:
                        event.update(result='refused', ended=time.monotonic())
                        raise
                    event.update(result='acquired', ended=time.monotonic())
                    return descriptor
                factory.budget.acquire = observed_acquire
                report['phase'] = 'measured'
            ready.wait(timeout=15)
            original = fixture.ledger.transaction
            @contextmanager
            def simultaneous_outer():
                with original():
                    report['outer_acquired'] = time.monotonic()
                    self.assertTrue(fixture.ledger.records.in_transaction)
                    acquired.wait(timeout=4)
                    yield
            fixture.ledger.transaction = simultaneous_outer
            report['started'] = time.monotonic()
            try:
                result = source_cases.ModelInputSourceTests.snapshot(fixture)
            except ProviderDenied as error:
                report.update(outcome='refused', refusal=str(error))
            else:
                self.assertEqual(result, baseline)
                report.update(outcome='complete', result=result)
            finally:
                report['ended'] = time.monotonic()
                fixture.ledger.transaction = original
                report['phase'] = 'post-check'
            self.assertFalse(fixture.ledger.records.in_transaction)
            self.assertFalse(fixture.policy_store.records.in_transaction)
            # After the peer exits its measured read, this retry must stand on
            # unchanged own records and current authority. It is not a provider retry.
            ready.wait(timeout=15)
            with preparation:
                self.assertEqual(tuple(fixture.ledger.records.budget()), before)
                self.assertEqual(source_cases.ModelInputSourceTests.snapshot(fixture), baseline)
            return report
        except BaseException:
            ready.abort()
            acquired.abort()
            raise
        finally:
            fixture.doCleanups()

    def test_actual_complete_input_reads_share_only_their_own_outer_sessions(self):
        configurations = [self._allocation(), self._allocation()]
        self.assertNotEqual(configurations[0][2], configurations[1][2])
        preparation, ready, acquired = Lock(), Barrier(2), Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self._worker, row, preparation, ready, acquired)
                       for row in configurations]
            reports = [future.result(timeout=60) for future in futures]
        self.assertEqual(len({row['factory'] for row in reports}), 2)
        self.assertEqual(reports[0]['budget_identity'], reports[1]['budget_identity'])
        self.assertEqual(reports[0]['budget_identity'], self.factory.budget.identities)
        self.assertTrue(all(row['rollback_control'] for row in reports))
        self.assertEqual([row['outcome'] for row in reports], ['complete', 'complete'])
        self.assertTrue(all(row['outcome'] in {'refused', 'complete'} for row in reports))
        self.assertTrue(all(any(event['result'] == 'acquired' for event in row['acquisitions'])
                            for row in reports))
        for row in reports:
            measured = [event for event in row['acquisitions'] if event['phase'] == 'measured']
            self.assertEqual([event['result'] for event in measured], ['acquired'])
        slots = []
        try:
            slots = [self.factory.budget.acquire(), self.factory.budget.acquire()]
        finally:
            for descriptor in slots:
                os.close(descriptor)
        safe = [{'namespace': row['namespace'], 'outcome': row['outcome'],
                 'seconds': row['ended'] - row['started'],
                 'refusal': row.get('refusal'),
                 'measured_acquisitions': [{key: value for key, value in event.items()}
                                            for event in row['acquisitions'] if event['phase'] == 'measured'],
                 'rollback_control': row['rollback_control']} for row in reports]
        print('MODEL_INPUT_CONTENTION_FIXED ' + json.dumps({
            'schema': self.schema_version, 'workers': 2, 'slots': 2, 'all_slots_released': True,
            'transport': 'verified-TLS', 'wrapper_qualified': False, 'results': safe}, sort_keys=True))


    def _read_pair(self):
        owner, run, namespace = self._allocation()
        ledger = self.factory.open_backend(namespace)
        self.addCleanup(ledger.close)
        policy_type = CurrentPolicyRecords
        reader = policy_type(self.factory, owner=owner, run=run, capacity=8 * MODEL_ATTEMPT_LIMIT,
            database_identity=self.identity, store=namespace, admission_store=self.store_id,
            runtime_role=self.role, epoch=1)
        self.addCleanup(reader.close)
        return ledger, reader

    def test_checked_read_refuses_writes_reentry_and_owner_session_loss(self):
        ledger, reader = self._read_pair()
        with self.assertRaises(ProviderDenied):
            with reader.read_with_ledger(ledger):
                self.fail('An absent outer transaction must refuse.')
        with ledger.transaction():
            with reader.read_with_ledger(ledger) as exposed:
                self.assertIsNone(exposed)
                self.assertEqual(reader.policy_count(), 0)
                for operation in (lambda: reader.policy_purge(0), reader.close):
                    with self.assertRaises(ProviderDenied):
                        operation()
                for context in (reader.transaction(), reader.read_with_ledger(ledger)):
                    with self.assertRaises(ProviderDenied):
                        with context:
                            self.fail('A nested transaction or loan must refuse.')
                self.assertIs(reader._db, ledger._db)
                self.assertEqual(reader.policy_count(), 0)
                session = ledger._db
                ledger._db = None
                try:
                    with self.assertRaises(ProviderDenied):
                        reader.policy_count()
                finally:
                    ledger._db = session
            self.assertIsNone(reader._db)
            self.assertTrue(ledger.in_transaction)
        self.assertFalse(ledger.in_transaction)
        self.assertFalse(reader.in_transaction)

    def test_checked_read_binding_schema_thread_and_worker_checks_refuse(self):
        ledger, reader = self._read_pair()
        class Spoof:
            @property
            def __class__(self):
                return type(ledger)
        other_policy = type(reader)(self.factory, owner=reader.owner, run=reader.run,
            capacity=reader.capacity, database_identity=self.identity, store=str(reader.store),
            admission_store=self.store_id, runtime_role=self.role, epoch=1)
        self.addCleanup(other_policy.close)
        with other_policy.transaction():
            with self.assertRaises(ProviderDenied):
                with reader.read_with_ledger(other_policy):
                    self.fail('A policy transaction is not the ledger transaction owner.')
        with ledger.transaction():
            for other in (object(), Spoof()):
                with self.assertRaises(ProviderDenied):
                    with reader.read_with_ledger(other):
                        self.fail('An arbitrary owner must refuse.')
            for name, changed in dict(identity=uuid4(), store=uuid4(), admission_store=uuid4(),
                    epoch=2, role='wrong_role', schema_version=3, _thread=-1,
                    run=str(uuid4()), capacity=1,
                    owner={**reader.owner, 'tenant': str(uuid4())}).items():
                with self.subTest(field=name):
                    original = getattr(reader, name)
                    setattr(reader, name, changed)
                    try:
                        with self.assertRaises(ProviderDenied):
                            with reader.read_with_ledger(ledger):
                                self.fail('An incompatible reader must refuse.')
                    finally:
                        setattr(reader, name, original)
                    self.assertIsNone(reader._db)
                    self.assertTrue(ledger.in_transaction)
            original = reader.connect
            reader.connect = lambda: self.fail('An unchecked factory must not open a connection.')
            try:
                with self.assertRaises(ProviderDenied):
                    with reader.read_with_ledger(ledger):
                        self.fail('A different factory must refuse.')
            finally:
                reader.connect = original
            other_factory = ModelLedgerConnectionFactory(self.descriptor(), expected_uid=self.uid)
            reader.connect = other_factory
            try:
                with self.assertRaises(ProviderDenied):
                    with reader.read_with_ledger(ledger):
                        self.fail('Equal profiles do not replace the exact factory owner.')
            finally:
                reader.connect = original
                other_factory.close()
            profile = self.factory.profile
            self.factory.profile = replace(profile, database_identity=str(uuid4()))
            try:
                with self.assertRaises(ProviderDenied):
                    with reader.read_with_ledger(ledger):
                        self.fail('A changed factory profile must refuse.')
            finally:
                self.factory.profile = profile
            def foreign_thread():
                with self.assertRaises(ProviderDenied):
                    with reader.read_with_ledger(ledger):
                        self.fail('A different thread must refuse.')
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(foreign_thread).result(timeout=5)
            with reader.read_with_ledger(ledger):
                self.assertEqual(reader.policy_count(), 0)

    def test_body_error_or_interrupt_keeps_outer_rollback_and_reader_reuse(self):
        ledger, reader = self._read_pair()
        before = tuple(ledger.budget())
        for marker in (RuntimeError('Synthetic body failure.'), KeyboardInterrupt('Synthetic interrupt.')):
            with self.assertRaises(type(marker)) as caught:
                with ledger.transaction():
                    ledger.debit_budget((1,))
                    with reader.read_with_ledger(ledger):
                        self.assertEqual(reader.policy_count(), 0)
                        raise marker
            self.assertIs(caught.exception, marker)
            self.assertIsNone(reader._borrowed_ledger)
            self.assertFalse(reader.in_transaction)
            self.assertFalse(ledger.in_transaction)
            self.assertEqual(tuple(ledger.budget()), before)
            with ledger.transaction(), reader.read_with_ledger(ledger):
                self.assertEqual(reader.policy_count(), 0)
