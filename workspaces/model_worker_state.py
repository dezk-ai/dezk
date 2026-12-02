"""Host observation of model-worker cleanup and unresolved computation.

File locks serialize cooperating trusted processes; they do not isolate tenants.
No function resets the host gate or claims that a disconnected model has stopped;
scripts/host_model_gate_reconcile.py is the explicit operator step.
"""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat

from .firecracker import ProviderDenied


def descriptor(path, uid, *, create=False):
    path = Path(path)
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != uid or parent.st_mode & 0o077:
        raise ProviderDenied('Private model process state required.')
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | (os.O_CREAT if create else 0), 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077 or info.st_nlink != 1:
        os.close(fd)
        raise ProviderDenied('Private model process file required.')
    return fd


@contextmanager
def worker_lease(path):
    fd = descriptor(path, os.geteuid(), create=True)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ProviderDenied('Previous model worker still active.') from exc
        yield
    finally:
        os.close(fd)


def model_quiescent(worker_path, gate_path, uid, *, gate_records):
    """The busy flag comes only from the selected PostgreSQL gate records."""
    if gate_records is None:
        return False
    descriptors = []
    try:
        for path in (worker_path, gate_path):
            try:
                fd = descriptor(path, uid)
            except FileNotFoundError:
                if path == worker_path:
                    continue
                return False
            descriptors.append(fd)
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        gate_records.check_lock(descriptors[-1])
        from .host_model_gate_postgresql import FRESH
        return gate_records.read_busy() in (0, FRESH)  # A fresh store records no attempt
    except (OSError, ProviderDenied):
        return False
    finally:
        for fd in descriptors:
            os.close(fd)


def worker_leases(root, run=None):
    """The worker leases of one model root (ADR 0300 decision 4): each turn's worker holds
    ``turns/<run>.lock``; a worker that a launcher before ADR 0300 started holds ``worker.lock``."""
    turns = Path(root) / 'turns'
    if run is not None:
        return [turns / f'{run}.lock']
    return [Path(root) / 'worker.lock', *(sorted(turns.glob('*.lock')) if turns.is_dir() else ())]


def worker_idle(worker_path, uid):
    """This root's worker lease is free (or was never taken); says nothing
    about the host gate, which several owners share."""
    try:
        fd = descriptor(worker_path, uid)
    except FileNotFoundError:
        return True
    except (OSError, ProviderDenied):
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)
