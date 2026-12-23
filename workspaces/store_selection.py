"""Shared record serialization, path syntax, and marker persistence helpers for store selection."""
import json
import os
from pathlib import Path
import re
from uuid import UUID


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def absolute_syntax(value):
    if (type(value) is not str or not Path(value).is_absolute() or str(Path(value)) != value
            or '..' in Path(value).parts):
        raise ValueError
    return Path(value)


def validate_uuid(value):
    if type(value) is not str or str(UUID(value)) != value:
        raise ValueError


def actor(value):
    if type(value) is not str or not re.fullmatch(r'operator:[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}', value):
        raise ValueError


def sha(value):
    if type(value) is not str or not re.fullmatch('[0-9a-f]{64}', value):
        raise ValueError


def file_identity(info):
    return (
        info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
        info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    )


def sync_directory(directory):
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def publish_record(path, value):
    """Publish once. An uncertain fsync never removes the published marker."""
    temporary = path.with_name(path.name + '.new')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            output.write(canonical(value))
            output.flush()
            os.fsync(output.fileno())
        os.link(temporary, path, follow_symlinks=False)
        temporary.unlink()
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def replace_record(path, value):
    """Atomically replace one root-private marker; an uncertain sync never restores the old one."""
    temporary = path.with_name(path.name + '.new')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            output.write(canonical(value))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)
