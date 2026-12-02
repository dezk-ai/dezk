"""Closed trusted-parent selection for the existing leaf launch paths."""
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class CurrentLeafDatabaseInput:
    """Required-current selection mode; never an authorization or exclusion proof. A leaf that a start does not name
    is not required (the open start names only its own leaf). The input of a launch service can name
    further leaves in a subclass."""
    owner: str
    browser: bool = False


def required_leaf(args, state, name):
    """Read a finite trusted mode; a flag cannot supply service authorization. A leaf that the input does not name
    is not required."""
    import os
    from pathlib import Path
    from .firecracker import ProviderDenied
    value = getattr(args, 'current_leaf_databases', None)
    if value is None:
        return False
    root = Path(state)
    named = (tuple(field.name for field in fields(value) if field.name != 'owner')
             if isinstance(value, CurrentLeafDatabaseInput) else ())
    if (os.geteuid() != 0 or not isinstance(value, CurrentLeafDatabaseInput)
            or not root.is_absolute() or root.resolve() != root or value.owner != str(root)
            or any(type(getattr(value, field)) is not bool for field in named)
            or type(name) is not str):
        raise ProviderDenied('Exact trusted current leaf selection required.')
    return getattr(value, name) if name in named else False
