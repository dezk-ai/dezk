"""Bounded mid-command egress Hold-and-Ask queue and per-call attribution tokens.

Allows an egress gateway to mint a constant-time-verified token per tool call
and park live outbound connection requests while awaiting inline user approval,
resolving or revoking cleanly without tearing down unrelated calls.
"""
import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import hmac
import secrets
import time
from uuid import uuid4

_DEFAULT_HOLD_TIMEOUT = 120.0
_DEFAULT_MAX_HELD = 32
_DEFAULT_MAX_HELD_PER_CALL = 4


class _EgressHoldError(RuntimeError):
    """Base error for egress hold-and-ask queue failures."""


class EgressHoldCapacityError(_EgressHoldError):
    """Raised when global or per-call parked-request capacity is exhausted."""


@dataclass(frozen=True)
class _HeldRequest:
    hold_id: str
    call_id: str
    host: str
    port: int
    created_at: float


class CallTokenRegistry:
    """Per-call random bearer tokens verified in constant time."""

    def __init__(self):
        self._tokens: dict[str, str] = {}

    def mint(self, call_id: str) -> str:
        if not isinstance(call_id, str) or not call_id:
            raise _EgressHoldError('call_id must be a non-empty string')
        token = secrets.token_urlsafe(32)
        self._tokens[call_id] = token
        return token

    def verify(self, call_id: str, token: str) -> bool:
        expected = self._tokens.get(call_id)
        if expected is None or not isinstance(token, str):
            return False
        return hmac.compare_digest(expected.encode('utf-8'), token.encode('utf-8', 'surrogatepass'))

    def revoke(self, call_id: str) -> bool:
        return self._tokens.pop(call_id, None) is not None


class EgressHoldQueue:
    """Async queue parking outbound connection checks for user approval."""

    def __init__(
        self,
        *,
        hold_timeout: float = _DEFAULT_HOLD_TIMEOUT,
        max_held: int = _DEFAULT_MAX_HELD,
        max_held_per_call: int = _DEFAULT_MAX_HELD_PER_CALL,
        on_hold: Callable[[_HeldRequest], None] | None = None,
    ):
        if hold_timeout <= 0:
            raise ValueError(f'hold_timeout must be > 0, got {hold_timeout!r}')
        if max_held < 1:
            raise ValueError(f'max_held must be >= 1, got {max_held!r}')
        if max_held_per_call < 1:
            raise ValueError(f'max_held_per_call must be >= 1, got {max_held_per_call!r}')
        self.hold_timeout = hold_timeout
        self.max_held = max_held
        self.max_held_per_call = max_held_per_call
        self.on_hold = on_hold
        self._pending: dict[str, tuple[_HeldRequest, asyncio.Future[bool]]] = {}

    def pending(self, call_id: str | None = None) -> tuple[_HeldRequest, ...]:
        items = [entry[0] for entry in self._pending.values()]
        if call_id is not None:
            items = [item for item in items if item.call_id == call_id]
        return tuple(items)

    async def hold(
        self,
        call_id: str,
        host: str,
        port: int,
        *,
        timeout: float | None = None,
    ) -> bool:
        if len(self._pending) >= self.max_held:
            raise EgressHoldCapacityError(f'Global egress hold capacity reached ({self.max_held})')
        per_call = sum(1 for req, _ in self._pending.values() if req.call_id == call_id)
        if per_call >= self.max_held_per_call:
            raise EgressHoldCapacityError(
                f'Per-call egress hold capacity reached ({self.max_held_per_call}) for {call_id}'
            )
        hold_id = str(uuid4())
        req = _HeldRequest(hold_id=hold_id, call_id=call_id, host=host, port=port, created_at=time.monotonic())
        loop = asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()
        self._pending[hold_id] = (req, future)
        try:
            if self.on_hold is not None:
                self.on_hold(req)
            effective_timeout = self.hold_timeout if timeout is None else timeout
            return bool(await asyncio.wait_for(future, timeout=effective_timeout))
        except asyncio.TimeoutError:
            return False
        finally:
            self._pending.pop(hold_id, None)

    def resolve(self, hold_id: str, *, allow: bool) -> bool:
        entry = self._pending.get(hold_id)
        if entry is None:
            return False
        _, future = entry
        if future.done():
            return False
        future.set_result(bool(allow))
        return True

    def revoke_call(self, call_id: str) -> int:
        cancelled = 0
        for req, future in list(self._pending.values()):
            if req.call_id == call_id and not future.done():
                future.set_result(False)
                cancelled += 1
        return cancelled
