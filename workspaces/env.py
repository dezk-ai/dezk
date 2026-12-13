"""Read the DEZK_* settings names; the former AGENT_PLATFORM_* names are no longer read.

A process reads each setting as ``DEZK_X`` only.
When only the former name ``AGENT_PLATFORM_X`` is set, a read ignores it, and the first such read in a process logs
one line that names the new name.
``check`` logs that line for each former name that is set alone; ``migrate`` is kept for the callers that ran it at
start, and it moves nothing now.
A writer uses ``put``: it sets the new name and removes the former name, and ``pop`` removes both names, so a child
process never gets a former name from this module.
``prefixes`` gives both forms of a name prefix, for a filter that removes settings from a child environment: a former
name is removed as well, because it can hold a credential.
``is_name`` matches a key under either name, for a filter or a guard: a former name is still caught.

This module reads only the environment mapping that it is given, or ``os.environ``.
It reads no file and imports no project module, so a stand-alone script and a service can both use it.
It is an application guard for the settings names, not a security boundary.
It does not cover stored values: database names, CI variables, migrations and audit records keep their names.
``scripts/dezk_env.sh`` gives the same rules to shell scripts.
"""
import logging
import os
import re
import threading

PREFIX = 'DEZK_'
LEGACY_PREFIX = 'AGENT_PLATFORM_'
_NAME = re.compile(r'DEZK_[A-Z0-9_]+')
_LOG = logging.getLogger('dezk.settings')
_WARNED = set()
_LOCK = threading.Lock()
_MISSING = object()


def legacy_name(name):
    """The former name of one DEZK_* name: ``DEZK_X`` gives ``AGENT_PLATFORM_X``."""
    if type(name) is not str or not _NAME.fullmatch(name):
        raise ValueError(f'{name!r} is not a DEZK_* setting name.')
    return LEGACY_PREFIX + name[len(PREFIX):]


def _ignored(old, new):
    with _LOCK:
        if old in _WARNED:
            return
        _WARNED.add(old)
    _LOG.warning('Setting %s is no longer read; use %s.', old, new)


def _lookup(name, environ):
    """The value of a setting, or ``_MISSING``. A former name that is set alone is ignored and logged once."""
    old = legacy_name(name)
    environ = os.environ if environ is None else environ
    value = environ.get(name, _MISSING)
    if value is _MISSING and old in environ:
        _ignored(old, name)
    return value


def get(name, default=None, environ=None):
    """Like ``os.environ.get(name, default)``."""
    value = _lookup(name, environ)
    return default if value is _MISSING else value


def require(name, environ=None):
    """Like ``os.environ[name]``: a missing setting raises ``KeyError(name)``."""
    value = _lookup(name, environ)
    if value is _MISSING:
        raise KeyError(name)
    return value


def contains(name, environ=None):
    """Like ``name in os.environ``."""
    return _lookup(name, environ) is not _MISSING


def put(environ, name, value):
    """Set ``name`` in a mapping and remove its former name, so the mapping holds one value."""
    environ[name] = value
    environ.pop(legacy_name(name), None)


def pop(name, default=None, environ=None):
    """Remove both names of a setting; return the value that a read would give, or ``default``."""
    environ = os.environ if environ is None else environ
    value = _lookup(name, environ)
    environ.pop(name, None)
    environ.pop(legacy_name(name), None)
    return default if value is _MISSING else value


def setdefault(name, value, environ=None):
    """Like ``os.environ.setdefault``: keep the value of ``name``, or set it."""
    environ = os.environ if environ is None else environ
    current = _lookup(name, environ)
    if current is _MISSING:
        environ[name] = value
        return value
    return current


def is_name(key, name):
    """Whether a key is ``name`` or its former name, for a filter or a guard that must also catch a former name,
    such as a credential in a child environment."""
    return key == name or key == legacy_name(name)


def prefixes(*names):
    """The new and the former form of each text that starts with DEZK_, for a ``str.startswith`` filter that
    removes settings: a former name is removed too."""
    result = []
    for name in names:
        if type(name) is not str or not name.startswith(PREFIX):
            raise ValueError(f'{name!r} does not start with {PREFIX}.')
        result += [name, LEGACY_PREFIX + name[len(PREFIX):]]
    return tuple(result)


def check(environ=None):
    """Log each former name that is set without its new name (run once at start); returns those former names."""
    environ = os.environ if environ is None else environ
    ignored = []
    for key in sorted(environ):
        if key.startswith(LEGACY_PREFIX) and _NAME.fullmatch(PREFIX + key[len(LEGACY_PREFIX):]):
            name = PREFIX + key[len(LEGACY_PREFIX):]
            if name not in environ:
                _ignored(key, name)
                ignored.append(key)
    return ignored


def migrate(environ=None):
    """Kept for the entry points that call it at start: it runs ``check`` and moves nothing; returns ``[]``."""
    check(environ)
    return []


_BASE_CONTROL_PLANE_ENVIRONMENT = frozenset({
    'DEZK_DB_PROFILE', 'DEZK_DB_PROFILE_FD',
    'DEZK_DB_ENGINE', 'DEZK_DB_PATH', 'DEZK_DB_NAME',
    'DEZK_DB_USER', 'DEZK_DB_PASSWORD', 'DEZK_DB_HOST',
    'DEZK_DB_PORT', 'DEZK_DB_CLIENT', 'DEZK_DISPOSABLE_DATABASE',
    'DJANGO_SECRET_KEY', 'DJANGO_SETTINGS_MODULE',
})
# A provider child also loses the former names of these settings before it drops to the connector UID.
CONTROL_PLANE_ENVIRONMENT = _BASE_CONTROL_PLANE_ENVIRONMENT | frozenset(
    legacy_name(name) for name in _BASE_CONTROL_PLANE_ENVIRONMENT if name.startswith(PREFIX)
)


def strip_control_plane_environment(environment):
    """Remove control-plane database and Django settings before dropping to a data-plane UID."""
    for key in CONTROL_PLANE_ENVIRONMENT:
        environment.pop(key, None)


# The install's app origin, `https://<host>` with no port or path, or unset (control_plane.content_security and
# workspaces.app_edge both read it).
APP_ORIGIN_SETTING = 'DEZK_APP_ORIGIN'
APP_ORIGIN = re.compile(r'https://((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})/?\Z')
