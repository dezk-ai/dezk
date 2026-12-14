"""Domain mixin modules and helpers for ``workspaces.bot_effects.BotEffectsService``."""

import sys


def _be():
    """Return ``workspaces.bot_effects`` so monkeypatches on it take effect."""
    mod = sys.modules.get('workspaces.bot_effects')
    if mod is None:
        from .. import bot_effects as mod
    return mod
