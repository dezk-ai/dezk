"""Cooperating alert source lock; legacy writers must be stopped separately."""
import fcntl
import os
from pathlib import Path
import stat

from .firecracker import ProviderDenied

REFUSAL = 'Alert source unavailable, selected or in transition.'


def private(path, service_uid, *, directory=False):
    info = Path(path).lstat()
    if (type(service_uid) is not int or not 0 < service_uid < 2**32-1
            or info.st_uid not in (0, service_uid)
            or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            or not directory and info.st_nlink != 1):
        raise ValueError
    return info


class AlertSourceGuard:
    def __init__(self, path, *, service_uid=None, exclusive=False, allow_selected=False, require_existing_lock=False):
        self.descriptor = None
        self.uid = os.geteuid() if service_uid is None else service_uid
        try:
            if type(require_existing_lock) is not bool or os.geteuid() not in (0, self.uid): raise ValueError
            self.path = Path(os.path.abspath(path))
            if self.path.parent.resolve(strict=True) != self.path.parent: raise ValueError
            private(self.path.parent, self.uid, directory=True)
            lock = self.path.with_name(self.path.name+'.source-lock')
            if require_existing_lock:
                self.descriptor = os.open(lock, os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
            else:
                try:
                    self.descriptor = os.open(lock, os.O_RDONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC, 0o600)
                    if os.geteuid() == 0: os.fchown(self.descriptor, self.uid, -1)
                except FileExistsError:
                    self.descriptor = os.open(lock, os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
            info = os.fstat(self.descriptor); checked = private(lock, self.uid)
            if (info.st_dev,info.st_ino)!=(checked.st_dev,checked.st_ino) or info.st_uid != self.uid:
                raise ValueError
            fcntl.flock(self.descriptor, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)|fcntl.LOCK_NB)
            if require_existing_lock:
                info = os.fstat(self.descriptor); checked = private(lock, self.uid)
                if ((info.st_dev, info.st_ino) != (checked.st_dev, checked.st_ino)
                        or info.st_uid != self.uid or not stat.S_ISREG(info.st_mode)
                        or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                    raise ValueError
            if (type(allow_selected) is not bool
                    or os.path.lexists(str(self.path)+'.recovery-pending.json')
                    or not allow_selected and os.path.lexists(str(self.path)+'.postgresql-selected.json')
                    or os.path.lexists(self.path) and not (stat.S_ISREG(self.path.lstat().st_mode)
                        or allow_selected and stat.S_ISDIR(self.path.lstat().st_mode))):
                raise ValueError
        except (OSError,ValueError,TypeError):
            self.close(); raise ProviderDenied(REFUSAL) from None

    def close(self):
        if self.descriptor is not None: os.close(self.descriptor); self.descriptor = None

    def __enter__(self): return self
    def __exit__(self, *_): self.close()
    def __del__(self): self.close()
