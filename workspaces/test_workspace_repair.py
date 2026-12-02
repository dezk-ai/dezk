"""Focused tests for the closed workspace repair request and result contract."""

from uuid import uuid4

from django.test import SimpleTestCase

from .firecracker import ProviderDenied
from .workspace_repair import MAX_REASON_BYTES, validate_request, validate_result


class WorkspaceRepairContractTests(SimpleTestCase):
    def setUp(self):
        self.command_id = str(uuid4())
        self.attempt_id = str(uuid4())
        self.request = {
            "operation": "workspace.repair", "version": 1,
            "command_id": self.command_id, "expected_revision": 0,
            "reason": "repair broken package state", "preserve_home": True,
        }
        self.result = {
            "operation": "workspace.repair", "version": 1,
            "command_id": self.command_id, "status": "completed",
            "attempt_id": self.attempt_id, "reason_code": "completed",
            "resulting_revision": 1,
        }

    def test_request_and_result_round_trip(self):
        self.assertEqual(validate_request(self.request), self.request)
        self.assertEqual(validate_result(self.result, expected_command_id=self.command_id), self.result)

    def test_request_has_exact_fields_and_no_identity_or_storage_fields(self):
        for field in ("tenant", "subject", "workspace", "generation", "disk_generation",
                      "image", "lower_image", "overlay", "storage", "key", "host"):
            with self.subTest(field=field):
                with self.assertRaises(ProviderDenied):
                    validate_request({**self.request, field: "foreign"})

    def test_request_requires_canonical_uuid_and_literal_true(self):
        for value in (self.command_id.upper(), "{" + self.command_id + "}", 1):
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                validate_request({**self.request, "command_id": value})
        for value in (1, "true", False, 0):
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                validate_request({**self.request, "preserve_home": value})

    def test_request_bounds_utf8_reason_without_normalizing_it(self):
        value = {**self.request, "reason": "  keep surrounding whitespace  "}
        self.assertEqual(validate_request(value)["reason"], value["reason"].strip())
        for reason in ("", "   ", "x" * (MAX_REASON_BYTES + 1), "é" * MAX_REASON_BYTES):
            with self.subTest(reason=reason), self.assertRaises(ProviderDenied):
                validate_request({**self.request, "reason": reason})

    def test_request_rejects_wrong_operation_schema_revision_and_types(self):
        variants = [
            {"operation": "workspace.reset"},
            {"version": 2},
            {"expected_revision": -1},
            {"expected_revision": True},
            {"command_id": 3},
        ]
        for change in variants:
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                validate_request({**self.request, **change})

    def test_result_has_exact_fields_and_binds_command(self):
        for field in ("tenant", "subject", "workspace", "generation", "disk_generation",
                      "image", "lower_image", "overlay", "storage", "key", "host"):
            with self.subTest(field=field):
                with self.assertRaises(ProviderDenied):
                    validate_result({**self.result, field: "foreign"})
        with self.assertRaises(ProviderDenied):
            validate_result(self.result, expected_command_id=str(uuid4()))

    def test_result_statuses_and_reason_codes_are_closed(self):
        for status in ("accepted", "in_progress", "completed", "failed", "unresolved"):
            with self.subTest(status=status):
                reason = {"accepted": "accepted", "in_progress": "in_progress",
                          "completed": "completed", "failed": "replacement_failed",
                          "unresolved": "unknown"}[status]
                self.assertEqual(validate_result({**self.result, "status": status,
                                                  "reason_code": reason})["status"], status)
        for field in ("status", "reason_code"):
            with self.assertRaises(ProviderDenied):
                validate_result({**self.result, field: "success"})
        with self.assertRaises(ProviderDenied):
            validate_result({**self.result, "resulting_revision": True})
        with self.assertRaises(ProviderDenied):
            validate_result({**self.result, "status": "failed", "reason_code": "completed"})
        with self.assertRaises(ProviderDenied):
            validate_result({**self.result, "status": "unresolved", "reason_code": "failed"})
