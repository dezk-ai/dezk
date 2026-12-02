"""Refuse credential effects that a routed writer does not convert, before external requests.

A writer that an extension routes the check to (``authority.write``) may refuse a credential effect that it does not
convert; without one, the check allows. This is an application guard.
"""

from functools import wraps

from django.http import HttpResponse

from workspaces.firecracker import ProviderDenied
from .authority_write_hooks import routed_write


@routed_write
def require_credential_profile(*, using='default'):
    """A routed writer raises ``ProviderDenied`` to refuse a credential effect on the connection ``using``."""


def credential_route(function):
    @wraps(function)
    def checked(request, *args, **kwargs):
        try:
            require_credential_profile()
        except ProviderDenied:
            # Keep pending state untouched. A notice stored in the session
            # would itself attempt an unsupported credential/session write.
            return HttpResponse('This action is unavailable. Contact your administrator.', status=503)
        return function(request, *args, **kwargs)
    return checked
