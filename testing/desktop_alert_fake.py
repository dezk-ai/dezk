"""Test double for the run-bound desktop alert content effect.

This fake checks the tool-to-content call shape.
It is not an authorization or delivery boundary.
"""

from workspaces.firecracker import ProviderDenied


class FakeDesktopAlertEffect:
    def __init__(self):
        self.calls = []

    def __call__(self, grant, action, **fields):
        if action != 'desktop.alert' or set(fields) - {'text', 'markdown', 'severity'} or type(grant) is not dict:
            raise ProviderDenied('Invalid desktop alert effect.')
        self.calls.append((grant, fields))
        return {'queued': True} if len(self.calls) == 1 else {'queued': False, 'reason': 'already-requested'}
