"""Subject-bound conversation-key adapter under ADR 0021.

The service binds this adapter from a trusted owner record, never client input.
It does not publish authority, create keys on read, cache plaintext keys, or
select a replacement key when the key source is unavailable.
"""

from copy import deepcopy

from .key_protocol import binding_checked
from .firecracker import ProviderDenied


class ConversationKeys:
    def __init__(self, custody, envelope):
        if not isinstance(envelope, dict) or set(envelope) != {'handle', 'binding'}:
            raise ProviderDenied('Invalid conversation key record.')
        self.envelope = deepcopy(envelope)
        self.binding = binding_checked(self.envelope['binding'], 'conversation-key')
        self.custody = custody

    def __call__(self, tenant, subject, *, access=None):
        if self.binding['owner'] != {'tenant': tenant, 'subject': subject}:
            raise ProviderDenied('Conversation key owner denied.')
        key = self.custody.resolve(self.envelope, self.binding, **({'access': access} if access is not None else {}))
        if not isinstance(key, bytes) or len(key) != 32:
            raise ProviderDenied('Invalid conversation key.')
        return key
