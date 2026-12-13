"""Shared private-profile validation and connection admission mechanics.

Service profile formats, credentials, stores and authority stay with each adapter.
The historical budget name and refusal text remain for import compatibility.
"""
import fcntl
import os
from pathlib import Path
import stat
import threading
import time

import psycopg

from .errors import ProviderDenied

# Keep the existing budget refusal for every current caller.
REFUSAL = 'Observation database credentials or connection unavailable.'


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError
        result[key] = value
    return result

def _private(info, *, directory=False, owner_uid=0):
    if (info.st_uid != owner_uid or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            or (not directory and info.st_nlink != 1)):
        raise ValueError

def _absolute(value):
    if type(value) is not str:
        raise ValueError
    path = Path(value)
    if not path.is_absolute() or str(path) != value or path.resolve(strict=True) != path:
        raise ValueError
    return path

def _ca(value):
    path = _absolute(value)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
            or info.st_mode & 0o022):
        raise ValueError
    return str(path)

# One slot for each content request thread and 4 for the other clients of the content profile.
# ADR 0279: a free-threaded content service runs up to 28 threads; on the default 8 the other slots stay
# unused. Installs prepared before an internal issue keep 2 until the upgrade.
CONTENT_CONNECTION_SLOTS = 32
# The edge runs controller admission on up to 32 worker threads; history reads and turn
# admissions all take a controller slot. Installs prepared before this keep 2 until the upgrade.
CONTROLLER_CONNECTION_SLOTS = 12


class _Freed:
    """The threads of this process that wait for a slot of one budget directory."""
    lock = threading.Lock()
    directories = {}

    def __init__(self):
        self.condition, self.generation = threading.Condition(), 0

    @classmethod
    def of(cls, info):
        with cls.lock:
            return cls.directories.setdefault((info.st_dev, info.st_ino), cls())


class ObservationConnectionBudget:
    """A fixed host-wide budget for cooperating trusted clients of one profile.

    ``slots`` None takes the count from the slot files, from 2 to ``max_slots``
, so an install keeps its prepared budget until an upgrade adds files.
    A thread that finds no free slot sleeps until ``release`` in this process
    wakes it, or for ``poll_seconds`` to see a slot that another process freed.
    This is a resource guard for trusted clients, not a security boundary."""
    acquire_seconds = 1.0
    poll_seconds = 0.05

    def __init__(self, directory, *, owner_uid=0, slots=2, max_slots=None):
        self.directory = None
        self.owner_uid = owner_uid
        self.slots = slots
        self.lock = threading.Lock()
        self.freed = _Freed()
        try:
            if (type(owner_uid) is not int or not 0 <= owner_uid < 2**32 - 1
                    or (slots is None and (type(max_slots) is not int or not 2 <= max_slots <= 32))
                    or (slots is not None and (type(slots) is not int or slots not in (2, CONTENT_CONNECTION_SLOTS, CONTROLLER_CONNECTION_SLOTS)
                                               or max_slots is not None))):
                raise ValueError
            path = _absolute(directory)
            self.directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            info = os.fstat(self.directory)
            _private(info, directory=True, owner_uid=self.owner_uid)
            self.freed = _Freed.of(info)
            names = set(os.listdir(self.directory))
            if slots is None:
                self.slots = len(names)
                if not 2 <= self.slots <= max_slots:
                    raise ValueError
            if names != {str(i) for i in range(self.slots)}:
                raise ValueError
            self.identities = []
            for index in range(self.slots):
                descriptor = self._open(index)
                try:
                    info = os.fstat(descriptor)
                    self.identities.append((info.st_dev, info.st_ino))
                finally:
                    os.close(descriptor)
            if len(set(self.identities)) != self.slots:
                raise ValueError
        except (OSError, ValueError, TypeError):
            self.close()
            raise ProviderDenied(REFUSAL) from None

    def _open(self, index):
        descriptor = os.open(str(index), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                             dir_fd=self.directory)
        try:
            _private(os.fstat(descriptor), owner_uid=self.owner_uid)
            return descriptor
        except BaseException:
            os.close(descriptor)
            raise

    def acquire(self):
        deadline = time.monotonic() + self.acquire_seconds
        try:
            while True:
                generation = self.freed.generation
                for index in range(self.slots):
                    # Serialize close against directory-relative open, not slot
                    # holders: threads look for a free slot in parallel.
                    with self.lock:
                        if self.directory is None:
                            raise ValueError
                        descriptor = self._open(index)
                    try:
                        info = os.fstat(descriptor)
                        if (info.st_dev, info.st_ino) != self.identities[index]:
                            raise ValueError
                        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        return descriptor
                    except BlockingIOError:
                        os.close(descriptor)
                    except BaseException:
                        os.close(descriptor)
                        raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError
                with self.freed.condition:
                    # A release after the scan changed the generation: scan again at once.
                    if self.freed.generation == generation:
                        self.freed.condition.wait(min(self.poll_seconds, remaining))
        except (OSError, ValueError, TypeError):
            raise ProviderDenied(REFUSAL) from None

    def release(self, descriptor):
        """Give a slot back and wake one thread of this process that waits for one."""
        os.close(descriptor)
        with self.freed.condition:
            self.freed.generation += 1
            self.freed.condition.notify()

    def close(self):
        with self.lock:
            if self.directory is not None:
                os.close(self.directory)
                self.directory = None

    def __del__(self):
        if hasattr(self, 'lock'):
            self.close()

class BudgetedConnection(psycopg.Connection):
    """Keep admission until libpq has closed, including failed context exit."""

    @classmethod
    def connect(cls, conninfo='', **kwargs):
        # A positive inherited timer starts at BEGIN. PostgreSQL does not
        # replace it when an adapter assigns another positive local timeout.
        # Normalize in the startup packet, before even an implicit transaction.
        if conninfo != '' or kwargs.get('options', '') != '':
            raise ValueError('Runtime startup options are fixed.')
        return super().connect(conninfo, **(kwargs | {'options': '-c transaction_timeout=0'}))

    def attach_slot(self, descriptor, release=os.close):
        self._observation_slot, self._observation_release = descriptor, release

    def detach_slot(self):
        """Give the slot back while the factory keeps this idle connection."""
        with self.lock:
            descriptor, self._observation_slot = getattr(self, '_observation_slot', None), None
        if descriptor is not None:
            self._observation_release(descriptor)

    def close(self):
        # psycopg serializes connection operations with this lock.
        with self.lock:
            try:
                super().close()
            finally:
                descriptor = getattr(self, '_observation_slot', None)
                if descriptor is not None:
                    self._observation_slot = None
                    self._observation_release(descriptor)

    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()

    def __del__(self):
        if hasattr(self, 'pgconn'):
            self.close()


_BudgetedConnection = BudgetedConnection
