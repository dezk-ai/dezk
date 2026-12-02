"""Observation source coordination for cooperating host processes (ADR 0198)."""
import fcntl
import os
from pathlib import Path
import stat

from .firecracker import ProviderDenied

REFUSAL = 'Observation source unavailable, selected, or in transition.'


def source_path(path):
    path = Path(os.path.abspath(path))
    if path.parent.resolve(strict=True) != path.parent:
        raise ValueError
    private(path.parent, directory=True)
    return path


def private(path, *, directory=False):
    info = Path(path).lstat()
    if (info.st_uid not in (0, os.geteuid())
            or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            or (not directory and info.st_nlink != 1)):
        raise ValueError
    return info


def marker_path(path):
    return Path(path).with_name(Path(path).name + '.postgresql-selected.json')


def recovery_pending_path(path):
    return Path(path).with_name(Path(path).name + '.recovery-pending.json')


def fresh_pending_path(path):
    return Path(path).with_name(Path(path).name + '.fresh-pending.json')


class ObservationSourceGuard:
    def __init__(self, path, *, exclusive=False):
        self.descriptor = None
        try:
            self.path = source_path(path)
            lock = self.path.with_name(self.path.name + '.source-lock')
            self.descriptor = os.open(lock, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            info = os.fstat(self.descriptor)
            checked = private(lock)
            if (info.st_dev, info.st_ino) != (checked.st_dev, checked.st_ino):
                raise ValueError
            fcntl.flock(self.descriptor, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except (OSError, ValueError, TypeError):
            self.close()
            raise ProviderDenied(REFUSAL) from None

    def close(self):
        if self.descriptor is not None:
            os.close(self.descriptor)
            self.descriptor = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def __del__(self):
        self.close()
