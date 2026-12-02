"""Untrusted presentation hints; no schema, owner, or authority can be supplied."""
import re

from .firecracker import ProviderDenied
from .identifiers import strict_loads

MAX_HINTS = 16
MAX_SIDECAR_BYTES = 4096
MAX_HINT_ISSUES = 128
SIDECAR = 'tool-preload.json'


def checked_names(value):
    if (type(value) is not list or len(value) > MAX_HINTS
            or any(type(name) is not str or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', name)
                   for name in value)):
        raise ProviderDenied('Invalid tool preload hints.')
    return list(dict.fromkeys(value))


def sidecar_hints(text):
    """An invalid optional sidecar never disables the skill's ordinary use."""
    if text is None:
        return [], 0
    try:
        if type(text) is not str or len(text.encode('utf-8')) > MAX_SIDECAR_BYTES:
            raise ValueError
        value = strict_loads(text, allow_nan=True)
        if (type(value) is not dict or set(value) != {'schema', 'tools'}
                or type(value['schema']) is not int or value['schema'] != 1):
            raise ValueError
        return checked_names(value['tools']), 0
    except (ValueError, TypeError, UnicodeError, RecursionError, ProviderDenied):
        return [], 1


def merge_hints(sources):
    """Preserve source priority; report bounded overflow without echoing names."""
    names, issues = [], 0
    for offered, errors in sources:
        offered = checked_names(offered)
        if type(errors) is not int or not 0 <= errors <= MAX_HINT_ISSUES:
            raise ProviderDenied('Invalid tool preload issues.')
        issues = min(MAX_HINT_ISSUES, issues + errors)
        overflow = False
        for name in offered:
            if name in names:
                continue
            if len(names) == MAX_HINTS:
                overflow = True
            else:
                names.append(name)
        if overflow:
            issues = min(MAX_HINT_ISSUES, issues + 1)
    return names, issues
