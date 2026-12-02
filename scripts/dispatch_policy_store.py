"""The dispatch permission decisions of the chat runtime, in the controller database.

ADR 0198: there is no SQLite dispatch policy file; without the selected
controller database the runtime refuses. This does not change policy evaluation.
"""
from pathlib import Path

from workspaces.firecracker import ProviderDenied

REFUSAL = 'Dispatch policy database required.'


def open_store(path, *, controller=None):
    if controller is None:
        raise ProviderDenied(REFUSAL)
    return controller.policy(Path(path))
