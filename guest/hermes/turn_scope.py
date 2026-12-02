"""The state of one host-driven turn in a tool runner that serves several turns (ADR 0300 decision 5).

The runner sets the turn on the thread of its connection. Pinned Hermes copies context
variables into its tool and code threads, so a handler that runs for a call finds the turn of
that call. A handler that runs with no turn fails closed.

This is an application guard between turns of one member's agents, not a boundary:
agents of one workspace are not isolated from one another (ADR 0052).
"""
from contextlib import ExitStack
from contextvars import ContextVar
from dataclasses import dataclass, field
from itertools import count
import threading
from typing import Any

_CURRENT = ContextVar('platform_turn', default=None)
_NUMBERS = count(1)


@dataclass
class TurnScope:
    bridge: Any
    config: dict
    bot_memory: str | None = None
    mcp_manager: Any = None
    checkpoints: Any = None
    name: str | None = None  # ADR 0300 decision 6: the turn's name for the route proxy.
    number: int = field(default_factory=lambda: next(_NUMBERS))

    @property
    def key(self):
        """The Hermes registry scope of this turn's own registrations and its session."""
        # Hermes resolves a scope as a path; this one is absolute and never exists on disk.
        return f'/run/platform-turn/{self.number}'

    def task(self, task_id):
        """The Hermes task of a host task: the host names the same tasks in each turn, and Hermes
        keys terminals, kernels and processes by task, so each turn has its own."""
        return f'{task_id}-t{self.number}'


def enter(scope):
    """Bind the turn on this thread, with Hermes's own tool overlay for its session.
    Leave it on the same thread."""
    from tools.registry import session_tool_scope
    stack = ExitStack()
    token = _CURRENT.set(scope)
    stack.callback(_CURRENT.reset, token)
    stack.enter_context(session_tool_scope(scope.key))
    if scope.name is not None:
        # Hermes puts its session ID into each command's environment (tools/environments/local.py),
        # so a skill helper that the turn runs can name the turn to the route proxy.
        from gateway.session_context import scoped_current_session_id
        stack.enter_context(scoped_current_session_id(scope.name))
    return stack


def leave(stack):
    stack.close()


def current(default=None):
    return _CURRENT.get() or default


def required():
    scope = _CURRENT.get()
    if scope is None:
        raise RuntimeError('No turn is active for this call.')
    return scope


class Shared:
    """Names that several turns can hold at once in one process-wide table.
    ``hold`` gives the names this turn is first to hold; ``release`` gives the names no turn still holds."""

    def __init__(self):
        self.lock = threading.Lock()
        self.counts = {}

    def hold(self, names):
        with self.lock:
            first = [name for name in names if not self.counts.get(name)]
            for name in names:
                self.counts[name] = self.counts.get(name, 0) + 1
            return first

    def release(self, names):
        with self.lock:
            last = []
            for name in names:
                left = self.counts.get(name, 0) - 1
                if left > 0:
                    self.counts[name] = left
                else:
                    self.counts.pop(name, None)
                    last.append(name)
            return last

    def held(self):
        with self.lock:
            return frozenset(self.counts)


# One process-wide lock while a turn changes the Hermes registry and reads its tool surface.
SURFACE = threading.RLock()
