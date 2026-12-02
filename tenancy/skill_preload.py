"""Tool-preload form helpers for curated skill bundles (ADR 0119)."""
import json
import re

from django.core.exceptions import ValidationError

from workspaces.firecracker import ProviderDenied


def preload_sidecar(text):
    """The ADR 0119 tool-preload sidecar from an administrator's comma- or
    line-separated tool names, or None when the field is empty. Hints rank
    presentation only; they never add a tool or grant authority."""
    from workspaces.tool_preload import checked_names
    if not isinstance(text, str):
        raise ValidationError('Tools to preload must be text.')
    names = [part.strip() for part in re.split(r'[,\n]', text) if part.strip()]
    if not names:
        return None
    try:
        names = checked_names(names)
    except ProviderDenied:
        raise ValidationError('Tools to preload: up to 16 exact tool names such as connector.docs.search.') from None
    return json.dumps({'schema': 1, 'tools': names}, separators=(',', ':'))
