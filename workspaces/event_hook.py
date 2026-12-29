"""ADR 0316 section 5: the route on the chat edge that takes the signed events of the event triggers.

The route needs no sign-in: the signature of the trigger's own secret is the only credential, and the content service
checks it over the raw body. This edge reads the body within a bound, a time and a rate, and passes it on unread. An
unknown trigger, a paused one and a bad signature give the same answer. These are application guards.
"""
import asyncio
import base64

from aiohttp import web

from . import env as dezk_env
from .client_address import CLIENT_ADDRESS_SETTING, edge_client_address, trusted_client_address_header
from .database_tasks import database_task
from .errors import ProviderDenied
from .event_triggers import BODY_LIMIT
from .http_request_head import read_body
from .rate_limit import TokenBuckets

PATH = '/chat/hooks/{trigger}'
READ_SECONDS = 5         # Short timeout to read the bounded body before taking a shared slot.
AT_ONCE = 8              # The requests that this edge passes on at one time, so that members keep their threads.
RATE, BURST = 2, 60      # Requests a second from one client address, and the burst it can start with.
SIGNED_HEADERS = {'delivery': 'webhook-id', 'timestamp': 'webhook-timestamp', 'signature': 'webhook-signature'}
_HEADERS = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}


def mount_event_hook(app, receive):
    """``receive`` sends one ``event.receive`` request to the content service. Without a trusted client address header
    behind a local front, all clients share one rate."""
    trusted_client_header = trusted_client_address_header(dezk_env.get(CLIENT_ADDRESS_SETTING, ''))
    buckets, running = TokenBuckets(RATE, BURST), set()

    async def hook(request):
        client = edge_client_address(request.remote or '', request.headers, trusted_client_header)
        if not buckets.take(client):
            raise web.HTTPTooManyRequests(headers={**_HEADERS, 'Retry-After': '10'})
        if request.headers.get('Content-Encoding', 'identity') != 'identity':
            raise web.HTTPUnsupportedMediaType(headers=_HEADERS)  # The signature covers the bytes as sent.
        signed = {name: request.headers.getall(header, []) for name, header in SIGNED_HEADERS.items()}
        if any(len(values) != 1 or len(values[0]) > 1024 for values in signed.values()):
            raise web.HTTPNotFound(headers=_HEADERS)
        try:
            body = await asyncio.wait_for(read_body(request.content, BODY_LIMIT), READ_SECONDS)
        except TimeoutError:
            raise web.HTTPRequestTimeout(headers=_HEADERS) from None
        if len(body) > BODY_LIMIT:
            raise web.HTTPRequestEntityTooLarge(max_size=BODY_LIMIT, actual_size=len(body), headers=_HEADERS)
        if len(running) >= AT_ONCE:
            raise web.HTTPTooManyRequests(headers={**_HEADERS, 'Retry-After': '10'})
        running.add(slot := object())
        try:
            try:
                answer = await database_task(receive, {
                    'action': 'event.receive', 'trigger': request.match_info['trigger'],
                    **{name: values[0] for name, values in signed.items()},
                    'body': base64.b64encode(body).decode('ascii')})
            except (ProviderDenied, ValueError):
                raise web.HTTPNotFound(headers=_HEADERS) from None
            except (OSError, TimeoutError):
                raise web.HTTPServiceUnavailable(headers={**_HEADERS, 'Retry-After': '10'}) from None
        finally:
            running.discard(slot)
        status = answer.get('status') if isinstance(answer, dict) else None
        if status == 'busy':
            raise web.HTTPTooManyRequests(headers={**_HEADERS, 'Retry-After': '600'})
        if status == 'invalid':
            raise web.HTTPBadRequest(headers=_HEADERS)
        if status not in ('accepted', 'duplicate'):
            raise web.HTTPNotFound(headers=_HEADERS)
        return web.json_response({'accepted': True}, status=202, headers=_HEADERS)

    app.router.add_post(PATH, hook)
