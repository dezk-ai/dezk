"""The inbound app edge against fake guests and wakes (ADR 0138); not an edge qualification."""

import asyncio
import os
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from aiohttp import ClientConnectionError, web
from aiohttp.test_utils import AioHTTPTestCase, TestClient, TestServer

from .app_contract import app_id_digest, new_app_id
from .app_edge import AppEdge, client_address, response_body
from testing.app_fake import FakeAppGuest, FakeAppWake
from .app_registry import AppRegistry
from .firecracker import ProviderDenied
from .rate_limit import TokenBuckets


class FakeAudit:
    def __init__(self):
        self.records, self.refuse = [], False

    def reserve(self, record, method, client_class, attempt, visit=None):
        if self.refuse:
            raise ProviderDenied('Audit full.')
        base = {'app': record['app'], 'method': method, 'client': client_class,
                'member': visit['member'] if visit is not None else None}
        self.records.append(('reserved', base))
        return base

    def finish(self, base, outcome, assurance):
        self.records.append((outcome, {**base, 'assurance': assurance}))


def http_app(status=200, body=b'ok', headers=(), seen=None, delay=0.0, chunked=False):
    async def handler(reader, writer):
        head = await reader.readuntil(b'\r\n\r\n')
        length = 0
        for line in head.split(b'\r\n'):
            if line.lower().startswith(b'content-length:'):
                length = int(line.split(b':', 1)[1])
        content = await reader.readexactly(length) if length else b''
        if seen is not None:
            seen.append((head.decode('latin-1'), content))
        await asyncio.sleep(delay)
        lines = [f'HTTP/1.1 {status} X'] + [f'{name}: {value}' for name, value in headers]
        if chunked:
            lines.append('Transfer-Encoding: chunked')
            payload = b''.join(b'%x\r\n%s\r\n' % (len(part), part) for part in (body[:2], body[2:]) if part)
            payload += b'0\r\n\r\n'
        else:
            lines.append(f'Content-Length: {len(body)}')
            payload = body
        writer.write(('\r\n'.join(lines) + '\r\n\r\n').encode() + payload)
        await writer.drain()
        writer.close()
    return handler


class AppEdgeTests(AioHTTPTestCase):
    async def get_application(self):
        self.registry, self.guest, self.wake, self.audit = AppRegistry(), FakeAppGuest(), FakeAppWake(), FakeAudit()
        self.touched = []
        self.edge = AppEdge(self.registry, self.guest, self.wake, self.audit,
                            touch=lambda owner, generation: self.touched.append((owner['workspace'], generation)))
        app = web.Application()
        self.edge.mount(app)
        self.platform = []

        async def platform(request):
            self.platform.append(request.path)
            return web.Response(text='platform')
        app.router.add_route('*', '/{path:.*}', platform)
        self.tenant, self.app_id = str(uuid4()), new_app_id()
        self.record = {'schema': 1, 'app': str(uuid4()), 'revision': 1, 'state': 'active',
                       'owner': {'tenant': self.tenant, 'subject': str(uuid4()), 'workspace': str(uuid4())},
                       'id_digest': app_id_digest(self.app_id), 'port': 8080, 'command': ['python3', 'app.py'],
                       'cwd': '', 'name': 'Notes'}
        self.registry.publish(self.record)
        return app

    async def asyncTearDown(self):
        await self.guest.close()
        await super().asyncTearDown()

    def path(self, tail='/'):
        return f'/{self.tenant}/{self.app_id}{tail}'

    async def finished(self, count):
        """The edge records an outcome just after the response; wait for `count` outcomes.

        The limit only stops a hung test; the wait ends when the outcome is recorded.
        """
        deadline = asyncio.get_running_loop().time() + 60
        while asyncio.get_running_loop().time() < deadline:
            if sum(1 for outcome, _ in self.audit.records if outcome != 'reserved') >= count:
                return self.audit.records
            await asyncio.sleep(0.01)
        return self.audit.records

    async def test_forwards_without_platform_credentials_and_forces_the_sandbox(self):
        seen = []
        self.guest.serve(8080, http_app(headers=[('Set-Cookie', 'sessionid=evil; Domain=example.com'),
                                                 ('Content-Security-Policy', 'default-src *'),
                                                 ('Location', '/login')], seen=seen))
        response = await self.client.get(self.path('/notes?x=1'), headers={
            'Cookie': 'sessionid=platform-secret', 'X-Forwarded-For': '6.6.6.6', 'X-CSRFToken': 't'})
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.text(), 'ok')
        self.assertNotIn('Set-Cookie', response.headers)
        self.assertTrue(response.headers['Content-Security-Policy'].startswith('sandbox '))
        self.assertEqual(response.headers['Location'], self.path('/login'))
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        head = seen[0][0]
        self.assertTrue(head.startswith('GET /notes?x=1 HTTP/1.1\r\n'))
        self.assertNotIn('platform-secret', head)
        self.assertNotIn('6.6.6.6', head)
        self.assertNotIn('X-CSRFToken', head)
        self.assertIn(f'X-Forwarded-Prefix: /{self.tenant}/{self.app_id}', head)
        self.assertEqual(self.platform, [])
        self.assertEqual([outcome for outcome, _ in await self.finished(1)], ['reserved', 'succeeded'])
        self.assertNotIn(self.app_id, repr(self.audit.records))
        self.assertIn('pl=10', self.audit.records[-1][1]['assurance'])
        # ADR 0288: the edge enforces the app policy, and keeps each report's directive and
        # blocked origin alone; the guest never sees a report.
        host = response.url.host + (f':{response.url.port}' if response.url.port else '')
        policy = response.headers['Content-Security-Policy']
        self.assertNotIn('Content-Security-Policy-Report-Only', response.headers)
        self.assertIn(f"script-src https://{host}{self.path('/')} 'unsafe-inline';", policy)
        self.assertTrue(policy.endswith(f"; report-uri {self.path('/.dezk/csp-report')}"))
        body = b'{"csp-report": {"effective-directive": "script-src-elem", "blocked-uri": "https://cdn.example.com/x.js?d=secret"}}'
        with self.assertLogs('workspaces.app_edge', 'WARNING') as logged:
            for _ in range(2):
                report = await self.client.post(self.path('/.dezk/csp-report'), data=body,
                                                headers={'Content-Type': 'application/csp-report', 'Origin': 'null'})
                self.assertEqual(report.status, 204)
        self.assertEqual(len(logged.output), 1)
        self.assertIn('script-src-elem https://cdn.example.com', logged.output[0])
        self.assertNotIn('secret', logged.output[0])
        self.assertNotIn(self.app_id, logged.output[0])
        self.assertEqual(list(self.edge.reports.values()), [2])
        self.assertEqual(len(seen), 1)
        # A browser checks only the host of a redirect, so the edge refuses one to another platform path.
        self.guest.serve(8080, http_app(status=302, headers=[('Location', f'https://{host}/account/')], seen=seen))
        refused = await self.client.get(self.path('/go'), allow_redirects=False)
        self.assertEqual((refused.status, 'Location' in refused.headers), (502, False))
        self.assertTrue((await self.finished(2))[-1][1]['assurance'].startswith('redirect-refused;s=502;'))

    async def test_post_body_chunked_response_and_null_origin(self):
        seen = []
        self.guest.serve(8080, http_app(body=b'chunked-body', chunked=True, seen=seen))
        response = await self.client.post(self.path('/api'), data=b'{"a":1}', headers={'Origin': 'null'})
        self.assertEqual(await response.read(), b'chunked-body')
        self.assertEqual(response.headers['Access-Control-Allow-Origin'], 'null')
        self.assertEqual(seen[0][1], b'{"a":1}')
        preflight = await self.client.options(self.path('/api'), headers={
            'Origin': 'null', 'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'content-type'})
        self.assertEqual(preflight.status, 204)
        self.assertEqual(preflight.headers['Access-Control-Allow-Headers'], 'content-type')
        self.assertEqual(len(seen), 1)
        # A signed, prefixed or spaced size never reaches read(-1).
        chunked = [('Transfer-Encoding', 'chunked')]
        for headers, value in ((chunked, b'-1\r\nabc'), (chunked, b'+2\r\nab\r\n0\r\n\r\n'),
                               (chunked, b'0x2\r\nab\r\n0\r\n\r\n'), (chunked, b'1_0\r\n'),
                               ([('Content-Length', '-1')], b'abc'), ([('Content-Length', '+2')], b'ab')):
            reader = asyncio.StreamReader()
            reader.feed_data(value)
            reader.feed_eof()
            blocks = []
            with self.subTest(headers=headers, value=value), self.assertRaises(ValueError):
                async for block in response_body(reader, headers, 200, 'GET'):
                    blocks.append(block)
            self.assertEqual(blocks, [])

    async def test_unknown_other_tenant_and_stopped_apps_look_the_same(self):
        self.guest.serve(8080, http_app())
        responses = [await self.client.get(f'/{self.tenant}/{new_app_id()}/'),
                     await self.client.get(f'/{uuid4()}/{self.app_id}/')]
        self.registry.publish({**self.record, 'state': 'stopped', 'revision': 2})
        responses.append(await self.client.get(self.path()))
        self.assertEqual({(response.status, await response.text()) for response in responses}, {(404, 'Not found.')})
        self.assertEqual(self.guest.opened, [])
        self.assertEqual(self.platform, [])

    async def test_bare_link_redirects_under_the_prefix(self):
        response = await self.client.get(f'/{self.tenant}/{self.app_id}', allow_redirects=False)
        self.assertEqual((response.status, response.headers['Location']), (308, self.path('/')))
        # With an app origin, a public link lives only on the app host, which serves nothing else.
        with patch.dict(os.environ, {'DEZK_APP_ORIGIN': 'https://bad.example.test:8443'}):
            with self.assertRaisesRegex(ProviderDenied, 'Invalid app origin'):
                AppEdge(AppRegistry(), self.guest, self.wake, self.audit)
        with patch.dict(os.environ, {'DEZK_APP_ORIGIN': 'https://apps.example.test'}):
            edge = AppEdge(self.registry, self.guest, self.wake, self.audit)
        app = web.Application()
        edge.mount(app)
        app.router.add_route('*', '/{path:.*}', lambda request: web.Response(text='platform'))
        tenant, company_id = self.tenant, new_app_id()
        self.registry.publish({**self.record, 'schema': 2, 'visibility': 'company', 'app': str(uuid4()),
                               'id_digest': app_id_digest(company_id)})
        self.guest.serve(8080, http_app())
        apps = {'Host': 'apps.example.test'}
        async with TestClient(TestServer(app)) as client:
            moved = await client.post(self.path('/notes?x=1'), allow_redirects=False)
            bare = await client.get(f'/{tenant}/{self.app_id}', allow_redirects=False)
            served = await client.get(self.path('/notes'), headers=apps)
            answers = [(moved.status, moved.headers.get('Location')), (bare.status, bare.headers.get('Location')),
                       (served.status, await served.text())]
            for path in (f'/{tenant}/{company_id}/', '/accounts/login/', '/'):
                response = await client.get(path, headers=apps, allow_redirects=False)
                answers.append((response.status, await response.text()))
            platform = await client.get('/accounts/login/')
            answers.append((platform.status, await platform.text()))
        self.assertEqual(answers, [
            (308, 'https://apps.example.test' + self.path('/notes?x=1')),
            (308, f'https://apps.example.test/{tenant}/{self.app_id}'), (200, 'ok'),
            (404, 'Not found.'), (404, 'Not found.'), (404, 'Not found.'), (200, 'platform')])

    async def test_only_platform_pages_may_frame_an_app(self):
        self.guest.serve(8080, http_app())
        response = await self.client.get(self.path(), headers={'Sec-Fetch-Dest': 'iframe'})
        self.assertEqual((response.status, await response.read()), (200, b'ok'))
        self.assertIn("; frame-ancestors 'self'; default-src 'none';", response.headers['Content-Security-Policy'])
        # A platform page never runs an app path as script; the app's own opaque pages still may.
        for site, dest, status in (('same-origin', 'script', 404), ('same-origin', 'worker', 404),
                                   ('cross-site', 'script', 200), ('same-origin', 'image', 200)):
            with self.subTest(site=site, dest=dest):
                response = await self.client.get(self.path('/x.js'), headers={'Sec-Fetch-Site': site, 'Sec-Fetch-Dest': dest})
                self.assertEqual(response.status, status)
        from .app_contract import CLIENT_BURST as burst, CLIENT_RATE as rate
        from .rate_limit import TokenBuckets as buckets
        self.edge.client_buckets = buckets(rate, burst)  # the checks above spent the client's burst
        self.wake.refuse = 'asleep'
        response = await self.client.get(self.path(), headers={'Sec-Fetch-Dest': 'iframe'})
        self.assertEqual(response.status, 503)
        self.assertTrue(response.headers['Content-Security-Policy'].endswith("; frame-ancestors 'self'"))
        self.wake.refuse = None
        # No visit, another app's visit, a foreign session, an expired visit, or a page
        # of its own all fail before the guest; a visit forwards with the visitor's identity.
        import hashlib, time
        from .app_contract import new_visit_code, visit_digest
        seen = []
        self.guest.serve(8080, http_app(headers=[('Location', '/next')], seen=seen))
        company = {**self.record, 'schema': 2, 'visibility': 'company', 'revision': 2}
        self.registry.publish(company)
        code, other = new_visit_code(), new_visit_code()
        member, session = str(uuid4()), 'platform-session'
        # A colleague's visit carries the app's standing wake.
        self.registry.publish_visit({'schema': 1, 'visit_digest': visit_digest(code), 'app': company['app'],
                                     'member': member, 'name': 'Ann Lee', 'email': 'ann@example.com',
                                     'session_digest': hashlib.sha256(session.encode()).hexdigest(),
                                     'expires_at': int(time.time()) + 3600, 'wake': 'b' * 64})
        framed = {'Sec-Fetch-Dest': 'iframe'}
        for path, headers in ((self.path('/'), framed), (self.path(f'/~{other}/'), framed),
                              (self.path(f'/~{code}/'), {**framed, 'Cookie': 'sessionid=someone-else'})):
            with self.subTest(path=path[-30:]):
                self.assertEqual((await self.client.get(path, headers=headers)).status, 404)
        self.assertEqual((await self.client.get(self.path(f'/~{code}/'), headers={'Sec-Fetch-Dest': 'document'})).status, 403)
        bare = await self.client.get(self.path(f'/~{code}'), headers=framed, allow_redirects=False)
        self.assertEqual((bare.status, bare.headers['Location']), (308, self.path(f'/~{code}/')))
        self.assertEqual(seen, [])
        response = await self.client.get(self.path(f'/~{code}/notes?x=1'), headers={
            **framed, 'Cookie': f'sessionid={session}', 'X-Dezk-Member-Email': 'boss@example.com'})
        self.assertEqual((response.status, response.headers['Location']), (200, self.path(f'/~{code}/next')))
        head = seen[0][0]
        self.assertTrue(head.startswith('GET /notes?x=1 HTTP/1.1\r\n'))
        self.assertIn('X-Dezk-Member-Name: Ann Lee', head)
        self.assertIn('X-Dezk-Member-Email: ann@example.com', head)
        self.assertNotIn('boss@example.com', head)
        self.assertNotIn('X-Dezk-App-Owner', head)
        self.assertNotIn('b' * 64, head)
        self.assertEqual(self.wake.standing[-1], 'b' * 64)
        # Open standing_wake reads only a colleague's visit; without extensions, a public record
        # carries no standing wake.
        from testing.edition_test_support import as_open_edition
        from .app_edge import standing_wake
        with as_open_edition():
            self.assertEqual((standing_wake({'wake': 'b' * 64}, {'visibility': 'public', 'wake': 'c' * 64}),
                              standing_wake({'wake': ''}, {'visibility': 'public', 'wake': 'c' * 64}),
                              standing_wake(None, {'visibility': 'public', 'wake': 'c' * 64}),
                              standing_wake(None, {'visibility': 'company', 'wake': 'c' * 64})),
                             ('b' * 64, None, None, None))
        self.assertIn('X-Dezk-App-Access: edit', head)
        self.assertIn(f'X-Forwarded-Prefix: {self.path(f"/~{code}")}', head)
        self.assertIn(member, [base['member'] for _, base in await self.finished(1)])
        # Shared to view, a visitor who is not the owner only reads; the edge refuses the rest itself.
        self.registry.publish({**company, 'schema': 3, 'access': 'view', 'revision': 3})
        visitor = {**framed, 'Cookie': f'sessionid={session}'}
        for method, headers in (('POST', visitor), ('DELETE', visitor), ('PUT', visitor),
                                ('GET', {**visitor, 'Upgrade': 'websocket', 'Connection': 'Upgrade'})):
            with self.subTest(method=method, upgrade='Upgrade' in headers):
                refused = await self.client.request(method, self.path(f'/~{code}/notes'), headers=headers, data=b'{}')
                self.assertEqual((refused.status, await refused.text()), (403, 'This app is shared to view only.'))
        self.assertEqual(len(seen), 1)
        # The edge answers a viewer's CORS preflight itself, so the browser gets the refusal above.
        asked = await self.client.options(self.path(f'/~{code}/notes'), headers={
            **visitor, 'Access-Control-Request-Method': 'POST', 'Origin': 'null'})
        self.assertEqual(asked.status, 204)
        refused = await self.client.post(self.path(f'/~{code}/notes'), headers={**visitor, 'Origin': 'null'}, data=b'{}')
        self.assertEqual((refused.status, refused.headers.get('Access-Control-Allow-Origin')), (403, 'null'))
        self.assertEqual(len(seen), 1)
        self.assertEqual((await self.client.get(self.path(f'/~{code}/notes'), headers=visitor)).status, 200)
        self.assertIn('X-Dezk-App-Access: view', seen[1][0])
        self.assertEqual(self.registry.end_visits({'by': 'member', 'value': member}), {'ended': 1})
        self.assertEqual((await self.client.get(self.path(f'/~{code}/'), headers=framed)).status, 404)
        self.assertEqual(len(seen), 2)
        # The owner (2026-11-12): a public app shared to view still lets its owner edit through the owner's visit;
        # its link alone reads, and a visit path that is not the owner's opens nothing.
        self.registry.publish({**company, 'schema': 3, 'visibility': 'public', 'access': 'view', 'revision': 4})
        from .app_contract import APP_BURST, APP_RATE, CLIENT_BURST, CLIENT_RATE
        from .app_edge import TokenBuckets
        # This test has spent the app's burst; fresh buckets keep the check about access, not rate.
        self.edge.app_buckets, self.edge.client_buckets = TokenBuckets(APP_RATE, APP_BURST), TokenBuckets(CLIENT_RATE, CLIENT_BURST)
        mine = new_visit_code()
        self.registry.publish_visit({'schema': 1, 'visit_digest': visit_digest(mine), 'app': company['app'],
                                     'member': member, 'name': 'Ann Lee', 'email': 'ann@example.com', 'owner': True,
                                     'session_digest': hashlib.sha256(session.encode()).hexdigest(),
                                     'expires_at': int(time.time()) + 3600})
        self.assertEqual((await self.client.post(self.path(f'/~{mine}/notes'), headers=visitor, data=b'{}')).status, 200)
        self.assertIn('X-Dezk-App-Owner: 1', seen[2][0])
        self.assertIn('X-Dezk-App-Access: edit', seen[2][0])
        self.assertEqual((await self.client.post(self.path('/notes'), headers=framed, data=b'{}')).status, 403)
        self.assertEqual((await self.client.get(self.path(f'/~{other}/'), headers=framed)).status, 404)
        self.assertEqual(len(seen), 3)


    async def test_a_framed_request_for_a_refusing_app_gets_the_edge_page(self):
        self.guest.serve(8080, http_app(body=b'secret page', headers=[('X-Frame-Options', 'DENY')]))
        response = await self.client.get(self.path(), headers={'Sec-Fetch-Dest': 'iframe'})
        body = await response.read()
        self.assertEqual(response.status, 200)
        self.assertNotIn(b'secret page', body)
        self.assertIn(b'Open it in a new tab', body)
        self.assertTrue((await self.finished(1))[-1][1]['assurance'].startswith('frame-refused;'))
        response = await self.client.get(self.path(), headers={'Sec-Fetch-Dest': 'document'})
        self.assertEqual(await response.read(), b'secret page')
        self.assertIn("; frame-ancestors 'none'; default-src 'none';", response.headers['Content-Security-Policy'])
        self.assertNotIn('X-Frame-Options', response.headers)

    async def test_limits_answer_without_contacting_the_guest(self):
        self.guest.serve(8080, http_app())
        response = await self.client.post(self.path('/'), data=b'x' * (1024 * 1024 + 1))
        self.assertEqual(response.status, 413)
        # A held clock: the bucket refills at 5 tokens per second, so a loaded
        # runner that took over 0.2 s between the two requests refilled it.
        self.edge.client_buckets = TokenBuckets(5, 1, clock=lambda: 0.0)
        self.assertEqual((await self.client.get(self.path())).status, 200)
        self.assertEqual((await self.client.get(self.path())).status, 429)
        self.assertEqual(len(self.guest.opened), 1)

    async def test_audit_unavailable_forwards_nothing(self):
        self.guest.serve(8080, http_app())
        self.audit.refuse = True
        self.assertEqual((await self.client.get(self.path())).status, 503)
        self.assertEqual(self.guest.opened, [])

    async def test_asleep_or_refused_guest_is_503_with_retry_after(self):
        self.wake.refuse = 'asleep'
        response = await self.client.get(self.path())
        self.assertEqual((response.status, response.headers['Retry-After']), (503, '30'))
        self.wake.refuse = None
        response = await self.client.get(self.path())
        self.assertEqual(response.status, 503)
        self.assertEqual(self.audit.records[-1][1]['assurance'].split(';')[0], 'guest')
        # The app's time starts when its computer is ready; A timeout is 503 with the edge's
        # own text, since the front replaces a 504; a start that outlasts WAKE_SECONDS is asleep.
        from unittest import mock
        with mock.patch('workspaces.app_edge.WAKE_SECONDS', 0.8), mock.patch('workspaces.app_edge.REQUEST_SECONDS', 0.6):
            self.wake.asleep, self.wake.wake_seconds = True, 0.4
            self.guest.generation = self.wake.generation + 1
            self.guest.serve(8080, http_app(delay=0.35))
            response = await self.client.get(self.path())
            self.assertEqual((response.status, await response.text()), (200, 'ok'))
            self.guest.serve(8080, http_app(delay=1.5))
            response = await self.client.get(self.path())
            self.assertEqual((response.status, response.headers['Retry-After']), (503, '30'))
            self.assertIn('did not answer in time', await response.text())
            self.assertIn('~/.app-logs/8080.log', await response.text())
            records = await self.finished(4)
            self.assertEqual(records[-1][1]['assurance'].split(';')[:2], ['timeout', 's=503'])
            self.wake.asleep, self.wake.wake_seconds = True, 1.5
            response = await self.client.get(self.path())
            self.assertEqual(response.status, 503)
            self.assertEqual(await response.text(), 'Temporarily unavailable.')


    async def test_stopping_the_app_ends_an_open_request(self):
        received, disconnected = asyncio.Event(), asyncio.Event()
        remaining = []

        async def pending(reader, writer):
            try:
                await reader.readuntil(b'\r\n\r\n')
                received.set()
                remaining.append(await reader.read())
            finally:
                writer.close()
                await writer.wait_closed()
                disconnected.set()

        self.guest.serve(8080, pending)
        request = asyncio.ensure_future(self.client.get(self.path()))
        try:
            await asyncio.wait_for(received.wait(), 2)
            self.assertTrue(self.edge.tasks)
            started = asyncio.get_running_loop().time()
            self.registry.publish({**self.record, 'state': 'stopped', 'revision': 2})
            with self.assertRaises(ClientConnectionError):
                response = await asyncio.wait_for(request, 2)
                await asyncio.wait_for(response.read(), 2)
            self.assertLess(asyncio.get_running_loop().time() - started, 2)
            await asyncio.wait_for(disconnected.wait(), 2)
            self.assertEqual(remaining, [b''])
            self.assertEqual(self.edge.tasks, {})
        finally:
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)


    async def test_a_first_dropped_connection_is_retried_once_for_get_only(self):
        connections = []
        answer = http_app(body=b'second')

        async def flaky(reader, writer):
            connections.append(1)
            if len(connections) == 1:
                await reader.readuntil(b'\r\n\r\n')
                writer.close()  # an app that is still starting drops this one
                return
            await answer(reader, writer)
        self.guest.serve(8080, flaky)
        response = await self.client.get(self.path())
        self.assertEqual((response.status, await response.read()), (200, b'second'))
        self.assertEqual(len(connections), 2)
        self.assertTrue((await self.finished(1))[-1][1]['assurance'].startswith('ok-retried;'))
        connections.clear()
        response = await self.client.post(self.path('/api'), data=b'{}')
        self.assertEqual(response.status, 502)
        self.assertEqual(len(connections), 1)
        self.assertTrue((await self.finished(2))[-1][1]['assurance'].startswith('no-response;'))

    async def test_a_websocket_is_carried_both_ways_and_audited(self):
        from .app_websocket import BINARY, CLOSE, TEXT, accept_for, encode, read_message
        seen = []

        async def echo(reader, writer):
            head = (await reader.readuntil(b'\r\n\r\n')).decode('latin-1')
            seen.append(head)
            key = next(line.split(':', 1)[1].strip() for line in head.split('\r\n')
                       if line.lower().startswith('sec-websocket-key:'))
            writer.write(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                          f'Sec-WebSocket-Accept: {accept_for(key)}\r\n\r\n').encode())
            await writer.drain()
            while True:
                opcode, payload = await read_message(reader)
                if opcode == CLOSE:
                    writer.write(encode(CLOSE, payload, mask=False))
                    await writer.drain()
                    writer.close()
                    return
                writer.write(encode(opcode, b'echo:' + payload, mask=False))
                await writer.drain()
        self.guest.serve(8080, echo)
        ws = await self.client.ws_connect(self.path('/live'), headers={'Origin': 'null', 'Cookie': 'sessionid=secret'})
        await ws.send_str('hi')
        self.assertEqual(await ws.receive_str(timeout=5), 'echo:hi')
        await ws.send_bytes(b'\x00\x01')
        self.assertEqual(await ws.receive_bytes(timeout=5), b'echo:\x00\x01')
        await ws.close()
        for _ in range(100):
            if self.audit.records and self.audit.records[-1][0] != 'reserved':
                break
            await asyncio.sleep(0.02)
        self.assertNotIn('secret', seen[0])
        self.assertTrue(seen[0].startswith('GET /live HTTP/1.1\r\n'))
        self.assertIn('Sec-WebSocket-Version: 13', seen[0])
        outcome, record = self.audit.records[-1]
        self.assertEqual((outcome, record['method']), ('succeeded', 'WS'), record['assurance'])
        self.assertIn('up=4;', record['assurance'])

    async def test_a_refused_handshake_and_other_upgrades_answer_without_a_socket(self):
        self.guest.serve(8080, http_app())
        response = await self.client.get(self.path(), headers={'Upgrade': 'websocket', 'Connection': 'Upgrade',
                                                                'Sec-WebSocket-Key': 'x', 'Sec-WebSocket-Version': '13'})
        self.assertEqual(response.status, 502)
        response = await self.client.get(self.path(), headers={'Upgrade': 'h2c', 'Connection': 'Upgrade'})
        self.assertEqual(response.status, 501)


class EdgeHelpersTests(TestCase):
    def test_the_front_header_is_trusted_only_from_loopback(self):
        class Request:
            def __init__(self, remote, header):
                self.remote, self.headers = remote, {'CF-Connecting-IP': header}
        front = 'CF-Connecting-IP'
        self.assertEqual(str(client_address(Request('127.0.0.1', '203.0.113.9'), front)), '203.0.113.9')
        self.assertEqual(str(client_address(Request('198.51.100.7', '203.0.113.9'), front)), '198.51.100.7')
        self.assertIsNone(client_address(Request('127.0.0.1', 'not-an-address'), front))
        # With the setting unset, a forged header changes nothing.
        self.assertIsNone(client_address(Request('127.0.0.1', '203.0.113.9'), None))
        self.assertEqual(str(client_address(Request('198.51.100.7', '203.0.113.9'), None)), '198.51.100.7')

    def test_token_buckets_refill_and_stay_bounded(self):
        now = [0.0]
        buckets = TokenBuckets(10, 2, limit=2, clock=lambda: now[0])
        self.assertTrue(buckets.take('a'))
        self.assertTrue(buckets.take('a'))
        self.assertFalse(buckets.take('a'))
        now[0] = 0.1
        self.assertTrue(buckets.take('a'))
        self.assertTrue(buckets.take('b'))
        self.assertFalse(buckets.take('c'))
        now[0] = 10
        self.assertTrue(buckets.take('c'))


class ChatHostKeepAliveTests(TestCase):
    def test_touch_restarts_only_the_matching_sessions_idle_bound(self):
        import sys, time
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(root / 'scripts'))
        try:
            from chat_host import ChatHost
        finally:
            sys.path.pop(0)
        host = object.__new__(ChatHost)
        host.session = None
        self.assertFalse(host.touch_session(3))
        host.session = {'generation': 3, 'idle_since': 0.0}
        self.assertFalse(host.touch_session(4))
        self.assertEqual(host.session['idle_since'], 0.0)
        self.assertTrue(host.touch_session(3))
        self.assertGreater(host.session['idle_since'], time.monotonic() - 5)


class HostWakeTests(TestCase):
    def owner(self):
        return {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}

    def test_running_answers_without_a_wake(self):
        from .app_edge import HostWake
        requests = []
        wake = HostWake(lambda owner: {'state': 'running', 'generation': 4}, lambda owner: {'session_digest': 'x'},
                        lambda owner, login, app: requests.append(app))
        self.assertEqual(asyncio.run(wake.ensure_running(self.owner(), 'a')), 4)
        self.assertEqual(requests, [])

    def test_no_sign_in_wakes_nothing(self):
        from .app_contract import AppUnavailable
        from .app_edge import HostWake
        requests = []
        wake = HostWake(lambda owner: {'state': 'stopped'}, lambda owner: None,
                        lambda owner, login, app: requests.append(app))
        with self.assertRaises(AppUnavailable) as caught:
            asyncio.run(wake.ensure_running(self.owner(), 'a'))
        self.assertEqual((caught.exception.reason, requests), ('asleep', []))
        # A colleague's visit carries the app's standing wake. A new one may not have
        # reached the owner's chat host yet, so its refused request is tried again.
        states = iter([{'state': 'stopped'}, {'state': 'running', 'generation': 9}])

        def request(owner, login, app):
            requests.append(login['session_digest'])
            if len(requests) == 1:
                raise ProviderDenied('App wake sign-in unavailable.')
        wake = HostWake(lambda owner: next(states), lambda owner: None, request, interval=0)
        self.assertEqual(asyncio.run(wake.ensure_running(self.owner(), 'a', 's' * 64)), 9)
        self.assertEqual(requests, ['s' * 64, 's' * 64])

    def test_a_wake_is_requested_and_awaited(self):
        from .app_edge import HostWake
        states = iter([{'state': 'stopped'}, {'state': 'starting'}, {'state': 'running', 'generation': 7}])
        requests = []
        wake = HostWake(lambda owner: next(states), lambda owner: {'session_digest': 'x'},
                        lambda owner, login, app: requests.append((login['session_digest'], app)), interval=0)
        self.assertEqual(asyncio.run(wake.ensure_running(self.owner(), 'app-1')), 7)
        self.assertEqual(requests, [('x', 'app-1')])


    def test_an_unreadable_wake_state_counts_as_still_waking(self):
        from .app_contract import AppUnavailable
        from .app_edge import HostWake
        now = [0.0]

        def clock():
            now[0] += 10
            return now[0]

        def broken(owner):
            raise OSError('queue unavailable')
        with self.assertRaises(AppUnavailable):
            asyncio.run(HostWake(lambda owner: {'state': 'running', 'generation': 3}, lambda owner: None,
                                 lambda owner, login, app: None, pending=broken, clock=clock,
                                 interval=0).ensure_running(self.owner(), 'a'))

    def test_a_refused_wake_or_a_timeout_is_asleep(self):
        from .app_contract import AppUnavailable
        from .app_edge import HostWake

        def refuse(owner, login, app):
            raise ProviderDenied('App wake sign-in unavailable.')
        with self.assertRaises(AppUnavailable):
            asyncio.run(HostWake(lambda owner: {'state': 'stopped'}, lambda owner: {'session_digest': 'x'},
                                 refuse).ensure_running(self.owner(), 'a'))
        now = [0.0]

        def clock():
            now[0] += 10
            return now[0]
        with self.assertRaises(AppUnavailable):
            asyncio.run(HostWake(lambda owner: {'state': 'stopped'}, lambda owner: {'session_digest': 'x'},
                                 lambda owner, login, app: None, clock=clock, interval=0).ensure_running(self.owner(), 'a'))


class StartFailureTests(TestCase):
    def test_a_failed_start_names_the_apps_log(self):
        from .app_edge import unavailable
        response = unavailable('start', 8090)
        self.assertEqual(response.status, 503)
        self.assertIn('~/.app-logs/8090.log', response.text)
        self.assertIn('Ask the agent that made it to start it again.', response.text)
        self.assertEqual(unavailable('asleep', 8090).status, 503)


class ChatRuntimeReadinessTests(TestCase):
    """The runtime's readiness rule for app requests."""

    def test_a_workspace_without_a_chat_host_is_not_ready(self):
        import sys
        from pathlib import Path
        from types import SimpleNamespace
        scripts = str(Path(__file__).resolve().parents[1] / 'scripts')
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        from chat_runtime import app_wake_pending
        owner = {'workspace': 'w-1'}
        self.assertTrue(app_wake_pending({}, owner))
        self.assertTrue(app_wake_pending({'w-1': SimpleNamespace(app_wake_pending=lambda: True)}, owner))
        self.assertFalse(app_wake_pending({'w-1': SimpleNamespace(app_wake_pending=lambda: False)}, owner))
