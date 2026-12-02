"""ADR 0166 state-root selection guard used by host and maintenance tools."""
import json
import os
from pathlib import Path
import stat
from uuid import UUID

from django.core.exceptions import ImproperlyConfigured

from .database_profile import PrivateDatabaseProfileSource, _pairs


def source_marker(state_root):
    path = Path(state_root) / 'pins/control-plane-database.json'
    if not path.exists() and not path.is_symlink():
        return None
    try:
        info = path.lstat()
        if (path.resolve() != path or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError
        value = json.loads(path.read_text(), object_pairs_hook=_pairs)
        if (type(value) is not dict or set(value) != {'schema', 'backend', 'database_identity', 'database'}
                or type(value['schema']) is not int or value['schema'] != 1 or value['backend'] != 'postgresql'
                or str(UUID(value['database_identity'])) != value['database_identity']):
            raise ValueError
        return value
    except (OSError, ValueError, TypeError, AttributeError):
        raise ImproperlyConfigured('The control-plane source marker is unavailable or invalid.') from None


def selected_profile(state_root, backend, path=None):
    marker = source_marker(state_root) if state_root is not None else None
    if backend != 'pilot-postgresql':
        if path is not None or marker is not None:
            raise ImproperlyConfigured('The state root requires its configured PostgreSQL database.')
        return None
    if path is None or marker is None:
        raise ImproperlyConfigured('Configured PostgreSQL requires a profile and a source marker.')
    profile = PrivateDatabaseProfileSource().read(Path(path))
    if (marker['database_identity'] != str(profile.database_identity)
            or marker['database'] != profile.database):
        raise ImproperlyConfigured('The database profile conflicts with the state-root source marker.')
    return profile


def protect_retired_sqlite(database):
    """docs/editions.md (owner decision ND-TB-1 of 2026-12-01): keep the database file that an install from before the open
    edition retired (part ``retired_store_custody`` of a launch service). An open tree holds no such file, so it does
    nothing; a tree with extensions that gives no such part refuses (``EditionRefused``), and so does its start
    (``workspaces.extensions.check_launch_parts``)."""
    from workspaces.extensions import required_launch_part
    keep = required_launch_part('retired_store_custody')
    return None if keep is None else keep(database)
