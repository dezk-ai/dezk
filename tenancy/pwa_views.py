"""Installation routes for the web application (ADR 0097).

The manifest and service worker live at the site root so the worker's scope is
the application. The worker comes from the request's pinned web release when
one is selected, else from the running tree, and so do the assets that an extension adds after it.
Neither route reads member data.
"""
import json
import os
import stat

from django.conf import settings
from django.contrib.staticfiles import finders
from django.http import Http404, HttpResponse
from django.templatetags.static import static
from django.views.decorators.http import require_GET

from control_plane.web_templates import TemplateDeploymentError, current_asset


def _asset(name):
    """The bytes and public URL of one application asset."""
    pinned = current_asset(name)
    if pinned is not None:
        release, path = pinned
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(descriptor, 'rb') as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022 or info.st_size > 256 * 1024:
                    raise Http404
                return source.read(), f'/web-assets/{release}/{name}'
        except (OSError, TemplateDeploymentError):
            raise Http404 from None
    path = finders.find(name)
    if not path:
        raise Http404
    with open(path, 'rb') as source:
        return source.read(), static(name)


def _appended(name):
    """The bytes of an asset that an extension adds after the worker, or None when the pinned web release has no
    such asset because it is older than the asset: that release serves its own worker unchanged."""
    pinned = current_asset(name)
    if pinned is not None and not os.path.lexists(pinned[1]):
        return None
    return _asset(name)[0]


@require_GET
def service_worker(request):
    # docs/editions.md: an extension may add assets after the worker.
    from workspaces.extensions import registry
    body, _ = _asset('tenancy/sw.js')
    for entry in registry('web').entries():
        for name in entry.get('service_worker', ()):
            added = _appended(name)
            if added is not None:
                body += b'\n' + added
    response = HttpResponse(body, content_type='text/javascript')
    # Browsers check the worker for updates; never let a cache pin an old one.
    response['Cache-Control'] = 'no-cache'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@require_GET
def manifest(request):
    icons = []
    for name, size, purpose in (('tenancy/icon-192.png', '192x192', 'any'), ('tenancy/icon-512.png', '512x512', 'any'),
                                ('tenancy/icon-maskable-512.png', '512x512', 'maskable')):
        icons.append({'src': _asset(name)[1], 'sizes': size, 'type': 'image/png', 'purpose': purpose})
    body = {'name': settings.PRODUCT_NAME, 'short_name': settings.PRODUCT_NAME, 'id': '/', 'start_url': '/', 'scope': '/',
            'display': 'standalone', 'background_color': '#0e1013', 'theme_color': '#0e1013', 'icons': icons}
    response = HttpResponse(json.dumps(body), content_type='application/manifest+json')
    response['Cache-Control'] = 'no-cache'
    response['X-Content-Type-Options'] = 'nosniff'
    return response
