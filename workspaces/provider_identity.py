"""The provider identity of a provider root: the authenticated ``fleet-state`` file (docs/editions.md).

Each install writes it once, when it creates the provider's first manifest key
(``scripts/current_database_preparation.py``), and open code reads the identity from it.
The file keeps its name and its closed shape ``{'identity', 'incarnation', 'drain'}``, so an upgrade reads the
existing file. A provider root of one host keeps the incarnation and the drain as None; this document does not
cover a root that binds them.
These are application guards, not a security boundary.
"""
import hashlib
import hmac
import json
import os
import stat
from uuid import UUID, uuid4

from .firecracker import ProviderDenied, durable_json


def identifier(value):
    try:
        if type(value) is not str or str(UUID(value)) != value:
            raise ValueError
        return value
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProviderDenied('Invalid provider fleet identity.') from exc


def write(store, state):
    body = json.dumps(state, sort_keys=True, separators=(',', ':')).encode()
    durable_json(store.root / 'fleet-state', {
        'state': state, 'mac': hmac.digest(store.key, body, hashlib.sha256).hex(),
    })


def initialize(store):
    """Only called while creating the provider's first manifest key."""
    path = store.root / 'fleet-state'
    if path.exists() or path.is_symlink() or path.with_suffix('.pending').exists():
        raise ProviderDenied('Provider fleet state already exists.')
    write(store, {'identity': str(uuid4()), 'incarnation': None, 'drain': None})


def read(store):
    path = store.root / 'fleet-state'
    try:
        if os.path.lexists(store.root/'fleet-migration-blocked'):
            raise ValueError
        pending = path.with_suffix('.pending')
        if pending.exists() or pending.is_symlink():
            raise ValueError
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 4096):
                raise ValueError
            record = json.loads(source.read(4097))
        if type(record) is not dict or set(record) != {'state', 'mac'}:
            raise ValueError
        state = record['state']
        if type(state) is not dict or set(state) != {'identity', 'incarnation', 'drain'}:
            raise ValueError
        body = json.dumps(state, sort_keys=True, separators=(',', ':')).encode()
        if (type(record['mac']) is not str or not hmac.compare_digest(
                record['mac'], hmac.digest(store.key, body, hashlib.sha256).hex())):
            raise ValueError
        identifier(state['identity'])
        for name in ('incarnation', 'drain'):
            if state[name] is not None:
                identifier(state[name])
        if state['drain'] is not None and state['incarnation'] is None:
            raise ValueError
        return state
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ProviderDenied('Provider fleet state unavailable; new lifecycle work refused.') from exc
