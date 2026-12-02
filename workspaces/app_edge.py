"""The inbound app edge in the platform's web process (ADR 0138).

A request for `/<tenant>/<app id>/<tail>` is admitted only for an active record
under exactly that tenant, inside the per-app, per-client, and concurrency limits,
after the audit sink answers its reservation request, and only to the current generation of the
owner's workspace. The edge writes one HTTP/1.1 request to the guest relay with
the edge's own forwarding headers and no platform credential, and returns the
response with the forced sandbox. A stopped record ends its open requests.

Unknown ids, other tenants' ids, stopped apps, and disabled switches all answer the
same not-found response. These are application guards; guest isolation and host
packet policy remain the operating-system boundaries. A WebSocket upgrade is carried
by `app_websocket`; any other upgrade receives 501.

Only the platform's own pages may frame an app (ADR 0201). A framed request for an
app that refuses framing receives the edge's own page that says so, not the app.

With `DEZK_APP_ORIGIN` set, a public app's link is served only on that host, and the platform
host redirects it there; the app host serves nothing else. A members-only app and an owner's visit stay on the
platform host, because only a platform pane frames them. Unset, apps stay on the platform host.
This keeps an agent-written page off the platform host; it is not an isolation boundary.
"""

import asyncio
import contextlib
import hashlib
import ipaddress
import logging
import os
import re
import time
from pathlib import Path

from aiohttp import web

from .app_contract import (APP_BURST, APP_CONNECTIONS, APP_ID, APP_RATE, CLIENT_BURST, CLIENT_RATE, VISIT_VISIBILITIES,
                           FORCED_RESPONSE, FRONT_SECONDS, FRAMED_DESTINATIONS, RELAY_PORT, REQUEST_BODY_LIMIT, REQUEST_SECONDS,
                           RESPONSE_BODY_LIMIT, RESPONSE_HEAD_LIMIT, WAKE_HELD_REQUESTS, WAKE_SECONDS,
                           WEBSOCKET_SECONDS, VIEW_METHODS, AppUnavailable, checked_relay_reply, checked_relay_stop_reply,
                           forwarded_request_headers, refuses_framing, relay_request, relay_stop_request, request_access, sandboxed_response_headers, VISIT_SEGMENT,
                           visit_digest, REPORT_BODY_LIMIT, REPORT_ENTRIES, REPORT_PATH, report_facts, RedirectRefused)
from .firecracker import ProviderDenied
from .database_tasks import database_task
from .rate_limit import TokenBuckets
from tenancy.recovery_address import CLIENT_ADDRESS_SETTING, edge_client_address, trusted_client_address_header
from control_plane import dezk_env

ROUTE = r'/{tenant:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}}/{app_id:[A-Za-z0-9_-]{22}}'
METHODS = frozenset({'GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'})
PREFLIGHT_METHODS = 'GET, HEAD, POST, PUT, PATCH, DELETE'
HEADER_LIST = re.compile(r'[A-Za-z0-9-]+(\s*,\s*[A-Za-z0-9-]+)*\Z')
STATUS_LINE = re.compile(rb'HTTP/1\.[01] ([1-5][0-9]{2})(?: ([^\r\n]*))?\r\n\Z')
HEADER_NAME = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
# RFC 9112: a chunk size is hex digits only and a length is decimal digits
# only; int() also takes a sign, underscores and spaces, and read(-1) would
# buffer the whole stream before the caller's limit applies.
CHUNK_SIZE = re.compile(rb'[0-9A-Fa-f]{1,16}\Z')
CONTENT_LENGTH = re.compile(r'[0-9]{1,19}\Z')
CHUNK_LINE_LIMIT = 1024
# The request destinations whose answer a same-origin page would run or apply.
EXECUTED_DESTINATIONS = frozenset({'script', 'style', 'worker', 'sharedworker', 'serviceworker', 'xslt', 'object',
                                   'embed', 'paintworklet', 'audioworklet'})
# The install's app origin, `https://<host>` with no port or path, or unset.
APP_ORIGIN_SETTING = 'DEZK_APP_ORIGIN'
_APP_ORIGIN = re.compile(r'https://((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})/?\Z')
RETRY_AFTER = str(WAKE_SECONDS)
# The relay ends a program within 3 s and then kills it; its answer comes inside this bound.
HALT_REPLY_SECONDS = 6


def _plain(status, text, extra=()):
    response = web.Response(status=status, text=text)
    for name, value in (*FORCED_RESPONSE, *extra):
        response.headers[name] = value
    return response


def unavailable(reason, port):
    """The visitor's answer when the guest cannot carry a request; a failed start names its log."""
    if reason == 'start':
        # 503, not 502: the front (Cloudflare) replaces an origin 502 with its own page.
        # A saved command can be older than the app's helper; the agent that made it starts it again.
        return _plain(503, 'The app did not start. Ask the agent that made it to start it again. '
                           f'Its output is in ~/.app-logs/{port}.log in the workspace.',
                      (('Retry-After', RETRY_AFTER),))
    return _plain(503, 'Temporarily unavailable.', (('Retry-After', RETRY_AFTER),))


def timed_out(port):
    """503, not 504; the front (Cloudflare) replaces an origin 504 with its own page."""
    return _plain(503, 'The app did not answer in time. If this repeats, ask the agent that made it to check the app. '
                       f'Its output is in ~/.app-logs/{port}.log in the workspace.', (('Retry-After', RETRY_AFTER),))


def not_found():
    return _plain(404, 'Not found.')


def app_host(value):
    """The host of an app origin setting, or None when it is empty. A malformed value stops the edge."""
    if not value:
        return None
    found = _APP_ORIGIN.match(value)
    if found is None:
        raise ProviderDenied('Invalid app origin.')
    return found.group(1)


def request_host(request):
    """The request's host name, without its port."""
    return (request.url.host or '').lower()


def pane_only():
    """A members-only app opens only inside a Dezk pane, never as a page of its own."""
    return _plain(403, 'This app opens only inside Dezk. Open it from Dezk.')


def framing_refused():
    """The pane's answer for an app that refuses framing; the app's response is not shown."""
    return _plain(200, 'This app does not allow display in a pane. Open it in a new tab.')


def client_address(request, trusted_header):
    """The client address under the install's setting: the socket peer, or the trusted
    front header on a loopback connection. None without one, so a forged header changes nothing."""
    value = edge_client_address(request.remote or '', request.headers, trusted_header)
    return ipaddress.ip_address(value) if value else None


def address_class(address):
    return 'none' if address is None else ('v4' if address.version == 4 else 'v6')


def edge_records():
    """The composer of the inbound app records from their outcome fields, resolved when the edge's audit is built,
    before the edge takes a request. The tree decides, not the environment: an open tree's sink (NullAudit)
    takes the fields and records nothing; a commercial tree composes each record with its named part, and refuses
    to build the audit when it is missing."""
    from .edition import COMMERCIAL, open_tree
    from .extensions import provided
    if open_tree():
        return dict
    return provided('app_request_records', {'DEZK_EDITION': COMMERCIAL}).app_request_record


class AppAudit:
    """One reservation before the guest is contacted, then one metadata-only outcome.
    The fields hold no app id, body, query, header value, or path; the outcome detail holds the path length."""

    def __init__(self, client):
        if not callable(getattr(client, 'append', None)):
            raise ProviderDenied('Inbound app audit client required.')
        self.client, self.record = client, edge_records()

    @classmethod
    def configured(cls, audit_config):
        from .security_record_sink import AuditSinkClient
        if type(audit_config) is not dict or set(audit_config) != {'socket', 'uid'}:
            raise ProviderDenied('Inbound app audit configuration unavailable.')
        return cls(AuditSinkClient(audit_config['socket'], audit_config['uid']))

    def reserve(self, record, method, client_class, attempt, visit=None):
        # A members-only request names its visitor's membership; a public one names only its client class.
        base = {'tenant': record['owner']['tenant'], 'member': None if visit is None else visit['member'],
                'client': client_class, 'app': record['app'], 'subject': record['owner']['subject'],
                'request': attempt, 'method': method}
        self.client.append(self.record({**base, 'outcome': 'reserved', 'revision': record['revision'],
                                        'port': record['port']}))
        return base

    def finish(self, base, outcome, detail):
        with contextlib.suppress(ProviderDenied, OSError):
            self.client.append(self.record({**base, 'outcome': outcome, 'detail': detail}))


class VsockAppGuest:
    """`AppGuest` over the current generation's jail vsock socket and the guest relay."""

    def __init__(self, inspect, endpoint, link=None):
        """`link(state)` gives a connected `stream.app` socket for a computer that another host runs,
        past the relay's `OK` line, or None for a computer on this host."""
        self.inspect, self.endpoint, self.link = inspect, endpoint, link

    async def _relay(self, state):
        """A stream to the relay of the computer in `state`, after the jail's `OK` line."""
        if self.link is not None:
            try:
                linked = await asyncio.to_thread(self.link, state)
            except (ProviderDenied, OSError):
                raise AppUnavailable('guest') from None
            if linked is not None:
                try:
                    return await asyncio.open_unix_connection(sock=linked, limit=RESPONSE_HEAD_LIMIT)
                except OSError:
                    linked.close()
                    raise AppUnavailable('guest') from None
        path = Path(await asyncio.to_thread(self.endpoint, state))
        from .unix_peer import connect_jail_socket
        try:
            connection = await asyncio.wait_for(asyncio.to_thread(connect_jail_socket, path, timeout=3), 3)
        except (OSError, asyncio.TimeoutError, ProviderDenied):
            raise AppUnavailable('guest') from None
        try:
            reader, writer = await asyncio.open_unix_connection(sock=connection, limit=RESPONSE_HEAD_LIMIT)
        except OSError:
            connection.close()
            raise AppUnavailable('guest') from None
        try:
            writer.write(f'CONNECT {RELAY_PORT}\n'.encode())
            await asyncio.wait_for(writer.drain(), 3)
            line = await asyncio.wait_for(reader.readline(), 3)
            if len(line) > 128 or not line.startswith(b'OK ') or not line.endswith(b'\n'):
                raise AppUnavailable('guest')
            return reader, writer
        except (OSError, asyncio.TimeoutError, ValueError, asyncio.LimitOverrunError):
            writer.close()
            raise AppUnavailable('guest') from None
        except BaseException:
            writer.close()
            raise

    async def open(self, owner, generation, port, command, cwd):
        state = await asyncio.to_thread(self.inspect, owner)
        if (not isinstance(state, dict) or state.get('state') != 'running'
                or state.get('generation') != generation):
            raise AppUnavailable('guest')
        reader, writer = await self._relay(state)
        try:
            writer.write(relay_request(port, command, cwd))
            await asyncio.wait_for(writer.drain(), 3)
            reply = checked_relay_reply(await asyncio.wait_for(reader.readline(), 25))
            if reply['state'] == 'refused':
                raise AppUnavailable('start' if reply['reason'] in ('start', 'timeout') else 'guest')
            return reader, writer
        except (OSError, asyncio.TimeoutError, ValueError, asyncio.LimitOverrunError):
            writer.close()
            raise AppUnavailable('guest') from None
        except BaseException:
            writer.close()
            raise

    async def halt(self, owner, port):
        """Ask the running computer's relay to end the program on `port`; a stopped
        computer runs nothing and is not woken."""
        try:
            state = await asyncio.to_thread(self.inspect, owner)
        except (ProviderDenied, OSError):
            return 'unavailable'
        if not isinstance(state, dict) or state.get('state') != 'running':
            return 'asleep'
        try:
            reader, writer = await self._relay(state)
        except AppUnavailable:
            return 'unavailable'
        try:
            writer.write(relay_stop_request(port))
            await asyncio.wait_for(writer.drain(), 3)
            return checked_relay_stop_reply(await asyncio.wait_for(reader.readline(), HALT_REPLY_SECONDS))
        except (OSError, asyncio.TimeoutError, ValueError, asyncio.LimitOverrunError):
            return 'unavailable'
        finally:
            writer.close()


def standing_wake(visit, record=None):
    """The wake digest of a colleague's visit, or None. An extension hook on ``app.wake`` may supply one
    from ``record`` when there is no visit."""
    if visit is not None:
        return visit.get('wake') or None
    if record is not None:
        from .extensions import contribute
        return contribute('app.wake', record=record).get('wake') or None
    return None


class HostWake:
    """`AppWake` while the owner is signed in (ADR 0138 amendment, 2026-10-07).

    A running generation answers at once. Otherwise the owner's latest sign-in, as
    the chat edge last resolved it, asks the owner's chat host for one wake, which
    runs the bot admission, policy, audit sink request, and preparation; this waits for the
    generation within WAKE_SECONDS. With no live sign-in nothing wakes, except
    for a colleague's visit that carries the app's standing wake.

    A generation counts as ready only when no wake is still preparing it:
    a woken generation reports running before its preparation ends, and a
    request sent then could lose its connection (iteration 648)."""

    def __init__(self, inspect, login, request, *, pending=lambda owner: False, clock=time.monotonic, interval=0.5):
        self.inspect, self.login, self.request, self.pending = inspect, login, request, pending
        self.clock, self.interval = clock, interval

    async def ready(self, owner):
        state = await asyncio.to_thread(self.inspect, owner)
        if not (isinstance(state, dict) and state.get('state') == 'running' and type(state.get('generation')) is int):
            return None, False
        try:
            waking = await asyncio.to_thread(self.pending, owner)
        except (ProviderDenied, OSError, KeyError, ValueError):
            waking = True
        return state['generation'], waking is not False

    async def ensure_running(self, owner, app, standing=None):
        """`standing` is the digest of the app's wake eligibility from a colleague's visit
        (ADR 0138 amendment of 2026-11-07). It is used only when the owner has no live
        sign-in. A new one may not have reached the owner's chat host yet, so its request is
        tried again until WAKE_SECONDS pass."""
        generation, waking = await self.ready(owner)
        if generation is not None and not waking:
            return generation
        if generation is None:
            login = self.login(owner)
            if login is None and standing:
                login = {'session_digest': standing}
            if login is None:
                raise AppUnavailable('asleep')
            retry_until = self.clock() + (WAKE_SECONDS if login.get('session_digest') == standing else 0)
            while True:
                try:
                    await database_task(self.request, owner, login, app)
                    break
                except (ProviderDenied, OSError, KeyError, ValueError):
                    if self.clock() >= retry_until:
                        raise AppUnavailable('asleep') from None
                    await asyncio.sleep(self.interval)
        deadline = self.clock() + WAKE_SECONDS
        while self.clock() < deadline:
            await asyncio.sleep(self.interval)
            generation, waking = await self.ready(owner)
            if generation is not None and not waking:
                return generation
        raise AppUnavailable('asleep')


async def read_response_head(reader):
    line = await reader.readuntil(b'\r\n')
    match = STATUS_LINE.match(line)
    if match is None:
        raise ValueError('status line')
    status, size, headers = int(match.group(1)), len(line), []
    while True:
        line = await reader.readuntil(b'\r\n')
        size += len(line)
        if size > RESPONSE_HEAD_LIMIT:
            raise ValueError('response head')
        if line == b'\r\n':
            return status, headers
        name, separator, value = line[:-2].partition(b':')
        if not separator or not HEADER_NAME.match(name):
            raise ValueError('header')
        headers.append((name.decode('ascii'), value.strip().decode('latin-1')))


def content_length(value):
    """A Content-Length value: decimal digits only, or ValueError."""
    if not CONTENT_LENGTH.match(value):
        raise ValueError('length')
    return int(value)


async def response_body(reader, headers, status, method):
    """Yield the response body's bytes, decoding chunked framing; the caller bounds the total."""
    if method == 'HEAD' or status in (204, 304) or 100 <= status < 200:
        return
    lowered = {name.lower(): value for name, value in headers}
    if 'chunked' in lowered.get('transfer-encoding', '').lower():
        while True:
            size_line = await reader.readuntil(b'\r\n')
            if len(size_line) > CHUNK_LINE_LIMIT:
                raise ValueError('chunk')
            digits = size_line[:-2].split(b';', 1)[0].rstrip(b' \t')
            if not CHUNK_SIZE.match(digits):
                raise ValueError('chunk')
            size = int(digits, 16)
            if size == 0:
                while (await reader.readuntil(b'\r\n')) != b'\r\n':
                    pass
                return
            remaining = size
            while remaining:
                block = await reader.read(min(remaining, 65536))
                if not block:
                    raise ValueError('chunk')
                remaining -= len(block)
                yield block
            if await reader.readexactly(2) != b'\r\n':
                raise ValueError('chunk')
    elif 'content-length' in lowered:
        remaining = content_length(lowered['content-length'])
        while remaining:
            block = await reader.read(min(remaining, 65536))
            if not block:
                raise ValueError('length')
            remaining -= len(block)
            yield block
    else:
        while block := await reader.read(65536):
            yield block


class AppEdge:
    def __init__(self, registry, guest, wake, audit, *, clock=time.monotonic, uuid=None, touch=None):
        from uuid import uuid4
        self.registry, self.guest, self.wake, self.audit = registry, guest, wake, audit
        # `touch(owner, generation)`: an answered request keeps a held bot session awake.
        self.touch = touch
        self.clock, self.uuid = clock, uuid or uuid4
        # The per-install front header, as the shell edge reads it; an unknown value stops the edge.
        self.trusted_client_header = trusted_client_address_header(dezk_env.get(CLIENT_ADDRESS_SETTING, ''))
        self.app_host = app_host(dezk_env.get(APP_ORIGIN_SETTING, ''))
        self.app_buckets = TokenBuckets(APP_RATE, APP_BURST, clock=clock)
        self.client_buckets = TokenBuckets(CLIENT_RATE, CLIENT_BURST, clock=clock)
        self.active = {}
        self.waiting = {}
        self.tasks = {}
        self.stopping = set()
        # ADR 0288 step 1: (app id digest, directive, blocked origin) -> count, bounded.
        self.reports = {}
        registry.on_stop(self.stop)
        registry.on_halt(self.guest.halt)

    def mount(self, app):
        """Register before any catch-all route, so an app path never reaches the platform."""
        app.router.add_route('*', ROUTE + '/{tail:.*}', self.handle)
        app.router.add_route('*', ROUTE, self.redirect)
        if self.app_host is not None:
            app.middlewares.append(self._app_host_only)

    @web.middleware
    async def _app_host_only(self, request, handler):
        """The app host serves app links only; no platform page or file answers there."""
        if request_host(request) == self.app_host and getattr(handler, '__self__', None) is not self:
            return not_found()
        return await handler(request)

    def _moved(self, request, record):
        """The answer when a request is on the wrong host for its app, or None.
        A public app's link moves to the app host; anything else on the app host does not exist."""
        if self.app_host is None:
            return None
        link = (record['visibility'] == 'public'
                and VISIT_SEGMENT.match(request.match_info.get('tail', '')) is None)
        if request_host(request) == self.app_host:
            return None if link else not_found()
        if link:
            raise web.HTTPPermanentRedirect(f'https://{self.app_host}{request.raw_path}')
        return None

    def stop(self, app):
        self.stopping.add(app)
        for task in list(self.tasks.get(app, ())):
            task.cancel()

    async def redirect(self, request):
        record = self._record(request)
        if record is None:
            return not_found()
        return self._moved(request, record) or self._slash(request)

    @staticmethod
    def _slash(request):
        raise web.HTTPPermanentRedirect(request.path + '/')

    def _record(self, request):
        app_id = request.match_info['app_id']
        if not APP_ID.match(app_id):
            return None
        return self.registry.lookup(request.match_info['tenant'], hashlib.sha256(app_id.encode()).hexdigest())

    def _visit(self, request, record):
        """The current visit in the path of a members-only request, as
        `(visit, segment)`, or None. A session cookie on the request must be the visit's own."""
        found = VISIT_SEGMENT.match(request.match_info['tail'])
        if found is None:
            return None
        visit = self.registry.visit(visit_digest(found.group(1)), record['app'])
        if visit is None:
            return None
        cookie = request.cookies.get('sessionid')
        if cookie and hashlib.sha256(cookie.encode()).hexdigest() != visit['session_digest']:
            return None
        return visit, '/' + found.group(0)

    async def handle(self, request):
        record = self._record(request)
        if record is None:
            return not_found()
        moved = self._moved(request, record)
        if moved is not None:
            return moved
        # Apps share the platform's host, and platform pages allow script from their own origin. A platform
        # page never loads an app path as script, style or a worker; only an app's own pages do, and those are
        # sandboxed with an opaque origin, so the browser marks their requests cross-site. A browser guard, not a
        # boundary: a client that sends no Sec-Fetch headers is not refused.
        if (request.headers.get('Sec-Fetch-Site', '').lower() == 'same-origin'
                and request.headers.get('Sec-Fetch-Dest', '').lower() in EXECUTED_DESTINATIONS):
            return not_found()
        app = record['app']
        prefix = f"/{request.match_info['tenant']}/{request.match_info['app_id']}"
        visit = None
        # A public app takes its owner's visit too, so the owner edits in a pane; without one it serves its link.
        owner_visit = record['visibility'] == 'public' and VISIT_SEGMENT.match(request.match_info['tail']) is not None
        if record['visibility'] in VISIT_VISIBILITIES or owner_visit:
            found = self._visit(request, record)
            if found is None or owner_visit and not found[0].get('owner'):
                return not_found()
            visit, segment = found
            if request.headers.get('Sec-Fetch-Dest', '').lower() == 'document':
                return pane_only()
            prefix += segment
            if request.path == prefix:
                raise web.HTTPPermanentRedirect(prefix + '/')
        if request.path == prefix + REPORT_PATH:
            # Before the view check: a viewer's browser reports too. It never reaches the guest.
            return await self._report(request, record)
        if request.method not in METHODS:
            return _plain(405, 'Method not allowed.')
        upgrade = request.headers.get('Upgrade', '')
        if upgrade and (upgrade.lower() != 'websocket' or request.method != 'GET'):
            return _plain(501, 'Only WebSocket upgrades are carried.')
        # A `view` request reads only; the refusal comes before audit, wake and the guest.
        # The edge answers a CORS preflight itself, so a viewer's browser may ask; the request
        # that follows is refused here if it would change state (live check, 2026-11-07).
        access = request_access(record, visit)
        preflight = request.method == 'OPTIONS' and 'Access-Control-Request-Method' in request.headers
        if access == 'view' and ((request.method not in VIEW_METHODS and not preflight) or upgrade):
            # The app's sandboxed page has an opaque origin; it can read this refusal, as it reads the app's answers.
            readable = (('Access-Control-Allow-Origin', 'null'),) if request.headers.get('Origin') == 'null' else ()
            return _plain(403, 'This app is shared to view only.', readable)
        address = client_address(request, self.trusted_client_header)
        if not self.app_buckets.take(app) or not self.client_buckets.take((app, str(address))):
            return _plain(429, 'Too many requests.', (('Retry-After', '1'),))
        null_origin = request.headers.get('Origin') == 'null'
        if request.method == 'OPTIONS' and 'Access-Control-Request-Method' in request.headers:
            return self._preflight(request, null_origin)
        if self.active.get(app, 0) >= APP_CONNECTIONS:
            return _plain(429, 'Too many requests.', (('Retry-After', '1'),))
        length = request.content_length
        if length is not None and length > REQUEST_BODY_LIMIT:
            return _plain(413, 'Request too large.')
        task = asyncio.current_task()
        self.active[app] = self.active.get(app, 0) + 1
        self.tasks.setdefault(app, set()).add(task)
        try:
            if upgrade:
                return await self._websocket(request, record, prefix, address, visit)
            return await self._forward(request, record, prefix, address, null_origin, visit, access)
        finally:
            self.active[app] -= 1
            if not self.active[app]:
                del self.active[app]
            self.tasks[app].discard(task)
            if not self.tasks[app]:
                del self.tasks[app]

    async def _report(self, request, record):
        """ADR 0288: note one policy report. Only the app id digest, the directive and the
        blocked origin are kept, each new triple once per process; the guest never sees a report."""
        if request.method != 'POST':
            return _plain(405, 'Method not allowed.')
        address = client_address(request, self.trusted_client_header)
        if not self.app_buckets.take(record['app']) or not self.client_buckets.take((record['app'], str(address))):
            return _plain(429, 'Too many requests.', (('Retry-After', '1'),))
        body = await request.content.read(REPORT_BODY_LIMIT + 1)
        if len(body) > REPORT_BODY_LIMIT:
            return _plain(413, 'Request too large.')
        facts = report_facts(body)
        key = facts and (record['id_digest'][:16], *facts)
        if key and key in self.reports:
            self.reports[key] += 1
        elif key and len(self.reports) < REPORT_ENTRIES:
            self.reports[key] = 1
            logging.getLogger(__name__).warning('App policy report (ADR 0288): app %s %s %s', *key)
        response = web.Response(status=204)
        for name, value in FORCED_RESPONSE:
            response.headers[name] = value
        return response

    def _preflight(self, request, null_origin):
        headers = [('Access-Control-Allow-Methods', PREFLIGHT_METHODS), ('Access-Control-Max-Age', '600')]
        requested = request.headers.get('Access-Control-Request-Headers', '')
        if requested and len(requested) <= 512 and HEADER_LIST.match(requested):
            headers.append(('Access-Control-Allow-Headers', requested))
        if null_origin:
            headers.append(('Access-Control-Allow-Origin', 'null'))
        response = web.Response(status=204)
        for name, value in (*FORCED_RESPONSE, *headers):
            response.headers[name] = value
        return response

    def _app_deadline(self, started):
        """The app's REQUEST_SECONDS start when its computer is ready, not before the
        computer's start; the whole answer still ends inside FRONT_SECONDS."""
        left = min(REQUEST_SECONDS, FRONT_SECONDS - (self.clock() - started))
        return asyncio.get_running_loop().time() + max(left, 0)

    async def _websocket(self, request, record, prefix, address, visit=None):
        """Carry one WebSocket: the edge is the client to the app, for at most WEBSOCKET_SECONDS."""
        from .app_websocket import MESSAGE_LIMIT, handshake_ok, new_key, pump
        app, started = record['app'], self.clock()
        tail = request.raw_path[len(prefix):] or '/'
        if tail.startswith('?'):
            tail = '/' + tail
        try:
            base = await asyncio.to_thread(self.audit.reserve, record, 'WS', address_class(address), str(self.uuid()),
                                           visit)
        except (ProviderDenied, OSError):
            return _plain(503, 'Temporarily unavailable.', (('Retry-After', '5'),))
        status, outcome, reason, writer, counts = 503, 'failed', 'guest', None, {'up': 0, 'down': 0}
        woke = False
        try:
            async with asyncio.timeout(WAKE_SECONDS) as budget:
                generation = await self.wake.ensure_running(record['owner'], app, standing_wake(visit, record))
                woke = True
                budget.reschedule(self._app_deadline(started))
                if not self.registry.current(app, record['revision']):
                    raise AppUnavailable('guest')
                reader, writer = await self.guest.open(record['owner'], generation, record['port'],
                                                       record['command'], record['cwd'])
                key = new_key()
                head = [f'GET {tail} HTTP/1.1']
                for name, value in forwarded_request_headers(
                        [(name, value) for name, value in request.headers.items()
                         if not name.lower().startswith('sec-websocket-') or name.lower() == 'sec-websocket-protocol'],
                        client=str(address) if address is not None else 'unknown', prefix=prefix, host=request.host,
                        visit=visit):
                    head.append(f'{name}: {value}')
                head += ['Upgrade: websocket', 'Connection: Upgrade', f'Sec-WebSocket-Key: {key}',
                         'Sec-WebSocket-Version: 13']
                writer.write(('\r\n'.join(head) + '\r\n\r\n').encode('latin-1'))
                await writer.drain()
                status, headers = await read_response_head(reader)
                if not handshake_ok(status, headers, key):
                    status, reason = 502, 'bad-handshake'
                    return _plain(502, 'The app did not accept the WebSocket.')
            protocol = next((value for name, value in headers if name.lower() == 'sec-websocket-protocol'), None)
            ws = web.WebSocketResponse(protocols=(protocol,) if protocol else (), max_msg_size=MESSAGE_LIMIT)
            await ws.prepare(request)
            outcome, reason = 'succeeded', 'closed'
            try:
                async with asyncio.timeout(WEBSOCKET_SECONDS):
                    await pump(ws, reader, writer, counts)
            except TimeoutError:
                outcome, reason = 'succeeded', 'time-limit'
                await ws.close()
            return ws
        except AppUnavailable as exc:
            reason = exc.reason
            return unavailable(exc.reason, record['port'])
        except TimeoutError:
            if not woke:
                status, reason = 503, 'asleep'
                return unavailable('asleep', record['port'])
            status, reason = 503, 'timeout'
            return timed_out(record['port'])
        except asyncio.CancelledError:
            # A stopped app, or the visitor leaving mid-socket.
            reason = 'stopped' if app in self.stopping else reason
            raise
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            status, outcome, reason = 502, 'failed', 'bad-handshake'
            return _plain(502, 'The app did not accept the WebSocket.')
        finally:
            if writer is not None:
                writer.close()
            elapsed = int((self.clock() - started) * 1000)
            await asyncio.to_thread(self.audit.finish, base, outcome,
                                    f"{reason};s={status};up={counts['up']};dn={counts['down']};ms={elapsed};pl={len(tail)}")

    async def _body(self, request):
        body = bytearray()
        while chunk := await request.content.read(65536):
            body += chunk
            if len(body) > REQUEST_BODY_LIMIT:
                return None
        return bytes(body)

    async def _forward(self, request, record, prefix, address, null_origin, visit=None, access='edit'):
        app, started = record['app'], self.clock()
        body = await self._body(request)
        if body is None:
            return _plain(413, 'Request too large.')
        tail = request.raw_path[len(prefix):] or '/'
        if tail.startswith('?'):
            tail = '/' + tail
        try:
            base = await asyncio.to_thread(self.audit.reserve, record, request.method, address_class(address),
                                           str(self.uuid()), visit)
        except (ProviderDenied, OSError):
            return _plain(503, 'Temporarily unavailable.', (('Retry-After', '5'),))
        up = down = 0
        status, outcome, reason = 503, 'failed', 'guest'
        writer, headed, woke = None, False, False
        try:
            async with asyncio.timeout(WAKE_SECONDS) as budget:
                waiting = self.waiting.get(app, 0)
                if waiting >= WAKE_HELD_REQUESTS:
                    raise AppUnavailable('busy')
                self.waiting[app] = waiting + 1
                try:
                    generation = await self.wake.ensure_running(record['owner'], app, standing_wake(visit, record))
                finally:
                    self.waiting[app] -= 1
                    if not self.waiting[app]:
                        del self.waiting[app]
                woke = True
                budget.reschedule(self._app_deadline(started))
                if not self.registry.current(app, record['revision']):
                    raise AppUnavailable('guest')
                head = [f'{request.method} {tail} HTTP/1.1']
                for name, value in forwarded_request_headers(
                        [(name, value) for name, value in request.headers.items() if name.lower() != 'content-length'],
                        client=str(address) if address is not None else 'unknown', prefix=prefix, host=request.host,
                        visit=visit, access=access):
                    head.append(f'{name}: {value}')
                if body or request.method in ('POST', 'PUT', 'PATCH'):
                    head.append(f'Content-Length: {len(body)}')
                head.append('Connection: close')
                payload = ('\r\n'.join(head) + '\r\n\r\n').encode('latin-1') + body
                for attempt in (1, 2):
                    reader, writer = await self.guest.open(record['owner'], generation, record['port'],
                                                           record['command'], record['cwd'])
                    writer.write(payload)
                    await writer.drain()
                    up += len(payload)
                    try:
                        status, headers = await read_response_head(reader)
                        break
                    except (asyncio.IncompleteReadError, ConnectionError) as exc:
                        # An app that has just started may accept and drop a first
                        # connection. A request that cannot change state (GET, HEAD)
                        # is sent once more on a fresh stream when nothing came back.
                        empty = not getattr(exc, 'partial', b'')
                        writer.close()
                        writer = None
                        if not (empty and attempt == 1 and request.method in ('GET', 'HEAD')):
                            reason = 'no-response' if empty else 'bad-response'
                            raise
                        reason = 'retried'
                if (request.headers.get('Sec-Fetch-Dest', '').lower() in FRAMED_DESTINATIONS
                        and refuses_framing(headers)):
                    outcome, reason = 'succeeded', 'frame-refused'
                    return framing_refused()
                response = web.StreamResponse(status=status)
                for name, value in sandboxed_response_headers(
                        [(name, value) for name, value in headers if name.lower() != 'content-length'],
                        prefix=prefix, null_origin=null_origin, host=request.host,
                        base=f"/{request.match_info['tenant']}/{request.match_info['app_id']}",
                        here=f'https://{request.host}{request.raw_path.split("?")[0]}'):
                    response.headers.add(name, value)
                lowered = {name.lower(): value for name, value in headers}
                if 'content-length' in lowered and 'chunked' not in lowered.get('transfer-encoding', '').lower():
                    length = content_length(lowered['content-length'])
                    if length > RESPONSE_BODY_LIMIT:
                        raise ValueError('response too large')
                    response.content_length = length
                await response.prepare(request)
                headed = True
                async for block in response_body(reader, headers, status, request.method):
                    down += len(block)
                    if down > RESPONSE_BODY_LIMIT:
                        reason = 'limit'
                        raise ValueError('response too large')
                    await response.write(block)
                await response.write_eof()
                outcome, reason = 'succeeded', 'ok' if reason != 'retried' else 'ok-retried'
                if self.touch is not None:
                    with contextlib.suppress(Exception):
                        self.touch(record['owner'], generation)
                return response
        except AppUnavailable as exc:
            reason = exc.reason
            return unavailable(exc.reason, record['port'])
        except TimeoutError:
            if not woke:
                status, reason = 503, 'asleep'
                return unavailable('asleep', record['port'])
            reason = 'timeout'
            if not headed:
                status = 503
                return timed_out(record['port'])
            raise
        except asyncio.CancelledError:
            reason = 'stopped'
            raise
        except RedirectRefused:
            status, reason = 502, 'redirect-refused'
            return _plain(502, 'The app redirected outside itself, so the redirect was refused.')
        except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            if reason == 'guest' and up:
                reason = 'bad-response'
            if not headed and up:
                status = 502
                return _plain(502, 'The app answered badly.')
            if not headed:
                return _plain(503, 'Temporarily unavailable.', (('Retry-After', RETRY_AFTER),))
            raise
        finally:
            if writer is not None:
                writer.close()
            elapsed = int((self.clock() - started) * 1000)
            await asyncio.to_thread(self.audit.finish, base, outcome,
                                    f'{reason};s={status};up={up};dn={down};ms={elapsed};pl={len(tail)}')
