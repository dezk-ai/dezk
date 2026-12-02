"""Closed trusted chat-to-desktop handoff seam for ADR 0110.

The chat adapter derives every field from authenticated source and durable
admission state. The session digest names the requesting login, which can
differ from the login holding the desktop. The gateway checks current authority
for that requesting login and the exact target slot before fencing it.
This application guard grants no authority to a client-supplied run or slot.
"""

from copy import deepcopy

from .conversations import identifier
from .admission_owner import owner_checked
from .firecracker import ProviderDenied


FIELDS = frozenset({'owner', 'session_digest', 'turn', 'generation', 'slot'})


def ticket_request_checked(body):
    """Only an explicit takeover flag permits retirement of another login."""
    if type(body) is not dict or body and (set(body) != {'takeover'} or body['takeover'] is not True):
        raise ProviderDenied('Invalid desktop ticket request.')
    return bool(body)


def handoff_claim_checked(claim):
    if type(claim) is not dict or set(claim) != FIELDS:
        raise ProviderDenied('Invalid desktop handoff claim.')
    owner_checked(claim['owner'])
    for field in ('turn', 'slot'):
        identifier(claim[field])
    digest = claim['session_digest']
    if (type(digest) is not str or len(digest) != 64
            or any(character not in '0123456789abcdef' for character in digest)
            or type(claim['generation']) is not int or claim['generation'] < 1):
        raise ProviderDenied('Invalid desktop handoff claim.')
    return deepcopy(claim)


BROWSER_FENCE_REQUEST = {'action': 'shutdown-for-fence'}
