"""Watch the owner's current computer without an input channel.

This relay shows the owner's running automated or interactive generation to
another login without granting a desktop slot or input into the guest.
The RFB filter consumes every key and pointer event.
The relay follows the exact generation and closes when it changes.
The owner comes from the signed-in session the desktop registry vouches for.
"""
from .image_features import image_features
import asyncio
import hmac
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from .conversations import identifier
from .desktop_gateway import allowed_origins, private_headers
from .desktop_cursor_contract import CursorState, WatchCursor
from .desktop_rfb import RFBFilter, RFBRejected
from .firecracker import ProviderDenied
from .http_request_head import read_body

WATCHERS_LIMIT = 8
FRAME = 65536


class BotWatch:
    """``inspect(owner)`` returns the owner's workspace journal state;
    ``endpoint(state)`` the running generation's vsock relay path."""

    def __init__(self, registry, origin, cookie_name, *, inspect, endpoint,
                 active_bot=None, take_control=None, cursor: WatchCursor | None = None, system_update=None):
        if not callable(inspect) or not callable(endpoint):
            raise ProviderDenied('Bot watch requires a workspace inspector and endpoint.')
        if system_update is not None and not callable(system_update):
            raise ProviderDenied('System update adapter is invalid.')
        self.system_update = system_update
        if ((active_bot is None) != (take_control is None)
                or active_bot is not None and (not callable(active_bot) or not callable(take_control))):
            raise ProviderDenied('Take control adapter is incomplete.')
        self.registry, self.origins, self.cookie_name = registry, allowed_origins(origin), cookie_name
        self.inspect, self.endpoint = inspect, endpoint
        self.active_bot, self.take_control = active_bot, take_control
        if cursor is not None and not callable(cursor):
            raise ProviderDenied('Watch cursor adapter is invalid.')
        self.cursor = cursor
        self.watchers = {}
        self.ready = set()  # (owner key, generation) whose display has answered once

    def authenticate(self, request, csrf=False):
        if request.headers.get('Origin') not in self.origins or request.query_string:
            raise web.HTTPForbidden()
        try:
            binding = self.registry.lookup(request.cookies.get(self.cookie_name))
        except ProviderDenied:
            raise web.HTTPForbidden() from None
        if csrf and not hmac.compare_digest(request.headers.get('X-CSRFToken', ''), binding['csrf']):
            raise web.HTTPForbidden()
        return binding

    def same_login(self, binding):
        """The registry republishes a login on every eligibility refresh with a new
        revision; the same login is the same owner, epoch and CSRF, unexpired."""
        try:
            record = (self.registry.session(binding['session_digest'])
                      if hasattr(self.registry, 'session') else self.registry.sessions.get(binding['session_digest']))
        except ProviderDenied:
            return False
        if hasattr(self.registry, 'session') and record['policy_revisions'] != binding['policy_revisions']:
            return False
        return (record is not None and record['deadline'] > time.time()
                and all(record.get(key) == binding[key] for key in ('owner', 'epoch', 'csrf')))

    async def running_display(self, binding):
        """The owner's running desktop or automated generation, or None."""
        try:
            state = await asyncio.to_thread(self.inspect, binding['owner'])
        except OSError:
            # Outage, 2026-11-19: the computer's capacity host did not answer; the page polls
            # again, and a server error with a traceback for each poll told the member nothing.
            raise web.HTTPServiceUnavailable() from None
        if not isinstance(state, dict) or state.get('state') != 'running':
            return None
        # Provider journals use desktop (or its legacy absent default), while
        # the watch API calls that control mode interactive.
        mode = state.get('boot_mode', 'desktop')
        if mode not in ('automated', 'interactive', 'desktop'):
            return None
        state = {**state, 'boot_mode': 'interactive' if mode == 'desktop' else mode}
        if self.modern_cursor(state) and self.cursor_state(binding, state) is None:
            return None
        return state

    @staticmethod
    def modern_cursor(state):
        return (state.get('boot_mode') == 'interactive'
                and 'desktop-local-cursor-v1' in image_features(state.get('image', '')))

    def cursor_state(self, binding, state):
        if self.cursor is None:
            return None
        try:
            value = self.cursor(binding['owner'], state['generation'])
        except (ProviderDenied, ValueError, TypeError):
            return None
        return value if isinstance(value, CursorState) else None

    async def display_ready(self, binding, state):
        """The generation's display relay answers; it comes up seconds after boot.

        A display that answered once is not probed again for that generation: each
        probe is a fresh VNC session inside the guest, and a status poll every few
        seconds must not become load on the bot while it works.
        """
        key = (tuple(sorted(binding['owner'].items())), state['generation'])
        if key in self.ready:
            return True
        try:
            reader, writer = await self.connect(state)
        except (ProviderDenied, OSError, asyncio.TimeoutError):
            return False
        writer.close()
        self.ready.add(key)
        if len(self.ready) > 256:
            self.ready = set(list(self.ready)[-128:])
        return True

    async def computer(self, request):
        """Read-only: whether the owner's cloud computer is awake, and as a desktop or for a bot."""
        binding = self.authenticate(request)
        state = await asyncio.to_thread(self.inspect, binding['owner'])
        running = isinstance(state, dict) and state.get('state') == 'running'
        mode = state.get('boot_mode') if running else None
        # ADR 0231: the base-series move notice; an unreadable one is not shown.
        update = None
        if self.system_update is not None:
            try:
                update = await asyncio.to_thread(self.system_update, binding['owner'])
            except (ProviderDenied, OSError):
                update = None
        return web.json_response({'state': 'awake' if running else 'asleep',
                                  'mode': mode if mode in ('automated', 'interactive', 'desktop') else None,
                                  'system_update': update},
                                 headers={'Cache-Control': 'no-store'})

    async def status(self, request):
        binding = self.authenticate(request, csrf=True)
        state = await self.running_display(binding)
        run = conversation = None
        if state is not None and state['boot_mode'] == 'automated' and self.active_bot is not None:
            try:
                active = await asyncio.to_thread(self.active_bot,
                                                 request.cookies.get(self.cookie_name), binding['owner'])
                if active is not None:
                    # The turn's conversation, so the page names the agent that Take control stops.
                    run, conversation = identifier(active['run']), identifier(active['conversation'])
            except (ProviderDenied, OSError, ValueError, TypeError, KeyError):
                raise web.HTTPServiceUnavailable() from None
        watching = binding['session_digest'] in self.watchers
        if watching:
            result = 'watching'
        elif state is None:
            result = 'idle'
        else:
            result = 'available' if await self.display_ready(binding, state) else 'starting'
        return web.json_response(
            {'state': result, 'generation': state['generation'] if state else None,
             'run': run, 'conversation': conversation, 'mode': state['boot_mode'] if state else None},
            headers={'Cache-Control': 'no-store'})

    async def reclaim(self, request):
        binding = self.authenticate(request, csrf=True)
        if self.take_control is None or request.content_type != 'application/json':
            raise web.HTTPServiceUnavailable()
        try:
            raw = await read_body(request.content, 1024)
            if len(raw) > 1024:
                raise ValueError
            import json
            value = json.loads(raw)
            if not isinstance(value, dict) or set(value) != {'run'}:
                raise ValueError
            identifier(value['run'])
        except (ValueError, TypeError, ProviderDenied):
            raise web.HTTPBadRequest() from None
        try:
            outcome = await asyncio.to_thread(self.take_control,
                request.cookies.get(self.cookie_name), binding['owner'], value['run'])
            if outcome not in ('pending', 'ready', 'absent'):
                raise ProviderDenied('Invalid Take control outcome.')
        except (ProviderDenied, OSError, TimeoutError):
            raise web.HTTPServiceUnavailable() from None
        release = getattr(self, 'release_input', None)
        if outcome != 'absent' and release is not None:
            # ADR 0110 (2026-11-14): the run is canceled, so a shared step's input lock ends now.
            await release(binding['owner'])
        return web.json_response({'state': outcome}, headers={'Cache-Control': 'no-store'})

    async def connect(self, state):
        link = getattr(self, 'link', None)
        if link is not None:
            # An extension's `link` gives a connected `stream.desktop` socket past the relay's OK line, or None.
            linked = await asyncio.to_thread(link, state)
            if linked is not None:
                try:
                    return await asyncio.open_unix_connection(sock=linked, limit=FRAME)
                except BaseException:
                    linked.close()
                    raise
        path = Path(await asyncio.to_thread(self.endpoint, state))
        from .unix_peer import connect_jail_socket
        connection = await asyncio.wait_for(asyncio.to_thread(connect_jail_socket, path, timeout=3), 3)
        try:
            reader, writer = await asyncio.open_unix_connection(sock=connection, limit=FRAME)
        except BaseException:
            connection.close()
            raise
        try:
            writer.write(b'CONNECT 5900\n')
            await asyncio.wait_for(writer.drain(), 3)
            line = await asyncio.wait_for(reader.readline(), 3)
            if len(line) > 128 or not line.startswith(b'OK ') or not line.endswith(b'\n'):
                raise ProviderDenied('Bot display unavailable.')
            return reader, writer
        except BaseException:
            writer.close()
            raise

    async def websocket(self, request):
        binding = self.authenticate(request)
        digest = binding['session_digest']
        if digest in self.watchers or len(self.watchers) >= WATCHERS_LIMIT:
            raise web.HTTPConflict()
        state = await self.running_display(binding)
        if state is None:
            raise web.HTTPServiceUnavailable()
        # ADR 0228 rule 1: a member's view-only watch of their own bot writes no
        # audit record (it amends ADR 0110's watch start and end records).
        try:
            reader, writer = await self.connect(state)
        except (ProviderDenied, OSError, asyncio.TimeoutError):
            raise web.HTTPServiceUnavailable() from None
        ws = web.WebSocketResponse(max_msg_size=FRAME, protocols=('binary.cursor-v1', 'binary'))
        try:
            await ws.prepare(request)
        except BaseException:
            writer.close()
            raise
        self.watchers[digest] = ws
        modern = self.modern_cursor(state) and ws.ws_protocol == 'binary.cursor-v1'
        filtering = RFBFilter(view_only=True, cursor_shapes=modern)
        reason = 'Watch ended'

        async def current():
            latest = await self.running_display(binding)
            return (latest is not None and latest['generation'] == state['generation']
                    and latest['boot_mode'] == state['boot_mode']
                    and self.same_login(binding))

        async def client_stream():
            bucket_time, count = time.monotonic(), 0
            async for message in ws:
                if message.type != WSMsgType.BINARY:
                    break
                now = time.monotonic()
                if now - bucket_time >= 1:
                    bucket_time, count = now, 0
                count += len(message.data)
                if count > 256 * 1024:
                    raise RFBRejected('Input rate exceeded.')
                data = filtering.feed('client', message.data)
                if data:
                    writer.write(data)
                    await asyncio.wait_for(writer.drain(), 2)

        async def guest_stream():
            bucket_time, count = time.monotonic(), 0
            while True:
                data = await reader.read(FRAME)
                if not data:
                    return
                now = time.monotonic()
                if now - bucket_time >= 1:
                    bucket_time, count = now, 0
                count += len(data)
                if count > 64 * 1024 * 1024:
                    raise RFBRejected('Display rate exceeded.')
                output = filtering.feed('server', data)
                for offset in range(0, len(output), FRAME):
                    await asyncio.wait_for(ws.send_bytes(output[offset:offset + FRAME]), 2)

        async def follow():
            # The bot's generation is retired at the end of its turn; the watch
            # ends with it rather than showing a stale or successor screen.
            while await current():
                await asyncio.sleep(1)

        async def pointer_stream():
            previous = object()
            while True:
                cursor = self.cursor_state(binding, state)
                if cursor is None:
                    return
                point = (cursor.x, cursor.y)
                if point != previous:
                    await asyncio.wait_for(ws.send_json({
                        'type': 'pointer-position', 'x': cursor.x, 'y': cursor.y}), 2)
                    previous = point
                await asyncio.sleep(.05)

        tasks = [asyncio.create_task(client_stream()), asyncio.create_task(guest_stream()),
                 asyncio.create_task(follow())]
        if modern:
            tasks.append(asyncio.create_task(pointer_stream()))
        try:
            done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                exc = task.exception()
                if isinstance(exc, RFBRejected):
                    reason = 'Display protocol rejected'
                elif exc is not None and not isinstance(exc, (OSError, asyncio.TimeoutError)):
                    raise exc
                # Which stream ended and how, for the gateway journal; no display data.
                print('Bot watch ended: generation=%s stream=%s outcome=%s' % (
                    state['generation'], task.get_coro().__name__, type(exc).__name__ if exc else 'closed'),
                      flush=True)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.watchers.pop(digest, None)
            writer.close()
            if not ws.closed:
                await ws.close(message=reason.encode())
        return ws


def mount_bot_watch(app, registry, origin, cookie_name='sessionid', *, inspect, endpoint,
                    active_bot=None, take_control=None, cursor: WatchCursor | None = None, system_update=None,
                    release_input=None, link=None):
    """Mount beside the desktop gateway; same origin and cookie rules, no authority.

    An extension's `link(state)` gives a connected `stream.desktop` socket for the computer, or None to watch it
    through this host's jail socket."""
    watch = BotWatch(registry, origin, cookie_name, inspect=inspect, endpoint=endpoint,
                     active_bot=active_bot, take_control=take_control, cursor=cursor,
                     system_update=system_update)
    # ADR 0110 (2026-11-14): Take control during a shared step returns the member's input at once.
    watch.release_input = release_input
    if link is not None and not callable(link):
        raise ProviderDenied('Watch link adapter is invalid.')
    watch.link = link
    app['bot_watch'] = watch
    app.router.add_post('/desktop/api/watch', watch.status)
    app.router.add_post('/desktop/api/computer', watch.computer)
    app.router.add_post('/desktop/api/take-control', watch.reclaim)
    app.router.add_get('/desktop/watch-ws', watch.websocket)
    return watch
