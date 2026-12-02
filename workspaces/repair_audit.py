"""Durable, bounded audit capacity for workspace system repair."""

from contextlib import contextmanager
import hashlib
import json

from .conversations import identifier
from .desktop_authority import canonical_bytes
from .admission_owner import owner_checked
from .firecracker import ProviderDenied


TERMINAL_STATUSES = {"completed", "failed", "unresolved"}
REASON_CODES = {
    "completed",
    "invalid_request",
    "revision_conflict",
    "missing_authority",
    "active_lease",
    "audit_unavailable",
    "incompatible_home",
    "replacement_failed",
    "readiness_failed",
    "fenced",
    "unknown",
}
STATUS_REASONS = {
    "completed": {"completed"},
    "failed": REASON_CODES - {"completed", "unknown"},
    "unresolved": {"unknown"},
}


def _digest(value, message):
    if (type(value) is not str or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)):
        raise ProviderDenied(message)
    return value


def repair_audit_binding_checked(value):
    required = {
        "schema", "operation", "command_id", "event", "request", "owner", "actor",
        "attempt_id", "expected_revision", "source_generation",
        "source_disk_generation", "request_digest", "target_profile_digest",
    }
    if type(value) is not dict or set(value) != required:
        raise ProviderDenied("Repair audit binding unavailable.")
    if type(value["schema"]) is not int or value["schema"] != 1:
        raise ProviderDenied("Repair audit binding unavailable.")
    if value["operation"] != "workspace.repair":
        raise ProviderDenied("Repair audit binding unavailable.")
    for field in ("command_id", "event", "request", "attempt_id"):
        identifier(value[field])
    owner_checked(value["owner"])
    actor = value["actor"]
    if (type(actor) is not dict or set(actor) != {"kind", "id"}
            or actor["kind"] not in {"customer", "operator", "host"}):
        raise ProviderDenied("Repair audit actor unavailable.")
    identifier(actor["id"])
    if (type(value["expected_revision"]) is not int or value["expected_revision"] < 0
            or type(value["source_generation"]) is not int or value["source_generation"] < 0
            or type(value["source_disk_generation"]) is not int
            or value["source_disk_generation"] < 1):
        raise ProviderDenied("Repair audit generation unavailable.")
    _digest(value["request_digest"], "Repair request digest unavailable.")
    _digest(value["target_profile_digest"], "Repair target profile unavailable.")
    return json.loads(canonical_bytes(value))


class RepairAuditStore:
    """Reserve one exact repair outcome row before any replacement effect."""

    def __init__(self, *args, **kwargs):
        # The controller source opens the selected PostgreSQL records.
        raise ProviderDenied('Selected controller repair audit capability required.')

    @classmethod
    def from_records(cls, records):
        value = cls.__new__(cls)
        value._records = records
        try:
            if records.binding.service != 'controller-admission':
                raise ProviderDenied('Repair audit controller binding unavailable.')
            value.capacity = records.capacity()
            if value.capacity != 1024:
                raise ProviderDenied('Repair audit configuration changed.')
            return value
        except BaseException:
            records.close()
            raise

    def close(self):
        self._records.close()

    def _event(self, event):
        return self._records.event(event)

    def _request(self, request):
        return self._records.request(request)

    def _count(self):
        return self._records.count()

    def _insert(self, event, request, encoded, digest):
        self._records.insert(dict(event=event, request=request, binding=encoded,
            binding_digest=digest, status='reserved', reason=None))

    def _outcome(self, event, request, status, reason):
        self._records.outcome(event, request, status, reason)

    @contextmanager
    def transaction(self):
        with self._records.transaction():
            yield

    def reserve(self, binding):
        binding = repair_audit_binding_checked(binding)
        encoded = canonical_bytes(binding).decode("ascii")
        digest = hashlib.sha256(encoded.encode("ascii")).hexdigest()
        event, request = binding["event"], binding["request"]
        with self.transaction():
            row = self._event(event) or self._request(request)
            if row is not None:
                if (row["event"], row["request"], row["binding"], row["binding_digest"]) != (
                        event, request, encoded, digest):
                    raise ProviderDenied("Conflicting repair audit reservation.")
                return self._public(row)
            if self._count() >= self.capacity:
                raise ProviderDenied("Repair audit capacity unavailable.")
            self._insert(event, request, encoded, digest)
            return self._public(self._event(event))

    def finish(self, event, request, outcome):
        identifier(event)
        identifier(request)
        if (type(outcome) is not dict or set(outcome) != {"status", "reason_code"}
                or outcome["status"] not in TERMINAL_STATUSES
                or outcome["reason_code"] not in REASON_CODES
                or outcome["reason_code"] not in STATUS_REASONS[outcome["status"]]):
            raise ProviderDenied("Invalid repair audit outcome.")
        with self.transaction():
            row = self._event(event)
            if row is None or row['request'] != request:
                raise ProviderDenied("Repair audit reservation unavailable.")
            prior = (row["status"], row["reason"])
            wanted = (outcome["status"], outcome["reason_code"])
            if prior[0] in {"completed", "failed"} and prior != wanted:
                raise ProviderDenied("Conflicting repair audit outcome.")
            if prior[0] == "unresolved" and wanted[0] == "unresolved" and prior != wanted:
                raise ProviderDenied("Conflicting repair audit outcome.")
            if prior[0] == "reserved" or prior[0] == "unresolved":
                self._outcome(event, request, *wanted)
            return self._public(self._event(event))

    def inspect(self, event):
        identifier(event)
        row = self._event(event)
        if row is None:
            raise ProviderDenied("Repair audit reservation unavailable.")
        return self._public(row)

    @staticmethod
    def _public(row):
        binding = json.loads(row["binding"])
        return {
            "event": row["event"],
            "request": row["request"],
            "binding_digest": row["binding_digest"],
            "attempt_id": binding["attempt_id"],
            "status": row["status"],
            "reason_code": row["reason"],
        }
