"""Closed run namespace lifecycle seam for trusted service adapters.

The caller gives the authority of one cleanup (``NamespaceRetentionAuthority``): the hold sources, the
maintenance fence and the record of each page. A namespace identifier or a caller's hold flag is
not authority. These application guards do not qualify an OS boundary.
"""
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class NamespaceState(Enum):
    OPEN = 'open'
    CLOSED = 'closed'
    RETIRED = 'retired'


class RetirementBlocker(Enum):
    LIVE = 'live'
    PENDING = 'pending'
    UNRESOLVED = 'unresolved'
    AUDIT = 'audit'
    HOLD = 'hold'
    RETENTION = 'retention'


@dataclass(frozen=True)
class NamespaceScope:
    """Service-created immutable scope, checked against the protected binding."""
    service: str
    database_identity: str
    service_store: str
    epoch: int
    namespace: str
    tenant: str
    subject: str
    workspace: str
    run: str
    reviewer_identity: str | None = None


@dataclass(frozen=True)
class NamespaceStatus:
    state: NamespaceState
    closed_at: float | None
    blockers: tuple[RetirementBlocker, ...]
    # The last cleanup page and whether its outcome is acknowledged: the next
    # cleanup call resumes that page, or starts the one after it.
    cleanup_page: int = 0
    cleanup_acknowledged: bool = True


@dataclass(frozen=True)
class CleanupResult:
    """One committed page. A lost reply requires an exact status read."""
    removed: int
    retired: bool


class NamespaceRetentionAuthority(Protocol):
    def maintenance(self, scope: NamespaceScope) -> AbstractContextManager:
        """Keep the hold sources and the maintenance fence of the cleanup stable.

        Refuse on any placed hold, absent source, mismatched scope or lost fence.
        Do not accept hold state from the client, guest or model.
        """
        ...

    def reserve(self, scope: NamespaceScope, request: str, page: int, limit: int) -> None:
        """Prepare a page before its deletion, or refuse. An authority that records pages reserves the record."""
        ...

    def finish(self, scope: NamespaceScope, request: str, page: int, limit: int, result: dict) -> None:
        """Take the exact outcome of a page before another page."""
        ...


class NamespaceLifecycle(Protocol):
    def status(self) -> NamespaceStatus: ...
    def close_namespace(self) -> NamespaceStatus: ...
    def receipt(self, page: int) -> dict: ...
    def cleanup(self, authority: NamespaceRetentionAuthority, *, page: int, limit: int) -> CleanupResult: ...
