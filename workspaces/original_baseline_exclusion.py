"""Original same-host observations; no stop, fence, allocator or SQL authority.

The root, directory and file checks, the held lease and the process start time. This module does not prove that
the writers of a provider root stopped.
"""
import fcntl
import os
from pathlib import Path
import stat
import threading

from .errors import ProviderDenied
from workspaces.service_identities import fixture_root_lock_path

REFUSAL = 'Original baseline writer exclusion is unconfirmed.'


def canonical_root(value):
    path = Path(value)
    if not path.is_absolute() or str(path) != str(value) or path.resolve() != path:
        raise ProviderDenied(REFUSAL)
    return path


def private_directory(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ProviderDenied(REFUSAL)
    return info.st_dev, info.st_ino


def private_file(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077
            or info.st_nlink != 1):
        raise ProviderDenied(REFUSAL)
    return info.st_dev, info.st_ino


class HeldOriginalLease:
    """An owned duplicate of the original description, never a fresh acquisition."""
    def __init__(self, root, descriptor):
        self.root = canonical_root(root)
        self._mutex = threading.RLock()
        self._creator = os.getpid()
        self._creator_start = process_start(self._creator)
        self._boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        self.path = fixture_root_lock_path(self.root)
        self.identity = private_file(self.path)
        self.descriptor = None
        self.root_identity = None
        fd = fcntl.fcntl(descriptor, fcntl.F_DUPFD_CLOEXEC, 3)
        try:
            self.descriptor = fd
            self.check(require_root=False)
        except BaseException:
            self.close()
            raise

    def _exclusive_kernel_record(self):
        if (os.getpid() != self._creator or process_start(self._creator) != self._creator_start
                or Path('/proc/sys/kernel/random/boot_id').read_text().strip() != self._boot):
            raise ProviderDenied(REFUSAL)
        # The descriptor-local kernel record names this retained open file
        # description. A mutable global enumeration can omit an unchanged lock.
        rows = [line.split()[1:] for line in
                Path('/proc/self/fdinfo', str(self.descriptor)).read_text().splitlines()
                if line.startswith('lock:')]
        if len(rows) != 1:
            raise ProviderDenied(REFUSAL)
        row = rows[0]
        if (len(row) != 8 or not row[0].endswith(':')
                or not row[0][:-1].isascii() or not row[0][:-1].isdecimal()
                or row[1:4] != ['FLOCK','ADVISORY','WRITE']
                or row[4] != str(self._creator) or row[6:] != ['0','EOF']):
            raise ProviderDenied(REFUSAL)
        try:
            major,minor,inode = row[5].split(':')
            actual = (int(major,16),int(minor,16),int(inode))
        except ValueError:
            raise ProviderDenied(REFUSAL) from None
        if actual != (os.major(self.identity[0]),os.minor(self.identity[0]),self.identity[1]):
            raise ProviderDenied(REFUSAL)

    def check(self, *, require_root=True):
        with self._mutex:self._check(require_root=require_root)

    def _check(self, *, require_root):
        if os.geteuid() != 0 or self.descriptor is None:
            raise ProviderDenied(REFUSAL)
        if require_root:
            current_root = private_directory(self.root)
            if self.root_identity is None:self.root_identity = current_root
            elif current_root != self.root_identity:raise ProviderDenied(REFUSAL)
        if private_file(self.path) != self.identity:
            raise ProviderDenied(REFUSAL)
        info = os.fstat(self.descriptor)
        if ((info.st_dev, info.st_ino) != self.identity
                or fcntl.fcntl(self.descriptor, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDWR):
            raise ProviderDenied(REFUSAL)
        self._exclusive_kernel_record()
        probe = os.open(self.path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(probe)
            if (info.st_dev, info.st_ino) != self.identity:
                raise ProviderDenied(REFUSAL)
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise ProviderDenied(REFUSAL)
            fcntl.flock(self.descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._exclusive_kernel_record()
        finally:
            os.close(probe)

    def duplicate(self):
        with self._mutex:return self._duplicate()

    def _duplicate(self):
        self.check()
        fd = fcntl.fcntl(self.descriptor, fcntl.F_DUPFD_CLOEXEC, 3)
        try:
            self.check()
            return fd
        except BaseException:
            os.close(fd)
            raise

    def close(self):
        with self._mutex:
            fd, self.descriptor = self.descriptor, None
            if fd is not None:os.close(fd)


def process_start(pid):
    try:
        return int(Path('/proc', str(pid), 'stat').read_bytes().rsplit(b')', 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        raise ProviderDenied(REFUSAL) from None
