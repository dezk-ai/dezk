"""The observation selection of a stopped state root, for an upgrade or a release inventory (ADR 0198).

The open launch reads :func:`observation_backup_selection`. A pending recovery or fresh selection refuses, and so
does a partial or malformed selection. This module does not make, verify or restore a capture.
This is an application guard, not a security boundary.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import stat

from .firecracker import ProviderDenied
from .network_observation_fence import marker_path, private, recovery_pending_path
from .network_observation_selection import check_blocker, read_receipt

REFUSAL = 'Observation backup selection unavailable or conflicting.'


@contextmanager
def _refusal():
    try:
        yield
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError, ProviderDenied):
        raise ValueError(REFUSAL) from None


def observation_backup_selection(state_root):
    """No database access. A partial or malformed selection always refuses."""
    with _refusal():
        source = Path(state_root) / 'hostname-egress/network-observations.sqlite3'
        marker = marker_path(source)
        from .network_observation_fence import fresh_pending_path
        if os.path.lexists(recovery_pending_path(source)) or os.path.lexists(fresh_pending_path(source)):
            raise ValueError
        if not os.path.lexists(marker):
            if os.path.lexists(source) and not stat.S_ISREG(source.lstat().st_mode):
                raise ValueError
            return None
        receipt = read_receipt(marker, source)
        check_blocker(source, receipt)
        return receipt
