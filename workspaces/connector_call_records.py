"""Closed connector call observations; trusted adapters supply these records.

This interface cannot authorize a provider effect or resolve a credential.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class CallObservation:
    recorded_at: float
    tenant: str
    subject: str
    workspace: str
    dispatch: str
    provider: str
    operation: str
    arguments: str
    outcome: str
    failure: str | None
    citation: str | None
    truncated: int
    result: str | None
    result_sha256: str | None
    audit_event: str
    grant_handle: str | None
