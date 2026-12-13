"""The fleet admission lock and state of the controller admission queue; not a channel fence receipt.

docs/editions.md decision 2e: the open edition binds and drains no queue, so its state has no incarnation and no
drain. It still reads the state, and it refuses an admission when the state names a drain or conflicts, so that it
fails closed on a database that it did not write (coordinator review of 2026-11-27: this read stays open)."""
from contextlib import contextmanager
import fcntl
import os
import stat
import time

from .conversations import identifier
from .errors import ProviderDenied
from .controller_records import AdmissionOperation


class FleetAdmissionMixin:
    @contextmanager
    def fleet_lock(self, *, exclusive=False, blocking=True, deadline=None):
        fd = os.open(self.lock_root / 'fleet.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1):
                raise ProviderDenied('Private fleet admission lock required.')
            operation = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            while True:
                try:
                    fcntl.flock(fd, operation | (fcntl.LOCK_NB if deadline is not None or not blocking else 0))
                    break
                except BlockingIOError:
                    if not blocking:
                        yield False
                        return
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ProviderDenied('Fleet admission lock deadline expired.') from None
                    time.sleep(min(.01, remaining))
            if deadline is not None and time.monotonic() >= deadline:
                raise ProviderDenied('Fleet admission lock deadline expired.')
            yield True
        finally:
            os.close(fd)

    def _fleet_state(self):
        rows = self._execute(AdmissionOperation.FLEET_STATE_SELECT).fetchall()
        if len(rows) != 1 or rows[0]['singleton'] != 1:
            raise ProviderDenied('Fleet admission state missing.')
        row = dict(rows[0])
        identifier(row['identity'])
        for key in ('incarnation', 'drain'):
            if row[key] is not None:
                identifier(row[key])
        if row['incarnation'] is None and row['drain'] is not None:
            raise ProviderDenied('Fleet admission state conflicts.')
        return {key: row[key] for key in ('identity', 'incarnation', 'drain')}

    def _admission_open(self):
        if self._fleet_state()['drain'] is not None:
            raise ProviderDenied('Fleet admission is draining.')
