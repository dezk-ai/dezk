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
An application page has ``Cross-Origin-Resource-Policy: same-origin``, so another site cannot load it as a resource.
``asset_sharing`` gives the cross-origin headers of a public asset (CASA scan finding F2, 2026-12-11).
"""
import re

from django.conf import settings

from control_plane import dezk_env

# The install's app origin, `https://<host>` with no port or path, or unset (workspaces.app_edge reads it too).
APP_ORIGIN_SETTING = 'DEZK_APP_ORIGIN'
APP_ORIGIN = re.compile(r'https://((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})/?\Z')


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

# The opaque-origin frames (/desktop/frame/, /pages/frame/, /files/run-frame/) load public assets from this site.
# A module script loads with CORS, so a script needs Access-Control-Allow-Origin. A stylesheet and a classic
# script load without CORS, so they need only Cross-Origin-Resource-Policy: cross-origin. The frames load no other
# type: their policies allow only data: and blob: images and fonts.
SCRIPT_TYPES = frozenset({'text/javascript', 'application/javascript'})
STYLE_TYPES = frozenset({'text/css'})


def asset_sharing(status, content_type):
    """The cross-origin headers of a public asset answer: CORS for a 200 script, a cross-origin resource policy for
    a 200 stylesheet, and same-origin for any other answer (another type, an error or a directory listing)."""
    media = (content_type or '').split(';')[0].strip().lower()
    if status == 200 and media in SCRIPT_TYPES:
        return {'Access-Control-Allow-Origin': '*', 'Cross-Origin-Resource-Policy': 'cross-origin'}
    if status == 200 and media in STYLE_TYPES:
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
            response.headers.setdefault('Permissions-Policy', PERMISSIONS_POLICY)
            response.headers.setdefault('Cross-Origin-Resource-Policy', 'same-origin')
        return response
