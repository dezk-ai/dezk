"""Preserve the fixed legacy NSS stores before the browser changes HOME.

Run only during stopped-guest startup. This is a guest application consistency
check, not isolation between programs that share the member's computer.
"""
import argparse
from contextlib import contextmanager
import ctypes
import json
import os
import secrets
import stat
import sys


STORES = ('.pki/nssdb', '.local/share/pki/nssdb')
JOURNAL = '.browser-home-upgrade'
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC


class BrowserHomeError(RuntimeError):
    def __init__(self, reason):
        if reason not in ('unsafe-layout', 'storage-failed'):
            raise ValueError('Invalid browser HOME failure reason.')
        self.reason = reason
        super().__init__(reason)


def _rename(source, name, target, destination):
    # The supported guest is Linux. Refuse rather than fall back to a rename
    # that can replace a target created after the layout check.
    try:
        rename = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError as exc:
        raise BrowserHomeError('storage-failed') from exc
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(source, os.fsencode(name), target, os.fsencode(destination), 1) != 0:
        raise OSError(ctypes.get_errno(), 'Browser HOME rename refused.')


def _details(parent, name):
    try:
        return os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None


@contextmanager
def _directory(parent, name, *, create=False, uid=1000, gid=1000):
    details = _details(parent, name)
    if details is None:
        if not create:
            yield None
            return
        os.mkdir(name, 0o700, dir_fd=parent)
        descriptor = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
        try:
            os.fchown(descriptor, uid, gid)
            os.fchmod(descriptor, 0o700)
            os.fsync(descriptor)
            os.fsync(parent)
        finally:
            os.close(descriptor)
    elif not stat.S_ISDIR(details.st_mode):
        raise BrowserHomeError('unsafe-layout')
    descriptor = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def _parent(root, path, *, create=False, uid=1000, gid=1000):
    parts = path.split('/')
    if len(parts) == 1:
        yield root
        return
    with _directory(root, parts[0], create=create, uid=uid, gid=gid) as child:
        if child is None:
            yield None
        else:
            with _parent(child, '/'.join(parts[1:]), create=create, uid=uid, gid=gid) as parent:
                yield parent


def _identity(root, path):
    with _parent(root, path) as parent:
        details = None if parent is None else _details(parent, path.split('/')[-1])
        if details is None:
            return None
        if not stat.S_ISDIR(details.st_mode):
            raise BrowserHomeError('unsafe-layout')
        return [details.st_dev, details.st_ino]


def _private_file(parent, name):
    details = _details(parent, name)
    if details is None:
        return None
    if (not stat.S_ISREG(details.st_mode) or details.st_uid != os.geteuid()
            or stat.S_IMODE(details.st_mode) != 0o600 or details.st_nlink != 1):
        raise BrowserHomeError('unsafe-layout')
    descriptor = os.open(name, FILE_FLAGS, dir_fd=parent)
    try:
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != (details.st_dev, details.st_ino):
            raise BrowserHomeError('unsafe-layout')
        with os.fdopen(os.dup(descriptor), 'rb') as stream:
            value = stream.read(4097)
        if len(value) > 4096:
            raise BrowserHomeError('unsafe-layout')
        # A previous write may be readable even when its fsync failed. A
        # resumed move must not outrun that still-undurable record.
        os.fsync(descriptor)
        return value
    finally:
        os.close(descriptor)


def _write_private(parent, name, value):
    descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600, dir_fd=parent)
    os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(parent)


def _read_plan(journal):
    if set(os.listdir(journal)) - {'plan.json', 'complete'}:
        raise BrowserHomeError('unsafe-layout')
    value = _private_file(journal, 'plan.json')
    if value is None:
        raise BrowserHomeError('unsafe-layout')
    try:
        plan = json.loads(value)
    except (ValueError, UnicodeError) as exc:
        raise BrowserHomeError('unsafe-layout') from exc
    if (not isinstance(plan, dict) or set(plan) != {'version', 'stores'}
            or type(plan['version']) is not int or plan['version'] != 1
            or not isinstance(plan['stores'], dict) or not plan['stores']
            or set(plan['stores']) - set(STORES)):
        raise BrowserHomeError('unsafe-layout')
    for identity in plan['stores'].values():
        if (not isinstance(identity, list) or len(identity) != 2
                or any(type(item) is not int or item < 0 for item in identity)):
            raise BrowserHomeError('unsafe-layout')
    complete = _private_file(journal, 'complete')
    if complete not in (None, b''):
        raise BrowserHomeError('unsafe-layout')
    return plan['stores'], complete is not None


def _preserve_home(root):
    # The exclusive root-private archive has no existing target to overwrite.
    while True:
        name = '.browser-home-preserved-' + secrets.token_hex(12)
        try:
            os.mkdir(name, 0o700, dir_fd=root)
            break
        except FileExistsError:
            continue
    with _directory(root, name) as archive:
        _rename(root, 'home', archive, 'entry')
        os.fsync(archive)
        os.fsync(root)


def _resume(root, home, journal, stores, uid, gid):
    # An unrecorded store can change Chromium's selection across NSS paths.
    for path in set(STORES) - set(stores):
        if _identity(root, path) is not None or _identity(home, path) is not None:
            raise BrowserHomeError('unsafe-layout')
    # Validate the complete plan before making another change.
    for path, expected in stores.items():
        source, target = _identity(root, path), _identity(home, path)
        if not ((source == expected and target is None) or (source is None and target == expected)):
            raise BrowserHomeError('unsafe-layout')
    for path, expected in stores.items():
        moved = _identity(home, path) == expected
        with _parent(root, path) as source, _parent(home, path, create=True, uid=uid, gid=gid) as target:
            if source is None or target is None:
                raise BrowserHomeError('unsafe-layout')
            if not moved:
                name = path.split('/')[-1]
                _rename(source, name, target, name)
            # A previous rename can be readable despite a failed parent flush.
            # Target-only recovery must establish that durability before done.
            os.fsync(source)
            os.fsync(target)
    _write_private(journal, 'complete', b'')


def prepare_home(workspace='/run/workspace', *, standalone=False, uid=1000, gid=1000):
    """Prepare only the fixed HOME upgrade; refuse ambiguous certificate state."""
    try:
        root = os.open(workspace, DIRECTORY_FLAGS)
        try:
            home = _details(root, 'home')
            if home is not None and not stat.S_ISDIR(home.st_mode):
                if not standalone:
                    raise BrowserHomeError('unsafe-layout')
                _preserve_home(root)
                home = None
            if home is None and not standalone:
                raise BrowserHomeError('unsafe-layout')
            with _directory(root, 'home', create=standalone, uid=uid, gid=gid) as home:
                if standalone:
                    os.fchown(home, uid, gid)
                    os.fsync(home)
                details = _details(root, JOURNAL)
                if details is not None:
                    if (not stat.S_ISDIR(details.st_mode) or details.st_uid != os.geteuid()
                            or stat.S_IMODE(details.st_mode) != 0o700):
                        raise BrowserHomeError('unsafe-layout')
                    with _directory(root, JOURNAL) as journal:
                        stores, complete = _read_plan(journal)
                        os.fsync(journal)
                        os.fsync(root)
                        if not complete:
                            _resume(root, home, journal, stores, uid, gid)
                    return
                stores = {path: identity for path in STORES if (identity := _identity(root, path)) is not None}
                if not stores:
                    return
                if any(_identity(home, path) is not None for path in STORES):
                    raise BrowserHomeError('unsafe-layout')
                with _directory(root, JOURNAL, create=True, uid=os.geteuid(), gid=os.getegid()) as journal:
                    _write_private(journal, 'plan.json', json.dumps({'version': 1, 'stores': stores}).encode())
                    _resume(root, home, journal, stores, uid, gid)
        finally:
            os.close(root)
    except BrowserHomeError:
        raise
    except OSError as exc:
        raise BrowserHomeError('storage-failed') from exc


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--standalone', action='store_true')
    args = parser.parse_args()
    try:
        prepare_home(standalone=args.standalone)
    except BrowserHomeError as exc:
        print('Browser HOME preparation refused: ' + exc.reason, file=sys.stderr)
        sys.exit(1)
