"""The default Content-Security-Policy of application pages.

This is a browser defence for pages that the application renders, not an isolation boundary.
A view that sets its own policy keeps it, so frames, downloads and published pages stay stricter.
Styles allow inline text because templates and browser libraries use it.
Form actions allow this site only (``settings.FORM_ACTION_SOURCES``): a form and the redirect after it stay on
this site. An extension's settings may add the sources that its own forms or their redirects reach.
Frames allow any HTTPS target because a published app can have its own hostname.
The Permissions-Policy lets only this site use the microphone, for chat dictation (ADR 0305); a frame of another
origin does not get it. The browser still asks the member before the first recording.
"""
from django.conf import settings


def form_action():
    """The form-action directive of the default policy."""
    return ' '.join(('form-action', *settings.FORM_ACTION_SOURCES))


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
        "frame-src 'self' blob: https:",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'none'",
        form_action(),
        "frame-ancestors 'self'",
    ))


# ADR 0305 section 6.
PERMISSIONS_POLICY = 'microphone=(self)'


class ContentSecurityMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.policy = policy()

    def __call__(self, request):
        response = self.get_response(request)
        if response.get('Content-Type', '').startswith('text/html'):
            response.headers.setdefault('Content-Security-Policy', self.policy)
            response.headers.setdefault('Permissions-Policy', PERMISSIONS_POLICY)
        return response
