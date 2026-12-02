"""Exact provider-root repair selection; historical facts are never adopted."""
import json
import os
from pathlib import Path
import stat

from .firecracker import ProviderDenied
from .network_observation_selection import canonical, publish_record

REFUSAL = 'Selected controller repair audit capability required.'


def selected_marker(path):
    path = Path(path)
    return path.with_name('.' + path.name + '.controller-repair-selected')


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def pin_current(source, path):
    path = Path(path)
    if (os.geteuid() != 0 or not path.is_absolute()
            or path.parent.resolve(strict=True) != path.parent
            or path != source.path.parent / 'member-repair-audit.sqlite3'):
        raise ProviderDenied(REFUSAL)
    source.check_selection()
    marker = selected_marker(path)
    expected = dict(schema=1, service='controller-repair-audit', locator=str(path),
                    controller_locator=str(source.path), controller=source.selection)
    if not os.path.lexists(marker):
        if os.path.lexists(path):
            raise ProviderDenied('Historical repair facts require retained stopped-store disposition.')
        publish_record(marker, expected)
    parent = descriptor = None
    upgrade = False
    try:
        parent = os.open(marker.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        directory = os.fstat(parent)
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != 0 or directory.st_mode & 0o077):
            raise ProviderDenied(REFUSAL)
        descriptor = os.open(marker.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0
                or stat.S_IMODE(before.st_mode) != 0o600 or before.st_nlink != 1
                or not 0 < before.st_size <= 16384):
            raise ProviderDenied(REFUSAL)
        raw = os.read(descriptor, 16385)
        if raw != canonical(expected):
            from .controller_selection import PREDECESSOR_FINGERPRINTS
            try:
                recorded = json.loads(raw)
                controller = recorded['controller']
                upgraded = dict(recorded, controller=dict(
                    controller, schema_fingerprint=source.selection['schema_fingerprint']))
            except (ValueError, TypeError, KeyError):
                raise ProviderDenied(REFUSAL) from None
            if (controller.get('schema_fingerprint') not in PREDECESSOR_FINGERPRINTS
                    or canonical(recorded) != raw or upgraded != expected):
                raise ProviderDenied(REFUSAL)
            upgrade = True
        os.fsync(descriptor)
        os.fsync(parent)
        named = os.stat(marker.name, dir_fd=parent, follow_symlinks=False)
        current_parent = marker.parent.lstat()
        if (_identity(before) != _identity(os.fstat(descriptor))
                or _identity(before) != _identity(named)
                or (directory.st_dev, directory.st_ino, directory.st_mode, directory.st_uid, directory.st_gid)
                != (current_parent.st_dev, current_parent.st_ino, current_parent.st_mode,
                    current_parent.st_uid, current_parent.st_gid)):
            raise ProviderDenied(REFUSAL)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if parent is not None:
            os.close(parent)
    if upgrade:
        # The source verified the migrated catalog and every other binding field is exact.
        from .controller_selection import replace_record
        source.check_selection()
        replace_record(marker, expected)
        return pin_current(source, path)
    return path
