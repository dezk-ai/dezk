"""Domain helper and mixin modules for ``workspaces.conversation_service``."""

import sys


def _cs():
    """Return ``workspaces.conversation_service`` so monkeypatches on it take effect."""
    mod = sys.modules.get('workspaces.conversation_service')
    if mod is None:
        from .. import conversation_service as mod
    return mod
