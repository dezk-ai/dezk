"""Internal cancellation reports for ADR 0195.

These trusted host callbacks are application guards that give their outcome to the audit sink.
They add no broker or operating-system boundary.
A missing commit report does not prove whether cancellation took effect.
"""
from typing import Literal, Protocol

from .firecracker import ProviderDenied


CancelState = Literal['canceled', 'canceling', 'retired']


class Attempting(Protocol):
    def __call__(self) -> None: ...


class Committed(Protocol):
    def __call__(self, state: CancelState, changed: bool, names: bool) -> None: ...


class CancellationQueue(Protocol):
    def cancel(
        self, owner: dict[str, str], turn: str, *,
        participant: bool = False, administrator: bool = False,
        attempting: Attempting | None = None,
        committed: Committed | None = None,
    ) -> CancelState: ...


class CancellationReportError(ProviderDenied):
    """An internal cancellation report is missing or invalid."""


class CancellationAudit:
    """One in-memory receipt; callers keep their own outcome and write-error policy.

    Failed is valid only before the checked queue's attempt marker.
    Commit acknowledgement is positive evidence, never a no-change inference.
    """
    def __init__(self, audit, record):
        self.audit, self.record = audit, record
        self.reservation = audit.reserve(record) if audit is not None else None
        self.outcome = 'failed'
        self.attempted = self.acknowledged = self.written = False
        self.effect = None

    def attempting(self):
        repeated = self.attempted
        self.attempted = True
        self.outcome = 'unknown'
        if repeated or self.acknowledged:
            self.effect = None
            raise CancellationReportError('Invalid cancellation report order.')

    def committed(self, *values):
        repeated = self.acknowledged
        self.acknowledged = True
        self.outcome = 'unknown'
        self.effect = None
        if not self.attempted or repeated or len(values) != 3:
            raise CancellationReportError('Invalid cancellation commit report.')
        state, changed, names = values
        if (type(state) is not str or state not in ('canceled', 'canceling', 'retired')
                or type(changed) is not bool or type(names) is not bool
                or (names and (not changed or state != 'canceled'))
                or (changed and state == 'retired')):
            raise CancellationReportError('Invalid cancellation commit report.')
        self.effect = {'state': state, 'changed': changed, 'names': names}

    def require_committed(self):
        if not self.attempted or not self.acknowledged or self.effect is None:
            self.outcome = 'unknown'
            raise CancellationReportError('Missing cancellation commit report.')

    def write(self):
        if self.written:
            return
        self.written = True
        if self.audit is not None:
            self.audit.outcome(self.record, self.reservation, self.outcome)
