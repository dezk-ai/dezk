"""Further headers on a request to a model, speech or search provider, which only an extension gives.

An extension answers the ``provider.headers`` event for the member that a request is for, or sets
``request_headers`` for a turn (``workspaces.worker_assembly.ROUND_SETTINGS``). The host adds them to the request, so
the guest and the model never see or set them. The open edition gives none, and its requests do not change.
This is an application guard, not a security boundary."""
import re

from .errors import ProviderDenied

HEADERS_MAX = 4
# Only a header of its own: a hook can never replace the key, the host name or the content type of a request.
NAME = re.compile(r'X-[A-Za-z0-9](?:[A-Za-z0-9-]{0,46}[A-Za-z0-9])?')
RESERVED = frozenset({'x-api-key', 'x-forwarded-for', 'x-forwarded-host', 'x-forwarded-proto', 'x-real-ip'})
VALUE = re.compile(r'[!-~]{1,1024}')


def headers_checked(value):
    """``value`` as a new mapping of at most :data:`HEADERS_MAX` further headers, or a refusal. None gives none."""
    if value is None:
        return {}
    if type(value) is not dict or len(value) > HEADERS_MAX or any(
            type(name) is not str or not NAME.fullmatch(name) or name.lower() in RESERVED
            or type(text) is not str or not VALUE.fullmatch(text) for name, text in value.items()):
        raise ProviderDenied('Invalid provider request headers.')
    return dict(value)


def member_headers(organization_id, member_id, endpoint):
    """The further headers of a speech request to ``endpoint`` for one member of a company. The hook gets the address,
    so that it gives a header only to the service that the header is for."""
    from .extensions import contribute
    return headers_checked(contribute('provider.headers', organization=str(organization_id), subject=str(member_id),
                                      provider=endpoint['provider'], base_url=endpoint['base_url']))
