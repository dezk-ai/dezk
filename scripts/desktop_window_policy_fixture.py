"""Qualification-only desktop window policy source.

This module is not a production policy service or an isolation boundary.
"""
from pathlib import Path
import time

from workspaces.desktop_window_policy import DesktopWindowPolicyBroker
from workspaces.errors import ProviderDenied


def fixture_policy_store(*args, **kwargs):
    """Import the process-local fixture store lazily so installed release bundles without ``testing/`` start."""
    from testing.policy_fixture_records import fixture_policy_store as _store
    return _store(*args, **kwargs)


def qualification_desktop_window_policy(path, registry, *, capacity=4096, controller=None):
    """Return a per-call broker factory for gateway worker threads.

    The controller database holds the decisions.
    Without a controller, a qualification harness keeps them in this process only.
    """
    path = Path(path)
    records = None
    if controller is not None:
        initial = controller.policy(path)
        initial.close()
    else:
        from testing.policy_fixture_records import FixturePolicyRecords
        records = FixturePolicyRecords(capacity)

    def factory():
        store = (controller.policy(path) if controller is not None
                 else fixture_policy_store(capacity=capacity, records=records.reopen()))

        def context(binding, claim, metadata):
            current = (registry.checked(binding) if hasattr(registry, 'checked')
                       else registry.sessions.get(binding['session_digest']))
            if current is None:
                raise ProviderDenied('Desktop session policy is unavailable.')
            now = time.time()
            return {
                'ceiling': ['desktop:window'],
                'required_capability': 'desktop:window',
                'restriction_revision': max(binding['policy_revisions'].values()),
                'current_restriction_revision': max(current['policy_revisions'].values()),
                'current_policy_revisions': current['policy_revisions'],
                'policy_effect': 'allow',
                'evaluated_at': now,
                'expires_at': min(binding['deadline'], now + 60),
                'reevaluate_at': min(binding['deadline'], now + 30),
            }

        return DesktopWindowPolicyBroker(store, context, wall=time.time)

    return factory
