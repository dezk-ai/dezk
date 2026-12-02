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

MAX_ROWS, MAX_BYTES = 100000, 128*1024*1024
BINDING = {'database','user','host','port','database_identity','store','epoch'}

__all__ = ('BINDING', 'MAX_BYTES', 'MAX_ROWS', 'binding_checked', 'canonical', 'digest', 'identifier', 'read_record')


def digest(value): return hashlib.sha256(canonical(value)).hexdigest()


def identifier(value):
    if type(value) is not str or str(UUID(value)) != value: raise ValueError


def binding_checked(binding):
    if (type(binding) is not dict or set(binding)!=BINDING or binding['host']!='127.0.0.1'
            or type(binding['port']) is not int or not 0<binding['port']<65536
            or type(binding['epoch']) is not int or not 0<binding['epoch']<2**63
            or any(type(binding[k]) is not str or not re.fullmatch('[a-z][a-z0-9_]{0,62}',binding[k]) for k in ('database','user'))):
        raise ValueError
    identifier(binding['database_identity']); identifier(binding['store'])


def read_record(path):
    info=path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_size>16384 or info.st_uid!=os.geteuid()
            or info.st_mode&0o777!=0o600 or info.st_nlink!=1): raise ValueError
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    try:
        if os.fstat(fd)!=info: raise ValueError
        def pairs(items):
            value={}
            for k,v in items:
                if k in value: raise ValueError
                value[k]=v
            return value
        return json.loads(os.read(fd,16385),object_pairs_hook=pairs)
    finally: os.close(fd)
