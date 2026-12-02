"""Read-only host controller readiness guard, not an isolation boundary."""

import os
import json
from pathlib import Path
import re
import stat

from .disk_writeback import parse_mountinfo
from .firecracker import ProviderDenied


REQUIRED_CONTROLLERS = frozenset({"cpu", "memory", "pids"})
DENIAL = "Host cgroup controller readiness unavailable."
CONTROLLER = re.compile(r"[a-z][a-z0-9_]{0,63}")


def _controllers(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError
        encoded = os.read(descriptor, 4097)
        if len(encoded) > 4096:
            raise ValueError
        names = encoded.decode("ascii").split()
        if (len(names) > 64 or len(names) != len(set(names))
                or any(not CONTROLLER.fullmatch(name) for name in names)):
            raise ValueError
        return frozenset(names)
    finally:
        os.close(descriptor)


def cgroup_launch_profile(root=Path("/sys/fs/cgroup"), *, mountinfo=None):
    """Require the caller's writable full cgroup-v2 hierarchy before launch.

    The host service manager enables controllers. This call never writes them.
    mountinfo injection is for application failure-injection tests only.
    """
    try:
        root = Path(root)
        if not root.is_absolute() or root.resolve() != root:
            raise ValueError
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError
        if mountinfo is None:
            with Path("/proc/self/mountinfo").open() as source:
                mountinfo = source.read(1024 * 1024 + 1)
        if not isinstance(mountinfo, str) or len(mountinfo) > 1024 * 1024:
            raise ValueError
        mounts = [mount for mount in parse_mountinfo(mountinfo) if mount.point == root]
        if len(mounts) != 1:
            raise ValueError
        mount = mounts[0]
        device = f"{os.major(info.st_dev)}:{os.minor(info.st_dev)}"
        if (mount.filesystem != "cgroup2" or mount.root != "/"
                or "rw" not in mount.options or "rw" not in mount.super_options
                or mount.device != device):
            raise ValueError
        available = _controllers(root / "cgroup.controllers")
        enabled = _controllers(root / "cgroup.subtree_control")
        if not REQUIRED_CONTROLLERS <= available or not REQUIRED_CONTROLLERS <= enabled:
            raise ValueError
        parent = root / "agent-platform-m1"
        try:
            parent_info = parent.lstat()
        except FileNotFoundError:
            parent_info = None
        if parent_info is not None:
            if (not stat.S_ISDIR(parent_info.st_mode) or parent_info.st_dev != info.st_dev
                    or not REQUIRED_CONTROLLERS <= _controllers(parent / "cgroup.controllers")):
                raise ValueError
            # Validate the existing control file without enabling its controllers.
            _controllers(parent / "cgroup.subtree_control")
        return {
            "schema": 1,
            "filesystem": "cgroup2",
            "mount": mount.identifier,
            "device": device,
            "available_controllers": sorted(available),
            "enabled_controllers": sorted(enabled),
        }
    except (OSError, ValueError, TypeError, UnicodeError, ProviderDenied) as exc:
        raise ProviderDenied(DENIAL) from exc



def guest_io_readiness(root=Path('/sys/fs/cgroup'), *, mountinfo=None):
    """Additional read-only accounting capability; not a VM launch requirement."""
    profile = cgroup_launch_profile(root, mountinfo=mountinfo)
    parent = Path(root)/'agent-platform-m1'
    try:
        before = parent.lstat()
        if not stat.S_ISDIR(before.st_mode) or before.st_dev != Path(root).stat().st_dev:
            raise ValueError
        available = _controllers(parent/'cgroup.controllers')
        enabled = _controllers(parent/'cgroup.subtree_control')
        after = parent.lstat()
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            raise ValueError
        root_io = 'io' in profile['enabled_controllers']
        return {'schema': 1, 'parent': str(parent), 'device': before.st_dev, 'inode': before.st_ino,
                'root_io_enabled': root_io, 'available_controllers': sorted(available),
                'enabled_controllers': sorted(enabled),
                'ready': root_io and 'io' in available and 'io' in enabled}
    except (OSError, ValueError, TypeError) as exc:
        raise ProviderDenied('Guest I/O readiness unavailable.') from exc

if __name__ == "__main__":
    try:
        print(json.dumps(cgroup_launch_profile(), sort_keys=True))
    except ProviderDenied:
        raise SystemExit(DENIAL) from None
