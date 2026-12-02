"""The authority of the `site-login` key service (ADR 0239, ADR 0015 amendment, ADR 0245).

The key service asks before it creates, retires or releases a `site-login` secret.
Create and retire need the exact current secret. A sign-in code check (`sign-in.code`) and each further seed
reason of an extension (``key_protocol.SEED_REASONS``) need an active member and a seed. The key service
returns only a code or a time step for a seed, never the seed.
docs/editions.md R5-W: a resolve for another reason is of an extension (``key_protocol.ITEM_FIELDS``,
``authority_names`` and ``authority_resolve``); the open edition has none, so it refuses such a request.

docs/editions.md (amendment 4a): the open edition's `sign-in-custody` socket uses this authority for the
seeds of the sign-in authenticators, with the sign-in factor check as its ``authorized`` callback. The owner
chose the neutral names (2026-11-25); the stored reason values stay.
The caller always gives the ``authorized`` callback; without one the authority refuses to start.

This is an application guard served on its own socket to the key service uid by
kernel peer credentials; the key service stays the broker boundary for the secrets.
A key class of an extension that this instance also keeps has its own authority in a subclass; the open edition
has none.
"""
from . import key_protocol
from .key_protocol import binding_checked
from .firecracker import ProviderDenied
from .identifiers import canonical_uuid
from .sign_in_seed_contract import CUSTODY_CLASS

OPERATIONS = ('create', 'retire', 'resolve')


def _uuid(value, what):
    return canonical_uuid(value, ProviderDenied, f'Invalid site login custody authority {what}.')


class SiteLoginCustodyAuthority:
    """Answers the key service of the `site-login` class; called only by its uid."""

    def __init__(self, custody_uid, *, authorized):
        if type(custody_uid) is not int or type(custody_uid) is bool or custody_uid < 0:
            raise ProviderDenied('Invalid site login custody authority caller.')
        if not callable(authorized):
            raise ProviderDenied('Invalid site login custody authority callback.')
        self.custody_uid, self.authorized = custody_uid, authorized

    def handle(self, request, uid):
        if uid != self.custody_uid or not isinstance(request, dict):
            raise ProviderDenied('Site login custody authority caller denied.')
        operation, reason = request.get('operation'), request.get('reason')
        secrets = key_protocol.ITEM_FIELDS
        names = ({'reason', 'request'} if reason in key_protocol.SEED_REASONS
                 else secrets is not None and secrets.authority_names(reason) or {'invalid'}
                 ) if operation == 'resolve' else set()
        if operation not in OPERATIONS or set(request) != {'operation', 'binding', 'handle'} | names:
            raise ProviderDenied('Invalid site login custody authority request.')
        binding = binding_checked(request['binding'], CUSTODY_CLASS)
        handle = _uuid(request['handle'], 'handle')
        answer = {'operation': operation, 'tenant': binding['owner']['tenant'],
                  'subject': binding['owner']['subject'], 'handle': handle, 'key_version': binding['key_version']}
        if operation != 'resolve':
            if self.authorized(operation, binding, handle) is not True:
                raise ProviderDenied('Site login secret is not current.')
            return answer
        if reason in key_protocol.SEED_REASONS:
            request_id = _uuid(request['request'], 'request')
            if self.authorized(operation, binding, handle, reason=reason) is not True:
                raise ProviderDenied('Site login code is unavailable.')
            return {**answer, 'reason': reason, 'request': request_id}
        if secrets is None:
            raise ProviderDenied('Invalid site login custody authority request.')
        return secrets.authority_resolve(self, request, binding, handle, answer, reason)
