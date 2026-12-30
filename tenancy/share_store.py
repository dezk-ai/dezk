"""The host store of shared file copies (ADR 0280 amendment).

A shared file, its waiting version and the slide PDF of a shared deck are files on the
install's state volume, not database bytes. Each one is named by its SHA-256 under its
share: `<root>/<tenant>/<share>/<sha256>`. The row keeps the digest and the size.

Only the host services that share files hold the store's group; a guest never reaches it.
A file is written under a temporary name, synced and renamed, so a reader never sees a part.
A read checks the size and the SHA-256 before it serves a byte.
`keep` deletes the files of a share that its row no longer names; `reconcile` deletes the
files of shares that ended and reports rows whose file is missing.
These are application guards and file permissions of the host; nothing here is a tenant boundary.
"""
import hashlib
import logging
import os
from pathlib import Path
import re
import stat
import time
import uuid

from django.conf import settings

log = logging.getLogger(__name__)
DIGEST = re.compile(r'[0-9a-f]{64}\Z')
CHUNK = 1024 * 1024
# A file that no row names yet may belong to a share whose transaction has not committed.
GRACE_SECONDS = 3600


class StoreUnavailable(Exception):
    """The store is not configured, or a file is missing or does not match its record."""


def root():
    value = getattr(settings, 'SHARE_STORE_ROOT', '')
    if not value:
        raise StoreUnavailable('The shared file store is not configured.')
    path = Path(value)
    if not path.is_absolute() or not path.is_dir():
        raise StoreUnavailable('The shared file store is not a directory.')
    return path


def _share_dir(tenant, share, create=False):
    directory = root() / str(uuid.UUID(str(tenant))) / str(uuid.UUID(str(share)))
    if create:
        for path in (directory.parent, directory):
            try:
                path.mkdir(mode=0o2770)
            except FileExistsError:
                continue
            # The service umask is 077; the group of the store must still reach the folder.
            os.chmod(path, 0o2770)
    return directory


def _checked_digest(digest):
    if type(digest) is not str or not DIGEST.match(digest):
        raise StoreUnavailable('Invalid file digest.')
    return digest


def put(tenant, share, data):
    """Keep `data` for the share and return its SHA-256 and size; an equal file is kept once."""
    if type(data) not in (bytes, bytearray) or not data:
        raise StoreUnavailable('Nothing to keep.')
    digest = hashlib.sha256(data).hexdigest()
    directory = _share_dir(tenant, share, create=True)
    target = directory / digest
    if target.is_file() and target.stat().st_size == len(data):
        try:
            # A fresh time keeps the reconcile's grace for a file that a row names again.
            os.utime(target)
            return digest, len(data)
        except PermissionError:
            # Another host service wrote it (the registry writes a followed version); only its owner
            # may set its time, so this service writes its own copy in its place.
            pass
    temporary = directory / f'.{digest}.{uuid.uuid4().hex}'
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), 0o640)
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    directory_descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_descriptor)
    finally:
        os.close(directory_descriptor)
    return digest, len(data)


def open_checked(tenant, share, digest, size):
    """An open file whose size and SHA-256 match the record, at offset 0; the caller closes it."""
    path = _share_dir(tenant, share) / _checked_digest(digest)
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise StoreUnavailable('The shared file is missing.') from None
    handle = os.fdopen(descriptor, 'rb')
    try:
        status = os.fstat(handle.fileno())
        if not stat.S_ISREG(status.st_mode) or status.st_size != size:
            raise StoreUnavailable('The shared file does not match its record.')
        hasher = hashlib.sha256()
        while chunk := handle.read(CHUNK):
            hasher.update(chunk)
        if hasher.hexdigest() != digest:
            raise StoreUnavailable('The shared file does not match its record.')
        handle.seek(0)
        return handle
    except BaseException:
        handle.close()
        raise


def read(tenant, share, digest, size):
    with open_checked(tenant, share, digest, size) as handle:
        return handle.read()


def keep(tenant, share, digests):
    """Delete the files of the share that are not in `digests`; with none, the whole share.
    Callers must serialize this with concurrent `put` calls for the same share.
    Returns the number of files deleted."""
    kept = {_checked_digest(value) for value in digests if value}
    try:
        directory = _share_dir(tenant, share)
        entries = list(directory.iterdir())
    except (FileNotFoundError, StoreUnavailable):
        return 0
    deleted = 0
    for entry in entries:
        if entry.name not in kept:
            entry.unlink(missing_ok=True)
            deleted += 1
    if not kept:
        try:
            directory.rmdir()
        except OSError:
            pass
    return deleted


def reconcile(live, now=None, grace=GRACE_SECONDS):
    """Delete store files that no live share names, once they are older than `grace`.
    `live` maps (tenant, share) to the digests its row names. Returns the counts and the
    shares whose named file is missing; no file content or name of a member's file is in them."""
    now = time.time() if now is None else now
    result = {'deleted': 0, 'missing': []}
    base = root()
    for tenant_dir in base.iterdir():
        if not tenant_dir.is_dir() or tenant_dir.is_symlink():
            continue
        for share_dir in tenant_dir.iterdir():
            if not share_dir.is_dir() or share_dir.is_symlink():
                continue
            names = live.get((tenant_dir.name, share_dir.name), set())
            for entry in share_dir.iterdir():
                if entry.name not in names and now - entry.lstat().st_mtime > grace:
                    entry.unlink(missing_ok=True)
                    result['deleted'] += 1
            if not names:
                try:
                    share_dir.rmdir()
                except OSError:
                    pass
    for (tenant, share), names in live.items():
        directory = base / tenant / share
        for digest in names:
            if not (directory / digest).is_file():
                result['missing'].append(share)
                break
    return result
