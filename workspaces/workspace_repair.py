"""Closed request and result shapes for the workspace repair lifecycle operation."""

import hashlib

from .firecracker import ProviderDenied
from .desktop_authority import canonical_bytes
from .identifiers import canonical_uuid


OPERATION = "workspace.repair"
VERSION = 1
MAX_REASON_BYTES = 500

REQUEST_FIELDS = frozenset({
    "operation", "version", "command_id", "expected_revision", "reason", "preserve_home",
})
RESULT_FIELDS = frozenset({
    "operation", "version", "command_id", "status", "attempt_id", "reason_code",
    "resulting_revision",
})
STATUSES = frozenset({"accepted", "in_progress", "completed", "failed", "unresolved"})
REASON_CODES = frozenset({
    "accepted", "in_progress", "completed", "invalid_request", "revision_conflict",
    "missing_authority", "active_lease", "audit_unavailable", "incompatible_home",
    "replacement_failed", "readiness_failed", "fenced", "unknown",
})
STATUS_REASON_CODES = {
    "accepted": frozenset({"accepted"}),
    "in_progress": frozenset({"in_progress"}),
    "completed": frozenset({"completed"}),
    "failed": REASON_CODES - {"accepted", "in_progress", "completed", "unknown"},
    "unresolved": frozenset({"unknown"}),
}


def _deny(message="Invalid workspace repair message."):
    raise ProviderDenied(message)


def _uuid(value):
    return canonical_uuid(value, _deny)


def _reason(value):
    if type(value) is not str or not value.strip():
        _deny()
    try:
        if len(value.encode("utf-8")) > MAX_REASON_BYTES:
            _deny()
    except UnicodeError:
        _deny()
    return value.strip()


def validate_request(value):
    """Validate a client repair request without resolving any identity or storage."""
    if type(value) is not dict or set(value) != REQUEST_FIELDS:
        _deny()
    if value["operation"] != OPERATION or value["version"] != VERSION:
        _deny()
    _uuid(value["command_id"])
    if type(value["expected_revision"]) is not int or value["expected_revision"] < 0:
        _deny()
    reason = _reason(value["reason"])
    if value["preserve_home"] is not True:
        _deny()
    return {
        "operation": OPERATION,
        "version": VERSION,
        "command_id": value["command_id"],
        "expected_revision": value["expected_revision"],
        "reason": reason,
        "preserve_home": True,
    }


def validate_result(value, *, expected_command_id=None):
    """Validate a bounded repair result with no identity or storage authority."""
    if type(value) is not dict or set(value) != RESULT_FIELDS:
        _deny()
    if value["operation"] != OPERATION or value["version"] != VERSION:
        _deny()
    command_id = _uuid(value["command_id"])
    if expected_command_id is not None and command_id != _uuid(expected_command_id):
        _deny()
    if (value["status"] not in STATUSES or value["reason_code"] not in REASON_CODES
            or value["reason_code"] not in STATUS_REASON_CODES[value["status"]]):
        _deny()
    _uuid(value["attempt_id"])
    if type(value["resulting_revision"]) is not int or value["resulting_revision"] < 0:
        _deny()
    return {
        "operation": OPERATION,
        "version": VERSION,
        "command_id": command_id,
        "status": value["status"],
        "attempt_id": value["attempt_id"],
        "reason_code": value["reason_code"],
        "resulting_revision": value["resulting_revision"],
    }


class WorkspaceRepairCoordinator:
    """Hold durable admission while the local provider executes one repair."""

    def __init__(self, store, admission, audit, *, actor):
        self.store = store
        self.admission = admission
        self.audit = audit
        self.actor = actor

    def execute(self, owner, request, expected_generation):
        request = validate_request(request)
        owner_binding = owner.fields()
        context = {
            "request_digest": hashlib.sha256(canonical_bytes(request)).hexdigest(),
        }
        current = self.store.inspect(owner)
        retained = current.get("repair")
        if (isinstance(retained, dict)
                and retained.get("command_id") == request["command_id"]
                and retained.get("request_digest") == context["request_digest"]
                and retained.get("expected_generation") == expected_generation
                and retained.get("actor") == self.actor
                and retained.get("phase") in {"completed", "failed"}):
            return self._result(owner, request, current)
        held = self.admission.workspace(owner_binding)
        if (held is not None and held["slot"] == request["command_id"]
                and held["kind"] == "repair" and held["generation"] == expected_generation):
            claim = self.admission.resume_repair(
                owner_binding, request["command_id"], expected_generation, context)
        else:
            claim = self.admission.reserve_repair(
                owner_binding,
                request["command_id"],
                expected_generation,
                context,
            )
        try:
            state = self.store.repair(
                owner,
                request,
                expected_generation,
                actor=self.actor,
                audit=self.audit,
                exclusion=lambda proof: self.admission.require_repair(claim),
            )
        except BaseException:
            # A pre-intent denial must not leave an admission slot stranded.
            # Once the provider has persisted its repair record, retain the
            # slot for reconciliation instead.
            try:
                retained = self.store.inspect(owner).get("repair")
                persisted = (isinstance(retained, dict)
                             and retained.get("command_id") == request["command_id"]
                             and retained.get("expected_generation") == expected_generation)
                if not persisted:
                    self.admission.cancel_repair(owner_binding, request["command_id"])
            except BaseException:
                pass
            raise
        return self._result(owner, request, state)

    def _result(self, owner, request, state, *, release=True):
        phase = state["repair"]["phase"]
        status = {
            "completed": "completed",
            "failed": "failed",
            "unresolved": "unresolved",
            "candidate_fence_uncertain": "unresolved",
            "candidate_cleanup_uncertain": "unresolved",
            "predecessor_retire_uncertain": "unresolved",
        }.get(phase, "in_progress")
        reason_code = state["repair"].get("terminal", "in_progress")
        if release and status in {"completed", "failed"}:
            self.admission.release_repair(owner.fields(), request["command_id"])
        return validate_result({
            "operation": OPERATION,
            "version": VERSION,
            "command_id": request["command_id"],
            "status": status,
            "attempt_id": state["repair"]["binding"]["attempt_id"],
            "reason_code": reason_code,
            "resulting_revision": request["expected_revision"] + 1,
        })
