"""Shared helpers for operator attempt records and PostgreSQL service bindings.

Each function is an application guard in trusted host code, not a boundary.
This module opens no database and does not decide which fields a record holds.
These helpers came from the removed SQLite alert copy module.
"""
import hashlib
import json
import os
import re
import stat
from uuid import UUID

from .identifiers import canonical_json as canonical

MAX_ROWS, MAX_BYTES = 100000, 128 * 1024 * 1024
BINDING = {'database', 'user', 'host', 'port', 'database_identity', 'store', 'epoch'}

__all__ = (
    'BINDING', 'MAX_BYTES', 'MAX_ROWS', 'actor', 'binding_checked',
    'canonical', 'digest', 'identifier', 'is_fresh_creation',
    'read_record', 'register_fresh_creation_type', 'sha',
)

_FRESH_CREATION_TYPE = None


def register_fresh_creation_type(cls):
    """Register the single non-serializable fresh-creation authority class once."""
    global _FRESH_CREATION_TYPE
    if not isinstance(cls, type) or (_FRESH_CREATION_TYPE is not None and _FRESH_CREATION_TYPE is not cls):
        raise ValueError('Fresh database creation type is already registered.')
    _FRESH_CREATION_TYPE = cls


def is_fresh_creation(value):
    """True only when ``value`` is an exact instance of the registered fresh-creation class."""
    return _FRESH_CREATION_TYPE is not None and type(value) is _FRESH_CREATION_TYPE


def actor(value):
    if type(value) is not str or not re.fullmatch(r'operator:[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}', value):
        raise ValueError('Invalid operator actor identifier.')


def sha(value):
    if type(value) is not str or not re.fullmatch('[0-9a-f]{64}', value):
        raise ValueError('Invalid SHA-256 hex digest.')


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def identifier(value):
    if type(value) is not str or str(UUID(value)) != value:
        raise ValueError('Non-canonical UUID identifier.')


def binding_checked(binding):
    if (type(binding) is not dict
            or set(binding) != BINDING
            or binding['host'] != '127.0.0.1'
            or type(binding['port']) is not int or not 0 < binding['port'] < 65536
            or type(binding['epoch']) is not int or not 0 < binding['epoch'] < 2**63
            or any(type(binding[k]) is not str or not re.fullmatch('[a-z][a-z0-9_]{0,62}', binding[k])
                   for k in ('database', 'user'))):
        raise ValueError('Invalid PostgreSQL service binding.')
    identifier(binding['database_identity'])
    identifier(binding['store'])


def read_record(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode)
            or info.st_size > 16384
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o777 != 0o600
            or info.st_nlink != 1):
        raise ValueError('Invalid private operator record file.')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        if os.fstat(fd) != info:
            raise ValueError('Operator record changed while opening.')

        def pairs(items):
            value = {}
            for k, v in items:
                if k in value:
                    raise ValueError('Duplicate JSON key in operator record.')
                value[k] = v
            return value

        return json.loads(os.read(fd, 16385), object_pairs_hook=pairs)
    finally:
        os.close(fd)
