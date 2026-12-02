"""Closed shape of the per-subject automated-review modes a node document carries (ADR 0083).

Runtime processes import this without Django; the control plane resolves the modes.
"""

REVIEW_MODES = ('off', 'advisory', 'required')
# The action classes whose review a company or group can set.
REVIEW_CLASSES = ('shell', 'connector')


def review_modes_checked(value):
    """Return an exact copy of a complete mode map, or raise ProviderDenied."""
    from .firecracker import ProviderDenied
    if (type(value) is not dict or set(value) != set(REVIEW_CLASSES)
            or any(type(mode) is not str or mode not in REVIEW_MODES for mode in value.values())):
        raise ProviderDenied('Invalid node review settings.')
    return {action_class: value[action_class] for action_class in sorted(value)}
