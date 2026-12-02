"""Read the DEZK_* settings names, with the former AGENT_PLATFORM_* names as a fallback.

A process reads each setting as ``DEZK_X`` first and as ``AGENT_PLATFORM_X`` second.
The first read of a former name in a process logs one deprecation line for that name.
When both names are set and their values differ, a read refuses with ``SettingsConflict`` (fail closed).
``check`` does the same refusal for every pair at start.
``migrate`` moves the former names of a mapping to the new names; a process entry point calls it once at start,
so a read of ``os.environ`` through a name that is not a literal, such as a name in a tuple, also sees the new name.
A writer uses ``put``: it sets the new name and removes the former name, so a child process never
gets two different values.
``is_name`` matches a key of a settings file, such as install.env, under either name, and ``prefixes`` gives both
forms of a name prefix for ``str.startswith``.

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


class SettingsConflict(RuntimeError):
    """A setting is set under its new name and its former name with different values."""


def legacy_name(name):
    """The former name of one DEZK_* name: ``DEZK_X`` gives ``AGENT_PLATFORM_X``."""
    if type(name) is not str or not _NAME.fullmatch(name):
        raise ValueError(f'{name!r} is not a DEZK_* setting name.')
    return LEGACY_PREFIX + name[len(PREFIX):]


def _deprecated(old, new):
    with _LOCK:
        if old in _WARNED:
            return
        _WARNED.add(old)
    _LOG.warning('Setting %s is deprecated; use %s.', old, new)


def _lookup(name, environ):
    """The value of a setting and the name that gave it, or ``_MISSING``; refuses a conflict."""
    old = legacy_name(name)
    environ = os.environ if environ is None else environ
    value = environ.get(name, _MISSING)
    former = environ.get(old, _MISSING)
    if former is _MISSING:
        return value
    if value is _MISSING:
        _deprecated(old, name)
        return former
    if value != former:
        raise SettingsConflict(f'{name} and {old} are both set with different values; remove {old}.')
    return value


def get(name, default=None, environ=None):
    """Like ``os.environ.get(name, default)``, with the former name as a fallback."""
    value = _lookup(name, environ)
    return default if value is _MISSING else value


def require(name, environ=None):
    """Like ``os.environ[name]``: a missing setting raises ``KeyError(name)``."""
    value = _lookup(name, environ)
    if value is _MISSING:
        raise KeyError(name)
    return value


def contains(name, environ=None):
    """Like ``name in os.environ``, with the former name as a fallback."""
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
    """Like ``os.environ.setdefault``: keep a value under either name, or set ``name``."""
    environ = os.environ if environ is None else environ
    current = _lookup(name, environ)
    if current is _MISSING:
        environ[name] = value
        return value
    return current


def is_name(key, name):
    """Whether a key, such as a line key of a settings file, is ``name`` or its former name."""
    return key == name or key == legacy_name(name)


def prefixes(*names):
    """The new and the former form of each text that starts with DEZK_, for ``str.startswith``."""
    result = []
    for name in names:
        if type(name) is not str or not name.startswith(PREFIX):
            raise ValueError(f'{name!r} does not start with {PREFIX}.')
        result += [name, LEGACY_PREFIX + name[len(PREFIX):]]
    return tuple(result)


def check(environ=None):
    """Refuse when any setting has two different values under its two names (run once at start)."""
    environ = os.environ if environ is None else environ
    for key in sorted(environ):
        if key.startswith(LEGACY_PREFIX) and _NAME.fullmatch(PREFIX + key[len(LEGACY_PREFIX):]):
            _lookup(PREFIX + key[len(LEGACY_PREFIX):], environ)


def migrate(environ=None):
    """Move each former name in a mapping to its new name, in place; refuse a conflict first.

    A launcher calls this before it copies its environment to a child process.
    Returns the new names that a former name gave.
    """
    environ = os.environ if environ is None else environ
    check(environ)
    moved = []
    for key in sorted(environ):
        if key.startswith(LEGACY_PREFIX) and _NAME.fullmatch(PREFIX + key[len(LEGACY_PREFIX):]):
            name = PREFIX + key[len(LEGACY_PREFIX):]
            put(environ, name, _lookup(name, environ))
            moved.append(name)
    return moved
