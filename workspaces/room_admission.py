"""A per-host bound on concurrent room workspace admissions (ADR 0178).

ADR 0178 lets one room post ask up to four bots, each with a fresh workspace.
Admission provisions the workspace and creates its chat host.
In node mode the guest boots later, from that host's dispatch loop.
This queue runs at most ``bound`` admissions at a time, in arrival order.
A waiting turn keeps its published authority until the ADR 0133 expiry.
A turn that expires while waiting closes unanswered.

The bound does not limit later guest boots or model turns.
It is an application guard for host admission work, not an isolation boundary.
"""
import threading
from collections import deque

DEFAULT_BOUND = 2


def bound_checked(value):
    if type(value) is not int or not 1 <= value <= 64:
        raise ValueError('The room admission bound must be an integer from 1 to 64.')
    return value


def start_thread(work, name):
    threading.Thread(target=work, name=name, daemon=True).start()


class BoundedAdmissions:
    """Run each submitted admission once, at most ``bound`` at a time, first in first out."""

    def __init__(self, bound=DEFAULT_BOUND, *, start=start_thread):
        self.bound = bound_checked(bound)
        self.start = start
        self.lock = threading.Lock()
        self.waiting = deque()
        self.running = 0

    def submit(self, work):
        with self.lock:
            self.waiting.append(work)
            ready = self._take()
        for item in ready:
            self.start(lambda item=item: self._run(item), 'room-admission')

    def _take(self):
        """Under the lock: the waiting admissions that may start now."""
        ready = []
        while self.running < self.bound and self.waiting:
            ready.append(self.waiting.popleft())
            self.running += 1
        return ready

    def _run(self, work):
        try:
            work()
        finally:
            with self.lock:
                self.running -= 1
                ready = self._take()
            for item in ready:
                self.start(lambda item=item: self._run(item), 'room-admission')

    def counts(self):
        with self.lock:
            return {'running': self.running, 'waiting': len(self.waiting), 'bound': self.bound}
