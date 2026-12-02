"""Synthetic current-policy adapter for bot dispatch qualification only.

This fixture grants no production authority and does not replace published source checks.
"""
import math

from workspaces.firecracker import ProviderDenied


def context(source, now):
    """Return a closed policy context from an independently verified source."""
    if type(now) not in (int, float) or not math.isfinite(now):
        raise ProviderDenied('Synthetic bot dispatch policy time unavailable.')
    expires_at = source['expires_at']
    revisions = {
        'eligibility': source['eligibility_revision'],
        'manifest': source['manifest_revision'] + 1,
        'permission': source['permission_revision'] + 1,
    }
    return {
        'ceiling': ['bot:dispatch'], 'required_capability': 'bot:dispatch',
        'restriction_revision': source['restriction_hwm'] + 1,
        'current_restriction_revision': source['restriction_hwm'] + 1,
        'policy_revisions': revisions, 'current_policy_revisions': revisions,
        'policy_effect': 'allow', 'evaluated_at': now,
        'reevaluate_at': expires_at, 'expires_at': expires_at,
    }
