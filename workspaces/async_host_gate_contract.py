"""Closed selected-gate owner port; no database or provider I/O. Its in-memory fake is in its test."""
import asyncio
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from .firecracker import ProviderDenied

OPERATIONS = frozenset({'open', 'acquire', 'attempted', 'terminal', 'release', 'idle', 'close'})


@dataclass(frozen=True)
class GateCompletion:
    """Actual accepted-operation outcome, with deferred cancellation kept separate."""
    operation: str
    sequence: int
    value: bool | None = None
    error: BaseException | None = field(default=None, repr=False)
    cancellation: asyncio.CancelledError | None = field(default=None, repr=False)

    def __post_init__(self):
        if (type(self.operation) is not str or self.operation not in OPERATIONS
                or type(self.sequence) is not int or self.sequence < 1
                or self.error is not None and not isinstance(self.error, BaseException)
                or self.cancellation is not None and not isinstance(self.cancellation, asyncio.CancelledError)
                or (self.operation == 'idle' and self.error is None and type(self.value) is not bool)
                or (self.operation != 'idle' or self.error is not None) and self.value is not None):
            raise ProviderDenied('Invalid selected host gate completion.')


@runtime_checkable
class AsyncHostGate(Protocol):
    """One immutable trusted owner/run binding; no caller SQL or backend selector."""
    async def open(self) -> GateCompletion: ...
    async def acquire(self) -> GateCompletion: ...
    async def attempted(self) -> GateCompletion: ...
    async def terminal(self) -> GateCompletion: ...
    async def release(self) -> GateCompletion: ...
    async def idle(self) -> GateCompletion: ...
    async def close(self) -> GateCompletion: ...
