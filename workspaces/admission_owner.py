"""Exact admission owner binding: an application guard, not authorization."""

import json

from .conversations import identifier
from .firecracker import ProviderDenied


def owner_checked(owner):
    if not isinstance(owner, dict) or set(owner) != {'tenant', 'subject', 'workspace'}:
        raise ProviderDenied('Invalid admission owner.')
    for value in owner.values():
        identifier(value)
    return json.dumps(owner, sort_keys=True, separators=(',', ':'))
