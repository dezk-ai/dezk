"""Persistent host observation profile selection and pre-drain checks.

This application guard does not drain, restart, initialize, or recover a store.
The install preparation writes the selection; this module checks it.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .firecracker import ProviderDenied
from .upgrade_capture import observation_backup_selection
from .network_observation_database import observation_descriptor_for_service
from .network_observation_selection import canonical, open_observation_store, _pairs, absolute_syntax
from .runtime_postgresql_schema import forget_verified_schemas

REFUSAL = 'Observation launch selection or database preflight unavailable or conflicting.'
FIELDS = {'schema', 'service', 'profile_path', 'selection_sha256', 'operator'}


def _root(state_root):
    root = Path(state_root)
    if not root.is_absolute() or root.resolve() != root:
        raise ValueError
    return root


def launch_path(state_root):
    return _root(state_root) / 'hostname-egress/network-observation-launch.json'


def _read(path):
    info = path.lstat()
    if (path.resolve(strict=True) != path or not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 16384):
        raise ValueError
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        if os.fstat(descriptor) != info:
            raise ValueError
        value = json.loads(os.read(descriptor, 16385), object_pairs_hook=_pairs)
    finally:
        os.close(descriptor)
    archived_launch(value)
    if Path(value['profile_path']).resolve(strict=True) != Path(value['profile_path']):
        raise ValueError
    return value


def archived_launch(value):
    if (type(value) is not dict or set(value) != FIELDS or type(value['schema']) is not int or value['schema'] != 1
            or value['service'] != 'network-observation' or type(value['profile_path']) is not str
            or type(value['selection_sha256']) is not str or not re.fullmatch('[0-9a-f]{64}', value['selection_sha256'])
            or type(value['operator']) is not str or not re.fullmatch('operator:[A-Za-z0-9_.@-]{1,96}', value['operator'])):
        raise ValueError
    absolute_syntax(value['profile_path'])
    return value


def _probe(root, profile_path):
    # A launch preflight checks the catalog again, as a new service process does.
    forget_verified_schemas()
    descriptor = observation_descriptor_for_service(profile_path)
    try:
        store = open_observation_store(root / 'hostname-egress/network-observations.sqlite3', descriptor)
        store.close()
    finally:
        os.close(descriptor)


def check_observation_launch(state_root, explicit_profile=None):
    """Read protected host selection and exercise the runtime identity and grants."""
    try:
        root = _root(state_root)
        path = launch_path(root)
        receipt = observation_backup_selection(root)
        if receipt is None:
            if os.path.lexists(path) or explicit_profile is not None:
                raise ValueError
            return None
        value = _read(path)
        if value['selection_sha256'] != hashlib.sha256(canonical(receipt)).hexdigest():
            raise ValueError
        profile = Path(value['profile_path'])
        if explicit_profile is not None and str(explicit_profile) != str(profile):
            raise ValueError
        _probe(root, profile)
        if _read(path) != value or observation_backup_selection(root) != receipt:
            raise ValueError
        return profile
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError, ProviderDenied):
        raise ProviderDenied(REFUSAL) from None
