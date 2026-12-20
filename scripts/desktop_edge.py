"""Loopback-only shell proxy for the controlled TLS desktop fixture.

The production edge is not qualified by this helper. It serves public noVNC
modules and forwards shell HTTP only, never desktop WebSocket frames to Django.
"""
import hashlib
import hmac
import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from aiohttp import ClientConnectionError, ClientSession, ClientTimeout, DummyCookieJar, web
from multidict import CIMultiDict

from control_plane import dezk_env
from control_plane.content_security import PERMISSIONS_POLICY, asset_name, asset_sharing
from tenancy.recovery_address import (CLIENT_ADDRESS_HEADER, CLIENT_ADDRESS_SETTING, edge_client_address,
                                      trusted_client_address_header)

ANNOUNCEMENT_FEED_PATH = '/api/announcements'


# Most shell requests are small forms. The two upload routes accept their own
# bound plus multipart framing: a 64 KiB cap for every body refused each real
# company logo with a 413 that the Security page read as a lost sign-in
# (2026-09-28). The body is streamed, so aiohttp's 1 MiB read cap does not apply.
BODY_LIMIT = 65536
SHELL_RESPONSE_LIMIT = 2 * 1024 * 1024
CHAT_BUNDLE_RESPONSE_LIMIT = 4 * 1024 * 1024
# Exact lazy-loaded voice barge-in VAD and wake-word assets (ADR 0305, ADR 0312, kept equal to
# control_plane.web_templates.VAD_ASSETS by test).
VAD_ASSET_RESPONSE_LIMITS = {
    'tenancy/chat-assets/vad/ort-wasm-simd-threaded.mjs': 256 * 1024,
    'tenancy/chat-assets/vad/ort-wasm-simd-threaded.wasm': 20 * 1024 * 1024,
    'tenancy/chat-assets/vad/silero_vad_v5.onnx': 4 * 1024 * 1024,
    'tenancy/chat-assets/vad/moonshine-tiny-encoder-int8.onnx': 10 * 1024 * 1024,
    'tenancy/chat-assets/vad/moonshine-tiny-decoder-int8.onnx': 24 * 1024 * 1024,
    'tenancy/chat-assets/vad/moonshine-vocab.json': 1024 * 1024,
    'tenancy/chat-assets/vad/melspectrogram.onnx': 2 * 1024 * 1024,
    'tenancy/chat-assets/vad/embedding_model.onnx': 3 * 1024 * 1024,
    'tenancy/chat-assets/vad/hey_dezk.onnx': 1024 * 1024,
}
_VAD_ASSET_PATH = re.compile(
    r'^/(?:static|web-assets/release-[0-9a-f]{32})/(tenancy/chat-assets/vad/[A-Za-z0-9._-]+)\Z'
)
_CHAT_BUNDLE_PATH = re.compile(
    r'^/(?:static|web-assets/release-[0-9a-f]{32})/tenancy/chat-assets/chat-[A-Za-z0-9_-]+\.js\Z'
)
_HASHED_STATIC_CHAT_ASSET = re.compile(
    r'^/static/tenancy/chat-assets/'
    r'(?:(?:chat|security|vad/(?:worker|worklet))|(?:mermaid|office|code|page)/[A-Za-z0-9._-]+)'
    r'-(?=[A-Za-z0-9_-]{0,7}[A-Z0-9_])[A-Za-z0-9_-]{8}\.(?:js|css)\Z'
)
_VAD_MODEL_VERSION = re.compile(r'^[0-9a-f]{16}\Z')


def shell_response_limit(path):
    """Maximum response bytes for one buffered shell reply; named VAD and chat bundle assets keep their explicit bounds."""
    matched = _VAD_ASSET_PATH.match(path)
    if matched:
        return VAD_ASSET_RESPONSE_LIMITS.get(matched.group(1), SHELL_RESPONSE_LIMIT)
    if _CHAT_BUNDLE_PATH.match(path):
        return CHAT_BUNDLE_RESPONSE_LIMIT
    return SHELL_RESPONSE_LIMIT
# A shared file's bytes and slides answer up to the size a share accepts
# (tenancy.published_pages.FILE_LIMIT; a test keeps them equal); every other answer keeps the bound above.
# They stream from the host share store with a declared size, as the app downloads do,
# for a public link and for a members-only share.
PUBLISHED_FILE_RESPONSE_LIMIT = 20 * 1024 * 1024
PUBLISHED_FILE_PATH = re.compile(r'/p/[A-Za-z0-9_-]{8,64}/(?:file|slides)'
                                 r'|/pages/company/[0-9a-f-]{36}/(?:file|slides)')
TRANSPORT_POLICY = 'max-age=31536000'
UPLOAD_LIMITS = {
    '/company/security/': 320 * 1024,
    '/company/security/api/logo/': 320 * 1024,
    '/company/plugin': 2 * 1024 * 1024 + 65536,
    # Each view's own bound, so the view answers with its own JSON refusal. A page over
    # 64 KiB met the edge's plain-text 413, which the publish confirmation showed as a JSON
    # parse error. The edge runs without Django; a test keeps these equal to the views' limits.
    '/pages/published/api/publish': 5 * 1024 * 1024,           # tenancy.published_pages.REQUEST_LIMIT
    '/pages/published/api/publish-file': 20 * 1024 * 1024,     # tenancy.published_pages.FILE_LIMIT (ADR 0280)
    '/company/assistant/api/': 256 * 1024,                     # tenancy.admin_assistant_views.REQUEST_LIMIT
    '/company/assistant/call/': 256 * 1024,                    # tenancy.assistant_bot_views.REQUEST_LIMIT
    '/api/speech/transcribe': 4 * 1024 * 1024,                 # workspaces.speech_transcription.MAX_CLIP_BYTES (ADR 0305)
}
# ADR 0305: a dictation clip's stated length and language travel beside its bytes, on its route alone.
SPEECH_PATH = '/api/speech/transcribe'
# Its answer waits for the speech service (tenancy.voice_settings.TRANSCRIBE_WAIT, 40 s, which covers the provider's
# 30 s deadline) and the clip's upload; a test keeps this longer. Every other proxied request keeps PROXY_TIMEOUT.
SPEECH_TIMEOUT = 50
# ADR 0305 slice 2: the provider voice route of the web application. Only the chat edge's `/chat/speech` sends to it
# (speech_sender), with the reply text that the edge read; the proxy below refuses it from a browser.
SPEAK_PATH = '/api/speech/speak'
STREAM_SESSION_PATH = '/api/speech/stream-session'
STREAM_FINISH_PATH = '/api/speech/stream-finish'
# tenancy.voice_settings.EDGE_SPEECH_HEADER: no browser copy passes the proxy's header allow list.
SPEAK_HEADER = 'X-Dezk-Speech-Edge'
# The MP3 audio of one part (workspaces.speech_output.MAX_AUDIO_BYTES) or a JSON refusal.
SPEAK_RESPONSE_LIMIT = 2 * 1024 * 1024
PROXY_TIMEOUT = 10
# ADR 0310 / model checks: Test model, Tune settings, and relayed Admin assistant calls (such as
# tune_model) run provider calls (45 s wall-time cap for tuning) that outlast PROXY_TIMEOUT (10 s)
# while finishing inside the WSGI worker's 60 s timeout.
MODEL_CHECK_PATHS = frozenset({
    '/company/model-endpoint/test', '/company/model-endpoint/tune', '/company/assistant/call/',
})
MODEL_CHECK_TIMEOUT = 65
SHARE_FILE_PATH = '/pages/published/api/publish-file'
# ADR 0155: one assistant message runs up to eight model rounds, and a
# confirmation may save a network policy; both outlast the ordinary bound.
ASSISTANT_ACTIONS_TIMEOUT = 150
# The message routes of the company assistants: the upload routes above that end in assistant/api/.
ASSISTANT_API_PATHS = frozenset(path for path in UPLOAD_LIMITS if path.endswith('assistant/api/'))
# Django closed or refused the connection before it answered. The edge does not
# send the request again, because it cannot know whether Django acted on it; the caller may retry.
UPSTREAM_UNAVAILABLE = 'The service is temporarily unavailable. Try again in a moment.'
UPSTREAM_RETRY_SECONDS = '2'
# A request attribute: the edge started its own streamed answer and can send no other.
STREAMING = 'desktop_edge.streaming'
# A request attribute: Django's error handler made the upstream answer.
HANDLED = 'desktop_edge.handled'
# Application guard, not a network rate limit or security boundary: bound concurrent
# upstream requests per caller so one burst cannot saturate the WSGI worker pool.
MAX_CONCURRENT_PER_CALLER = 8
CALLER_LIMIT_RETRY_SECONDS = '1'
CALLER_LIMIT_TEXT = 'Too many parallel requests. Wait a moment and try again.'
STATIC_CONCURRENCY_EXEMPT = ('/static/', '/web-assets/', '/desktop/vendor/')
CONCURRENCY_EXEMPT_PATHS = frozenset({'/accounts/login/', '/accounts/logout/'})


def _caller_concurrency_key(request, trusted_client_header) -> str | None:
    """Content-free per-caller key for the in-flight concurrency guard (not a principal)."""
    # Match Django's cookie parser by keeping the last non-empty sessionid value.
    # Arbitrary forged sessionid values map to fresh keys because this is an application guard,
    # not a security boundary.
    session_token = ''
    for part in request.headers.get('Cookie', '').split(';'):
        name, sep, value = part.strip().partition('=')
        if sep and name.strip() == 'sessionid':
            token = value.strip()
            if token:
                session_token = token
    if session_token:
        return 's:' + hashlib.sha256(session_token.encode('utf-8')).hexdigest()[:32]
    if not trusted_client_header:
        return None
    client = edge_client_address(request.remote or '', request.headers, trusted_client_header)
    return 'i:' + client if client else None


def _strip_cookie_vary(headers):
    """Remove Cookie from Vary on public cacheable assets so shared caches do not split by session."""
    raw_values = headers.getall('Vary', [])
    if not raw_values:
        return
    kept = []
    seen = set()
    for raw in raw_values:
        for token in raw.split(','):
            name = token.strip()
            if not name or name.lower() == 'cookie':
                continue
            lower = name.lower()
            if lower not in seen:
                seen.add(lower)
                kept.append(name)
    headers.popall('Vary', None)
    if kept:
        headers['Vary'] = ', '.join(kept)


def log_edge_answer(request, status, layer, exception=None):
    """One line for each 5xx answer that the edge makes or passes on.

    It names the layer that failed (edge, django, or upstream for an answer that Django's
    error handler did not make), the method, the route words of the path without its query
    (`control_plane.availability.log_path`),
    and for an edge failure the exception classes of the chain and the innermost line of this
    application's code. It logs no body, cookie, token, link secret or exception message."""
    from control_plane.availability import failure_summary, log_path
    chain, _state, where = failure_summary(exception) if exception is not None else ('-', '-', '-')
    logging.getLogger(__name__).error('Edge answer: status=%s layer=%s method=%s path=%s exception=%s at=%s',
                                      status, layer, request.method, log_path(request.path), chain, where)


def edge_routes():
    """The per-path handling of one mounted edge: the routes of this module and the routes of the ``edge_routes``
    part. The open edition registers no such part, so it adds no route, and those paths keep the ordinary
    bounds and headers. A part can add request headers and upload bounds, POST routes with a longer timeout and
    their timeout answer, and GET routes that stream a bounded attachment unless their probe parameter is 1. These
    are application guards, not a security boundary."""
    from workspaces import extensions
    part = extensions.provided('edge_routes')
    if part is None:
        return SimpleNamespace(headers={}, upload_limits=UPLOAD_LIMITS, assistant_paths=ASSISTANT_API_PATHS,
                               slow_actions=frozenset(), slow_timeout=None, slow_answer=None,
                               downloads=frozenset(), download_limit=None, download_probe=None)
    upload_limits = {**UPLOAD_LIMITS, **part.UPLOAD_LIMITS}
    return SimpleNamespace(headers=dict(part.REQUEST_HEADERS), upload_limits=upload_limits,
                           assistant_paths=frozenset(path for path in upload_limits if path.endswith('assistant/api/')),
                           slow_actions=frozenset(part.SLOW_ACTIONS), slow_timeout=part.SLOW_ACTIONS_TIMEOUT,
                           slow_answer=dict(part.SLOW_ACTIONS_ANSWER), downloads=frozenset(part.DOWNLOAD_PATHS),
                           download_limit=part.DOWNLOAD_LIMIT, download_probe=part.DOWNLOAD_PROBE)


def _assistant_action(request, assistant_paths=ASSISTANT_API_PATHS):
    return request.method == 'POST' and (request.path in assistant_paths
                                         or request.path.startswith('/company/assistant/proposals/'))


async def bounded_body(request, upload_limits=UPLOAD_LIMITS):
    """The request body, refused past its route's bound without reading further."""
    limit = upload_limits.get(request.path, BODY_LIMIT)
    body = bytearray()
    async for chunk in request.content.iter_chunked(65536):
        body.extend(chunk)
        if len(body) > limit:
            raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=len(body))
    return bytes(body)


def _loopback(django_url):
    parsed = urlsplit(django_url)
    if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost') or parsed.path not in ('', '/'):
        raise ValueError('The controlled shell backend must be loopback HTTP.')


async def _edge_speech_post(django_url, path, request, payload, *, accept, limit, timeout_seconds,
                            trusted_client_header, csrf=None):
    """Single bounded loopback POST from the chat edge to a Django edge-only speech route."""
    headers = {key: request.headers[key] for key in ('Cookie', 'Origin', 'Referer', 'X-CSRFToken')
               if key in request.headers}
    if csrf is not None:
        headers['X-CSRFToken'] = csrf
    headers.update({'Host': request.host, 'X-Forwarded-Proto': 'https', 'Content-Type': 'application/json',
                    'Accept': accept, SPEAK_HEADER: '1'})
    client = edge_client_address(request.remote or '', request.headers, trusted_client_header)
    if client:
        headers[CLIENT_ADDRESS_HEADER] = client
    base = django_url.rstrip('/')
    encoded = json.dumps(payload)

    async def post_once(session, post_headers):
        async with session.post(base + path, headers=post_headers, data=encoded, allow_redirects=False) as upstream:
            content = bytearray()
            async for chunk in upstream.content.iter_chunked(min(65536, max(4096, limit))):
                content.extend(chunk)
                if len(content) > limit:
                    raise OSError('The speech answer passed its bound.')
            content_type = upstream.headers.get('Content-Type', '').split(';')[0].strip()
            csrf_failed = upstream.headers.get('X-CSRF-Failure') == '1'
            return upstream.status, content_type, bytes(content), csrf_failed

    async def fetch_csrf_token(session):
        refresh_headers = {'Host': request.host, 'X-Forwarded-Proto': 'https', 'Accept': 'application/json'}
        if 'Cookie' in request.headers:
            refresh_headers['Cookie'] = request.headers['Cookie']
        if client:
            refresh_headers[CLIENT_ADDRESS_HEADER] = client
        refresh_timeout = ClientTimeout(total=min(5, timeout_seconds), sock_connect=min(5, timeout_seconds),
                                        sock_read=min(5, timeout_seconds))
        async with session.get(base + '/csrf-token', headers=refresh_headers, timeout=refresh_timeout,
                               allow_redirects=False) as refresh:
            if refresh.status != 200:
                return None
            raw = await refresh.content.read(4097)
            if len(raw) > 4096:
                return None
            try:
                parsed = json.loads(raw.decode('utf-8'))
            except (ValueError, UnicodeError):
                return None
            token = parsed.get('token') if isinstance(parsed, dict) else None
            return token if isinstance(token, str) and token else None

    timeout = ClientTimeout(total=timeout_seconds, sock_connect=min(10, timeout_seconds), sock_read=timeout_seconds)
    async with ClientSession(timeout=timeout, cookie_jar=DummyCookieJar()) as session:
        status, content_type, content, csrf_failed = await post_once(session, headers)
        if status == 403 and csrf_failed:
            token = await fetch_csrf_token(session)
            if token is not None:
                status, content_type, content, _ = await post_once(session, {**headers, 'X-CSRFToken': token})
        return status, content_type, content


def speech_sender(django_url, *, trusted_client_header=None):
    """ADR 0305 slice 2: the ``speech`` call of ``workspaces.chat_service.mount_chat``. It sends one part of a reply's
    speech text, which the chat edge read from the member's own conversation, to the web application's provider
    voice route with the member's session, CSRF token and origin, and answers ``(status, content type, body)``. The
    body is bounded. This is an application guard, not a boundary."""
    _loopback(django_url)
    trusted_client_header = trusted_client_address_header(
        dezk_env.get(CLIENT_ADDRESS_SETTING, '') if trusted_client_header is None else trusted_client_header)

    async def send(request, payload):
        return await _edge_speech_post(django_url, SPEAK_PATH, request, payload, accept='audio/mpeg',
                                       limit=SPEAK_RESPONSE_LIMIT, timeout_seconds=SPEECH_TIMEOUT,
                                       trusted_client_header=trusted_client_header)
    return send


def speech_stream_opener(django_url, *, trusted_client_header=None):
    """ADR 0305 streaming dictation: edge-to-Django helpers for `/chat/speech/stream` to mint one ephemeral OpenAI
    Realtime transcription session and report its final duration and outcome when the WebSocket closes."""
    _loopback(django_url)
    trusted_client_header = trusted_client_address_header(
        dezk_env.get(CLIENT_ADDRESS_SETTING, '') if trusted_client_header is None else trusted_client_header)

    async def post_json(path, request, csrf, payload):
        status, _, content = await _edge_speech_post(django_url, path, request, payload, accept='application/json',
                                                     limit=32768, timeout_seconds=15,
                                                     trusted_client_header=trusted_client_header, csrf=csrf)
        try:
            data = json.loads(content.decode('utf-8')) if content else {}
        except (ValueError, UnicodeError):
            data = {}
        return status, data if isinstance(data, dict) else {}

    async def start(request, csrf, payload):
        return await post_json(STREAM_SESSION_PATH, request, csrf, payload)

    async def finish(request, csrf, payload):
        return await post_json(STREAM_FINISH_PATH, request, csrf, payload)

    return {'start': start, 'finish': finish}


def mount_shell(app, django_url, vendor_root, *, private_replica_header=False, trusted_client_header=None,
                max_concurrent_per_caller=MAX_CONCURRENT_PER_CALLER):
    _loopback(django_url)
    # The per-install front header, read once; an unknown value stops the edge.
    trusted_client_header = trusted_client_address_header(
        dezk_env.get(CLIENT_ADDRESS_SETTING, '') if trusted_client_header is None else trusted_client_header)
    root = Path(vendor_root).resolve()
    routes = edge_routes()
    shared = {}
    in_flight: dict[str, int] = {}

    from workspaces.app_edge import AppEdge
    from workspaces.desktop_gateway import RELEASE_ASSET_CACHE, STATIC_MODEL_CACHE, UNCACHED

    async def transport_policy(request, response):
        # The edge serves only TLS. Each response carries the policy, including an edge error.
        response.headers['Strict-Transport-Security'] = TRANSPORT_POLICY
        # The platform's browser policies, on an answer of the edge itself (chat, desktop, files, an edge error) too.
        # A published app (ADR 0138) keeps its own Permissions-Policy and the resource policy its edge forces.
        handler = getattr(request.match_info, 'handler', None)
        if not isinstance(getattr(handler, '__self__', None), AppEdge):
            response.headers.setdefault('Permissions-Policy', PERMISSIONS_POLICY)
            response.headers.setdefault('Cross-Origin-Resource-Policy', 'same-origin')

    app.on_response_prepare.append(transport_policy)

    async def client_session(_app):
        # One pooled session for every proxied request. It keeps no cookies:
        # each request carries only its own caller's Cookie header, and a
        # Set-Cookie reply is passed back, never stored for the next caller.
        shared['client'] = ClientSession(timeout=ClientTimeout(total=PROXY_TIMEOUT), cookie_jar=DummyCookieJar())
        try:
            yield
        finally:
            await shared.pop('client').close()

    app.cleanup_ctx.append(client_session)

    async def vendor(request):
        relative = request.match_info['path']
        target = (root / relative).resolve()
        if not target.is_relative_to(root) or not target.is_file() or target.suffix not in ('.js', '.json', '.txt'):
            raise web.HTTPNotFound()
        # The desktop frame imports the noVNC modules with CORS; the other files keep this site only.
        sharing = asset_sharing(200, 'text/javascript' if target.suffix == '.js' else 'text/plain',
                                'desktop/vendor/' + relative)
        return web.FileResponse(target, headers={**sharing, 'X-Content-Type-Options': 'nosniff'})

    async def forward(request, release_slot=None):
        if (request.path.startswith('/desktop/api/') or request.path.startswith('/chat/api')
                or request.path == '/desktop/ws' or request.headers.get('Upgrade')
                or request.path in (SPEAK_PATH, STREAM_SESSION_PATH, STREAM_FINISH_PATH)):
            raise web.HTTPNotFound()
        body = await bounded_body(request, routes.upload_limits)
        public_asset_path = request.path.startswith(('/static/', '/web-assets/'))
        vad_match = _VAD_ASSET_PATH.match(request.path)
        is_vad_asset = bool(vad_match and vad_match.group(1) in VAD_ASSET_RESPONSE_LIMITS)
        hashed_vad_request = is_vad_asset and 'm' in request.query
        allowed = ('Content-Type', 'Cookie', 'Origin', 'Referer', 'X-CSRFToken', 'Accept')
        if public_asset_path and not hashed_vad_request and request.method in ('GET', 'HEAD'):
            allowed += ('If-None-Match', 'If-Modified-Since')
        # A route of the part may read more request headers; no other path gets them.
        allowed += routes.headers.get(request.path, ())
        if request.path == ANNOUNCEMENT_FEED_PATH:
            # ADR 0208: the feed refuses a poll without this display binding (409). It is not a credential.
            allowed += ('X-Announcement-Context',)
        if request.path == SHARE_FILE_PATH:
            # ADR 0280: a shared file's name, title, reach and the shown file it follows travel beside its bytes.
            allowed += ('X-File-Name', 'X-Title', 'X-Visibility', 'X-Conversation', 'X-Path', 'X-Bot')
        if request.path == SPEECH_PATH:
            allowed += ('X-Clip-Seconds', 'X-Clip-Language')
        headers = {key: request.headers[key] for key in allowed if key in request.headers}
        headers.update({'Host': request.host, 'X-Forwarded-Proto': 'https'})
        # The allow list above drops any caller copy; the edge alone sets this value.
        client = edge_client_address(request.remote or '', request.headers, trusted_client_header)
        if client:
            headers[CLIENT_ADDRESS_HEADER] = client
        # A part's download route streams an attachment; its probe returns bounded JSON, not an attachment.
        # Match Django QueryDict.get: the last repeated value selects the probe.
        part_download = (request.method == 'GET' and request.path in routes.downloads
                           and request.query.getall(routes.download_probe, [''])[-1] != '1')
        published_path = request.method == 'GET' and PUBLISHED_FILE_PATH.fullmatch(request.path) is not None
        request_options = ({'timeout': ClientTimeout(total=None, sock_connect=10, sock_read=60)}
                           if part_download or published_path else {})
        if _assistant_action(request, routes.assistant_paths):
            request_options = {'timeout': ClientTimeout(total=ASSISTANT_ACTIONS_TIMEOUT, sock_connect=10,
                                                        sock_read=ASSISTANT_ACTIONS_TIMEOUT)}
        if request.method == 'POST' and request.path in routes.slow_actions:
            request_options = {'timeout': ClientTimeout(total=routes.slow_timeout, sock_connect=10,
                                                        sock_read=routes.slow_timeout)}
        if request.method == 'POST' and request.path == SPEECH_PATH:
            request_options = {'timeout': ClientTimeout(total=SPEECH_TIMEOUT, sock_connect=10, sock_read=SPEECH_TIMEOUT)}
        if request.method == 'POST' and request.path in MODEL_CHECK_PATHS:
            request_options = {'timeout': ClientTimeout(total=MODEL_CHECK_TIMEOUT, sock_connect=10,
                                                        sock_read=MODEL_CHECK_TIMEOUT)}
        if request.method == 'POST' and request.path == '/workspace/recover':
            # Leave room for HTTP before a front proxy times out.
            request_options = {'timeout': ClientTimeout(total=95, sock_connect=10, sock_read=95)}
        async with shared['client'].request(request.method, django_url.rstrip('/') + request.rel_url.path_qs,
                                            headers=headers, data=body, allow_redirects=False,
                                            **request_options) as upstream:
            # The mark of Django's error handler (control_plane.availability.HANDLER_HEADER); it is not passed on.
            request[HANDLED] = upstream.headers.get('X-Dezk-Error-Handler') == '1'
            outgoing = CIMultiDict()
            upstream_headers = (
                'content-type', 'set-cookie', 'location', 'cache-control', 'retry-after', 'vary',
                'x-frame-options', 'content-security-policy', 'permissions-policy',
                'cross-origin-opener-policy', 'cross-origin-resource-policy', 'clear-site-data',
            )
            if public_asset_path and not hashed_vad_request:
                upstream_headers += ('etag', 'last-modified')
            for key, value in upstream.headers.items():
                if key.lower() in upstream_headers:
                    # CASA 6.6.1: Clear-Site-Data of the sign-out and session-end answers (tenancy.sign_in.cleared).
                    outgoing.add(key, value)
                elif key.lower() == 'referrer-policy' and value in ('same-origin', 'no-referrer'):
                    outgoing.add(key, value)
                elif key.lower() == 'x-csrf-failure' and value == '1':
                    # The page refreshes an outdated CSRF token on this marker.
                    outgoing.add(key, value)
            if private_replica_header:
                replica = upstream.headers.get('X-Private-Web-Replica')
                if replica in ('web-a', 'web-b', 'web-c', 'web-d'):
                    outgoing['X-Private-Web-Replica'] = replica
            published_file = published_path and upstream.status == 200
            if (part_download or published_file) and upstream.status == 200:
                try:
                    size = int(upstream.headers['Content-Length'])
                except (KeyError, ValueError) as exc:
                    raise web.HTTPBadGateway() from exc
                disposition = upstream.headers.get('Content-Disposition', '').lower()
                if (size < 1 or size > (PUBLISHED_FILE_RESPONSE_LIMIT if published_file else routes.download_limit)
                        or not (disposition == 'attachment' if published_file else disposition.startswith('attachment;'))):
                    raise web.HTTPBadGateway()
                outgoing['Content-Length'] = str(size)
                outgoing['Content-Disposition'] = upstream.headers['Content-Disposition']
                outgoing['X-Content-Type-Options'] = 'nosniff'
                response = web.StreamResponse(status=200, headers=outgoing)
                request[STREAMING] = True
                if release_slot is not None:
                    release_slot()
                await response.prepare(request)
                written = 0
                async for chunk in upstream.content.iter_chunked(65536):
                    written += len(chunk)
                    if written > size:
                        raise ConnectionError('Download exceeded its declared size')
                    await response.write(chunk)
                if written != size:
                    raise ConnectionError('Download ended before its declared size')
                await response.write_eof()
                return response
            if request.path.startswith(('/static/', '/web-assets/')):
                # Only a script or a stylesheet that the opaque-origin frames load is shared with another origin.
                outgoing.update(asset_sharing(upstream.status, upstream.headers.get('Content-Type'),
                                              asset_name(request.path)))
            outgoing['X-Content-Type-Options'] = 'nosniff'
            response_limit = shell_response_limit(request.path)
            content = bytearray()
            async for chunk in upstream.content.iter_chunked(65536):
                content.extend(chunk)
                if len(content) > response_limit:
                    raise web.HTTPBadGateway()
            if upstream.status in (200, 304) and request.path.startswith('/static/tenancy/chat-assets/'):
                if _HASHED_STATIC_CHAT_ASSET.match(request.path):
                    outgoing['Cache-Control'] = RELEASE_ASSET_CACHE
                elif is_vad_asset:
                    if 'm' in request.query:
                        versions = request.query.getall('m', [])
                        if (upstream.status == 200 and request.method == 'GET' and len(request.query) == 1
                                and len(versions) == 1 and _VAD_MODEL_VERSION.match(versions[0])
                                and hmac.compare_digest(versions[0], hashlib.sha256(content).hexdigest()[:16])):
                            outgoing['Cache-Control'] = RELEASE_ASSET_CACHE
                        else:
                            # Serve the current upstream bytes without caching so already-open tabs and rolling
                            # deployments keep working while mismatched hashes never enter browser or edge caches.
                            outgoing['Cache-Control'] = UNCACHED
                    else:
                        outgoing['Cache-Control'] = STATIC_MODEL_CACHE
            public_cacheable = (
                upstream.status in (200, 304)
                and 'Set-Cookie' not in outgoing
                and (
                    (request.path.startswith('/web-assets/') and outgoing.get('Cache-Control') == RELEASE_ASSET_CACHE)
                    or (request.path.startswith('/static/tenancy/chat-assets/')
                        and outgoing.get('Cache-Control') in (RELEASE_ASSET_CACHE, STATIC_MODEL_CACHE))
                )
            )
            if public_cacheable:
                _strip_cookie_vary(outgoing)
            response = web.Response(status=upstream.status, headers=outgoing, body=content)
            if request.path.startswith(('/web-assets/', '/static/tenancy/chat-assets/')) and upstream.status == 200:
                # Public code and voice model assets only, so compressing them reveals nothing secret.
                response.enable_compression()
            return response

    async def proxy(request):
        caller_key = None
        exempt = request.path in CONCURRENCY_EXEMPT_PATHS or request.path.startswith(STATIC_CONCURRENCY_EXEMPT)
        if max_concurrent_per_caller and not exempt:
            # Application guard, not a network rate limit or security boundary.
            caller_key = _caller_concurrency_key(request, trusted_client_header)
        release_slot = None
        if caller_key is not None:
            if in_flight.get(caller_key, 0) >= max_concurrent_per_caller:
                return web.Response(
                    status=429,
                    text=CALLER_LIMIT_TEXT,
                    headers={'Retry-After': CALLER_LIMIT_RETRY_SECONDS, 'X-Content-Type-Options': 'nosniff'},
                )
            in_flight[caller_key] = in_flight.get(caller_key, 0) + 1
            released = False

            def release_slot():
                nonlocal released
                if released:
                    return
                released = True
                remaining = in_flight.get(caller_key, 0) - 1
                if remaining <= 0:
                    in_flight.pop(caller_key, None)
                else:
                    in_flight[caller_key] = remaining

        try:
            try:
                response = await forward(request, release_slot=release_slot)
            except web.HTTPException:
                raise
            except TimeoutError as exc:
                # aiohttp answers 504; its own log line does not name the path.
                log_edge_answer(request, 504, 'edge', exc)
                if request.method != 'POST' or request.path not in routes.slow_actions:
                    raise
                return web.json_response(routes.slow_answer, status=504)
            except ClientConnectionError as exc:
                if request.get(STREAMING):
                    log_edge_answer(request, 500, 'edge', exc)
                    raise
                # A closed or refused Django connection is a retryable 503, not an unexplained 500.
                log_edge_answer(request, 503, 'edge', exc)
                return web.Response(status=503, text=UPSTREAM_UNAVAILABLE, headers={'Retry-After': UPSTREAM_RETRY_SECONDS})
            except Exception as exc:
                # aiohttp answers 500; its own log line does not name the path.
                log_edge_answer(request, 500, 'edge', exc)
                raise
        finally:
            if release_slot is not None:
                release_slot()
        if response.status >= 500 and response.status != 503:
            # Django's 503 is a deliberate retry answer. Django's error handler marks
            # its answers; an unmarked 5xx is the WSGI server's own error page or a view's own answer.
            log_edge_answer(request, response.status, 'django' if request.get(HANDLED) else 'upstream')
        return response

    app.router.add_get('/desktop/vendor/{path:.*}', vendor)
    app.router.add_route('*', '/{path:.*}', proxy)
