"""Private host metadata files (docs/editions.md: open).

Read a root-owned or service-owned private record with ``read_private``
(the control-plane database selection reads one).
These are application guards, not an operating-system boundary.
"""

import os
import stat

from .firecracker import ProviderDenied


def read_private(path, uid, limit=1024 * 1024):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= limit):
            raise ProviderDenied('Captured host metadata unavailable.')
        value = os.read(descriptor, limit + 1)
        if len(value) != info.st_size:
            raise ProviderDenied('Captured host metadata changed.')
        return value
    finally:
        os.close(descriptor)
