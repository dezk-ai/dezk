"""Application/protocol tests, not microVM or TLS qualification."""
import asyncio
import contextlib
import hashlib
import os
from pathlib import Path
import random
import struct
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import WSMsgType, WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

from .desktop_gateway import (AuthorityRegistry, Gateway, LoopAction, attach_loop_actions, create_app,
                              publication_server)
from .desktop_rfb import RFBFilter, RFBRejected
from .dispatch_queue import RetirementPending
from .firecracker import ProviderDenied
from .service_rpc import rpc


class FakeBackend:
    def __init__(self):
        self.opened, self.closed, self.events = [], [], []
        self.audit_available = True

    async def reserve(self, binding):
        if not self.audit_available:
            raise ProviderDenied('Audit unavailable.')
        self.events.append('reserve-admission-and-termination')
        return {'admission': str(uuid4()), 'termination': str(uuid4())}

    async def open(self, binding):
        self.opened.append(binding)
        return {'owner': binding['owner'], 'generation': 1, 'window': str(uuid4()),
                'deadline': time.monotonic() + 30, 'vsock_path': '/unused'}

    async def current(self, placement, binding):
        return True

    async def close(self, placement):
        self.closed.append(placement)
        return True

    async def close_channel(self, placement, claim):
        self.closed.append(('channel', placement))
        return {**{key: claim[key] for key in ('owner', 'generation', 'slot', 'kind')},
                'scope': 'channel', 'fenced': True}

    async def finish(self, reservation, stage, placement, confirmed):
        self.events.append((stage, confirmed))


class FakeWriter:
    def __init__(self):
        self.closed = False
        self.data = bytearray()

    def write(self, data):
        self.data.extend(data)

    async def drain(self):
        pass

    def close(self):
        self.closed = True


@contextlib.asynccontextmanager
async def monitor_held(gateway):
    """Hold the gateway monitor's own retirement until the block ends.

    Every 0.1 s the monitor closes each attachment that is revoked, closed or
    expired. On a loaded runner a tick can fall inside a test's patch of
    ``close`` or of a recovery hook, so that a call the monitor makes looks
    like a call that the code under test made. In the block the monitor sees
    every attachment as valid; every other caller gets the real check. While
    an attachment exists, the block starts after the monitor's next check, so
    no monitor close is then in progress."""
    monitor = next(task for task in asyncio.all_tasks()
                   if task.get_coro().__qualname__ == 'Gateway.monitor'
                   and task.get_coro().cr_frame.f_locals.get('self') is gateway)
    original, checked = gateway.valid, asyncio.Event()

    async def valid(attachment):
        if asyncio.current_task() is monitor:
            checked.set()
            return True
        return await original(attachment)
    with patch.object(gateway, 'valid', new=valid):
        if gateway.attachments:
            await asyncio.wait_for(checked.wait(), 30)
        yield


class DesktopGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.registry, self.backend = AuthorityRegistry(), FakeBackend()
        self.cookie, self.csrf = 'synthetic-session', 'csrf-value-at-least-16'
        self.record = {'session_digest': hashlib.sha256(self.cookie.encode()).hexdigest(),
                       'csrf': self.csrf, 'owner': {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')},
                       'epoch': 1, 'policy_revisions': {'subject': 1}, 'deadline': time.time() + 60}
        self.registry.publish(self.record)
        self.app = create_app(self.registry, self.backend, 'https://localhost:8443')
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.headers = {'Origin': 'https://localhost:8443', 'Cookie': 'sessionid=' + self.cookie,
                        'X-CSRFToken': self.csrf}
        self.writer = FakeWriter()

        async def connect_guest(placement):
            reader = asyncio.StreamReader()
            reader.feed_data(RFBFilter.VERSION)
            return reader, self.writer
        self.app['gateway'].connect_guest = connect_guest

    async def asyncTearDown(self):
        await self.client.close()

    async def ticket(self):
        response = await self.client.post('/desktop/api/ticket', json={}, headers=self.headers)
        self.assertEqual(response.status, 200)
        value = await response.json()
        self.assertEqual(set(value), {'ready', 'expires_in'})

    async def test_watch_cursor_is_bound_to_live_consumed_owner_and_generation(self):
        gateway = self.app['gateway']
        owner = self.record['owner']
        key = tuple(owner[name] for name in ('tenant', 'subject', 'workspace'))
        attachment = gateway.new_attachment(self.record)
        attachment.placement = {'generation': 7}
        gateway.owners[key] = attachment
        self.assertIsNone(gateway.watch_cursor(owner, 7))
        attachment.consumed = True
        self.assertIsNone(gateway.watch_cursor(owner, 7).x)
        attachment.pointer = (25, 40)
        self.assertEqual((gateway.watch_cursor(owner, 7).x, gateway.watch_cursor(owner, 7).y), (25, 40))
        for field in owner:
            self.assertIsNone(gateway.watch_cursor({**owner, field: str(uuid4())}, 7))
        self.assertIsNone(gateway.watch_cursor(owner, 8))
        attachment.expires = time.monotonic()-1
        self.assertIsNone(gateway.watch_cursor(owner, 7))
        attachment.expires = time.monotonic()+30
        attachment.closed = True
        self.assertIsNone(gateway.watch_cursor(owner, 7))

    async def test_manual_handoff_retires_only_the_exact_login_and_slot(self):
        await self.ticket()
        gateway = self.app['gateway']
        attachment = gateway.attachments[self.record['session_digest']]
        slot = str(uuid4())
        attachment.admission_claim = {
            'owner': self.record['owner'], 'generation': 1, 'slot': slot, 'kind': 'desktop'}
        claim = {'owner': self.record['owner'],
                 'session_digest': self.record['session_digest'],
                 'turn': str(uuid4()), 'generation': 1, 'slot': slot}
        with patch.object(gateway, 'close', new_callable=AsyncMock, return_value=True) as close:
            for changed in ({'slot': str(uuid4())},
                            {'session_digest': hashlib.sha256(b'other-login').hexdigest()},
                            {'generation': 2}):
                self.assertEqual(await gateway.handoff_manual({**claim, **changed}), 'absent')
            close.assert_not_awaited()
            self.assertEqual(await gateway.handoff_manual(claim), 'retired')
            close.assert_awaited_once_with(attachment)
        self.assertEqual(attachment.end_reason, 'handoff')
        with patch.object(gateway, 'close', new_callable=AsyncMock, return_value=False):
            self.assertEqual(await gateway.handoff_manual(claim), 'pending')
        with self.assertRaisesRegex(ProviderDenied, 'Invalid desktop handoff'):
            await gateway.handoff_manual({**claim, 'client_owner': self.record['owner']})

    async def test_second_login_can_handoff_only_its_owners_exact_desktop_slot(self):
        await self.ticket()
        gateway = self.app['gateway']
        holder = gateway.attachments[self.record['session_digest']]
        slot = str(uuid4())
        holder.admission_claim = {'owner': self.record['owner'], 'generation': 1,
                                  'slot': slot, 'kind': 'desktop'}
        second = {**self.record, 'session_digest': hashlib.sha256(b'second-login').hexdigest()}
        self.registry.publish(second)
        claim = {'owner': self.record['owner'], 'session_digest': second['session_digest'],
                 'turn': str(uuid4()), 'generation': 1, 'slot': slot}
        self.assertEqual(await gateway.handoff_manual({**claim, 'slot': str(uuid4())}), 'absent')
        other = {**second, 'session_digest': hashlib.sha256(b'other-owner').hexdigest(),
                 'owner': {**self.record['owner'], 'subject': str(uuid4())}}
        self.registry.publish(other)
        self.assertEqual(await gateway.handoff_manual({**claim, 'session_digest': other['session_digest']}), 'absent')
        with patch.object(gateway, 'close', new_callable=AsyncMock, return_value=False) as close:
            self.assertEqual(await gateway.handoff_manual(claim), 'pending')
            close.assert_awaited_once_with(holder)
        self.registry.revoke(second['session_digest'])
        with patch.object(gateway, 'close', new_callable=AsyncMock) as close:
            self.assertEqual(await gateway.handoff_manual(claim), 'absent')
            close.assert_not_awaited()
        self.registry.publish({**second, 'session_digest': hashlib.sha256(b'third-login').hexdigest()})
        claim['session_digest'] = hashlib.sha256(b'third-login').hexdigest()
        self.assertEqual(await gateway.handoff_manual(claim), 'retired')
        self.assertTrue(holder.confirmed)
        self.assertFalse(gateway.owners)
        self.assertEqual(await gateway.handoff_manual(claim), 'absent')

    async def test_explicit_ticket_takeover_fences_previous_login_before_open(self):
        await self.ticket()
        old_viewer = await self.client.ws_connect('/desktop/ws', headers=self.headers)
        self.assertEqual((await old_viewer.receive()).data, RFBFilter.VERSION)
        gateway = self.app['gateway']
        previous = gateway.attachments[self.record['session_digest']]
        second_cookie = 'second-login'
        second = {**self.record, 'session_digest': hashlib.sha256(second_cookie.encode()).hexdigest()}
        self.registry.publish(second)
        headers = {**self.headers, 'Cookie': 'sessionid=' + second_cookie}
        for body in ({}, {'takeover': False}, {'takeover': 1},
                     {'takeover': True, 'owner': self.record['owner']}):
            response = await self.client.post('/desktop/api/ticket', json=body, headers=headers)
            self.assertEqual(response.status, 409 if body == {} else 400)
            self.assertFalse(self.backend.closed)
        with patch.object(gateway, 'close', new_callable=AsyncMock, return_value=False):
            response = await self.client.post('/desktop/api/ticket', json={'takeover': True}, headers=headers)
        self.assertEqual(response.status, 503)
        self.assertIs(gateway.owners[tuple(self.record['owner'].values())], previous)
        self.assertEqual(len(self.backend.opened), 1)
        response = await self.client.post('/desktop/api/ticket', json={'takeover': True}, headers=headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(len(self.backend.closed), 1)
        self.assertNotIn(self.record['session_digest'], gateway.attachments)
        self.assertIn(second['session_digest'], gateway.attachments)
        self.assertNotEqual(gateway.attachments[second['session_digest']], previous)
        self.assertEqual((await asyncio.wait_for(old_viewer.receive(), 2)).type, WSMsgType.CLOSE)

    async def test_unavailable_admission_authority_returns_retryable_status_without_effects(self):
        gateway = self.app['gateway']
        with patch.object(gateway, 'new_attachment', side_effect=ProviderDenied('Authority unavailable.')):
            response = await self.client.post('/desktop/api/ticket', json={}, headers=self.headers)
        self.assertEqual(response.status, 503)
        self.assertFalse(self.backend.events)
        self.assertFalse(self.backend.opened)
        self.assertFalse(gateway.attachments)
        self.assertFalse(gateway.owners)
        await self.ticket()

    async def test_failed_websocket_upgrade_still_retires_guest_and_admission(self):
        await self.ticket()
        # A valid ticket does not make an ordinary GET a WebSocket upgrade.
        response = await self.client.get('/desktop/ws', headers=self.headers)
        self.assertEqual(response.status, 403)
        self.assertEqual(len(self.backend.closed), 1)
        self.assertTrue(self.writer.closed)
        self.assertFalse(self.app['gateway'].attachments)
        self.assertFalse(self.app['gateway'].owners)
        await self.ticket()

    async def test_readiness_denials_are_distinct_from_audit_failures_without_exposing_details(self):
        failures = (
            ('Prepared desktop authority is not ready.', 'host-readiness:ProviderDenied:readiness-pending'),
            ('Prepared desktop authority changed during admission.', 'host-readiness:ProviderDenied:readiness-changed'),
            ('Host service denied the operation.', 'audit-reserve:ProviderDenied:host-denied'),
            ('Interactive desktop requires a desktop generation.',
             'audit-reserve:ProviderDenied:desktop-generation-required'),
            ('private-content-sentinel /secret/host/path', 'audit-reserve:ProviderDenied:denied'),
        )
        for message, code in failures:
            with self.subTest(code=code):
                with patch.object(self.backend, 'reserve', side_effect=ProviderDenied(message)):
                    with self.assertLogs('workspaces.desktop_gateway', level='WARNING') as logs:
                        response = await self.client.post('/desktop/api/ticket', json={}, headers=self.headers)
                self.assertEqual(response.status, 503)
                self.assertEqual(await response.text(), 'Desktop admission unavailable.')
                self.assertEqual(len(logs.output), 1)
                self.assertTrue(logs.output[0].endswith('Desktop admission failed: ' + code))
                self.assertNotIn(message, logs.output[0])
                self.assertFalse(self.backend.opened)
                self.assertFalse(self.backend.events)
                self.assertFalse(self.app['gateway'].owners)

    async def test_origin_csrf_and_destination_selection_fail_before_admission(self):
        for override in ({'Origin': 'https://wrong.example'}, {'Origin': ''}, {'X-CSRFToken': ''}, {'Cookie': 'sessionid=unknown'}):
            response = await self.client.post('/desktop/api/ticket', json={}, headers={**self.headers, **override})
            self.assertEqual(response.status, 403)
        response = await self.client.post('/desktop/api/ticket', json={'host': '127.0.0.1'}, headers=self.headers)
        self.assertEqual(response.status, 400)
        self.assertFalse(self.backend.opened)
        # docs/editions.md: without a tool kind that gives a turn channel the gateway mounts none, and its publication
        # endpoint has no attached call. The suite of an extension checks the channel of its device tool kind.
        from testing.edition_test_support import no_extensions
        with no_extensions():
            app = create_app(self.registry, self.backend, 'https://localhost:8443')
        gateway = app['gateway']
        mounted = lambda app: {route.resource.canonical for route in app.router.routes()}
        self.assertEqual(getattr(gateway, 'loop_actions', {}), {})
        self.assertNotIn('/device/file/connect', mounted(app))
        with TemporaryDirectory() as root, unittest.mock.patch('workspaces.desktop_gateway.os.chown'):
            # The first endpoint takes this process as its own peer, and the second one as its second peer.
            first, second = Path(root) / 'authority.sock', Path(root) / 'second.sock'
            # Without a loop call that admits a second peer, an endpoint admits none, and its socket is 0600.
            private = Path(root) / 'private.sock'
            servers = [await publication_server(first, gateway, os.geteuid()),
                       await publication_server(private, gateway, os.geteuid() + 1, registry_uid=os.geteuid())]
            try:
                self.assertEqual(private.stat().st_mode & 0o777, 0o600)
                for request in ({'action': 'device.presence', 'devices': []},
                                {'action': 'device_file.publish', 'record': {}}):
                    for path in (first, private):
                        with self.assertRaises(ProviderDenied):
                            await asyncio.to_thread(rpc, path, request)
                # A part attaches a call that runs in the event loop of the gateway, with exactly its fields. The
                # second peer makes only a call that admits it.
                threads = []
                call = lambda request: threads.append(threading.get_ident()) or {'value': request['value']}
                fields = frozenset(('action', 'value'))
                attach_loop_actions(gateway, {'part.read': LoopAction(fields, call, second_peer=True),
                                              'part.write': LoopAction(fields, call),
                                              # A call with the name and fields of a core branch: the first peer
                                              # gets the core branch, and the second peer gets only this call.
                                              'app.visit.end': LoopAction(frozenset(('action', 'end')),
                                                                          lambda request: {'part': True}, second_peer=True)})
                servers.append(await publication_server(second, gateway, os.geteuid() + 1, registry_uid=os.geteuid()))
                self.assertEqual(second.stat().st_mode & 0o777, 0o660)
                self.assertEqual(await asyncio.to_thread(rpc, second, {'action': 'app.visit.end', 'end': {}}), {'part': True})
                with self.assertRaises(ProviderDenied):
                    await asyncio.to_thread(rpc, first, {'action': 'app.visit.end', 'end': {}})
                for path, action, admitted in ((first, 'part.read', True), (first, 'part.write', True),
                                               (second, 'part.read', True), (second, 'part.write', False),
                                               (second, 'publish', False)):
                    with self.subTest(path=path.name, action=action):
                        request = {'action': action, 'value': 7}
                        if admitted:
                            self.assertEqual(await asyncio.to_thread(rpc, path, request), {'value': 7})
                        else:
                            with self.assertRaises(ProviderDenied):
                                await asyncio.to_thread(rpc, path, request)
                for path in (first, second):
                    with self.assertRaises(ProviderDenied):
                        await asyncio.to_thread(rpc, path, {'action': 'part.read', 'value': 7, 'more': 1})
                self.assertEqual(threads, [threading.get_ident()] * 3)
                for malformed in ({'part.read': LoopAction(fields, call)}, {'part.other': call},
                                  {'part.other': LoopAction(frozenset(('value',)), call)},
                                  {'part.other': LoopAction(fields, call, second_peer=1)}):
                    with self.assertRaises(ProviderDenied):
                        attach_loop_actions(gateway, malformed)
                self.assertEqual(set(gateway.loop_actions), {'part.read', 'part.write', 'app.visit.end'})
                # The endpoint has no branch for a former renewal operation, which no gateway gave.
                gateway.authority_operation = AsyncMock(return_value={'renewed': True})
                with self.assertRaises(ProviderDenied):
                    await asyncio.to_thread(rpc, first, {'action': 'renewal_status'})
                gateway.authority_operation.assert_not_awaited()
            finally:
                for server in servers:
                    server.close()
                    await server.wait_closed()

    async def test_single_use_ticket_and_session_binding(self):
        await self.ticket()
        other = {**self.record, 'session_digest': hashlib.sha256(b'other').hexdigest(),
                 'owner': {**self.record['owner'], 'subject': str(uuid4())}}
        self.registry.publish(other)
        with self.assertRaises(WSServerHandshakeError):
            await self.client.ws_connect('/desktop/ws', headers={**self.headers, 'Cookie': 'sessionid=other'})
        ws = await self.client.ws_connect('/desktop/ws', headers=self.headers)
        message = await ws.receive(timeout=2)
        self.assertEqual(message.data, RFBFilter.VERSION)
        with self.assertRaises(WSServerHandshakeError):
            await self.client.ws_connect('/desktop/ws', headers=self.headers)
        await ws.close()
        await asyncio.sleep(.15)
        self.assertTrue(self.backend.closed)
        self.assertTrue(self.writer.closed)

    async def test_foreign_and_missing_desktop_objects_are_indistinguishable(self):
        """M1 exit audit row 2: a swapped identifier fails within and across
        tenants with the same public result as a missing one, and in the same
        time. Each foreign party holds a real published session; the ticket
        under attack is the owner's."""
        import statistics
        await self.ticket()
        same_tenant = {**self.record, 'session_digest': hashlib.sha256(b'same-tenant').hexdigest(),
                       'owner': {**self.record['owner'], 'subject': str(uuid4()), 'workspace': str(uuid4())}}
        other_tenant = {**self.record, 'session_digest': hashlib.sha256(b'other-tenant').hexdigest(),
                        'owner': {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}}
        self.registry.publish(same_tenant)
        self.registry.publish(other_tenant)
        parties = {'same-tenant': 'sessionid=same-tenant', 'other-tenant': 'sessionid=other-tenant',
                   'missing': 'sessionid=' + uuid4().hex, 'garbage': 'sessionid=' + 'x' * 300}
        upgrade = {'Connection': 'Upgrade', 'Upgrade': 'websocket', 'Sec-WebSocket-Version': '13',
                   'Sec-WebSocket-Key': 'dGhlIHNhbXBsZSBub25jZQ=='}
        results = {}

        async def attempt(name):
            # The websocket upgrade: the ticket is the owner's; nobody else may consume it.
            started = time.perf_counter()
            response = await self.client.get('/desktop/ws', headers={**self.headers, 'Cookie': parties[name], **upgrade})
            body = await response.read()
            elapsed = time.perf_counter() - started
            results.setdefault(name, set()).add((response.status, body, tuple(sorted(
                k for k in response.headers if k.lower() not in ('date', 'content-length', 'server')))))
            return elapsed

        # One untimed round first, so that no path pays a first-call cost
        # (connection set-up, code and cache warm-up) inside the measurement.
        for name in parties:
            await attempt(name)
        # Each round times every party once, in a new order, so that a load
        # burst on a shared CI runner falls on the parties of one round alike
        # and no party has a fixed position. The statistic is the median, over
        # rounds, of the difference between a party and the missing object in
        # the same round. A real lookup difference is in every round, so it
        # moves this median; a load burst in some rounds does not.
        order, differences = random.Random(192), {name: [] for name in parties if name != 'missing'}
        for _ in range(40):
            names = list(parties)
            order.shuffle(names)
            timings = {name: await attempt(name) for name in names}
            for name in differences:
                differences[name].append(timings[name] - timings['missing'])
        # One public result for every party, identical to a missing object. (A
        # party's own status endpoint answers about that party, not about the
        # owner's ticket, and is not an identifier a caller can swap.)
        self.assertEqual(len({frozenset(v) for v in results.values()}), 1, results)
        self.assertEqual(next(iter(results['missing']))[0], 403)
        # The owner's ticket is untouched by the attempts.
        ws = await self.client.ws_connect('/desktop/ws', headers=self.headers)
        self.assertEqual((await ws.receive(timeout=2)).data, RFBFilter.VERSION)
        await ws.close()
        # Timing: a foreign party's attempt costs the same as a missing
        # object's attempt, within a bound that no lookup difference reaches.
        medians = {name: statistics.median(values) for name, values in differences.items()}
        for median in medians.values():
            self.assertLess(abs(median), 0.005, medians)

    async def test_expired_ticket_and_audit_outage_deny(self):
        self.backend.audit_available = False
        response = await self.client.post('/desktop/api/ticket', json={}, headers=self.headers)
        self.assertEqual(response.status, 503)
        self.assertFalse(self.backend.opened)
        self.backend.audit_available = True
        await self.ticket()
        self.app['gateway'].attachments[self.record['session_digest']].expires = time.monotonic() - 1
        with self.assertRaises(WSServerHandshakeError):
            await self.client.ws_connect('/desktop/ws', headers=self.headers)
        self.assertEqual(len(self.backend.closed), 1)

    async def test_revoke_closes_display_and_fences(self):
        await self.ticket()
        ws = await self.client.ws_connect('/desktop/ws', headers=self.headers)
        await ws.receive(timeout=2)
        self.registry.revoke(self.record['session_digest'])
        message = await ws.receive(timeout=2)
        self.assertIn(message.type, (WSMsgType.CLOSE, WSMsgType.CLOSED))
        self.assertTrue(self.backend.closed)
        self.assertEqual(self.backend.closed[0]['owner'], self.record['owner'])
        self.assertEqual(self.backend.closed[0]['generation'], 1)
        self.assertEqual(self.backend.events[0], 'reserve-admission-and-termination')
        self.assertIn(('termination', True), self.backend.events)
        denied = await self.client.post('/desktop/api/ticket', json={}, headers=self.headers)
        self.assertEqual(denied.status, 403)
        await ws.close()

    async def test_exclusive_admission_and_explicit_release(self):
        await self.ticket()
        response = await self.client.post('/desktop/api/ticket', json={}, headers=self.headers)
        self.assertEqual(response.status, 409)
        response = await self.client.post('/desktop/api/release', json={}, headers=self.headers)
        self.assertEqual(await response.json(), {'released': True})
        self.assertEqual(len(self.backend.closed), 1)

    async def test_revoked_session_may_only_reconcile_its_exact_closed_attachment(self):
        await self.ticket()
        gateway = self.app['gateway']
        attachment = gateway.attachments[self.record['session_digest']]
        attachment.closed = True
        attachment.confirmed = False
        await self.enterAsyncContext(monitor_held(gateway))
        self.registry.revoke(self.record['session_digest'])
        with patch.object(gateway, 'close', new=AsyncMock(return_value=True)) as close:
            response = await self.client.post('/desktop/api/release', json={}, headers=self.headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {'released': True})
        close.assert_awaited_once_with(attachment)

    async def test_revoked_session_replays_only_its_existing_terminal_receipt(self):
        await self.ticket()
        gateway = self.app['gateway']
        response = await self.client.post('/desktop/api/release', json={}, headers=self.headers)
        self.assertEqual(response.status, 200)
        self.assertIn(self.record['session_digest'], gateway.release_receipts)
        await self.enterAsyncContext(monitor_held(gateway))
        self.registry.revoke(self.record['session_digest'])
        with patch.object(gateway, 'close', wraps=gateway.close) as close:
            response = await self.client.post('/desktop/api/release', json={}, headers=self.headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {'released': True})
        close.assert_not_awaited()

    async def test_terminal_receipt_expires_and_is_bound_to_its_origin(self):
        await self.ticket()
        gateway = self.app['gateway']
        response = await self.client.post('/desktop/api/release', json={}, headers=self.headers)
        self.assertEqual(response.status, 200)
        receipt = gateway.release_receipts[self.record['session_digest']]
        self.assertEqual(receipt['origin'], self.headers['Origin'])
        self.registry.revoke(self.record['session_digest'])
        receipt['expires'] = time.monotonic() - 1
        response = await self.client.post('/desktop/api/release', json={}, headers=self.headers)
        self.assertEqual(response.status, 403)
        self.assertNotIn(self.record['session_digest'], gateway.release_receipts)

    async def test_terminal_receipt_cache_refuses_growth_past_its_bound(self):
        await self.ticket()
        gateway = self.app['gateway']
        response = await self.client.post('/desktop/api/release', json={}, headers=self.headers)
        self.assertEqual(response.status, 200)
        other = gateway.new_attachment({**self.record, 'session_digest': 'b' * 64})
        other.release_origin = self.headers['Origin']
        with patch('workspaces.desktop_gateway.MAX_RELEASE_RECEIPTS', 1):
            gateway.record_release_receipt(other)
        self.assertEqual(set(gateway.release_receipts), {self.record['session_digest']})

    async def test_revoked_active_or_mismatched_release_cannot_enter_reconciliation(self):
        await self.ticket()
        gateway = self.app['gateway']
        attachment = gateway.attachments[self.record['session_digest']]
        await self.enterAsyncContext(monitor_held(gateway))
        self.registry.revoke(self.record['session_digest'])
        with patch.object(gateway, 'close', new=AsyncMock(return_value=True)) as close:
            for headers in (
                    self.headers,
                    {**self.headers, 'X-CSRFToken': 'wrong-csrf-value-at-least-16'},
                    {**self.headers, 'Origin': 'https://wrong.example'}):
                response = await self.client.post('/desktop/api/release', json={}, headers=headers)
                self.assertEqual(response.status, 403)
        close.assert_not_awaited()
        self.assertIs(gateway.attachments[self.record['session_digest']], attachment)

    async def test_successor_session_cannot_reconcile_predecessor_attachment(self):
        await self.ticket()
        gateway = self.app['gateway']
        predecessor = gateway.attachments[self.record['session_digest']]
        predecessor.closed = True
        predecessor.confirmed = False
        await self.enterAsyncContext(monitor_held(gateway))
        self.registry.revoke(self.record['session_digest'])
        successor_cookie = 'successor-session'
        successor = {
            **self.record,
            'session_digest': hashlib.sha256(successor_cookie.encode()).hexdigest(),
            'csrf': 'successor-csrf-at-least-16',
            'epoch': 2,
        }
        self.registry.publish(successor)
        headers = {
            'Origin': self.headers['Origin'],
            'Cookie': 'sessionid=' + successor_cookie,
            'X-CSRFToken': successor['csrf'],
        }
        with patch.object(gateway, 'close', wraps=gateway.close) as close:
            response = await self.client.post('/desktop/api/release', json={}, headers=headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.json(), {'released': True})
        close.assert_not_awaited()
        self.assertIs(gateway.attachments[self.record['session_digest']], predecessor)

    async def test_same_digest_successor_evicts_and_rejects_predecessor_receipt(self):
        await self.ticket()
        gateway = self.app['gateway']
        response = await self.client.post('/desktop/api/release', json={}, headers=self.headers)
        self.assertEqual(response.status, 200)
        predecessor_receipt = gateway.release_receipts[self.record['session_digest']]
        successor = {**self.record, 'csrf': 'successor-csrf-at-least-16', 'epoch': 2}
        self.registry.publish(successor)
        successor_headers = {**self.headers, 'X-CSRFToken': successor['csrf']}
        response = await self.client.post('/desktop/api/ticket', json={}, headers=successor_headers)
        self.assertEqual(response.status, 200)
        self.assertNotIn(self.record['session_digest'], gateway.release_receipts)
        successor_attachment = gateway.attachments[self.record['session_digest']]
        await self.enterAsyncContext(monitor_held(gateway))
        self.registry.revoke(self.record['session_digest'])
        gateway.release_receipts[self.record['session_digest']] = predecessor_receipt
        with patch.object(gateway, 'close', new=AsyncMock(return_value=True)) as close:
            response = await self.client.post('/desktop/api/release', json={}, headers=self.headers)
        self.assertEqual(response.status, 403)
        close.assert_not_awaited()
        self.assertIs(gateway.attachments[self.record['session_digest']], successor_attachment)


class DesktopCleanupRetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'scripts'), *sys.path]):
            from desktop_runtime import GatewayBackend
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.binding = {'owner': self.owner, 'session_digest': 'a' * 64,
                        'deadline': time.time() + 60}
        self.state = {'owner': self.owner, 'generation': 3, 'state': 'running'}
        self.adapter = GatewayBackend.__new__(GatewayBackend)
        def stopped(owner, generation):
            self.assertEqual(generation, self.state['generation'])
            self.state['state'] = 'stopped'
            return dict(self.state)
        self.adapter.store = SimpleNamespace(
            inspect=lambda owner: dict(self.state),
            stop=Mock(side_effect=ProviderDenied('Synthetic cleanup failure.')))
        self.adapter.backend = SimpleNamespace(
            running=lambda state: self.state['state'] != 'stopped',
            retirement_confirmed=Mock(return_value=False))
        self.stop_success = stopped
        self.adapter.finish = Mock()
        def retire(claim):
            if self.state['state'] != 'stopped':
                raise ProviderDenied('Retirement unconfirmed.')
            return True
        self.admission = SimpleNamespace(retire=Mock(side_effect=retire))
        self.gateway = Gateway(AuthorityRegistry(), self.adapter, 'https://example.test',
                               'sessionid', admission=self.admission)
        self.attachment = self.gateway.new_attachment(self.binding)
        self.attachment.placement = {**self.state, 'window': str(uuid4())}
        self.attachment.admission_claim = {
            'owner': self.owner, 'slot': str(uuid4()), 'generation': 3, 'kind': 'desktop'}
        self.attachment.open_attempted = True
        self.attachment.reservation = {'termination': str(uuid4())}
        self.gateway.attachments[self.binding['session_digest']] = self.attachment
        self.owner_key = tuple(self.owner[key] for key in ('tenant', 'subject', 'workspace'))
        self.gateway.owners[self.owner_key] = self.attachment

    async def test_retry_finishes_failed_host_cleanup_before_releasing_owner(self):
        self.assertFalse(await self.gateway.close(self.attachment))
        self.assertIn(self.owner_key, self.gateway.owners)
        self.adapter.store.stop.side_effect = self.stop_success
        self.assertTrue(await self.gateway.close(self.attachment))
        self.assertEqual(self.adapter.store.stop.call_count, 2)
        self.assertEqual(self.state['state'], 'stopped')
        self.assertFalse(self.gateway.owners)
        self.assertFalse(self.gateway.attachments)
        # Cleanup retries do not rewrite the already recorded uncertain audit.
        self.adapter.finish.assert_called_once_with(
            self.attachment.reservation, 'termination', self.attachment.placement, False)

    async def test_completed_cleanup_retries_lagging_admission_fence_proof(self):
        self.adapter.store.stop.side_effect = self.stop_success
        proof_attempts = 0
        def retire(claim):
            nonlocal proof_attempts
            self.assertEqual(claim['owner'], self.owner)
            self.assertEqual(claim['generation'], 3)
            self.assertEqual(self.state['state'], 'stopped')
            self.assertFalse(self.adapter.backend.running(self.state))
            proof_attempts += 1
            if proof_attempts == 1:
                raise RetirementPending('Retirement proof is still converging.')
            return True
        self.admission.retire.side_effect = retire
        self.assertTrue(await self.gateway.close(self.attachment))
        self.assertEqual(self.admission.retire.call_count, 2)
        self.assertFalse(self.gateway.owners)
        self.assertFalse(self.gateway.attachments)
        self.adapter.finish.assert_called_once_with(
            self.attachment.reservation, 'termination', self.attachment.placement, True)

    async def test_retry_cannot_stop_a_successor_or_release_without_independent_proof(self):
        self.assertFalse(await self.gateway.close(self.attachment))
        self.state['generation'] = 4
        self.adapter.store.stop.reset_mock()
        self.assertFalse(await self.gateway.close(self.attachment))
        self.adapter.store.stop.assert_not_called()
        self.adapter.backend.retirement_confirmed.assert_called_once_with(self.state, 3)
        self.assertIn(self.owner_key, self.gateway.owners)
        self.assertIn(self.binding['session_digest'], self.gateway.attachments)
        self.adapter.finish.assert_called_once()


class RFBFilterTests(unittest.TestCase):
    def ready(self, **options):
        filtering = RFBFilter(**options)
        pixel = struct.pack('!BBBBHHHBBB3x', 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
        messages = [('server', RFBFilter.VERSION), ('client', RFBFilter.VERSION),
                    ('server', b'\x01\x01'), ('client', b'\x01'), ('server', b'\0' * 4),
                    ('client', b'\x01'), ('server', struct.pack('!HH', 1024, 768) + pixel + struct.pack('!I', 4) + b'name')]
        for direction, message in messages:
            output = b''.join(filtering.feed(direction, bytes([byte])) for byte in message)
            self.assertTrue(output)
        return filtering

    def test_fragmented_handshake_raw_pixels_and_novnc_negotiation(self):
        filtering = self.ready()
        # noVNC 1.7 requests little-endian RGB; wayvnc init normally advertises BGR.
        pixel = struct.pack('!BBBBHHHBBB3x', 32, 24, 0, 1, 255, 255, 255, 0, 8, 16)
        self.assertEqual(filtering.feed('client', b'\0' * 4 + pixel), b'\0' * 4 + pixel)
        encodings = b'\x02\0\0\x03' + struct.pack('!iii', 7, -308, 0)
        output = b''.join(filtering.feed('client', bytes([byte])) for byte in encodings)
        self.assertEqual(output, b'\x02\0\0\x01' + struct.pack('!i', 0))
        update = b'\0\0\0\x01' + struct.pack('!HHHHi', 0, 0, 2, 1, 0) + b'\x80' * 8
        self.assertEqual(b''.join(filtering.feed('server', bytes([byte])) for byte in update), update)

    def cursor_peer(self, **options):
        peer = self.ready(**options)
        offered = b'\x02\0\0\x03' + struct.pack('!iii', 7, -239, 0)
        selected = peer.feed('client', offered)
        expected = (0,) if options.get('view_only') and not options.get('cursor_shapes') else (0, -239)
        self.assertEqual(selected, b'\x02\0' + struct.pack('!H', len(expected))
                         + struct.pack('!' + 'i' * len(expected), *expected))
        return peer

    def test_cursor_shapes_are_fragment_safe_and_preserve_mask_padding(self):
        # The wire peer is the fake for the ADR 0019 guest/gateway seam.
        for width, height, x, y in ((9, 3, 8, 2), (256, 256, 255, 255), (0, 0, 0, 0)):
            body = b'\xa5' * (width * height * 4 + ((width + 7) // 8) * height)
            cursor = struct.pack('!HHHHi', x, y, width, height, -239) + body
            update = b'\0\0\0\x01' + cursor
            for split in (0, 1, 4, 10, 15, len(update)-1, len(update)):
                with self.subTest(width=width, split=split):
                    peer = self.cursor_peer()
                    self.assertEqual(peer.feed('server', update[:split])
                                     + peer.feed('server', update[split:]), update)
                    self.assertIsNone(peer.updating)

    def test_watch_cursor_shapes_never_enable_pointer_or_key_input(self):
        peer = self.cursor_peer(view_only=True, cursor_shapes=True)
        pointer = b'\x05\x01' + struct.pack('!HH', 20, 30)
        key = b'\x04\x01\0\0' + struct.pack('!I', 65)
        self.assertEqual(peer.feed('client', pointer+key), b'')
        self.assertIsNone(peer.last_pointer)
        update = b'\0\0\0\x01' + struct.pack('!HHHHi', 0,0,0,0,-239)
        self.assertEqual(peer.feed('server', update), update)

    def test_cursor_invalid_dimensions_hotspots_and_unnegotiated_shapes_fail(self):
        for width, height, x, y in ((257, 1, 0, 0), (1, 257, 0, 0), (0, 1, 0, 0),
                                    (1, 0, 0, 0), (8, 8, 8, 0), (8, 8, 0, 8), (0, 0, 1, 0)):
            with self.subTest(width=width, height=height, x=x, y=y), self.assertRaises(RFBRejected):
                self.cursor_peer().feed('server', b'\0\0\0\x01'
                    + struct.pack('!HHHHi', x, y, width, height, -239))
        for peer in (self.ready(), self.cursor_peer(view_only=True)):
            with self.assertRaises(RFBRejected):
                peer.feed('server', b'\0\0\0\x01' + struct.pack('!HHHHi', 0, 0, 0, 0, -239))

    def test_cursor_body_waits_for_complete_payload_and_shares_update_bound(self):
        peer = self.cursor_peer()
        header = b'\0\0\0\x01' + struct.pack('!HHHHi', 0, 0, 9, 2, -239)
        self.assertEqual(peer.feed('server', header + b'\0' * 75), header[:4])
        self.assertEqual(peer.feed('server', b'\0'), header[4:] + b'\0' * 76)
        peer = self.cursor_peer()
        peer.MAX_BUFFER = 32
        with self.assertRaises(RFBRejected):
            peer.feed('server', b'\0\0\0\x01' + struct.pack('!HHHHi', 0, 0, 9, 2, -239))
        peer = self.cursor_peer()
        peer.feed('client', b'\x02\0\0\x01' + struct.pack('!i', 0))
        with self.assertRaises(RFBRejected):
            peer.feed('server', b'\0\0\0\x01' + struct.pack('!HHHHi', 0, 0, 0, 0, -239))

    def test_view_only_consumes_input_but_passes_updates_both_ways(self):
        """Watching a bot's screen: key and pointer events stop here, frames flow."""
        filtering = self.ready(view_only=True)
        key, pointer = b'\x04\x01\0\0' + struct.pack('!I', 65), b'\x05\x01' + struct.pack('!HH', 10, 10)
        self.assertEqual(filtering.feed('client', key + pointer), b'')
        self.assertEqual(filtering.input_events, 2)
        request = b'\x03\x01' + struct.pack('!HHHH', 0, 0, 1024, 768)
        self.assertEqual(filtering.feed('client', request), request)
        update = b'\0\0\0\x01' + struct.pack('!HHHHi', 0, 0, 2, 1, 0) + b'\x80' * 8
        self.assertEqual(filtering.feed('server', update), update)
        interactive = self.ready()
        self.assertEqual(interactive.feed('client', key), key)
        # ADR 0110 (2026-11-14): an agent step locks a live interactive stream. The key and button the
        # member holds are released into the guest, their own release is dropped, and input returns.
        down = b'\x05\x01' + struct.pack('!HH', 10, 10)
        self.assertEqual(interactive.feed('client', down), down)
        from .desktop_gateway import Attachment
        owner = {'tenant': 't', 'subject': 's', 'workspace': 'w'}
        gateway = Gateway(AuthorityRegistry(), Mock(), 'https://example.test', 'session')
        attachment = Attachment({'owner': owner})
        attachment.filter, attachment.placement = interactive, {'generation': 3}
        attachment.writer = SimpleNamespace(write=Mock(), drain=AsyncMock())
        attachment.ws = SimpleNamespace(send_str=AsyncMock())
        gateway.owners[('t', 's', 'w')] = attachment
        run = str(uuid4())

        async def step():
            held = await gateway.input_lock(owner, 3, True, time.time() + 60, run)
            self.assertEqual(interactive.feed('client', b'\x04\0\0\0' + struct.pack('!I', 65) + down), b'')
            self.assertEqual(interactive.release_input(), b'')
            returned = await gateway.input_lock(owner, 3, False, time.time() + 60)
            with patch('workspaces.desktop_gateway.INPUT_LOCK_GRACE_SECONDS', 0):
                await gateway.input_lock(owner, 3, True, time.time())
                await asyncio.sleep(0.05)
            return held, returned
        self.assertEqual(asyncio.run(step()), ({'held': True, 'attached': True}, {'held': False, 'attached': True}))
        attachment.writer.write.assert_called_with(
            struct.pack('!BBxxI', 4, 0, 65) + struct.pack('!BBHH', 5, 0, 10, 10))
        self.assertEqual(attachment.writer.write.call_count, 1)
        self.assertFalse(interactive.view_only)
        self.assertEqual(interactive.feed('client', key), key)
        self.assertEqual([call.args[0] for call in attachment.ws.send_str.call_args_list],
                         ['{"type": "input-lock", "held": true, "run": "%s"}' % run, '{"type": "input-lock", "held": false}',
                          '{"type": "input-lock", "held": true}', '{"type": "input-lock", "held": false}'])
        self.assertEqual(asyncio.run(gateway.input_lock({**owner, 'workspace': 'x'}, 3, True, time.time())),
                         {'held': True, 'attached': False})
        for held, run_key in (('yes', None), (True, 'not-a-run')):
            with self.assertRaises(ProviderDenied):
                asyncio.run(gateway.input_lock(owner, 3, held, time.time(), run_key))
        # Take control returns the member's input at once.
        asyncio.run(gateway.input_lock(owner, 3, True, time.time() + 60, run))
        self.assertTrue(asyncio.run(gateway.release_input_lock(owner)))
        self.assertFalse(interactive.view_only)
        self.assertFalse(asyncio.run(gateway.release_input_lock(owner)))

    def test_clipboard_file_transfer_and_oversized_frames_rejected(self):
        for direction, data in (('client', b'\x07'), ('server', b'\x04'),
                                ('server', b'\0\0\0\x01' + struct.pack('!HHHHi', 0, 0, 65535, 65535, 0))):
            with self.subTest(direction=direction, data=data), self.assertRaises(RFBRejected):
                self.ready().feed(direction, data)
        with self.assertRaises(RFBRejected):
            self.ready().feed('server', b'x' * (RFBFilter.MAX_BUFFER + 1))

    def test_guest_selection_reaches_only_interactive_desktop_without_ending_display(self):
        selection = b'https://example.test/private-selection'
        notice = b'\x03\0\0\0' + struct.pack('!i', len(selection)) + selection
        update = b'\0\0\0\x01' + struct.pack('!HHHHi', 0, 0, 2, 1, 0) + b'\x80' * 8
        for view_only in (False, True):
            for split in range(len(notice) + 1):
                with self.subTest(view_only=view_only, split=split):
                    filtering = self.ready(view_only=view_only)
                    output = filtering.feed('server', notice[:split])
                    output += filtering.feed('server', notice[split:] + update)
                    self.assertEqual(output, update if view_only else notice + update)
                    self.assertEqual(filtering.buffers['server'], b'')
                    pointer = struct.pack('!BBHH', 5, 1, 30, 40)
                    self.assertEqual(filtering.feed('client', pointer), b'' if view_only else pointer)

    def test_guest_selection_bound_and_extended_clipboard_denial(self):
        for length in (0, RFBFilter.MAX_SELECTION):
            filtering = self.ready()
            notice = b'\x03\0\0\0' + struct.pack('!i', length) + b'x' * length
            self.assertEqual(filtering.feed('server', notice + b'\x02'), notice + b'\x02')
        for length in (-1, -2147483648, RFBFilter.MAX_SELECTION + 1, 2147483647):
            with self.subTest(length=length), self.assertRaises(RFBRejected):
                self.ready().feed('server', b'\x03\0\0\0' + struct.pack('!i', length))
        with self.assertRaises(RFBRejected):
            self.ready().feed('server', b'\x03\x01\0\0' + struct.pack('!i', 0))

    def test_client_text_paste_is_bounded_and_view_only_cannot_write(self):
        text = b'example clipboard text'
        paste = b'\x06\0\0\0' + struct.pack('!i', len(text)) + text
        for view_only in (False, True):
            for split in range(len(paste) + 1):
                with self.subTest(view_only=view_only, split=split):
                    filtering = self.ready(view_only=view_only)
                    output = filtering.feed('client', paste[:split])
                    output += filtering.feed('client', paste[split:])
                    self.assertEqual(output, b'' if view_only else paste)
                    self.assertEqual(filtering.input_events, 1)
        key = b'\x04\x01\0\0' + struct.pack('!I', 0x76)
        self.assertEqual(self.ready().feed('client', paste + key), paste + key)
        for length in (-1, -2147483648, RFBFilter.MAX_SELECTION + 1):
            with self.subTest(length=length), self.assertRaises(RFBRejected):
                self.ready().feed('client', b'\x06\0\0\0' + struct.pack('!i', length))
        with self.assertRaises(RFBRejected):
            self.ready().feed('client', b'\x06\x01\0\0' + struct.pack('!i', 0))


class AuthorityOffLoopTests(unittest.IsolatedAsyncioTestCase):
    """A node authority check is a socket call; every attached desktop shares
    the gateway's event loop, so the call must not stall it."""

    def gateway(self, registry):
        gateway = Gateway.__new__(Gateway)
        gateway.registry = registry
        return gateway

    async def test_a_blocking_registry_answers_while_the_loop_keeps_running(self):
        class SlowNodeRegistry:
            blocking = True

            def current(self, binding):
                time.sleep(.3)  # a slow node reader
                return True

        ticks = 0

        async def stream():
            nonlocal ticks
            for _ in range(10):
                await asyncio.sleep(.02)
                ticks += 1

        answer, _ = await asyncio.gather(self.gateway(SlowNodeRegistry()).registry_call('current', {}), stream())
        self.assertIs(answer, True)
        self.assertEqual(ticks, 10)  # the other stream ran during the check

    async def test_the_in_process_registry_stays_on_the_loop(self):
        registry = AuthorityRegistry()
        with patch('asyncio.to_thread') as to_thread:
            self.assertFalse(await self.gateway(registry).registry_call('current', {'session_digest': 'a' * 64,
                                                                                      '_revision': 1}))
        to_thread.assert_not_called()

    def test_the_node_registry_is_marked_blocking(self):
        from .desktop_node_authority import NodeDesktopAuthority
        self.assertIs(NodeDesktopAuthority.blocking, True)
