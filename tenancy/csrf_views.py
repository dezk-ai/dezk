"""A stale page's CSRF token recovers without a reload.

Django issues a new CSRF token at each sign-in, so a sign-in in another tab of the
same browser profile leaves an open page with an outdated token. A CSRF rejection
is marked with X-CSRF-Failure, and a same-origin page reads the current token from
csrf_token and retries once. The middleware rejects before the view runs, so the
first attempt changed nothing. Same-origin policy keeps other sites from reading
the token; this grants no authority.
"""
import logging

from django.http import HttpResponseForbidden, JsonResponse
from django.middleware.csrf import get_token
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET


def csrf_failure(request, reason=''):
    # Django logs its CSRF refusals only with DEBUG on; one line names the route words of the
    # path and Django's reason, never a token, a link secret or the body.
    from control_plane.availability import log_path
    logging.getLogger(__name__).warning('CSRF refused: path=%s status=403 reason=%r',
                                        log_path(request.path), str(reason)[:160])
    response = HttpResponseForbidden('This page is out of date. Reload it and try again.',
                                     content_type='text/plain; charset=utf-8')
    response['X-CSRF-Failure'] = '1'
    return response


@never_cache
@require_GET
def csrf_token(request):
    return JsonResponse({'token': get_token(request)})
