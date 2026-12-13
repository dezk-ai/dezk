"""Domain helper and mixin modules for ``workspaces.browser_console``."""

import sys


def _bc():
    """Return ``workspaces.browser_console`` so monkeypatches on it take effect."""
    mod = sys.modules.get("workspaces.browser_console")
    if mod is None:
        from .. import browser_console as mod
    return mod
