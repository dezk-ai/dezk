"""Real PostgreSQL worker policy records and the shared worker state fixture."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.conf import settings
from django.test import SimpleTestCase

from .firecracker import ProviderDenied
from .service_schema_current import CurrentPolicyRecords,CurrentWorkerObservationRecords
from .observations import ObservationLedger
from .policy_decision import PolicyDecisionStore
from testing.model_ledger_test_support import ModelLedgerPostgreSQLFixture
from . import test_policy_decision as policy


class WorkerStateFixture(ModelLedgerPostgreSQLFixture):
    policy_records_type = CurrentPolicyRecords
    def worker_namespace(self,owner,run,capacity):
        store=self.namespace(owner['tenant'])
        self.operator.execute('INSERT INTO model_ledger.worker_configuration(store,tenant,subject,workspace,run,policy_capacity) VALUES(%s,%s,%s,%s,%s,%s)',
            (store,owner['tenant'],owner['subject'],owner['workspace'],run,capacity))
        return store
    def worker_records(self,kind,*,owner=None,run=None,capacity=None):
        base=self.backend(self.store)
        result=kind(base.connect,database_identity=self.identity,store=self.store,runtime_role=self.role,
            owner=owner or self.owner,run=run or self.run,capacity=self.capacity if capacity is None else capacity)
        self.addCleanup(result.close);return result
    def reopen_observations(self):
        result=ObservationLedger.from_records(self.worker_records(CurrentWorkerObservationRecords),clock=lambda:self.now[0])
        self.addCleanup(result.close);return result


@skipUnless(settings.DATABASES['default']['ENGINE']=='django.db.backends.postgresql','Requires isolated PostgreSQL.')
class WorkerPolicyTests(WorkerStateFixture,SimpleTestCase):
    databases={'default'}
    terminal=staticmethod(policy.PolicyDecisionStoreTests.terminal)
    test_reserve_record_finish_are_exact_and_idempotent=policy.PolicyDecisionStoreTests.test_reserve_record_finish_are_exact_and_idempotent
    test_compact_retries_reject_changed_attribution=policy.PolicyDecisionStoreTests.test_compact_retries_reject_changed_attribution
    test_tamper_replay_and_denial_cannot_record_effect=policy.PolicyDecisionStoreTests.test_tamper_replay_and_denial_cannot_record_effect
    test_unknown_terminal_can_resolve_without_changing_decision=policy.PolicyDecisionStoreTests.test_unknown_terminal_can_resolve_without_changing_decision
    def setUp(self):
        super().setUp()
        # The public API cases use the same compiled host policy fixture.
        policy.PolicyDecisionStoreTests.setUp(self);self.store.close()
        self.owner=self.value['owner'];self.run=self.value['run'];self.capacity=2
        self.store_id=self.worker_namespace(self.owner,self.run,self.capacity)
        self.store=PolicyDecisionStore.from_records(self.worker_records_for_store(),capacity=self.capacity);self.addCleanup(self.store.close)
    def worker_records_for_store(self,**changes):
        saved=self.store
        self.store=self.store_id
        try:return self.worker_records(CurrentPolicyRecords,**changes)
        finally:self.store=saved
    def reopen(self):
        result=PolicyDecisionStore.from_records(self.worker_records_for_store(),capacity=self.capacity);self.addCleanup(result.close);return result
    def test_capacity_and_unknown_reservation_survive_reopen(self):
        reserved=self.store.reserve(self.request,self.value);self.store.close();self.store=self.reopen()
        self.assertEqual(self.store.reserve(self.request,self.value),reserved)
        other=str(uuid4());self.store.reserve(other,self.value|dict(request=other))
        third=str(uuid4())
        with self.assertRaises(ProviderDenied):self.store.reserve(third,self.value|dict(request=third))
        foreign=self.value|dict(request=third,owner=self.owner|dict(tenant=str(uuid4())))
        with self.assertRaises(ProviderDenied):self.store.reserve(third,foreign)
        self.assertEqual(self.store.records.policy_count(),2)
    def test_foreign_owner_and_run_refuse_before_a_reservation(self):
        for change in (dict(owner=self.owner|dict(tenant=str(uuid4()))),dict(owner=self.owner|dict(subject=str(uuid4()))),dict(run=str(uuid4()))):
            request=str(uuid4())
            with self.subTest(change=change),self.assertRaises(ProviderDenied):
                self.store.reserve(request,self.value|change|dict(request=request))
        # ADR 0316: a later attempt of this namespace's turn reserves under its own run; another turn's does not.
        from .dispatch_queue import attempt_run
        for turn,count in ((str(uuid4()),0),(self.run,1)):
            request=str(uuid4())
            try:self.store.reserve(request,self.value|dict(request=request,run=attempt_run(turn,2)))
            except ProviderDenied:pass
            self.assertEqual(self.store.records.policy_count(),count)

    def test_old_and_compact_policy_inputs_reopen_without_rewriting_authority(self):
        from .desktop_authority import canonical_bytes
        values=[self.value,self.value|dict(request=str(uuid4()),dispatch=self.run)]
        for value in values:self.store.reserve(value['request'],value)
        self.operator.execute('UPDATE model_ledger.policy_decisions SET policy_input=%s WHERE store=%s AND request=%s',
            (canonical_bytes(values[0]).decode('ascii'),self.store_id,values[0]['request']))
        before=self.operator.execute('SELECT request,policy_input FROM model_ledger.policy_decisions WHERE store=%s ORDER BY request',(self.store_id,)).fetchall()
        self.store.close();self.store=self.reopen()
        for value in values:
            self.assertEqual(self.store.policy_input(value['request']),value)
            self.store.reserve(value['request'],value)
        after=self.operator.execute('SELECT request,policy_input FROM model_ledger.policy_decisions WHERE store=%s ORDER BY request',(self.store_id,)).fetchall()
        self.assertEqual(before,after)
        self.assertEqual({json.loads(row[1])['schema'] for row in after},{1,2})

    def test_two_concurrent_reservations_cannot_exceed_capacity(self):
        # The retained capacity is immutable. Consume one slot, then race for one.
        self.store.reserve(self.request,self.value);barrier=Barrier(2)
        def reserve(_):
            store=PolicyDecisionStore.from_records(self.worker_records_for_store(),capacity=self.capacity)
            try:
                request=str(uuid4());barrier.wait(5)
                try:store.reserve(request,self.value|dict(request=request));return 'reserved'
                except ProviderDenied:return 'denied'
            finally:store.close()
        # Avoid mutating the fixture's store field from the worker threads.
        base=self.backend(self.store_id)
        def records(**_):
            return self.policy_records_type(base.connect,database_identity=self.identity,store=self.store_id,runtime_role=self.role,
                owner=self.owner,run=self.run,capacity=self.capacity)
        from unittest.mock import patch
        with patch.object(self,'worker_records_for_store',records),ThreadPoolExecutor(max_workers=2) as pool:
            result=list(pool.map(reserve,range(2)))
        self.assertEqual(sorted(result),['denied','reserved'])
        self.assertEqual(self.store.records.policy_count(),2)
