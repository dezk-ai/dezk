"""The edge keeps release assets cacheable and compressed; everything else stays no-store."""
import hashlib
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from control_plane.content_security import PERMISSIONS_POLICY
from control_plane.web_templates import CHAT_BUNDLE_LIMIT, VAD_ASSETS
from testing.edition_test_support import edge_route_part

from .desktop_gateway import RELEASE_ASSET_CACHE, STATIC_MODEL_CACHE, UNCACHED, private_headers

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from desktop_edge import (  # noqa: E402
    CHAT_BUNDLE_RESPONSE_LIMIT, SHELL_RESPONSE_LIMIT, VAD_ASSET_RESPONSE_LIMITS,
    _assistant_action, edge_routes, mount_shell, shell_response_limit,
)

BUNDLE = b'console.log("release");\n' * 4000
LARGE_VAD = b'v' * (SHELL_RESPONSE_LIMIT + 4096)
RELEASE = 'release-0123456789abcdef0123456789abcdef'


class EdgeAssetCachingTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # The key route is a route of the edge_routes part; the open edition tests a synthetic part.
        self.part, routes = edge_route_part()
        self.enterContext(routes)
        self.key_route = next(iter(self.part.REQUEST_HEADERS))
        self.seen_conditional = []

        async def asset(request):
            if request.headers.get('If-None-Match') or request.headers.get('If-Modified-Since'):
                return web.Response(status=304, headers={'Cache-Control': RELEASE_ASSET_CACHE, 'Vary': 'Cookie',
                                                         'ETag': '"asset-1"'})
            return web.Response(body=BUNDLE, content_type='text/javascript',
                                headers={'Cache-Control': RELEASE_ASSET_CACHE, 'Vary': 'Cookie',
                                         'ETag': '"asset-1"'})

        async def missing(request):
            return web.Response(status=404, headers={'Cache-Control': RELEASE_ASSET_CACHE})

        async def page(request):
            if 'If-None-Match' in request.headers or 'If-Modified-Since' in request.headers:
                self.seen_conditional.append((request.path, dict(request.headers)))
            return web.Response(text='private page', content_type='text/html',
                                headers={'Cache-Control': RELEASE_ASSET_CACHE, 'Vary': 'Cookie',
                                         'ETag': '"priv-1"', 'Last-Modified': 'Wed, 16 Dec 2026 00:00:00 GMT',
                                         'Permissions-Policy': 'camera=()',
                                         'Cross-Origin-Opener-Policy': 'same-origin',
                                         'Cross-Origin-Resource-Policy': 'same-origin',
                                         'Clear-Site-Data': '"cache", "storage"'})

        async def typed(request):
            # Django's own sharing headers are replaced by the edge's.
            kind = {'css': 'text/css', 'png': 'image/png'}[request.match_info['kind']]
            return web.Response(body=b'x', content_type=kind, headers={'Access-Control-Allow-Origin': '*',
                                                                       'Cross-Origin-Resource-Policy': 'cross-origin'})

        async def named(request):
            if request.headers.get('If-None-Match'):
                return web.Response(status=304, headers={'Cache-Control': RELEASE_ASSET_CACHE})
            kind = 'text/css' if request.path.endswith('.css') else 'text/javascript'
            return web.Response(body=b'x', content_type=kind)

        async def large_asset(request):
            return web.Response(body=LARGE_VAD, content_type='application/octet-stream',
                                headers={'Cache-Control': RELEASE_ASSET_CACHE})

        async def uncached_static_asset(request):
            if 'If-None-Match' in request.headers or 'If-Modified-Since' in request.headers:
                self.seen_conditional.append((request.path_qs, dict(request.headers)))
                return web.Response(status=304, headers={'Vary': 'Cookie', 'ETag': '"static-1"',
                                                         'Last-Modified': 'Wed, 16 Dec 2026 00:00:00 GMT'})
            return web.Response(body=BUNDLE, content_type='application/octet-stream',
                                headers={'Vary': 'Cookie', 'ETag': '"static-1"',
                                         'Last-Modified': 'Wed, 16 Dec 2026 00:00:00 GMT'})

        async def echo(request):
            return web.json_response({'authorization': request.headers.get('Authorization')})

        upstream = web.Application()
        upstream.router.add_post(self.key_route, echo)
        upstream.router.add_post('/company/echo', echo)
        upstream.router.add_get('/web-assets/release-1/chat.js', asset)
        upstream.router.add_get('/web-assets/release-1/gone.js', missing)
        upstream.router.add_get('/web-assets/release-1/style.{kind}', typed)
        upstream.router.add_get('/web-assets/release-1/tenancy/{name:.*}', named)
        upstream.router.add_get(f'/web-assets/{RELEASE}/tenancy/chat-assets/vad/silero_vad_v5.onnx', large_asset)
        upstream.router.add_get(f'/web-assets/{RELEASE}/tenancy/chat-assets/chat-DNRZmPLR.js', large_asset)
        upstream.router.add_get(f'/web-assets/{RELEASE}/other.bin', large_asset)
        upstream.router.add_get('/static/tenancy/chat-assets/chat-DNRZmPLR.js', uncached_static_asset)
        upstream.router.add_get('/static/tenancy/chat-assets/chat-settings.js', uncached_static_asset)
        upstream.router.add_get('/static/tenancy/chat-assets/vad/silero_vad_v5.onnx', uncached_static_asset)
        upstream.router.add_get('/static/tenancy/other.js', uncached_static_asset)
        upstream.router.add_get('/', page)
        self.upstream = TestServer(upstream, host='127.0.0.1')
        await self.upstream.start_server()
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for name in ('rfb.js', 'package.json'):
            (Path(directory.name) / name).write_text('{}')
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
        self.assertNotIn('cookie', (response.headers.get('Vary') or '').lower())
        self.assertEqual(await response.read(), BUNDLE)
        self.assertEqual(response.headers['Strict-Transport-Security'], 'max-age=31536000')
        missing = await self.client.get('/desktop/vendor/missing.js')
        self.assertEqual(missing.status, 404)
        self.assertEqual(missing.headers['Strict-Transport-Security'], 'max-age=31536000')
        # CASA F6: an answer of the edge itself, and a proxied answer without them, carry the browser policies.
        echoed = await self.client.post('/company/echo', data=b'{}', headers={'Content-Type': 'application/json'})
        # An answer that is not a release asset is uncached, with every directive that says so.
        self.assertEqual((echoed.headers['Cache-Control'], UNCACHED), ('no-cache, no-store, must-revalidate',) * 2)
        for answer in (missing, echoed):
            self.assertEqual([answer.headers.get(name) for name in ('Permissions-Policy', 'Cross-Origin-Resource-Policy')],
                             [PERMISSIONS_POLICY, 'same-origin'])
        # CASA F2 and F3: the opaque-origin frames load their 200 stylesheets and classic scripts without CORS. Any
        # other answer, the page's own scripts too, is this site's only, and no answer has a CORS header.
        shared = {}
        frame_assets = ('chat-assets/desktop/frame.js', 'chat-assets/page/frame-a1.js', 'chat-assets/page/style-a1.css', 'desktop.css',
                        'html-frame.js', 'app.js')
        for path in ('/web-assets/release-1/chat.js', '/web-assets/release-1/style.css', '/web-assets/release-1/style.png',
                     '/web-assets/release-1/gone.js', '/desktop/vendor/rfb.js', '/desktop/vendor/package.json',
                     *(f'/web-assets/release-1/tenancy/{name}' for name in frame_assets)):
            answer = await self.client.get(path)
            shared[path] = (answer.status, answer.headers.get('Access-Control-Allow-Origin'),
                            answer.headers.get('Cross-Origin-Resource-Policy'))
        self.assertEqual(shared, {
            '/web-assets/release-1/chat.js': (200, None, 'same-origin'),
            '/web-assets/release-1/style.css': (200, None, 'same-origin'),
            '/web-assets/release-1/style.png': (200, None, 'same-origin'),
            '/web-assets/release-1/gone.js': (404, None, 'same-origin'),
            '/desktop/vendor/rfb.js': (200, None, 'same-origin'),
            '/desktop/vendor/package.json': (200, None, 'same-origin'),
            '/web-assets/release-1/tenancy/chat-assets/desktop/frame.js': (200, None, 'cross-origin'),
            '/web-assets/release-1/tenancy/chat-assets/page/frame-a1.js': (200, None, 'cross-origin'),
            '/web-assets/release-1/tenancy/chat-assets/page/style-a1.css': (200, None, 'cross-origin'),
            '/web-assets/release-1/tenancy/desktop.css': (200, None, 'cross-origin'),
            '/web-assets/release-1/tenancy/html-frame.js': (200, None, 'cross-origin'),
            '/web-assets/release-1/tenancy/app.js': (200, None, 'same-origin')})
        # CASA F6 and 6.6.1: the browser policies and the sign-out Clear-Site-Data that Django sets pass the edge.
        page = await self.client.get('/')
        self.assertIn('cookie', (page.headers.get('Vary') or '').lower())
        self.assertEqual([page.headers.get(name) for name in (
            'Permissions-Policy', 'Cross-Origin-Opener-Policy', 'Cross-Origin-Resource-Policy', 'Clear-Site-Data')],
            ['camera=()', 'same-origin', 'same-origin', '"cache", "storage"'])
        # ADR 0305 & ADR 0312: named VAD and wake-word assets over 2 MiB pass the edge within their exact allowlist bounds; other paths stay 502.
        self.assertEqual(VAD_ASSET_RESPONSE_LIMITS, {name: limit for name, (_, limit, _) in VAD_ASSETS.items()})
        self.assertIn('tenancy/chat-assets/vad/moonshine-tiny-encoder-int8.onnx', VAD_ASSET_RESPONSE_LIMITS)
        self.assertIn('tenancy/chat-assets/vad/moonshine-tiny-decoder-int8.onnx', VAD_ASSET_RESPONSE_LIMITS)
        self.assertIn('tenancy/chat-assets/vad/moonshine-vocab.json', VAD_ASSET_RESPONSE_LIMITS)
        self.assertIn('tenancy/chat-assets/vad/melspectrogram.onnx', VAD_ASSET_RESPONSE_LIMITS)
        self.assertIn('tenancy/chat-assets/vad/embedding_model.onnx', VAD_ASSET_RESPONSE_LIMITS)
        self.assertIn('tenancy/chat-assets/vad/hey_dezk.onnx', VAD_ASSET_RESPONSE_LIMITS)
        self.assertIn('tenancy/chat-assets/vad/tinyasr.wasm', VAD_ASSET_RESPONSE_LIMITS)
        self.assertIn('tenancy/chat-assets/vad/tinyasr-relaxed.wasm', VAD_ASSET_RESPONSE_LIMITS)
        self.assertIn('tenancy/chat-assets/vad/tinyasr-en.tzf.gz', VAD_ASSET_RESPONSE_LIMITS)
        vad = await self.client.get(f'/web-assets/{RELEASE}/tenancy/chat-assets/vad/silero_vad_v5.onnx',
                                    headers={'Accept-Encoding': 'gzip'})
        self.assertEqual((vad.status, vad.headers.get('Content-Encoding'), len(await vad.read())),
                         (200, 'gzip', len(LARGE_VAD)))
        oversized = await self.client.get(f'/web-assets/{RELEASE}/other.bin')
        self.assertEqual(oversized.status, 502)
        self.assertEqual(CHAT_BUNDLE_RESPONSE_LIMIT, CHAT_BUNDLE_LIMIT)
        self.assertEqual(shell_response_limit('/static/tenancy/chat-assets/chat-DNRZmPLR.js'),
                         CHAT_BUNDLE_RESPONSE_LIMIT)
        self.assertEqual(shell_response_limit(f'/web-assets/{RELEASE}/tenancy/chat-assets/other.js'),
                         SHELL_RESPONSE_LIMIT)
        chat_bundle = await self.client.get(f'/web-assets/{RELEASE}/tenancy/chat-assets/chat-DNRZmPLR.js',
                                            headers={'Accept-Encoding': 'gzip'})
        self.assertEqual((chat_bundle.status, chat_bundle.headers.get('Content-Encoding'), len(await chat_bundle.read())),
                         (200, 'gzip', len(LARGE_VAD)))
        static_bundle = await self.client.get('/static/tenancy/chat-assets/chat-DNRZmPLR.js',
                                              headers={'Accept-Encoding': 'gzip'})
        self.assertEqual((static_bundle.status, static_bundle.headers['Cache-Control'],
                          static_bundle.headers.get('Content-Encoding'), len(await static_bundle.read())),
                         (200, RELEASE_ASSET_CACHE, 'gzip', len(BUNDLE)))
        self.assertNotIn('cookie', (static_bundle.headers.get('Vary') or '').lower())
        static_model = await self.client.get('/static/tenancy/chat-assets/vad/silero_vad_v5.onnx',
                                             headers={'Accept-Encoding': 'gzip'})
        self.assertEqual((static_model.status, static_model.headers['Cache-Control'],
                          static_model.headers.get('Content-Encoding'), len(await static_model.read())),
                         (200, STATIC_MODEL_CACHE, 'gzip', len(BUNDLE)))
        self.assertNotIn('cookie', (static_model.headers.get('Vary') or '').lower())
        bundle_hash = hashlib.sha256(BUNDLE).hexdigest()[:16]
        hashed_model = await self.client.get(f'/static/tenancy/chat-assets/vad/silero_vad_v5.onnx?m={bundle_hash}',
                                             headers={'Accept-Encoding': 'gzip'})
        self.assertEqual((hashed_model.status, hashed_model.headers['Cache-Control'],
                          hashed_model.headers.get('Content-Encoding'), len(await hashed_model.read())),
                         (200, RELEASE_ASSET_CACHE, 'gzip', len(BUNDLE)))
        self.assertNotIn('cookie', (hashed_model.headers.get('Vary') or '').lower())
        head_model = await self.client.head(f'/static/tenancy/chat-assets/vad/silero_vad_v5.onnx?m={bundle_hash}')
        self.assertEqual((head_model.status, head_model.headers['Cache-Control']), (200, UNCACHED))
        wrong_hash = '0' * 16 if bundle_hash != '0' * 16 else '1' * 16
        for bad_query in (f'?m={wrong_hash}', '?m=not-a-hash', f'?m={bundle_hash}&extra=1'):
            bad_model = await self.client.get(f'/static/tenancy/chat-assets/vad/silero_vad_v5.onnx{bad_query}',
                                              headers={'Accept-Encoding': 'gzip'})
            self.assertEqual((bad_model.status, bad_model.headers['Cache-Control'],
                              bad_model.headers.get('Content-Encoding'), len(await bad_model.read())),
                             (200, UNCACHED, 'gzip', len(BUNDLE)))
            self.assertIn('cookie', (bad_model.headers.get('Vary') or '').lower())
        static_other = await self.client.get('/static/tenancy/other.js', headers={'Accept-Encoding': 'gzip'})
        self.assertEqual((static_other.status, static_other.headers['Cache-Control'],
                          static_other.headers.get('Content-Encoding')),
                         (200, UNCACHED, None))
        unhashed_chat = await self.client.get('/static/tenancy/chat-assets/chat-settings.js',
                                              headers={'Accept-Encoding': 'gzip'})
        self.assertEqual((unhashed_chat.status, unhashed_chat.headers['Cache-Control'],
                          unhashed_chat.headers.get('Content-Encoding')),
                         (200, UNCACHED, 'gzip'))
        cond = {'If-None-Match': '"v1"', 'If-Modified-Since': 'Wed, 16 Dec 2026 00:00:00 GMT'}
        script_304 = await self.client.get('/web-assets/release-1/tenancy/chat-assets/desktop/frame.js', headers=cond)
        self.assertEqual((script_304.status, script_304.headers.get('Access-Control-Allow-Origin'),
                          script_304.headers.get('Cross-Origin-Resource-Policy'), script_304.headers.get('Cache-Control')),
                         (304, None, 'cross-origin', RELEASE_ASSET_CACHE))
        css_304 = await self.client.get('/web-assets/release-1/tenancy/chat-assets/page/main.css', headers=cond)
        self.assertEqual((css_304.status, css_304.headers.get('Access-Control-Allow-Origin'),
                          css_304.headers.get('Cross-Origin-Resource-Policy')),
                         (304, None, 'cross-origin'))
        nocors_304 = await self.client.get('/web-assets/release-1/tenancy/desktop.css', headers=cond)
        self.assertEqual((nocors_304.status, nocors_304.headers.get('Cross-Origin-Resource-Policy')),
                         (304, 'cross-origin'))
        static_bundle_304 = await self.client.get('/static/tenancy/chat-assets/chat-DNRZmPLR.js', headers=cond)
        self.assertEqual((static_bundle_304.status, static_bundle_304.headers['Cache-Control'],
                          static_bundle_304.headers.get('ETag'),
                          'cookie' in (static_bundle_304.headers.get('Vary') or '').lower()),
                         (304, RELEASE_ASSET_CACHE, '"static-1"', False))
        vad_304 = await self.client.get('/static/tenancy/chat-assets/vad/silero_vad_v5.onnx', headers=cond)
        self.assertEqual((vad_304.status, vad_304.headers['Cache-Control'],
                          vad_304.headers.get('Last-Modified'),
                          'cookie' in (vad_304.headers.get('Vary') or '').lower()),
                         (304, STATIC_MODEL_CACHE, 'Wed, 16 Dec 2026 00:00:00 GMT', False))
        other_static_304 = await self.client.get('/static/tenancy/other.js', headers=cond)
        self.assertEqual((other_static_304.status, other_static_304.headers['Cache-Control'],
                          other_static_304.headers.get('Cross-Origin-Resource-Policy')),
                         (304, UNCACHED, 'same-origin'))
        private_req = await self.client.get('/', headers=cond)
        self.assertEqual((private_req.status, private_req.headers.get('ETag'),
                          private_req.headers.get('Last-Modified')),
                         (200, None, None))
        model_digest = hashlib.sha256(BUNDLE).hexdigest()[:16]
        vad_hashed = await self.client.get(f'/static/tenancy/chat-assets/vad/silero_vad_v5.onnx?m={model_digest}',
                                           headers=cond)
        self.assertEqual((vad_hashed.status, vad_hashed.headers['Cache-Control'],
                          vad_hashed.headers.get('ETag'), vad_hashed.headers.get('Last-Modified')),
                         (200, RELEASE_ASSET_CACHE, None, None))
        self.assertFalse(any(path in ('/', f'/static/tenancy/chat-assets/vad/silero_vad_v5.onnx?m={model_digest}')
                             for path, _ in self.seen_conditional))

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
