"""Watching a bot's screen: owner-only, view-only, and only while that generation runs."""
import asyncio
import hashlib
import json
import struct
import time
import unittest
from uuid import uuid4
from unittest.mock import AsyncMock, patch

from aiohttp import WSMsgType, WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer

from .bot_watch import BotWatch, mount_bot_watch
from .desktop_gateway import AuthorityRegistry, private_headers
from .desktop_cursor_contract import CursorState
from .desktop_rfb import RFBFilter
from .firecracker import ProviderDenied


async def ws_send(ws, data):
    await ws.send_bytes(data)

PIXEL = struct.pack('!BBBBHHHBBB3x', 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
SERVER_INIT = struct.pack('!HH', 1024, 768) + PIXEL + struct.pack('!I', 3) + b'bot'


class FakeWriter:
    def __init__(self):
        self.data, self.closed = bytearray(), False

    def write(self, data):
        self.data.extend(data)

    async def drain(self):
        pass

    def close(self):
        self.closed = True


class FakeAudit:
    def __init__(self):
        self.records = []

    def reserve(self, record):
        self.records.append(('reserve', dict(record)))
        return str(uuid4())

    def outcome(self, record, receipt, outcome):
        self.records.append((outcome, dict(record)))
        return True


class BotWatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.registry = AuthorityRegistry()
        self.cookie, self.csrf = 'synthetic-session', 'csrf-value-at-least-16'
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.record = {'session_digest': hashlib.sha256(self.cookie.encode()).hexdigest(),
                       'csrf': self.csrf, 'owner': self.owner,
                       'epoch': 1, 'policy_revisions': {'subject': 1}, 'deadline': time.time() + 60}
        self.registry.publish(self.record)
        self.state = {'state': 'running', 'boot_mode': 'automated', 'generation': 3}
        self.inspected = []
        self.run, self.conversation = str(uuid4()), str(uuid4())
        self.take_calls = []

        def inspect(owner):
            self.inspected.append(owner)
            return dict(self.state) if owner == self.owner else {'state': 'stopped'}

        app = web.Application(middlewares=[private_headers])
        def active(cookie, owner):
            self.assertEqual((cookie, owner), (self.cookie, self.owner))
            return {'run': self.run, 'conversation': self.conversation}
        def take(cookie, owner, run):
            self.take_calls.append((cookie, owner, run))
            return 'pending' if run == self.run else 'absent'
        self.watch = mount_bot_watch(app, self.registry, 'https://localhost:8443',
                                     inspect=inspect, endpoint=lambda state: '/unused/browser.vsock',
                                     active_bot=active, take_control=take)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.headers = {'Origin': 'https://localhost:8443', 'Cookie': 'sessionid=' + self.cookie,
                        'X-CSRFToken': self.csrf}
        self.writer = FakeWriter()
        self.reader = asyncio.StreamReader()

        async def connect(state):
            self.reader.feed_data(RFBFilter.VERSION)
            return self.reader, self.writer
        self.watch.connect = connect

    async def asyncTearDown(self):
        await self.client.close()

    async def test_modern_cursor_requires_exact_live_controller_and_ends_when_it_leaves(self):
        self.state = {'state': 'running', 'boot_mode': 'desktop', 'generation': 4,
                      'image': 'base:desktop-local-cursor-v1'}
        self.assertIsNone(await self.watch.running_display(self.record))
        live = {'cursor': CursorState(10,20)}
        self.watch.cursor = lambda owner,generation: live['cursor'] if owner == self.owner and generation == 4 else None
        self.assertIsNotNone(await self.watch.running_display(self.record))
        ws = await self.client.ws_connect('/desktop/watch-ws', headers=self.headers, protocols=('binary.cursor-v1','binary'))
        await self.handshake(ws)
        offered = b'\x02\0\0\x02' + struct.pack('!ii',0,-239)
        await self.sent(offered)
        before = bytes(self.writer.data)
        await ws.send_bytes(b'\x05\x01'+struct.pack('!HH',100,100))
        await asyncio.sleep(.08)
        self.assertEqual(bytes(self.writer.data),before)
        live['cursor'] = CursorState(40,60)
        while True:
            message = await ws.receive(timeout=2)
            self.assertEqual(message.type, WSMsgType.TEXT)
            value = json.loads(message.data)
            self.assertLessEqual(len(message.data),128)
            if value['x'] == 40:
                self.assertEqual(value,{'type':'pointer-position','x':40,'y':60})
                break
        live['cursor'] = None
        self.assertIsNone(await self.watch.running_display(self.record))
        self.assertEqual((await ws.receive(timeout=2)).type,WSMsgType.CLOSE)
        self.assertTrue(self.writer.closed)

    def test_cursor_position_contract_refuses_invalid_or_partial_coordinates(self):
        self.assertEqual(CursorState().x,None)
        self.assertEqual(CursorState(1023,767).y,767)
        for x,y in ((None,1),(1,None),(True,1),(1.0,1),(-1,0),(1024,0),(0,768)):
            with self.subTest(x=x,y=y), self.assertRaises(ValueError):
                CursorState(x,y)


    async def test_watch_endpoint_is_selected_only_from_qualified_interactive_state(self):
        for mode, image, port in (
                ('automated', 'desktop-local-cursor-v1', 5900),
                ('interactive', 'legacy-image', 5900),
                ('interactive', 'legacy:desktop-local-cursor-v1:resource-small-adr0139', 5900),
                ('interactive', 'desktop-local-cursor-v1-unqualified', 5900)):
            with self.subTest(mode=mode, image=image):
                reader, writer = asyncio.StreamReader(), FakeWriter()
                reader.feed_data(b'OK 1\n')
                with patch('workspaces.unix_peer.connect_jail_socket', return_value=object()), \
                     patch('workspaces.bot_watch.asyncio.open_unix_connection',
                           new=AsyncMock(return_value=(reader, writer))):
                    await BotWatch.connect(self.watch, {'boot_mode': mode, 'image': image})
                self.assertEqual(bytes(writer.data), f'CONNECT {port}\n'.encode())

    async def test_computer_reports_awake_or_asleep_for_the_owner_only(self):
        headers = {'Origin': 'https://localhost:8443', 'Cookie': 'sessionid=' + self.cookie}
        response = await self.client.post('/desktop/api/computer', headers=headers)
        self.assertEqual((response.status, await response.json()),
                         (200, {'state': 'awake', 'mode': 'automated', 'system_update': None}))
        self.state = {'state': 'stopped', 'generation': 3}
        self.assertEqual(await (await self.client.post('/desktop/api/computer', headers=headers)).json(),
                         {'state': 'asleep', 'mode': None, 'system_update': None})
        # ADR 0231: the base-series move notice for this owner; an unreadable one is not shown.
        asked = []
        self.watch.system_update = lambda owner: asked.append(owner) or {'status': 'pending', 'command': None}
        self.assertEqual((await (await self.client.post('/desktop/api/computer', headers=headers)).json())['system_update'],
                         {'status': 'pending', 'command': None})
        self.assertEqual(len(asked), 1)

        def unreadable(owner):
            raise ProviderDenied('unavailable')
        self.watch.system_update = unreadable
        self.assertIsNone((await (await self.client.post('/desktop/api/computer', headers=headers)).json())['system_update'])
        self.assertEqual((await self.client.post('/desktop/api/computer', headers={'Cookie': 'sessionid=' + self.cookie})).status, 403)
        self.assertEqual((await self.client.post('/desktop/api/computer', headers={'Origin': 'https://localhost:8443',
                                                                                  'Cookie': 'sessionid=forged'})).status, 403)

    async def test_status_names_the_running_bot_generation_or_idle(self):
        response = await self.client.post('/desktop/api/watch', headers=self.headers)
        self.assertEqual((response.status, await response.json()),
                         (200, {'state': 'available', 'generation': 3, 'run': self.run,
                                'conversation': self.conversation, 'mode': 'automated'}))
        self.assertTrue(self.writer.closed)  # the probe connection is released
        # A display that answered is not probed again for that generation; a
        # running bot whose display relay is not up yet is starting, not available.
        async def refused(state):
            raise OSError('refused')
        connect, self.watch.connect = self.watch.connect, refused
        self.assertEqual((await (await self.client.post('/desktop/api/watch', headers=self.headers)).json())['state'], 'available')
        self.state = {'state': 'running', 'boot_mode': 'automated', 'generation': 5}
        self.assertEqual((await (await self.client.post('/desktop/api/watch', headers=self.headers)).json())['state'], 'starting')
        self.watch.connect = connect
        self.state = {'state': 'running', 'boot_mode': 'automated', 'generation': 3}
        self.state = {'state': 'running', 'generation': 4}  # the desktop, not a bot
        response = await self.client.post('/desktop/api/watch', headers=self.headers)
        self.assertEqual((await response.json())['state'], 'available')
        self.state = {'state': 'stopped', 'boot_mode': 'automated', 'generation': 3}
        self.assertEqual((await (await self.client.post('/desktop/api/watch', headers=self.headers)).json())['state'], 'idle')
        # Outage, 2026-11-19: a capacity host that does not answer is unavailable, not a server error.
        def unanswered(owner):
            raise OSError('The capacity host did not answer computer.inspect.')
        kept, self.watch.inspect = self.watch.inspect, unanswered
        self.assertEqual((await self.client.post('/desktop/api/watch', headers=self.headers)).status, 503)
        self.watch.inspect = kept
        # Origin, cookie, and CSRF are required; nothing else identifies the owner.
        for headers in ({**self.headers, 'Origin': 'https://other.test'},
                        {**self.headers, 'Cookie': 'sessionid=unknown'},
                        {**self.headers, 'X-CSRFToken': 'wrong'}):
            response = await self.client.post('/desktop/api/watch', headers=headers)
            self.assertEqual(response.status, 403)
        self.assertTrue(all(owner == self.owner for owner in self.inspected))


    async def test_take_control_requires_login_csrf_and_exact_run_lookup(self):
        released = []
        async def release(owner):
            released.append(owner)
        self.watch.release_input = release
        response = await self.client.post('/desktop/api/take-control', headers=self.headers,
                                          json={'run': self.run})
        self.assertEqual((response.status, await response.json()), (200, {'state': 'pending'}))
        self.assertEqual(self.take_calls, [(self.cookie, self.owner, self.run)])
        # ADR 0110 (2026-11-14): the canceled run's shared step returns the member's input at once.
        self.assertEqual(released, [self.owner])
        for body in ({'run': self.run, 'owner': self.owner}, {'run': 'not-a-run'}, {}):
            response = await self.client.post('/desktop/api/take-control', headers=self.headers,
                                              json=body)
            self.assertEqual(response.status, 400)
        response = await self.client.post('/desktop/api/take-control',
            headers={**self.headers, 'X-CSRFToken': 'wrong'}, json={'run': self.run})
        self.assertEqual(response.status, 403)
        self.assertEqual(len(self.take_calls), 1)

    async def test_a_members_own_watch_probes_and_streams_with_no_audit_record(self):
        # ADR 0228 rule 1: a view-only watch of the member's own bot is not an audit event.
        with self.assertRaises(TypeError):
            mount_bot_watch(web.Application(), self.registry, 'https://localhost:8443', inspect=lambda owner: {},
                            endpoint=lambda state: '/unused', audit=FakeAudit())
        response = await self.client.post('/desktop/api/watch', headers=self.headers)
        self.assertEqual(response.status, 200)
        self.reader = asyncio.StreamReader()
        self.writer = FakeWriter()
        ws = await self.client.ws_connect('/desktop/watch-ws', headers=self.headers,
                                          protocols=('binary',))
        await self.handshake(ws)
        await ws.close()

    async def sent(self, data, expect=None):
        """Send a client message and wait until the relay has written it to the guest."""
        expect = data if expect is None else expect
        before = len(self.writer.data)
        await ws_send(self.ws, data)
        for _ in range(200):
            if len(self.writer.data) >= before + len(expect) and bytes(self.writer.data).endswith(expect):
                return
            await asyncio.sleep(.01)
        self.fail('relay did not forward the client message')

    async def binary(self, ws):
        while True:
            message = await ws.receive(timeout=2)
            if message.type != WSMsgType.TEXT:
                return message
            value = json.loads(message.data)
            self.assertEqual(set(value),{'type','x','y'})
            self.assertEqual(value['type'],'pointer-position')

    async def handshake(self, ws):
        self.ws = ws
        self.assertEqual((await self.binary(ws)).data, RFBFilter.VERSION)
        await self.sent(RFBFilter.VERSION)
        self.reader.feed_data(b'\x01\x01')
        self.assertEqual((await self.binary(ws)).data, b'\x01\x01')
        await self.sent(b'\x01')
        self.reader.feed_data(b'\0' * 4)
        self.assertEqual((await self.binary(ws)).data, b'\0' * 4)
        await self.sent(b'\x00', expect=b'\x01')
        self.reader.feed_data(SERVER_INIT)
        # The filter names the display itself; the guest's name never reaches the page.
        init = (await self.binary(ws)).data
        self.assertEqual(init[:20], SERVER_INIT[:20])
        self.assertNotIn(b'bot', init)

    async def test_relay_is_view_only_and_ends_with_the_generation(self):
        ws = await self.client.ws_connect('/desktop/watch-ws', headers=self.headers, protocols=('binary',))
        await self.handshake(ws)
        self.assertEqual(self.writer.data, RFBFilter.VERSION + b'\x01' + b'\x01')
        # The page asked for an exclusive session (ClientInit 0); a watcher is
        # always shared so it never evicts another viewer of the bot's screen.
        self.assertEqual(bytes(self.writer.data[-1:]), b'\x01')
        # A framebuffer request reaches the guest; key and pointer events do not.
        request = b'\x03\x01' + struct.pack('!HHHH', 0, 0, 1024, 768)
        await self.sent(request)
        await ws.send_bytes(b'\x04\x01\0\0' + struct.pack('!I', 65))
        await ws.send_bytes(b'\x05\x01' + struct.pack('!HH', 5, 5))
        update = b'\0\0\0\x01' + struct.pack('!HHHHi', 0, 0, 2, 1, 0) + b'\x80' * 8
        self.reader.feed_data(update)
        self.assertEqual((await ws.receive()).data, update)
        self.assertEqual(bytes(self.writer.data[-len(request):]), request)
        self.assertNotIn(b'\x04\x01', bytes(self.writer.data))
        # A second watcher for the same session is refused while one is open.
        with self.assertRaises(WSServerHandshakeError):
            await self.client.ws_connect('/desktop/watch-ws', headers=self.headers, protocols=('binary',))
        # A republished login (new registry revision, same identity) keeps the watch.
        self.registry.publish(dict(self.record))
        self.reader.feed_data(update)
        self.assertEqual((await asyncio.wait_for(ws.receive(), 5)).data, update)
        # The bot's generation retires: the watch closes and the writer with it.
        self.state = {'state': 'stopped', 'boot_mode': 'automated', 'generation': 3}
        message = await asyncio.wait_for(ws.receive(), 5)
        self.assertEqual(message.type, WSMsgType.CLOSE)
        self.assertTrue(self.writer.closed)
        self.assertEqual(self.watch.watchers, {})

    async def test_unknown_mode_or_unreachable_display_is_unavailable(self):
        self.state = {'state': 'running', 'boot_mode': 'unknown', 'generation': 4}
        with self.assertRaises(Exception) as caught:
            await self.client.ws_connect('/desktop/watch-ws', headers=self.headers, protocols=('binary',))
        self.assertIn('503', str(caught.exception))
        self.state = {'state': 'running', 'boot_mode': 'automated', 'generation': 3}

        async def unreachable(state):
            raise OSError('no relay')
        self.watch.connect = unreachable
        with self.assertRaises(Exception) as caught:
            await self.client.ws_connect('/desktop/watch-ws', headers=self.headers, protocols=('binary',))
        self.assertIn('503', str(caught.exception))
        self.assertEqual(self.watch.watchers, {})

    def test_watch_requires_its_host_callables(self):
        with self.assertRaises(ProviderDenied):
            BotWatch(self.registry, 'https://localhost:8443', 'sessionid', inspect=None, endpoint=lambda s: s)
