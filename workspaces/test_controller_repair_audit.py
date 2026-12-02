"""Repair receipt behavior under generated fixtures and the owning runtime role."""
from contextlib import contextmanager
import os
from unittest import TestCase, skipUnless
from uuid import uuid4

from .controller_admission_postgresql import PostgreSQLControllerBackend, ControllerRepairAuditRecords
from .firecracker import ProviderDenied
from .repair_audit import RepairAuditStore
from testing.service_schema_test_support import ServiceDatabaseFixture
from control_plane import dezk_env


def binding():
    return dict(schema=1, operation='workspace.repair', command_id=str(uuid4()),
        event=str(uuid4()), request=str(uuid4()),
        owner={name:str(uuid4()) for name in ('tenant','subject','workspace')},
        actor=dict(kind='customer',id=str(uuid4())), attempt_id=str(uuid4()),
        expected_revision=7, source_generation=4, source_disk_generation=2,
        request_digest='a'*64, target_profile_digest='b'*64)


@skipUnless(dezk_env.get('DEZK_DB_ENGINE')=='postgresql'
            and dezk_env.get('DEZK_TEST_POSTGRESQL_CA'), 'Private verified-TLS PostgreSQL required.')
class CurrentRepairAuditPostgreSQLTests(ServiceDatabaseFixture, TestCase):
    fixture_service='controller-admission'
    fixture_schema='controller_execution'

    def setUp(self):
        self.bootstrap_service()
        self.fleet=str(self.operator.execute('SELECT identity FROM controller_execution.fleet_admission').fetchone()[0])
        self.frame=binding()
        self.audit=self.open()
        self.addCleanup(self.audit.close)

    def open(self):
        backend=PostgreSQLControllerBackend(self.connect,database_identity=self.identity,
                                           store=self.store,runtime_role=self.role)
        records=ControllerRepairAuditRecords(backend,fleet_identity=self.fleet)
        return RepairAuditStore.from_records(records)

    def test_exact_replay_unknown_refinement_and_terminal_conflict(self):
        first=self.audit.reserve(self.frame)
        self.assertEqual(self.audit.reserve(dict(self.frame)),first)
        for changed in ('source_generation','owner'):
            other=dict(self.frame)
            other[changed]=5 if changed=='source_generation' else dict(self.frame['owner'],tenant=str(uuid4()))
            with self.assertRaises(ProviderDenied):self.audit.reserve(other)
        unknown=self.audit.finish(first['event'],first['request'],dict(status='unresolved',reason_code='unknown'))
        self.assertEqual(self.audit.inspect(first['event']),unknown)
        completed=self.audit.finish(first['event'],first['request'],dict(status='completed',reason_code='completed'))
        self.assertEqual(self.audit.finish(first['event'],first['request'],dict(status='completed',reason_code='completed')),completed)
        with self.assertRaises(ProviderDenied):
            self.audit.finish(first['event'],first['request'],dict(status='failed',reason_code='readiness_failed'))
        self.assertFalse(hasattr(self.audit,'db'))

    def test_capacity_is_per_provider_and_retains_all_terminal_receipts(self):
        frames=[dict(self.frame,event=str(uuid4()),request=str(uuid4())) for _ in range(1024)]
        records=self.audit._records
        from .desktop_authority import canonical_bytes
        import hashlib
        with records.transaction():
            for frame in frames:
                encoded=canonical_bytes(frame).decode('ascii')
                records.insert(dict(event=frame['event'],request=frame['request'],binding=encoded,
                    binding_digest=hashlib.sha256(encoded.encode('ascii')).hexdigest(),status='completed',reason='completed'))
        self.assertEqual(records.count(),1024)
        with self.assertRaisesRegex(ProviderDenied,'capacity unavailable'):self.audit.reserve(self.frame)
        self.assertEqual(self.audit.reserve(frames[0])['status'],'completed')

    def test_runtime_binding_outcome_and_delete_guards_refuse(self):
        import psycopg
        self.audit.reserve(self.frame)
        for statement in (
            "UPDATE controller_execution.configuration SET repair_capacity=2048",
            "UPDATE controller_execution.repair_audit_events SET binding='changed'",
            "UPDATE controller_execution.repair_audit_events SET status='completed'",
            "DELETE FROM controller_execution.repair_audit_events",
        ):
            with self.subTest(statement=statement),self.connect() as db,self.assertRaises(psycopg.Error):
                db.execute(statement)
        self.audit.finish(self.frame['event'],self.frame['request'],dict(status='completed',reason_code='completed'))
        with self.connect() as db,self.assertRaises(psycopg.errors.CheckViolation):
            db.execute("UPDATE controller_execution.repair_audit_events SET status='unresolved',reason='unknown'")
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.operator.execute('DELETE FROM controller_execution.repair_audit_events')

    def test_last_capacity_slot_is_serialized_across_connections(self):
        import hashlib
        import threading
        from .desktop_authority import canonical_bytes
        records=self.audit._records
        with records.transaction():
            for _ in range(1023):
                frame=dict(self.frame,event=str(uuid4()),request=str(uuid4()))
                encoded=canonical_bytes(frame).decode('ascii')
                records.insert(dict(event=frame['event'],request=frame['request'],binding=encoded,
                    binding_digest=hashlib.sha256(encoded.encode('ascii')).hexdigest(),status='reserved',reason=None))
        barrier=threading.Barrier(2)
        results=[]
        def reserve():
            audit=self.open()
            try:
                barrier.wait(timeout=5)
                frame=dict(self.frame,event=str(uuid4()),request=str(uuid4()))
                try:results.append(('reserved',audit.reserve(frame)))
                except ProviderDenied as error:results.append(('refused',str(error)))
            finally:audit.close()
        workers=[threading.Thread(target=reserve) for _ in range(2)]
        for worker in workers:worker.start()
        for worker in workers:worker.join(timeout=10)
        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(sorted(kind for kind,_ in results),['refused','reserved'])
        self.assertEqual(records.count(),1024)

    def test_lost_commit_reply_preserves_receipt_for_exact_later_inspection(self):
        records=self.audit._records
        original=records.transaction
        lost=False
        @contextmanager
        def transaction(*,readonly=False):
            nonlocal lost
            with original(readonly=readonly):yield
            if not readonly and not lost:
                lost=True
                raise ProviderDenied('Synthetic lost repair commit reply')
        records.transaction=transaction
        with self.assertRaisesRegex(ProviderDenied,'lost repair commit reply'):
            self.audit.reserve(self.frame)
        records.transaction=original
        self.assertEqual(records.count(),1)
        receipt=self.audit.inspect(self.frame['event'])
        self.assertEqual(receipt['status'],'reserved')
        self.assertEqual(self.audit.reserve(self.frame),receipt)
        self.assertEqual(records.count(),1)
