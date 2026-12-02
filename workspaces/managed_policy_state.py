"""Private file check shared by node journals; retired the managed policy consumer."""
import os
import stat

from .firecracker import ProviderDenied


def _private_file(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        os.close(fd)
        raise ProviderDenied('Private policy journal required.')
    return fd
