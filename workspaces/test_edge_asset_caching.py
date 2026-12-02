"""The edge keeps release assets cacheable and compressed; everything else stays no-store."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from testing.edition_test_support import edge_route_part

from .desktop_gateway import RELEASE_ASSET_CACHE, private_headers

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from desktop_edge import _assistant_action, edge_routes, mount_shell  # noqa: E402

BUNDLE = b'console.log("release");\n' * 4000


class EdgeAssetCachingTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # The key route is a route of the edge_routes part; the open edition tests a synthetic part.
        self.part, routes = edge_route_part()
        self.enterContext(routes)
        self.key_route = next(iter(self.part.REQUEST_HEADERS))
        async def asset(request):
            return web.Response(body=BUNDLE, content_type='text/javascript',
                                headers={'Cache-Control': RELEASE_ASSET_CACHE})

        async def missing(request):
            return web.Response(status=404, headers={'Cache-Control': RELEASE_ASSET_CACHE})

        async def page(request):
            return web.Response(text='private page', content_type='text/html',
                                headers={'Cache-Control': RELEASE_ASSET_CACHE})

        async def echo(request):
            return web.json_response({'authorization': request.headers.get('Authorization')})

        upstream = web.Application()
        upstream.router.add_post(self.key_route, echo)
        upstream.router.add_post('/company/echo', echo)
        upstream.router.add_get('/web-assets/release-1/chat.js', asset)
        upstream.router.add_get('/web-assets/release-1/gone.js', missing)
        upstream.router.add_get('/', page)
        self.upstream = TestServer(upstream, host='127.0.0.1')
        await self.upstream.start_server()
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = web.Application(middlewares=[private_headers])
        mount_shell(app, f'http://127.0.0.1:{self.upstream.port}', directory.name)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.upstream.close()

    async def test_release_asset_keeps_its_immutable_cache_and_is_compressed(self):
        response = await self.client.get('/web-assets/release-1/chat.js', headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers['Cache-Control'], RELEASE_ASSET_CACHE)
        self.assertEqual(response.headers.get('Content-Encoding'), 'gzip')
        self.assertEqual(await response.read(), BUNDLE)
        self.assertEqual(response.headers['Strict-Transport-Security'], 'max-age=31536000')
        missing = await self.client.get('/desktop/vendor/missing.js')
        self.assertEqual(missing.status, 404)
        self.assertEqual(missing.headers['Strict-Transport-Security'], 'max-age=31536000')

    async def test_only_the_mcp_endpoint_receives_a_bearer_key(self):
        headers = {'Authorization': 'Bearer apak_example', 'Content-Type': 'application/json'}
        mcp = await self.client.post(self.key_route, data=b'{}', headers=headers)
        self.assertEqual((await mcp.json())['authorization'], 'Bearer apak_example')
        other = await self.client.post('/company/echo', data=b'{}', headers=headers)
        self.assertIsNone((await other.json())['authorization'])
        # Each assistant's messages run several model rounds, so they get the long bound (2026-11-11). The part's
        # assistant route gets it too.
        from aiohttp.test_utils import make_mocked_request
        added = next(path for path in self.part.UPLOAD_LIMITS if path.endswith('assistant/api/'))
        paths = edge_routes().assistant_paths
        self.assertEqual([_assistant_action(make_mocked_request(method, path), paths) for method, path in (
            ('POST', '/company/assistant/api/'), ('POST', added),
            ('GET', added), ('POST', '/company/echo'))], [True, True, False, False])
