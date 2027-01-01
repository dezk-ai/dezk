"""The shell edge replaces recovery addresses before the fake HTTP upstream."""
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aiohttp import web
from aiohttp import ClientSession, UnixConnector
from aiohttp.test_utils import TestClient, TestServer

from scripts.desktop_edge import mount_shell


class RecoveryEdgeTests(IsolatedAsyncioTestCase):
    async def test_only_recovery_posts_allow_the_existing_host_rpc_budget(self):
        original = ClientSession.request
        observed = []

        def capture(session, method, url, **options):
            timeout = options.get('timeout', session.timeout)
            observed.append((method, url, timeout.total, timeout.sock_read))
            return original(session, method, url, **options)

        with patch.object(ClientSession, 'request', capture):
            for method, path in [('POST', '/workspace/recover'), ('GET', '/workspace/recover'),
                                 ('POST', '/workspace/recover-extra'), ('POST', '/accounts/login/')]:
                response = await self.client.request(method, path)
                self.assertEqual(response.status, 200)
                await response.read()
        upstream = [entry for entry in observed if str(entry[1]).startswith(str(self.upstream.make_url('/')))]
        self.assertEqual([entry[2] for entry in upstream], [95, 10, 10, 10])
        self.assertEqual(upstream[0][3], 95)

    async def asyncSetUp(self):
        async def observe(request):
            # The CSRF rejection marker, and a value the edge must not pass.
            marker = {'/csrf-refused': '1', '/csrf-other': 'yes'}.get(request.path)
            return web.json_response(dict(request.headers), headers={'X-CSRF-Failure': marker} if marker else None)

        upstream = web.Application()
        upstream.router.add_route('*', '/{path:.*}', observe)
        self.upstream = TestServer(upstream)
        await self.upstream.start_server()
        self.addAsyncCleanup(self.upstream.close)
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        edge = web.Application()
        mount_shell(edge, str(self.upstream.make_url('/')), self.directory.name,
                    trusted_client_header='CF-Connecting-IP')
        self.client = TestClient(TestServer(edge))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)


    async def test_direct_peer_ignores_all_forwarding_headers(self):
        # The HTTP transport is real; this fake supplies its observed external peer.
        with patch.object(web.Request, 'remote', '198.51.100.7'):
            response = await self.client.post('/accounts/password/recovery/', headers={
                'CF-Connecting-IP': '198.51.100.99', 'X-Dezk-Client-Address': '198.51.100.97'})
        observed = await response.json()
        # A non-loopback peer is the client whatever the install trusts.
        self.assertEqual(observed['X-Dezk-Client-Address'], '198.51.100.7')

    async def test_other_routes_receive_no_recovery_identity(self):
        response = await self.client.post('/accounts/login/', headers={
            'CF-Connecting-IP': '198.51.100.7', 'X-Recovery-Address': '198.51.100.99'})
        observed = await response.json()
        # Recovery has no header of its own any more, and a caller copy is dropped.
        self.assertNotIn('X-Recovery-Address', observed)
        # From the loopback front, the header that the install trusts replaces any caller copy.
        self.assertEqual(observed['X-Dezk-Client-Address'], '198.51.100.7')
        for headers in ({'X-Dezk-Client-Address': '198.51.100.99'},
                        {'CF-Connecting-IP': 'not-an-address', 'X-Dezk-Client-Address': '198.51.100.99'}):
            with self.subTest(headers=headers):
                response = await self.client.post('/accounts/login/', headers=headers)
                self.assertNotIn('X-Dezk-Client-Address', await response.json())
        # An install that trusts no header gives a loopback peer no address; an unknown setting stops the edge.
        untrusted = web.Application()
        with patch.dict('os.environ', {'DEZK_TRUSTED_CLIENT_ADDRESS_HEADER': ''}):
            mount_shell(untrusted, str(self.upstream.make_url('/')), self.directory.name)
        with patch.dict('os.environ', {'DEZK_TRUSTED_CLIENT_ADDRESS_HEADER': 'X-Forwarded-For'}), \
                self.assertRaises(ValueError):
            mount_shell(web.Application(), str(self.upstream.make_url('/')), self.directory.name)
        async with TestClient(TestServer(untrusted)) as client:
            for path in ('/accounts/login/', '/accounts/password/recovery/'):
                response = await client.post(path, headers={
                    'CF-Connecting-IP': '198.51.100.7', 'X-Dezk-Client-Address': '198.51.100.99'})
                self.assertNotIn('X-Dezk-Client-Address', await response.json())
        # An install behind a local nginx front can instead trust X-Dezk-Real-IP and ignore CF-Connecting-IP.
        real_ip = web.Application()
        with patch.dict('os.environ', {'DEZK_TRUSTED_CLIENT_ADDRESS_HEADER': 'X-Dezk-Real-IP'}):
            mount_shell(real_ip, str(self.upstream.make_url('/')), self.directory.name)
        async with TestClient(TestServer(real_ip)) as client:
            response = await client.post('/accounts/login/', headers={
                'X-Dezk-Real-IP': '198.51.100.7', 'CF-Connecting-IP': '198.51.100.88',
                'X-Dezk-Client-Address': '198.51.100.99'})
            observed = await response.json()
            self.assertEqual(observed['X-Dezk-Client-Address'], '198.51.100.7')
            self.assertNotIn('X-Dezk-Real-IP', observed)
            for headers in ({'CF-Connecting-IP': '198.51.100.88', 'X-Dezk-Client-Address': '198.51.100.99'},
                            {'X-Dezk-Real-IP': 'not-an-address', 'X-Dezk-Client-Address': '198.51.100.99'},
                            {'X-Dezk-Real-IP': '127.0.0.1', 'X-Dezk-Client-Address': '198.51.100.99'}):
                with self.subTest(headers=headers):
                    response = await client.post('/accounts/login/', headers=headers)
                    observed = await response.json()
                    self.assertNotIn('X-Dezk-Client-Address', observed)
                    self.assertNotIn('X-Dezk-Real-IP', observed)
        # Over an AF_UNIX socket (request.remote == ''), the trusted front header and User-Agent still forward;
        # without a trusted header, the Unix socket fails closed.
        ua = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) Chrome/132.0'
        for trusted, expected_ip in (('X-Dezk-Real-IP', '198.51.100.7'), ('', None)):
            unix_edge = web.Application()
            mount_shell(unix_edge, str(self.upstream.make_url('/')), self.directory.name,
                        trusted_client_header=trusted)
            runner = web.AppRunner(unix_edge)
            await runner.setup()
            sock_path = f'{self.directory.name}/edge-{int(bool(trusted))}.sock'
            site = web.UnixSite(runner, sock_path)
            await site.start()
            try:
                async with ClientSession(connector=UnixConnector(sock_path)) as unix_client:
                    async with unix_client.post('http://localhost/accounts/login/', headers={
                        'X-Dezk-Real-IP': '198.51.100.7', 'X-Dezk-Client-Address': '198.51.100.99',
                        'User-Agent': ua}) as response:
                        observed = await response.json()
                self.assertEqual(observed['User-Agent'], ua)
                if expected_ip:
                    self.assertEqual(observed['X-Dezk-Client-Address'], expected_ip)
                else:
                    self.assertNotIn('X-Dezk-Client-Address', observed)
            finally:
                await runner.cleanup()

    async def test_only_the_announcement_feed_receives_its_context_header(self):
        # ADR 0208: without this header the feed answers 409 and an open app never shows a banner.
        response = await self.client.get('/api/announcements', headers={'X-Announcement-Context': 'bound'})
        self.assertEqual((await response.json())['X-Announcement-Context'], 'bound')
        for path in ('/api/announcements/dismiss', '/api/bootstrap'):
            with self.subTest(path=path):
                response = await self.client.get(path, headers={'X-Announcement-Context': 'bound'})
                self.assertNotIn('X-Announcement-Context', await response.json())
        # Of the response headers, the CSRF rejection marker passes only as '1'.
        refused = await self.client.post('/csrf-refused')
        self.assertEqual(refused.headers.get('X-CSRF-Failure'), '1')
        other = await self.client.post('/csrf-other')
        self.assertNotIn('X-CSRF-Failure', other.headers)
        # Document navigation header is forwarded so GET navigations count as session activity.
        response = await self.client.get('/', headers={'Sec-Fetch-Dest': 'document'})
        observed = await response.json()
        self.assertEqual(observed.get('Sec-Fetch-Dest'), 'document')
        # Sign-in and extension-exempt paths bypass per-caller concurrency limits.
        import asyncio
        from types import SimpleNamespace

        release = asyncio.Event()
        entered = asyncio.Event()

        async def slow(request):
            if request.path == '/slow':
                entered.set()
                await release.wait()
            return web.json_response({'path': request.path})

        upstream = web.Application()
        upstream.router.add_route('*', '/{path:.*}', slow)
        server = TestServer(upstream)
        await server.start_server()
        self.addAsyncCleanup(server.close)

        part = SimpleNamespace(
            REQUEST_HEADERS={},
            UPLOAD_LIMITS={},
            SLOW_ACTIONS=(),
            SLOW_ACTIONS_TIMEOUT=None,
            SLOW_ACTIONS_ANSWER={},
            DOWNLOAD_PATHS=(),
            DOWNLOAD_LIMIT=None,
            DOWNLOAD_PROBE=None,
            CONCURRENCY_EXEMPT_PATHS=('/accounts/ext/callback',),
            CONCURRENCY_EXEMPT_PREFIXES=('/accounts/ext/saml/',),
        )
        with patch('workspaces.extensions.provided', return_value=part):
            edge = web.Application()
            mount_shell(edge, str(server.make_url('/')), self.directory.name, max_concurrent_per_caller=1)
        async with TestClient(TestServer(edge)) as client:
            cookie = {'Cookie': 'sessionid=exempt-test-session'}
            blocker = asyncio.create_task(client.get('/slow', headers=cookie))
            await entered.wait()
            try:
                blocked = await client.get('/api/other', headers=cookie)
                self.assertEqual(blocked.status, 429)
                for path in ('/accounts/second-factor/', '/accounts/invitation/password/',
                             '/accounts/ext/callback', '/accounts/ext/saml/org-1/acs'):
                    with self.subTest(path=path):
                        response = await client.get(path, headers=cookie)
                        self.assertEqual(response.status, 200)
            finally:
                release.set()
                self.assertEqual((await blocker).status, 200)
