"""The default Content-Security-Policy and the other browser policies of application pages.

This is a browser defence for pages that the application renders, not an isolation boundary.
A view that sets its own policy keeps it, so frames, downloads and published pages stay stricter.
Styles allow inline text because templates and browser libraries use it.
Form actions allow this site only (``settings.FORM_ACTION_SOURCES``): a form and the redirect after it stay on
this site. An extension's settings may add the sources that its own forms or their redirects reach.
Frames allow this site, ``blob:`` and the install's app origin (``DEZK_APP_ORIGIN``), because an app pane follows a
public app's link to that origin (workspaces.app_edge). An extension's settings may add the sources of its own frames
(``settings.FRAME_SOURCES``).
The Permissions-Policy lets only this site use the microphone, for chat dictation (ADR 0305); a frame of another
origin does not get it. The browser still asks the member before the first recording.
The policy turns off the other device and sensor features, which no page uses.
Every answer has the Permissions-Policy and ``Cross-Origin-Resource-Policy: same-origin``, so another site cannot
load it as a resource. The Content-Security-Policy is for pages only.
``asset_sharing`` gives the cross-origin headers of a public asset: only the assets that the opaque-origin frames load
are shared with another origin (CASA scan findings F2 and F3, 2026-12-11).
"""
import re

from django.conf import settings

from control_plane import dezk_env
from workspaces.env import APP_ORIGIN, APP_ORIGIN_SETTING


def app_origin():
    """The install's app origin as a CSP source, or None when it is unset or malformed (the edge then stops)."""
    found = APP_ORIGIN.match(dezk_env.get(APP_ORIGIN_SETTING, ''))
    return f'https://{found.group(1)}' if found else None


def form_action():
    """The form-action directive of the default policy."""
    return ' '.join(('form-action', *settings.FORM_ACTION_SOURCES))


def frame_src():
    """The frame-src directive of the default policy."""
    origin = app_origin()
    return ' '.join(('frame-src', *settings.FRAME_SOURCES, *((origin,) if origin else ())))


def policy():
    """The default policy of application pages."""
    return '; '.join((
        "default-src 'self'",
        # 'wasm-unsafe-eval' permits local WebAssembly compilation (e.g. Silero VAD for voice barge-in)
        # while keeping JavaScript eval() and inline scripts blocked.
        "script-src 'self' 'wasm-unsafe-eval'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "media-src 'self' blob:",
        frame_src(),
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'none'",
        form_action(),
        "frame-ancestors 'self'",
    ))


# ADR 0305 section 6: the microphone for this site only. The features after it are off for every origin.
# Clipboard, fullscreen and WebAuthn keep their browser default (this site), because pages use them.
PERMISSIONS_POLICY = ('microphone=(self), camera=(), display-capture=(), geolocation=(), payment=(), usb=(), '
                      'serial=(), hid=(), midi=(), accelerometer=(), gyroscope=(), magnetometer=()')

# The opaque-origin frames (/desktop/frame/, /pages/frame/, /files/run-frame/) load some public assets from this
# site. A module script, and each module that it imports, loads with CORS, so it needs Access-Control-Allow-Origin.
# A stylesheet and a classic script load without CORS, so they need only Cross-Origin-Resource-Policy: cross-origin.
# The frames load no other type: their policies allow only data: and blob: images and fonts.
# Each name is a logical asset name: the path under /static/ or under /web-assets/<release>/.
# The frame templates name these assets (tenancy/templates/tenancy/desktop_frame.html, html_frame.html, and the
# generated page_runtime.html and page_frame_assets.html); tenancy.test_bootstrap checks that each one is here.
# The page runtime build (frontend/vite.page.config.ts) writes only the page frame's modules, with content-hashed
# names, to its own folder, so the folder names them. /desktop/vendor/ holds only the noVNC modules of desktop.js.
FRAME_MODULES = frozenset({'tenancy/desktop.js'})
FRAME_MODULE_FOLDERS = ('tenancy/chat-assets/page/', 'desktop/vendor/')
FRAME_NO_CORS = frozenset({'tenancy/desktop.css', 'tenancy/html-frame.js'})
SCRIPT_TYPES = frozenset({'text/javascript', 'application/javascript'})
STYLE_TYPES = frozenset({'text/css'})
_ASSET_PATH = re.compile(r'/(?:static|web-assets/[^/]+)/(.+)\Z')


def asset_name(path):
    """The logical asset name of a /static/ or /web-assets/<release>/ request path, or None."""
    found = _ASSET_PATH.match(path)
    return found.group(1) if found else None


def asset_sharing(status, content_type, name):
    """The cross-origin headers of a public asset answer. A 200 or 304 module script of an opaque-origin frame gets
    CORS; a 200 or 304 stylesheet or classic script of such a frame gets a cross-origin resource policy. Every other
    answer (another script, another type, an error or a directory listing) is this site's only."""
    media = (content_type or '').split(';')[0].strip().lower()
    name = name or ''
    if status not in (200, 304):
        return {'Cross-Origin-Resource-Policy': 'same-origin'}
    script = media in SCRIPT_TYPES or (status == 304 and not media and name.endswith(('.js', '.mjs')))
    style = media in STYLE_TYPES or (status == 304 and not media and name.endswith('.css'))
    if script and (name in FRAME_MODULES or name.startswith(FRAME_MODULE_FOLDERS)):
        return {'Access-Control-Allow-Origin': '*', 'Cross-Origin-Resource-Policy': 'cross-origin'}
    if name in FRAME_NO_CORS or (style and name.startswith(FRAME_MODULE_FOLDERS)):
        return {'Cross-Origin-Resource-Policy': 'cross-origin'}
    return {'Cross-Origin-Resource-Policy': 'same-origin'}


class ContentSecurityMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.policy = policy()

    def __call__(self, request):
        response = self.get_response(request)
        if response.get('Content-Type', '').startswith('text/html'):
            response.headers.setdefault('Content-Security-Policy', self.policy)
        # Every answer: a script or JSON answer carries the same policies as a page. A public asset view sets its own
        # resource policy (asset_sharing).
        response.headers.setdefault('Permissions-Policy', PERMISSIONS_POLICY)
        response.headers.setdefault('Cross-Origin-Resource-Policy', 'same-origin')
        return response
