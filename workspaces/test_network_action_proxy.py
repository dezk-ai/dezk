"""Real loopback HTTP verifies route-specific waits; no workspace authority."""
import asyncio
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase,mock
from aiohttp import web,ClientPayloadError,ClientSession,ClientTimeout,ServerDisconnectedError
from aiohttp.test_utils import TestClient,TestServer
from yarl import URL
from control_plane.availability import HANDLER_HEADER
from scripts.desktop_edge import (CALLER_LIMIT_RETRY_SECONDS,CALLER_LIMIT_TEXT,MODEL_CHECK_PATHS,
                                UPSTREAM_UNAVAILABLE,mount_shell)
from tenancy.recovery_address import CLIENT_ADDRESS_HEADER
from testing.edition_test_support import edge_route_part


class NetworkActionProxyTests(IsolatedAsyncioTestCase):
    async def test_only_exact_post_actions_survive_the_ordinary_proxy_deadline(self):
        # The slow actions are routes of the edge_routes part; the open edition tests a synthetic part.
        part,routes=edge_route_part()
        self.enterContext(routes)
        action=sorted(part.SLOW_ACTIONS)[-1]
        received=[]
        async def backend(request):
            received.append((request.method,request.path))
            await asyncio.sleep(.1)
            return web.json_response({'ready':True})
        upstream=web.Application()
        upstream.router.add_route('*','/{path:.*}',backend)
        server=TestServer(upstream)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        directory=TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        def short_pool(*args,**kwargs):
            kwargs['timeout']=ClientTimeout(total=.03)
            return ClientSession(*args,**kwargs)
        with mock.patch('scripts.desktop_edge.ClientSession',side_effect=short_pool):
            edge=web.Application()
            mount_shell(edge,str(server.make_url('/')),directory.name)
            client=TestClient(TestServer(edge))
            await client.start_server()
            self.addAsyncCleanup(client.close)
            for path in (*sorted(part.SLOW_ACTIONS),*sorted(MODEL_CHECK_PATHS)):
                response=await client.post(path,data=b'csrf=synthetic')
                self.assertEqual(response.status,200)
                self.assertEqual(await response.json(),{'ready':True})
            with self.assertLogs('scripts.desktop_edge','ERROR') as logs:
                for method,path in (('GET',action),('GET','/company/model-endpoint/tune'),('POST',action+'-extra'),('POST','/accounts/logout/')):
                    response=await client.request(method,path)
                    self.assertEqual(response.status,504)
            self.assertEqual(len(logs.output),4)
            self.assertTrue(all('status=504 layer=edge' in entry for entry in logs.output))
        # Per-caller in-flight concurrency guard bounds one noisy caller while keeping other callers, auth paths,
        # cookieless proxy callers without a trusted client header, and streaming downloads unblocked.
        held_entered=asyncio.Event()
        cookieless_entered=asyncio.Event()
        ip_held_entered=asyncio.Event()
        release_gate=asyncio.Event()
        release_cookieless=asyncio.Event()
        release_download=asyncio.Event()
        held_count=0
        cookieless_count=0
        ip_held_count=0

        async def gated_backend(request):
            nonlocal held_count,cookieless_count,ip_held_count
            if request.path=='/p/abcdefgh/file':
                stream=web.StreamResponse(status=200,headers={'Content-Length':'10','Content-Disposition':'attachment'})
                await stream.prepare(request)
                await stream.write(b'hello')
                await stream.drain()
                await release_download.wait()
                await stream.write(b'world')
                await stream.write_eof()
                return stream
            cookie=request.headers.get('Cookie','')
            if request.path=='/slow-cookieless':
                cookieless_count+=1
                if cookieless_count==3:
                    cookieless_entered.set()
                await release_cookieless.wait()
            elif request.headers.get(CLIENT_ADDRESS_HEADER)=='203.0.113.5' and request.path=='/chat/' and not release_gate.is_set():
                ip_held_count+=1
                if ip_held_count==2:
                    ip_held_entered.set()
                await release_gate.wait()
            elif ('sessionid=noisy-user' in cookie and not request.path.startswith('/static/')
                  and request.path not in ('/accounts/login/','/accounts/logout/') and not release_gate.is_set()):
                held_count+=1
                if held_count==2:
                    held_entered.set()
                await release_gate.wait()
            return web.json_response({'ok':True,'path':request.path})

        async def fetch(test_client,path,headers=None):
            async with test_client.get(path,headers=headers or {}) as resp:
                return resp.status,resp.headers.get('Retry-After'),await resp.text()

        gated_upstream=web.Application()
        gated_upstream.router.add_route('*','/{path:.*}',gated_backend)
        gated_server=TestServer(gated_upstream)
        await gated_server.start_server()
        self.addAsyncCleanup(gated_server.close)
        gated_dir=TemporaryDirectory()
        self.addCleanup(gated_dir.cleanup)
        gated_edge=web.Application()
        mount_shell(gated_edge,str(gated_server.make_url('/')),gated_dir.name,max_concurrent_per_caller=2)
        gated_client=TestClient(TestServer(gated_edge))
        await gated_client.start_server()
        self.addAsyncCleanup(gated_client.close)
        # Duplicate sessionid uses the last cookie value (matching Django's cookie parser).
        noisy_cookies=('sessionid=noisy-user','sessionid=noisy-user','sessionid=noisy-user','sessionid=first; sessionid=noisy-user')
        noisy_tasks=[asyncio.create_task(fetch(gated_client,'/chat/',{'Cookie':cookie})) for cookie in noisy_cookies]
        await asyncio.wait_for(held_entered.wait(),timeout=2.0)
        done=set()
        pending=set(noisy_tasks)
        while len(done)<2:
            newly_done,pending=await asyncio.wait(pending,timeout=2.0,return_when=asyncio.FIRST_COMPLETED)
            self.assertTrue(newly_done)
            done.update(newly_done)
        self.assertEqual(len(pending),2)
        for task in done:
            self.assertEqual(await task,(429,CALLER_LIMIT_RETRY_SECONDS,CALLER_LIMIT_TEXT))
        for path,headers in (('/chat/',{'Cookie':'sessionid=other-tenant'}),('/accounts/login/',{}),
                             ('/accounts/logout/',{'Cookie':'sessionid=noisy-user'}),
                             ('/static/app.js',{'Cookie':'sessionid=noisy-user'})):
            status,_retry,_body=await fetch(gated_client,path,headers)
            self.assertEqual(status,200)
        # Cookieless proxy callers without trusted_client_header do not share a single fallback bucket.
        cookieless_tasks=[asyncio.create_task(fetch(gated_client,'/slow-cookieless')) for _ in range(3)]
        await asyncio.wait_for(cookieless_entered.wait(),timeout=2.0)
        release_cookieless.set()
        for task in cookieless_tasks:
            status,_retry,_body=await task
            self.assertEqual(status,200)
        release_gate.set()
        for task in pending:
            status,_retry,_body=await task
            self.assertEqual(status,200)
        follow_up_status,_retry,_body=await fetch(gated_client,'/chat/',{'Cookie':'sessionid=noisy-user'})
        self.assertEqual(follow_up_status,200)
        # Streaming published downloads release their concurrency slot once response headers prepare.
        downloads_ready=0
        download_headers_ready=asyncio.Event()

        async def stream_download():
            nonlocal downloads_ready
            async with gated_client.get('/p/abcdefgh/file',headers={'Cookie':'sessionid=downloader'}) as resp:
                self.assertEqual(resp.status,200)
                first_chunk=await resp.content.readexactly(5)
                self.assertEqual(first_chunk,b'hello')
                downloads_ready+=1
                if downloads_ready==2:
                    download_headers_ready.set()
                await release_download.wait()
                rest=await resp.read()
                self.assertEqual(rest,b'world')
                return resp.status

        download_tasks=[asyncio.create_task(stream_download()) for _ in range(2)]
        await asyncio.wait_for(download_headers_ready.wait(),timeout=2.0)
        for _ in range(2):
            status,_retry,_body=await fetch(gated_client,'/chat/',{'Cookie':'sessionid=downloader'})
            self.assertEqual(status,200)
        release_download.set()
        self.assertEqual(await asyncio.gather(*download_tasks),[200,200])
        # With trusted_client_header configured, cookieless callers are bounded per forwarded client IP.
        release_gate.clear()
        ip_dir=TemporaryDirectory()
        self.addCleanup(ip_dir.cleanup)
        ip_edge=web.Application()
        mount_shell(ip_edge,str(gated_server.make_url('/')),ip_dir.name,
                    trusted_client_header='CF-Connecting-IP',max_concurrent_per_caller=2)
        ip_client=TestClient(TestServer(ip_edge))
        await ip_client.start_server()
        self.addAsyncCleanup(ip_client.close)
        ip_tasks=[asyncio.create_task(fetch(ip_client,'/chat/',{'CF-Connecting-IP':'203.0.113.5'})) for _ in range(4)]
        await asyncio.wait_for(ip_held_entered.wait(),timeout=2.0)
        ip_done=set()
        ip_pending=set(ip_tasks)
        while len(ip_done)<2:
            newly_done,ip_pending=await asyncio.wait(ip_pending,timeout=2.0,return_when=asyncio.FIRST_COMPLETED)
            self.assertTrue(newly_done)
            ip_done.update(newly_done)
        self.assertEqual(len(ip_pending),2)
        for task in ip_done:
            self.assertEqual(await task,(429,CALLER_LIMIT_RETRY_SECONDS,CALLER_LIMIT_TEXT))
        for path,header_ip in (('/chat/','203.0.113.6'),('/accounts/login/','203.0.113.5')):
            status,_retry,_body=await fetch(ip_client,path,{'CF-Connecting-IP':header_ip})
            self.assertEqual(status,200)
        release_gate.set()
        for task in ip_pending:
            status,_retry,_body=await task
            self.assertEqual(status,200)

    async def test_network_timeout_returns_an_explicit_no_connection_error(self):
        part,routes=edge_route_part()
        self.enterContext(routes)
        action=sorted(part.SLOW_ACTIONS)[-1]
        async def backend(request):
            # Django's error handler marks its answer; the WSGI server's own error page has no mark.
            if request.path=='/desktop/authorize':
                return web.Response(status=500,text='synthetic Django failure',headers={HANDLER_HEADER:'1'})
            if request.path=='/company/security/api/authenticator-on/':
                return web.Response(status=500,text='Internal Server Error')
            raise web.HTTPGatewayTimeout(text='synthetic upstream failure')
        upstream=web.Application()
        upstream.router.add_post('/{path:.*}',backend)
        server=TestServer(upstream)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        directory=TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        edge=web.Application()
        mount_shell(edge,str(server.make_url('/')),directory.name)
        client=TestClient(TestServer(edge))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        # Exercise a transport timeout before any response rather than a guest result.
        real_request=ClientSession.request
        failures={action:TimeoutError(),'/chat/authorize':ServerDisconnectedError(),
                  '/chat/payload':ClientPayloadError('synthetic')}
        def failing_request(session,method,url,**kwargs):
            path=URL(str(url)).path
            if method=='POST' and str(url).startswith(str(server.make_url('/'))) and path in failures:
                raise failures[path]
            return real_request(session,method,url,**kwargs)
        with mock.patch.object(ClientSession,'request',failing_request), \
                self.assertLogs('scripts.desktop_edge','ERROR') as logs:
            response=await client.post(action)
            self.assertEqual(response.status,504)
            self.assertEqual(await response.json(),part.SLOW_ACTIONS_ANSWER)
            # A Django connection closed before its answer is a retryable 503, not a 500.
            response=await client.post('/chat/authorize?secret=synthetic',data=b'{"token":"synthetic"}',
                                       headers={'Cookie':'sessionid=synthetic'})
            self.assertEqual((response.status,response.headers.get('Retry-After'),await response.text()),(503,'2',UPSTREAM_UNAVAILABLE))
            response=await client.post('/chat/payload')
            self.assertEqual(response.status,500)
            response=await client.post('/desktop/authorize')
            self.assertEqual(response.status,500)
            self.assertNotIn(HANDLER_HEADER,response.headers)
            response=await client.post('/company/security/api/authenticator-on/')
            self.assertEqual(response.status,500)
        # One line names each 5xx, its layer and its innermost application line; no query, body, cookie or message.
        self.assertEqual([entry.split(' at=')[0] for entry in logs.output],[
            f'ERROR:scripts.desktop_edge:Edge answer: status=504 layer=edge method=POST path={action} exception=TimeoutError',
            'ERROR:scripts.desktop_edge:Edge answer: status=503 layer=edge method=POST path=/chat/authorize exception=ServerDisconnectedError',
            'ERROR:scripts.desktop_edge:Edge answer: status=500 layer=edge method=POST path=/chat/payload exception=ClientPayloadError',
            'ERROR:scripts.desktop_edge:Edge answer: status=500 layer=django method=POST path=/desktop/authorize exception=-',
            'ERROR:scripts.desktop_edge:Edge answer: status=500 layer=upstream method=POST path=/company/security/api/authenticator-on/ exception=-'])
        # The innermost application line is the patched request here; the Django layer has none.
        self.assertEqual({entry.split(' at=')[1].split(':')[0] for entry in logs.output},
                         {'workspaces/test_network_action_proxy.py','-'})
        self.assertNotIn('synthetic',' '.join(logs.output))
