"""A sign-in again before a sensitive change (CASA 2.4.1; owner decision of 2026-12-09, amends ADR 0098).

A change of roles or ownership, an authenticator reset, an API key issue and a sign-in policy change need a sign-in
of this session in the last ``RECENT_SECONDS``. A sign-in again keeps the session data, gives the session a new key
(``tenancy.sign_in.sign_in_again``) and restarts its sign-in time; in a tree with extensions, that time counts only with the proof cookie of the browser
that signed in again (``tenancy.sign_in.extension_marks``). An application guard over the Django session, not a
security boundary: it limits what a stolen open session changes.
"""
from urllib.parse import urlencode

from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse

from .sign_in import AUTH_AT, _now, extension_marks

RECENT_SECONDS = 600
REASON = 'confirm'
MESSAGE = 'Sign in again to confirm this change, then make the change again.'


def is_recent(request, now=None):
    """True when this session signed in within ``RECENT_SECONDS``. A missing or malformed time fails closed."""
    signed_in_at = request.session.get(AUTH_AT)
    now = _now() if now is None else now
    if type(signed_in_at) not in (int, float) or not 0 <= now - signed_in_at <= RECENT_SECONDS:
        return False
    return _proved(request)


def _proved(request):
    """No proof part (the open edition; ``provided`` refuses a tree with extensions without one): the time alone
    counts. A part needs a ``sign_in_proved`` check that answers True or False; another part or answer refuses
    (``EditionRefused``)."""
    from workspaces.edition import EditionRefused
    marks = extension_marks()
    if marks is None:
        return True
    proved = getattr(marks, 'sign_in_proved', None)
    if not callable(proved):
        raise EditionRefused('The proof part has no sign_in_proved check.')
    result = proved(request)
    if type(result) is not bool:
        raise EditionRefused('The sign_in_proved check answers True or False only.')
    return result


def sign_in_again_url(back):
    """The sign-in page, which says why, and returns to the path ``back`` after a password sign-in."""
    return reverse('login') + '?' + urlencode({'reason': REASON, 'next': back})


def refusal(request, back, *, json=False):
    """The answer to a sensitive change without a recent sign-in: nothing is changed."""
    target = sign_in_again_url(back)
    if json:
        return JsonResponse({'error': MESSAGE, 'sign_in_again': target}, status=403)
    return redirect(target)
