"""Persistent configured database selection; no transfer, drain, or recovery."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError

from .database_profile import _pairs, descriptor_for_service, require_migrated, verify_identity
from .install_database import selected_profile, source_marker
from workspaces.host_metadata import read_private
from workspaces.firecracker import ProviderDenied
from workspaces.network_observation_selection import canonical, publish_record
from control_plane import dezk_env

REFUSAL = 'Control-plane launch selection or database preflight unavailable or conflicting.'
FIELDS = {'schema', 'service', 'profile_path', 'selection_sha256', 'operator'}


def launch_path(state_root):
    root = Path(state_root)
    if not root.is_absolute() or root.resolve() != root:
        raise ValueError
    return root / 'pins/control-plane-launch.json'


def require_no_database_maintenance(state_root):
    """docs/editions.md (owner decision ND-TB-1 of 2026-12-01): a start refuses while a launch service holds the database of
    ``state_root`` under maintenance (its part ``database_maintenance``). An open tree has no such service, so it
    refuses a state root that holds a marker of one (``workspaces.extensions.check_launch_markers``,
    :class:`NotOffered`). A tree with extensions that gives no such part refuses (``EditionRefused``), and so does its
    start (``workspaces.extensions.check_launch_parts``)."""
    from workspaces.extensions import check_launch_markers, required_launch_part
    check = required_launch_part('database_maintenance')
    if check is None:
        return check_launch_markers(launch_path(state_root).parents[1])
    return check(state_root)


def _read(path):
    value = json.loads(read_private(path, 0, 16384), object_pairs_hook=_pairs)
    if (type(value) is not dict or set(value) != FIELDS
            or type(value['schema']) is not int or value['schema'] != 1 or value['service'] != 'control-plane'
            or type(value['profile_path']) is not str or type(value['selection_sha256']) is not str
            or not re.fullmatch('[0-9a-f]{64}', value['selection_sha256'])
            or type(value['operator']) is not str or not re.fullmatch('operator:[A-Za-z0-9_.@-]{1,96}', value['operator'])):
        raise ValueError
    profile = Path(value['profile_path'])
    if not profile.is_absolute() or profile.resolve(strict=True) != profile:
        raise ValueError
    return value


def _probe(profile):
    # Only the independent preflight process probes. Runtime startup configures
    # Django later and repeats its existing identity, schema, and grant checks.
    import django
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'control_plane.settings')
    django.setup()
    from django.db import connections
    from django.db.utils import ConnectionHandler
    handler = ConnectionHandler({'default': profile.django(client='launcher')})
    # MigrationRecorder routes ORM reads through Django's registry by alias.
    # A separate handler named default still reads the caller's default DB.
    alias = 'control_plane_launch_probe_' + uuid4().hex
    connections.databases[alias] = handler['default'].settings_dict
    connection = None
    try:
        connection = connections[alias]
        connection.ensure_connection()
        verify_identity(connection, profile.database_identity)
        require_migrated(connection)
    finally:
        if connection is not None:
            connection.close()
            del connections[alias]
        del connections.databases[alias]


def check_control_plane_launch(state_root, explicit_profile=None, *, probe=False):
    try:
        if type(probe) is not bool or os.geteuid() != 0:
            raise ValueError
        path = launch_path(state_root)
        marker = source_marker(state_root)
        if marker is None:
            if os.path.lexists(path) or explicit_profile is not None:
                raise ValueError
            return None
        value = _read(path)
        if value['selection_sha256'] != hashlib.sha256(canonical(marker)).hexdigest():
            raise ValueError
        profile_path = Path(value['profile_path'])
        if explicit_profile is not None and str(explicit_profile) != str(profile_path):
            raise ValueError
        profile = selected_profile(state_root, 'pilot-postgresql', profile_path)
        if probe:
            _probe(profile)
        if _read(path) != value or source_marker(state_root) != marker:
            raise ValueError
        return profile_path
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError,
            ProviderDenied, ImproperlyConfigured, DatabaseError):
        raise ProviderDenied(REFUSAL) from None


def select_control_plane_launch(state_root, profile_path, *, operator):
    """The root operator holds the state-root lock after verified selection."""
    try:
        if os.geteuid() != 0 or type(operator) is not str or not re.fullmatch('operator:[A-Za-z0-9_.@-]{1,96}', operator):
            raise ValueError
        path = launch_path(state_root)
        marker = source_marker(state_root)
        if marker is None:
            raise ValueError
        profile_path = Path(profile_path)
        profile = selected_profile(state_root, 'pilot-postgresql', profile_path)
        value = {'schema': 1, 'service': 'control-plane', 'profile_path': str(profile_path),
                 'selection_sha256': hashlib.sha256(canonical(marker)).hexdigest(), 'operator': operator}
        if os.path.lexists(path):
            if _read(path) != value:
                raise ValueError
            check_control_plane_launch(state_root, profile_path, probe=True)
            return path
        if not profile_path.is_absolute() or profile_path.resolve(strict=True) != profile_path:
            raise ValueError
        _probe(profile)
        if source_marker(state_root) != marker:
            raise ValueError
        publish_record(path, value)
        return path
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError,
            ProviderDenied, ImproperlyConfigured, DatabaseError):
        raise ProviderDenied(REFUSAL) from None


def configure_operator_database(state_root, *, groups=(), environment=None):
    """Give a one-shot operator tool the state root's selected PostgreSQL profile.

    Root opens one read-only profile descriptor and names it for Django.
    Then the process drops to the owner of the state root's source directory.
    A state root without a PostgreSQL selection refuses.
    """
    environment = os.environ if environment is None else environment
    try:
        profile_path = check_control_plane_launch(state_root)
        source = (Path(state_root) / 'source').lstat()
        if (profile_path is None or not stat.S_ISDIR(source.st_mode) or source.st_uid == 0 or source.st_gid == 0
                or any(type(group) is not int or group <= 0 for group in groups)):
            raise ValueError
        descriptor, selected = descriptor_for_service(profile_path)
        os.set_inheritable(descriptor, False)
        environment.update(selected)
        dezk_env.put(environment, 'DEZK_DB_CLIENT', 'operator')
        os.setgroups(list(groups))
        os.setgid(source.st_gid)
        os.setuid(source.st_uid)
        return descriptor
    except (OSError, ValueError, TypeError, ProviderDenied, ImproperlyConfigured):
        raise ProviderDenied(REFUSAL) from None
