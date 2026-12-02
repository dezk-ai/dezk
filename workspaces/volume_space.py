"""Free-space policy for install volumes.

A large write first asks `require` whether the volume keeps its reserve after the write; a
refusal names the action, the bytes it needs, the free bytes and the reserve. Below
`LOW_SPACE_FRACTION` free the host is in low-space mode: it defers optional work, such as a
base-series move, and keeps serving.

These are application guards on host code, not a boundary: a process that does not ask can
still fill the volume.
"""
import os

from .firecracker import ProviderDenied

GIB = 1024 ** 3
RESERVE_MIN_BYTES = 2 * GIB
RESERVE_FRACTION = 0.05
LOW_SPACE_FRACTION = 0.15


class SpaceRefused(ProviderDenied):
    """A large write that would leave the volume below its reserve."""


def usage(path):
    """``(free_bytes, total_bytes)`` of the volume that holds ``path``, for an unprivileged writer."""
    info = os.statvfs(path)
    return info.f_bavail * info.f_frsize, info.f_blocks * info.f_frsize


def reserve(total):
    """The bytes a large write must leave free: 5 percent of the volume, at least 2 GiB."""
    return max(RESERVE_MIN_BYTES, int(total * RESERVE_FRACTION))


def low_space(path):
    """True when the volume that holds ``path`` has less than 15 percent free."""
    free, total = usage(path)
    return total <= 0 or free < total * LOW_SPACE_FRACTION


def require(path, needed, action):
    """Refuse ``action`` when writing ``needed`` bytes under ``path`` would break the reserve."""
    if type(needed) is not int or needed < 0:
        raise SpaceRefused(f'{action}: invalid size.')
    free, total = usage(path)
    kept = reserve(total)
    if free < needed + kept:
        raise SpaceRefused(f'{action} needs {needed / GIB:.1f} GiB and must leave {kept / GIB:.1f} GiB free, '
                           f'but the volume has {free / GIB:.1f} GiB free.')
