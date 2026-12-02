#!/usr/bin/env python3
"""Operator host setup for guest I/O accounting; no guest or rate-limit writes."""
import argparse
import json
import os
from pathlib import Path
import stat
import sys
from typing import Protocol

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from workspaces.firecracker import ProviderDenied
from workspaces.firecracker_host import guest_io_readiness


class GuestIoHost(Protocol):
    def snapshot(self) -> dict: ...
    def enable_io(self, snapshot: dict) -> None: ...


class LinuxGuestIoHost:
    def snapshot(self):
        return guest_io_readiness()

    def enable_io(self, snapshot):
        parent = Path('/sys/fs/cgroup/agent-platform-m1')
        if snapshot['parent'] != str(parent):
            raise ProviderDenied('Guest I/O setup parent conflicts.')
        directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        control = None
        try:
            identity = os.fstat(directory)
            if (identity.st_dev, identity.st_ino) != (snapshot['device'], snapshot['inode']):
                raise ProviderDenied('Guest I/O setup parent identity changed.')
            control = os.open('cgroup.subtree_control', os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                              dir_fd=directory)
            info = os.fstat(control)
            if not stat.S_ISREG(info.st_mode) or info.st_dev != identity.st_dev:
                raise ProviderDenied('Guest I/O setup control conflicts.')
            if os.write(control, b'+io') != 3:
                raise OSError('Incomplete guest I/O setup write.')
        finally:
            if control is not None: os.close(control)
            os.close(directory)


def prepare(host: GuestIoHost, *, enable=False):
    """Never roll back an additive request with a disabling operation."""
    result = {'passed': False, 'enable_requested': enable, 'write_requested': False,
              'write_completed': False, 'error_class': None}
    try:
        before = result['before'] = host.snapshot()
        if before['ready']:
            result['passed'] = True
            result['after'] = before
            return result
        if not enable:
            result['denial'] = 'guest-io-not-delegated'
            return result
        if not before['root_io_enabled'] or 'io' not in before['available_controllers']:
            result['denial'] = 'host-io-prerequisite-unavailable'
            return result
        result['write_requested'] = True
        host.enable_io(before)
        result['write_completed'] = True
        after = result['after'] = host.snapshot()
        if (not after['ready'] or (after['parent'], after['device'], after['inode']) !=
                (before['parent'], before['device'], before['inode'])
                or not set(before['enabled_controllers']) <= set(after['enabled_controllers'])):
            raise ProviderDenied('Guest I/O setup postcondition conflicts.')
        result['passed'] = True
    except Exception as exc:
        result['error_class'] = type(exc).__name__
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--enable', action='store_true')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args(argv)
    if os.geteuid() != 0 or not args.report.is_absolute():
        parser.error('Operator root invocation and an absolute fresh report are required.')
    # Reserve the report before any host effect. O_EXCL also refuses symlinks.
    with os.fdopen(os.open(args.report, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as out:
        result = prepare(LinuxGuestIoHost(), enable=args.enable)
        result['operator'] = {'kind': 'operator', 'effective_uid': os.geteuid()}
        result['guest_limits_changed'] = False
        result['io_rates_or_weights_changed'] = False
        json.dump(result, out, indent=2)
        out.flush(); os.fsync(out.fileno())
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
