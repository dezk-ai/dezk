"""Bounded initial demo boot recovery, before any user admission or dispatch."""
from uuid import uuid4

from workspaces.browser_network import GuardianReadinessUnavailable
from workspaces.errors import ProviderDenied


def boot_initial_desktop(store, owner, *, retry_guardian=False):
    state = store.inspect(owner)
    # A reopened workspace (ADR 0043) is stopped at its last generation; the
    # retry proves ownership of the failed boot by command and generation.
    if retry_guardian and state['state'] != 'stopped':
        raise ProviderDenied('Demo startup retry requires a stopped workspace.')
    for attempt in range(2 if retry_guardian else 1):
        command, previous = uuid4(), state['generation']
        try:
            return store.boot(owner, command, previous)
        except GuardianReadinessUnavailable as exc:
            if not retry_guardian:
                raise
            failed = store.inspect(owner)
            if (failed['state'] != 'starting' or failed['generation'] != previous + 1
                    or failed.get('last_command') != str(command)
                    or failed.get('boot_mode', 'desktop') != 'desktop'):
                raise ProviderDenied('Failed demo boot ownership is uncertain.') from exc
            store.stop(owner, failed['generation'])
            state = store.inspect(owner)
            if (state['state'] != 'stopped'
                    or not store.backend.retirement_confirmed(state, failed['generation'])):
                raise ProviderDenied('Failed demo boot retirement remains unconfirmed.') from exc
            if attempt == 1:
                raise
