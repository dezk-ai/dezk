"""Optional static public product pages (about, privacy policy, terms of service, and logo).

The home page, privacy policy, terms of service and consent-screen logo are
fixed content: every visitor receives the same bytes, with no session,
database or tenant data, no cookie and no script. The operator of an install can enable them with
``DEZK_PUBLIC_PAGES=1`` (owner decision of 2026-11-25).
docs/editions.md: an extension may give the text of the about page, the privacy policy and the terms of service
(the template blocks ``public.about``, ``public.privacy`` and ``public.terms``, ``tenancy.templatetags.extensions``).
Without a block each page shows a short neutral text: the operator of an install sets its own terms and privacy policy.
"""
from pathlib import Path

from django.conf import settings
from django.http import Http404, HttpResponse
from django.template.loader import render_to_string
from django.views.decorators.http import require_GET

LOGO = Path(__file__).resolve().parent / 'static' / 'tenancy' / 'dezk-logo-120.png'
POLICY = "default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


def _enabled():
    if not settings.PUBLIC_PRODUCT_PAGES:
        raise Http404


def _page(template):
    _enabled()
    # render_to_string without a request: no context processor can add the
    # session, the user or a CSRF token to these pages.
    # docs/editions.md (owner, 2026-11-28): the footer names the edition that the install runs.
    from .edition_text import text
    response = HttpResponse(render_to_string(template, {'attribution': text('public.attribution')}))
    response['Content-Security-Policy'] = POLICY
    response['Cache-Control'] = 'public, max-age=3600'
    return response


@require_GET
def about(request):
    return _page('tenancy/public/about.html')


@require_GET
def privacy(request):
    return _page('tenancy/public/privacy.html')


@require_GET
def terms(request):
    return _page('tenancy/public/terms.html')


@require_GET
def logo(request):
    _enabled()
    response = HttpResponse(LOGO.read_bytes(), content_type='image/png')
    response['Cache-Control'] = 'public, max-age=86400'
    return response
