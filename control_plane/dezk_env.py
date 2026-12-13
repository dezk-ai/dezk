"""Compatibility re-export of ``workspaces.env``.

The DEZK_* environment reader lives in ``workspaces.env`` (zero internal
dependencies) so lower-level packages do not depend upward on ``control_plane``.
"""
from workspaces.env import (
    LEGACY_PREFIX,
    PREFIX,
    _WARNED,
    check,
    contains,
    get,
    is_name,
    legacy_name,
    migrate,
    pop,
    prefixes,
    put,
    require,
    setdefault,
)

__all__ = (
    'LEGACY_PREFIX',
    'PREFIX',
    '_WARNED',
    'check',
    'contains',
    'get',
    'is_name',
    'legacy_name',
    'migrate',
    'pop',
    'prefixes',
    'put',
    'require',
    'setdefault',
)
