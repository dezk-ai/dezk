from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.test import SimpleTestCase

from testing.controller_admission_test_support import ControllerAdmissionPostgreSQLFixture
from .firecracker import ProviderDenied
from .repair_audit import RepairAuditStore


class RepairAuditTests(ControllerAdmissionPostgreSQLFixture, SimpleTestCase):
    databases = {'default'}

    def setUp(self):
        self.fresh_controller_admission()
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "repair-audit.sqlite3"
        self.store = RepairAuditStore.from_records(self.controller_repair_audit_records())
        self.addCleanup(self.store.close)
        self.binding = {
            "schema": 1,
            "operation": "workspace.repair",
            "command_id": str(uuid4()),
            "event": str(uuid4()),
            "request": str(uuid4()),
            "owner": {name: str(uuid4()) for name in ("tenant", "subject", "workspace")},
            "actor": {"kind": "customer", "id": str(uuid4())},
            "attempt_id": str(uuid4()),
            "expected_revision": 7,
            "source_generation": 4,
            "source_disk_generation": 2,
            "request_digest": "a" * 64,
            "target_profile_digest": "b" * 64,
        }

    def test_reservation_is_exact_and_idempotent(self):
        first = self.store.reserve(self.binding)
        self.assertEqual(self.store.reserve(dict(self.binding)), first)
        self.assertEqual(first["status"], "reserved")
        with self.assertRaises(ProviderDenied):
            self.store.reserve({**self.binding, "source_generation": 5})

    def test_terminal_is_exact_and_unresolved_can_refine(self):
        self.store.reserve(self.binding)
        unresolved = self.store.finish(
            self.binding["event"], self.binding["request"],
            {"status": "unresolved", "reason_code": "unknown"},
        )
        self.assertEqual(unresolved["status"], "unresolved")
        completed = self.store.finish(
            self.binding["event"], self.binding["request"],
            {"status": "completed", "reason_code": "completed"},
        )
        self.assertEqual(self.store.inspect(self.binding["event"]), completed)
        with self.assertRaises(ProviderDenied):
            self.store.finish(
                self.binding["event"], self.binding["request"],
                {"status": "failed", "reason_code": "replacement_failed"},
            )

    def test_status_and_reason_code_pairing_is_closed(self):
        self.store.reserve(self.binding)
        for outcome in (
            {"status": "completed", "reason_code": "unknown"},
            {"status": "failed", "reason_code": "completed"},
            {"status": "unresolved", "reason_code": "replacement_failed"},
        ):
            with self.subTest(outcome=outcome), self.assertRaises(ProviderDenied):
                self.store.finish(
                    self.binding["event"], self.binding["request"], outcome
                )

    def test_invalid_or_foreign_binding_fails_before_reservation(self):
        bad_values = [
            {**self.binding, "owner": {**self.binding["owner"], "host": "leak"}},
            {**self.binding, "actor": {"kind": "guest", "id": str(uuid4())}},
            {**self.binding, "target_profile_digest": "not-a-digest"},
            {**self.binding, "source_disk_generation": 0},
            {**self.binding, "host_path": "/private/provider"},
        ]
        for value in bad_values:
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                self.store.reserve(value)
        self.assertEqual(self.store._records.count(), 0)

    def test_store_without_selected_records_fails_closed(self):
        # No local repair audit file is opened or created.
        for options in ({}, {"initialize": True}, {"capacity": 2}):
            with self.subTest(options=options), self.assertRaises(ProviderDenied):
                RepairAuditStore(self.path, **options)
        self.assertFalse(self.path.exists())
