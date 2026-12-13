"""Domain mixin modules for ``workspaces.conversations.ConversationStore``."""

import sys


def _conv():
    """Return ``workspaces.conversations`` so monkeypatches on it take effect."""
    mod = sys.modules.get('workspaces.conversations')
    if mod is None:
        from .. import conversations as mod
    return mod
