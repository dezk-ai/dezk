"""Domain mixin modules and helpers for ``workspaces.model_broker.ModelBroker``."""

import sys


def _mb():
    """Return ``workspaces.model_broker`` so monkeypatches on it take effect."""
    mod = sys.modules.get('workspaces.model_broker')
    if mod is None:
        from .. import model_broker as mod
    return mod
