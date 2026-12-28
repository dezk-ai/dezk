"""Bounded thread-safe mid-command egress Hold-and-Ask queue and per-call attribution tokens.

Allows the thread-based `GenerationAddressGateway` to mint a constant-time-verified
token per tool call and park live outbound connection checks on a `threading.Event`
while awaiting inline user approval, resolving or revoking cleanly without tearing
down unrelated calls.
"""
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
import hmac
import math
import secrets
import threading
import time
from uuid import uuid4

_DEFAULT_HOLD_TIMEOUT = 120.0
_DEFAULT_MAX_HELD = 32
_DEFAULT_MAX_HELD_PER_CALL = 4
_MAX_REVOKED_CALLS = 4096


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


@dataclass
class _HoldSlot:
    request: _HeldRequest
    event: threading.Event = field(default_factory=threading.Event)
    decision: bool = False


class CallTokenRegistry:
    """Thread-safe per-call random bearer tokens verified in constant time."""

    def __init__(self):
        self._lock = threading.Lock()
        self._tokens: dict[str, str] = {}

    def mint(self, call_id: str) -> str:
        if not isinstance(call_id, str) or not call_id:
            raise _EgressHoldError('call_id must be a non-empty string')
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._tokens[call_id] = token
        return token

    def verify(self, call_id: str, token: str) -> bool:
        with self._lock:
            expected = self._tokens.get(call_id)
        if expected is None or not isinstance(token, str):
            return False
        return hmac.compare_digest(expected.encode('utf-8'), token.encode('utf-8', 'surrogatepass'))

    def revoke(self, call_id: str) -> bool:
        with self._lock:
            return self._tokens.pop(call_id, None) is not None


class EgressHoldQueue:
    """Thread-safe queue parking outbound connection checks for user approval."""

    def __init__(
        self,
        *,
        hold_timeout: float = _DEFAULT_HOLD_TIMEOUT,
        max_held: int = _DEFAULT_MAX_HELD,
        max_held_per_call: int = _DEFAULT_MAX_HELD_PER_CALL,
        on_hold: Callable[[_HeldRequest], None] | None = None,
    ):
        if not isinstance(hold_timeout, (int, float)) or isinstance(hold_timeout, bool) or not math.isfinite(hold_timeout) or hold_timeout <= 0:
            raise ValueError(f'hold_timeout must be a finite number > 0, got {hold_timeout!r}')
        if max_held < 1:
            raise ValueError(f'max_held must be >= 1, got {max_held!r}')
        if max_held_per_call < 1:
            raise ValueError(f'max_held_per_call must be >= 1, got {max_held_per_call!r}')
        self.hold_timeout = hold_timeout
        self.max_held = max_held
        self.max_held_per_call = max_held_per_call
        self.on_hold = on_hold
        self._lock = threading.Lock()
        self._pending: dict[str, _HoldSlot] = {}
        self._revoked: OrderedDict[str, None] = OrderedDict()

    def pending(self, call_id: str | None = None) -> tuple[_HeldRequest, ...]:
        with self._lock:
            items = [slot.request for slot in self._pending.values()]
        if call_id is not None:
            items = [item for item in items if item.call_id == call_id]
        return tuple(items)

    def hold(
        self,
        call_id: str,
        host: str,
        port: int,
        *,
        timeout: float | None = None,
    ) -> bool:
        effective_timeout = self.hold_timeout if timeout is None else timeout
        if (not isinstance(effective_timeout, (int, float)) or isinstance(effective_timeout, bool)
                or not math.isfinite(effective_timeout) or effective_timeout <= 0):
            raise ValueError(f'timeout must be a finite number > 0, got {effective_timeout!r}')
        with self._lock:
            if call_id in self._revoked:
                return False
            if len(self._pending) >= self.max_held:
                raise EgressHoldCapacityError(f'Global egress hold capacity reached ({self.max_held})')
            per_call = sum(1 for slot in self._pending.values() if slot.request.call_id == call_id)
            if per_call >= self.max_held_per_call:
                raise EgressHoldCapacityError(
                    f'Per-call egress hold capacity reached ({self.max_held_per_call}) for {call_id}'
                )
            hold_id = str(uuid4())
            req = _HeldRequest(hold_id=hold_id, call_id=call_id, host=host, port=port, created_at=time.monotonic())
            slot = _HoldSlot(request=req)
            self._pending[hold_id] = slot
        try:
            if self.on_hold is not None:
                self.on_hold(req)
            slot.event.wait(timeout=effective_timeout)
            with self._lock:
                self._pending.pop(hold_id, None)
                return bool(slot.decision)
        finally:
            with self._lock:
                self._pending.pop(hold_id, None)

    def resolve(self, hold_id: str, *, allow: bool) -> bool:
        with self._lock:
            slot = self._pending.get(hold_id)
            if slot is None or slot.event.is_set():
                return False
            slot.decision = bool(allow)
            slot.event.set()
            return True

    def revoke_call(self, call_id: str) -> int:
        cancelled = 0
        with self._lock:
            self._revoked[call_id] = None
            self._revoked.move_to_end(call_id)
            while len(self._revoked) > _MAX_REVOKED_CALLS:
                self._revoked.popitem(last=False)
            for slot in list(self._pending.values()):
                if slot.request.call_id == call_id and not slot.event.is_set():
                    slot.decision = False
                    slot.event.set()
                    cancelled += 1
        return cancelled
