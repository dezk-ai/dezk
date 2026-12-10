"""Real loopback HTTP verifies route-specific waits; no workspace authority."""
import asyncio
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase,mock
from aiohttp import web,ClientPayloadError,ClientSession,ClientTimeout,ServerDisconnectedError
from aiohttp.test_utils import TestClient,TestServer
from yarl import URL
from control_plane.availability import HANDLER_HEADER
from scripts.desktop_edge import MODEL_CHECK_PATHS,UPSTREAM_UNAVAILABLE,mount_shell
from testing.edition_test_support import edge_route_part


class NetworkActionProxyTests(IsolatedAsyncioTestCase):
    async def test_only_exact_post_actions_survive_the_ordinary_proxy_deadline(self):
        # The slow actions are routes of the edge_routes part; the open edition tests a synthetic part.
        part,routes=edge_route_part();self.enterContext(routes)
        action=sorted(part.SLOW_ACTIONS)[-1]
        received=[]
        async def backend(request):
            received.append((request.method,request.path))
            await asyncio.sleep(.1)
            return web.json_response({'ready':True})
        upstream=web.Application();upstream.router.add_route('*','/{path:.*}',backend)
        server=TestServer(upstream);await server.start_server();self.addAsyncCleanup(server.close)
        directory=TemporaryDirectory();self.addCleanup(directory.cleanup)
        def short_pool(*args,**kwargs):
            kwargs['timeout']=ClientTimeout(total=.03)
            return ClientSession(*args,**kwargs)
        with mock.patch('scripts.desktop_edge.ClientSession',side_effect=short_pool):
            edge=web.Application();mount_shell(edge,str(server.make_url('/')),directory.name)
            client=TestClient(TestServer(edge));await client.start_server();self.addAsyncCleanup(client.close)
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

    async def test_network_timeout_returns_an_explicit_no_connection_error(self):
        part,routes=edge_route_part();self.enterContext(routes)
        action=sorted(part.SLOW_ACTIONS)[-1]
        async def backend(request):
            # Django's error handler marks its answer; the WSGI server's own error page has no mark.
            if request.path=='/desktop/authorize':return web.Response(status=500,text='synthetic Django failure',headers={HANDLER_HEADER:'1'})
            if request.path=='/company/security/api/authenticator-on/':return web.Response(status=500,text='Internal Server Error')
            raise web.HTTPGatewayTimeout(text='synthetic upstream failure')
        upstream=web.Application();upstream.router.add_post('/{path:.*}',backend)
        server=TestServer(upstream);await server.start_server();self.addAsyncCleanup(server.close)
        directory=TemporaryDirectory();self.addCleanup(directory.cleanup)
        edge=web.Application();mount_shell(edge,str(server.make_url('/')),directory.name)
        client=TestClient(TestServer(edge));await client.start_server();self.addAsyncCleanup(client.close)
        # Exercise a transport timeout before any response rather than a guest result.
        real_request=ClientSession.request
        failures={action:TimeoutError(),'/chat/authorize':ServerDisconnectedError(),
                  '/chat/payload':ClientPayloadError('synthetic')}
        def failing_request(session,method,url,**kwargs):
            path=URL(str(url)).path
            if method=='POST' and str(url).startswith(str(server.make_url('/'))) and path in failures:raise failures[path]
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
