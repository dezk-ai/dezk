"""One private SQLite store opener (D3).

About fifty stores repeated the same preamble with drift: a private parent
directory, an exclusive no-follow create, a regular single-link 0600 file
owned by this process, and a WAL connection with synchronous FULL.
These checks are an application guard: they keep a store from opening a
file another user can read or swap. They are not an operating-system
boundary; the directory and process uids are.
"""
import os
from pathlib import Path
import sqlite3
import stat

from .firecracker import ProviderDenied


def private_owner(path, *, directory, allow_root=False):
    """The owner uid of a private service directory (0700) or a single-link private file (0600)."""
    info = Path(path).lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    mode = 0o700 if directory else 0o600
    if (not kind(info.st_mode) or stat.S_IMODE(info.st_mode) != mode
            or (info.st_uid <= 0 and not allow_root)):
        raise ProviderDenied('Private service store is unavailable.')
    if not directory and info.st_nlink != 1:
        raise ProviderDenied('Private service store is unavailable.')
    return info.st_uid


def open_private_store(path, *, initialize, error=ProviderDenied,
                       directory_denied='Private store directory required.',
                       file_denied='Private store required.',
                       timeout=2, journal_mode='WAL', check_same_thread=False,
                       translate=(), isolation_level=None):
    """Return a connection to one private SQLite file.

    With ``initialize`` the file is created exclusively and must not exist.
    Without it the file must already exist. Either way the parent must be a
    directory this process owns with no group or other access, and the file
    must be a regular 0600 file this process owns with one link.
    A refused check raises ``error`` with the given closed message.
    ``OSError`` (a missing file, an existing one on create) and
    ``sqlite3.Error`` from the pragmas propagate, the connection closed,
    so each caller keeps its own translation of them.
    ``journal_mode=None`` sets no pragma, for a store that never did.
    ``isolation_level`` defaults to autocommit; a store whose ``with`` blocks
    rely on Python's implicit transactions passes ``''``.
    ``translate`` names the steps whose ``OSError`` instead raises ``error``
    for a store that already refused it that way: ``'directory'`` (the
    parent lstat) with ``directory_denied``, and ``'create'`` or ``'file'``
    (the file lstat) with ``file_denied``.
    """
    if journal_mode not in ('WAL', 'DELETE', None):
        raise ValueError('Unsupported journal mode.')
    if not set(translate) <= {'directory', 'create', 'file'}:
        raise ValueError('Unsupported private store translation.')
    path = os.fspath(path)

    def step(name, message, call, *args):
        try:
            return call(*args)
        except OSError as exc:
            if name in translate:
                raise error(message) from exc
            raise

    parent = step('directory', directory_denied, os.lstat,
                  os.path.dirname(os.path.abspath(path)))
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid()
            or stat.S_IMODE(parent.st_mode) & 0o077):
        raise error(directory_denied)
    if initialize:
        descriptor = step('create', file_denied, os.open, path,
                          os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(descriptor)
    info = step('file', file_denied, os.lstat, path)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise error(file_denied)
    database = sqlite3.connect(path, timeout=timeout, isolation_level=isolation_level,
                               check_same_thread=check_same_thread)
    if journal_mode is None:
        return database
    try:
        database.execute(f'PRAGMA journal_mode={journal_mode}')
        database.execute('PRAGMA synchronous=FULL')
    except BaseException:
        database.close()
        raise
    return database
