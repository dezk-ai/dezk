"""One lock per store for a service that answers callers on several threads
(ADR 0056). A store holds one SQLite connection; every public operation, and a
transaction for its whole extent, runs under the store's re-entrant lock, so
two threads never interleave statements on that connection. The locks are
leaves: a store's operation calls no other store, so no thread ever holds two,
and there is no order to get wrong."""
from contextlib import contextmanager
import functools
import threading


def synchronized(method):
    """Run ``method`` under ``self.lock`` (an RLock the instance creates)."""
    @functools.wraps(method)
    def locked(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return locked


class LeafLock:
    """A re-entrant lock that refuses to be taken while the thread holds another
    LeafLock: the invariant ADR 0056 test 6 asserts, checked at every entry."""
    _held = threading.local()

    def __init__(self, name):
        self.name = name
        self._lock = threading.RLock()

    def __enter__(self):
        held = getattr(self._held, 'names', None)
        if held is None:
            held = self._held.names = []
        if held and held[-1] is not self:
            raise RuntimeError(f'Lock order: {self.name} taken while holding {held[-1].name}')
        self._lock.acquire()
        held.append(self)
        return self

    def __exit__(self, *exc):
        self._held.names.pop()
        self._lock.release()
        return False


class ThreadLeafLock:
    """A LeafLock for each thread (ADR 0276): for a store whose records give each thread its own
    transaction, so threads do not wait for each other in the process. Lock order is still checked."""

    def __init__(self, name):
        self.name = name
        self._local = threading.local()

    def _leaf(self):
        leaf = getattr(self._local, 'leaf', None)
        if leaf is None:
            leaf = self._local.leaf = LeafLock(self.name)
        return leaf

    def __enter__(self):
        return self._leaf().__enter__()

    def __exit__(self, *exc):
        return self._leaf().__exit__(*exc)


class SharedLock:
    """A re-entrant exclusive lock with a shared mode for readers (ADR 0281).

    ``with lock`` and ``acquire``/``release`` take it exclusive, as an RLock.
    ``with lock.shared()`` takes it shared: readers do not wait for each other.
    A writer waits for the readers that hold the lock, and new readers wait while a writer waits.
    The thread that holds it exclusive can take either mode again; a reader cannot take it exclusive.
    This is an application guard, not a security boundary."""

    def __init__(self):
        self._condition = threading.Condition(threading.Lock())
        self._owner, self._depth, self._readers, self._writers = None, 0, 0, 0
        self._local = threading.local()

    def acquire(self, blocking=True, timeout=-1):
        me = threading.get_ident()
        with self._condition:
            if self._owner == me:
                self._depth += 1
                return True
            if getattr(self._local, 'shared', 0):
                raise RuntimeError('A reader cannot take the lock exclusive.')
            free = lambda: self._owner is None and self._readers == 0
            self._writers += 1
            try:
                taken = (self._condition.wait_for(free, None if timeout < 0 else timeout)
                         if blocking else free())
            finally:
                self._writers -= 1
            if not taken:
                self._condition.notify_all()
                return False
            self._owner, self._depth = me, 1
            return True

    def release(self):
        with self._condition:
            if self._owner != threading.get_ident():
                raise RuntimeError('The lock is not held exclusive by this thread.')
            self._depth -= 1
            if self._depth == 0:
                self._owner = None
                self._condition.notify_all()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()
        return False

    @contextmanager
    def shared(self):
        me = threading.get_ident()
        with self._condition:
            if self._owner == me:
                self._depth += 1
                held = 'exclusive'
            else:
                if not getattr(self._local, 'shared', 0):
                    self._condition.wait_for(lambda: self._owner is None and self._writers == 0)
                    self._readers += 1
                self._local.shared = getattr(self._local, 'shared', 0) + 1
                held = 'shared'
        try:
            yield self
        finally:
            if held == 'exclusive':
                self.release()
            else:
                with self._condition:
                    self._local.shared -= 1
                    if not self._local.shared:
                        self._readers -= 1
                        if not self._readers:
                            self._condition.notify_all()


class KeyedLock:
    """One exclusive lock for each key, kept only while a thread holds or waits for it.

    ``with lock.held(key)`` orders the threads of one key; threads of different keys do not wait.
    It is not re-entrant: a thread that holds a key and asks for it again waits for ever.
    A thread that holds two keys takes them in one fixed order.
    This is an application guard, not a security boundary."""

    def __init__(self):
        self._mutex, self._locks = threading.Lock(), {}

    @contextmanager
    def held(self, key):
        with self._mutex:
            entry = self._locks.setdefault(key, [threading.Lock(), 0])
            entry[1] += 1
        try:
            with entry[0]:
                yield
        finally:
            with self._mutex:
                entry[1] -= 1
                if not entry[1]:
                    del self._locks[key]
