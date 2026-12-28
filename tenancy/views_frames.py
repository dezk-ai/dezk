"""Opaque-origin desktop, page, and HTML sandbox frame views."""
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET


@never_cache
@xframe_options_sameorigin
def desktop_frame(request):
    # Public code only. The opaque-origin frame receives no cookies or authority.
    response = render(request, 'tenancy/desktop_frame.html')
    # WebKit matches 'self' in a sandboxed frame against its opaque origin, so
    # the frame's own script and style were refused in Safari and the Ubuntu
    # app (2026-09-25); the platform origin is named beside 'self'. The host is
    # the one ALLOWED_HOSTS admitted; behind the edge the scheme is https.
    scheme = 'https' if request.META.get('HTTP_X_FORWARDED_PROTO') == 'https' else request.scheme
    origin = f'{scheme}://{request.get_host()}'
    response['Content-Security-Policy'] = (
        f"default-src 'none'; script-src 'self' {origin}; style-src 'self' {origin}; img-src data: blob:; "
        "connect-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
    return response


@never_cache
@xframe_options_sameorigin
@require_GET
def page_frame(request):
    """ADR 0224: the fixed document that runs a bot's interactive page.

    Public code only: the chat page sends the compiled module and its data in
    one message after the frame says it is ready. The sandbox gives the frame an
    opaque origin, with no cookie, storage or network. Its one script is a
    classic script, which needs no CORS header; the script gives the page its
    runtime from blob: addresses. The frontend build writes the include that
    names the script (page_frame_assets.html)."""
    from django.template import TemplateDoesNotExist
    try:
        response = render(request, 'tenancy/page_frame.html')
    except TemplateDoesNotExist:
        raise Http404 from None
    scheme = 'https' if request.META.get('HTTP_X_FORWARDED_PROTO') == 'https' else request.scheme
    origin = f'{scheme}://{request.get_host()}'
    response['Content-Security-Policy'] = (
        f"sandbox allow-scripts; default-src 'none'; script-src 'self' {origin} blob:; "
        f"style-src 'self' {origin} 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; "
        "frame-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
    return response


@never_cache
@xframe_options_sameorigin
@require_GET
def html_frame(request):
    """The fixed document that runs an HTML file after the member chooses to run it.

    Public code only: the chat page sends the file in one message. An HTML file has inline
    scripts and can need dynamic code, so the policy allows both, and the file is untrusted
    code. The sandbox gives the frame an opaque origin, with no cookie, storage or network."""
    response = render(request, 'tenancy/html_frame.html')
    scheme = 'https' if request.META.get('HTTP_X_FORWARDED_PROTO') == 'https' else request.scheme
    origin = f'{scheme}://{request.get_host()}'
    response['Content-Security-Policy'] = (
        f"sandbox allow-scripts; default-src 'none'; script-src 'self' {origin} blob: 'unsafe-inline' 'unsafe-eval'; "
        f"style-src 'self' {origin} 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; "
        "frame-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
    return response
