"""Sign-in hardening under ADR 0098.

Every login stamps its session with the time it signed in, the time of the
member's last activity and the method that authenticated it, and fixes the
session's expiry at the absolute limit. The middleware ends a session that is
past its idle or absolute limit, as sign-out would. A live session needs no
recent sign-in for a company change (ADR 0098 amendment, 2026-10-30), except
the changes that ``tenancy.recent_sign_in`` names (amendment of 2026-12-09).
Signing in again as the same user keeps the session and restarts its sign-in
time (ADR 0098 amendment, 2026-10-07). In a tree with extensions, a named part
(:func:`extension_marks`) keeps its own marks of each sign-in and adds them to
the answer of a live session. The renewal publisher reads the
same stamps, so edge authority stops with the session. Failed password
sign-ins are recorded without the password or raw username and throttled.

These are application guards over the Django session; none is a boundary.
"""
import hashlib
import hmac
from datetime import timedelta
from functools import wraps
from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.forms import AuthenticationForm, UsernameField
from django.contrib.auth.signals import user_logged_in
from django.contrib.auth.views import redirect_to_login
from django.db.models import Count
from django.dispatch import receiver
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .authority_write_hooks import routed_write
from .models import Membership, Organization, SignInFailure
from .recovery_address import recovery_address
from workspaces.metric_hooks import auth_outcome as auth_metric_outcome

AUTH_AT = 'auth_at'
AUTH_SEEN = 'auth_seen'
AUTH_METHOD = 'auth_method'
# CASA 3.3.1: True when a session of a provider passed a second factor: an authenticator code, or the MFA assertion
# that a company requires of its provider. The method `password_totp` carries its own code.
AUTH_FACTOR = 'auth_second_factor'
# The first app page after an interactive sign-in starts the member's computer once.
START_COMPUTER = 'start_computer_after_sign_in'
# The sign-in methods of the open edition. A tree with extensions adds the methods of its named part
# (:func:`extension_methods`), with the methods of a session that resolves no tenant; every other method is unknown
# and fails closed.
OPEN_METHODS = frozenset(('password', 'password_totp'))


class _Methods:
    """The sign-in methods of this tree, read when a caller asks (``method in METHODS``): the open methods and, in a
    tree with extensions, the methods of its part. An application guard over the session's stored method."""

    def _known(self):
        part = extension_methods()
        return OPEN_METHODS if part is None else OPEN_METHODS | part.METHODS | part.TENANTLESS_METHODS

    def __contains__(self, method):
        return method in self._known()


METHODS = _Methods()
ACTIVITY_PATH = '/api/session/activity'
# Authority renewals and alert registration are made by the page on its own;
# they are not the member acting and never extend an idle session.
PASSIVE_PATHS = frozenset(('/desktop/authorize', '/chat/authorize'))
PASSIVE_PREFIXES = ('/api/alerts/',)
# Ending the session on these paths must not redirect back to themselves.
SIGN_IN_PATHS = frozenset(('/accounts/login/', '/accounts/logout/', '/accounts/invitation/password/'))


def is_sign_in_path(path):
    if path in SIGN_IN_PATHS or path.startswith('/accounts/password/recovery/'):
        return True
    part = extension_methods()
    check = getattr(part, 'is_sign_in_path', None)
    return bool(callable(check) and check(path))


SEEN_WRITE_SECONDS = 30
USERNAME_FAILURES = 10
USERNAME_GLOBAL_FAILURES = 100
# CASA 1.1.1: refused authenticator codes have their own lower limit in the same window.
CODE_FAILURES = 5
ADDRESS_FAILURES = 50
FAILURE_WINDOW = timedelta(minutes=15)


def _now():
    return timezone.now().timestamp()


def session_is_current(data, now):
    """True while a session's stamps are inside the idle and absolute limits.
    ``data`` is a decoded session; missing or malformed stamps fail closed."""
    return ended_by(data, now) is None


def ended_by(data, now):
    """None while a session is current; otherwise why it ended: 'idle', 'maximum',
    or 'invalid' for missing or malformed stamps. The limits are the
    ones of the session's company, held in the session itself."""
    from .session_limits import of_session
    signed_in, seen = data.get(AUTH_AT), data.get(AUTH_SEEN)
    if type(signed_in) not in (int, float) or type(seen) not in (int, float) or data.get(AUTH_METHOD) not in METHODS:
        return 'invalid'
    idle, absolute = of_session(data)
    if absolute is not None and not now - signed_in < absolute:
        return 'maximum'
    if idle is not None and not now - seen < idle:
        return 'idle'
    return None


def method_of(request):
    return request.session.get(AUTH_METHOD) if hasattr(request, 'session') else None


def set_method(request, method):
    if method not in METHODS:
        raise ValueError('Unknown sign-in method.')
    request.session[AUTH_METHOD] = method


def second_factor_proved(request):
    """Whether this session passed a second factor since its last sign-in."""
    return method_of(request) == 'password_totp' or request.session.get(AUTH_FACTOR) is True


def prove_second_factor(request):
    """Record the second factor of a provider's session. Each new sign-in removes it."""
    request.session[AUTH_FACTOR] = True


@routed_write
def login_routed(request, user):
    """Whether a writer that an extension routes this login to (``authority.write``) keeps its metadata itself.
    Such a writer recognizes only the completed trusted callback of this request; it is not an independent grant.
    Without one, False: the login metadata is written below."""
    return False


def login_metadata(sender, user, request=None, **kwargs):
    if login_routed(request, user):
        # The routed writer records the last sign-in itself.
        # Do not open an additional shared-account SQL write.
        return
    from django.contrib.auth.models import update_last_login
    update_last_login(sender, user, **kwargs)


def install_login_metadata():
    user_logged_in.disconnect(dispatch_uid='update_last_login')
    user_logged_in.connect(login_metadata, dispatch_uid='update_last_login', weak=False)


@receiver(user_logged_in)
def stamp(sender, request, user, **kwargs):
    """Every login starts at the most restrictive method; extension sign-in
    paths name their own method after ``login`` returns. A login that asks for
    a method this tree does not know is refused and signed out, so it never
    becomes a password session. Every login also leaves with a new session key."""
    if request is None or not hasattr(request, 'session'):
        return
    method = getattr(request, 'sign_in_method', 'password')
    if method not in METHODS:
        from django.core.exceptions import PermissionDenied
        logout(request)
        raise PermissionDenied('Unknown sign-in method.')
    # CASA 2.3.3: Django ``login`` keeps the key of a session that is already signed in as this user. When the
    # session still has the key that the browser sent, give it a new one, so every sign-in issues a new session key
    # and a copy of the old session cookie stops working at once. ``sign_in_again`` does the same for its sessions.
    key = request.session.session_key
    if key is not None and key in (getattr(request, 'COOKIES', {}).get(settings.SESSION_COOKIE_NAME),
                                   getattr(request, '_restored_session_key', None)):
        request.session.cycle_key()
    login_routed(request, user)
    now = _now()
    request.session[AUTH_AT] = now
    request.session[AUTH_SEEN] = now
    request.session[AUTH_METHOD] = method
    request.session.pop(AUTH_FACTOR, None)
    _marked(request, again=False)
    request.session.set_expiry(timezone.now() + timedelta(seconds=settings.SIGN_IN_ABSOLUTE_SECONDS))
    request.session[START_COMPUTER] = True
    request._enforce_concurrent_session = True
    # The company's limits come with the sign-in, so later requests read no row.
    # The membership the page selects first, as `views.selected` does with no choice yet.
    from .session_limits import bind
    member = available_memberships(Membership.objects.filter(user=user, status=Membership.Status.ACTIVE),
                                   request).order_by('created_at').first()
    bind(request.session, str(member.pk) if member else None, member.organization_id if member else None)
    # ADR 0103: best effort; an unavailable audit service never blocks sign-in.
    from .audit_sink import signed_in
    signed_in(request, user)


def sign_in_again(request, user, method):
    """Restart the sign-in time of a current session already signed in as ``user``.

    ADR 0098 amendment, 2026-10-07: a member who signs in again keeps the
    session data, its chats, and its computer. CASA 2.3.3 (owner, 2026-12-11): every successful sign-in issues a new
    session key, so a copy of the old session cookie stops working at once. The edge authority bound to the old key's
    digest is no longer renewed from it; the page enrolls the new key. Returns False when
    the session is not this user's or is past its limits; a normal login applies."""
    login_routed(request, user)
    now = _now()
    current = getattr(request, 'user', None)
    if (current is None or not current.is_authenticated or current.pk != user.pk
            or not session_is_current(request.session, now)):
        return False
    request.session.cycle_key()
    request.session[AUTH_AT] = now
    request.session[AUTH_SEEN] = now
    from .session_limits import of_session, session_expiry
    _, absolute = of_session(request.session)
    request.session.set_expiry(session_expiry(now, absolute, now=now))
    set_method(request, method)
    request.session.pop(AUTH_FACTOR, None)
    request.session[START_COMPUTER] = True
    _marked(request, again=True)
    from .audit_sink import signed_in
    signed_in(request, user)
    return True


def method_reaches(method, organization):
    """ADR 0245: whether a sign-in method reaches a company under its sign-in policy."""
    if method == 'password':
        return organization.sign_in_policy == Organization.SignInPolicy.PASSWORD_ALLOWED
    if method == 'password_totp':
        return organization.sign_in_policy != Organization.SignInPolicy.FEDERATED_ONLY
    # A method that this tree does not know reaches no company. A method of the part that resolves no
    # tenant reaches no company either.
    part = extension_methods()
    return part is not None and method in part.METHODS


def available_memberships(queryset, request):
    """A password session never resolves a provider-only organization. A session of a method that the part of a
    tree with extensions names as resolving no tenant resolves none, and so does a session whose method this tree
    does not know."""
    part = extension_methods()
    if part is not None and method_of(request) in part.TENANTLESS_METHODS:
        return queryset.none()
    # ADR 0109: a locked company resolves for no member.
    queryset = queryset.filter(organization__locked_at__isnull=True)
    if method_of(request) == 'password':
        from .password_identity import without_admins
        # ADR 0245: only a password-allowed company answers a password alone.
        return without_admins(queryset.filter(organization__sign_in_policy=Organization.SignInPolicy.PASSWORD_ALLOWED))
    if method_of(request) == 'password_totp':
        return queryset.exclude(organization__sign_in_policy=Organization.SignInPolicy.FEDERATED_ONLY)
    # A method of an extension narrows the memberships in its part. A method that this
    # tree does not know resolves none, so a session never reaches every company of its person.
    method = method_of(request)
    if part is not None and method in part.METHODS:
        reached = part.memberships(method, queryset, request)
        if second_factor_proved(request):
            return reached
        # CASA 3.3.1: an administrator's membership needs a code after a provider sign-in too.
        from .password_identity import without_unproved_admins
        return without_unproved_admins(reached)
    return queryset.none()


def provider_factor_memberships(request):
    """The administrator memberships that this provider session reaches only after a code (CASA 3.3.1)."""
    part, method = extension_methods(), method_of(request)
    if part is None or method not in part.METHODS or second_factor_proved(request):
        return Membership.objects.none()
    from .password_identity import admins_awaiting_code
    reached = Membership.objects.filter(user=request.user, organization__locked_at__isnull=True)
    return admins_awaiting_code(part.memberships(method, reached, request))


def extension_methods():
    """The extension part for additional sign-in methods, or None in the open edition."""
    from workspaces.extensions import provided
    return provided('sign_in_reach')


def end_session(request, operation='login.expired'):
    """End a session as sign-out does: give the sign-in event and the session end to their handlers, end alerts,
    retire its edge authority, then log out. Retirement failure never keeps it open."""
    from .activity import record_login
    from .alert_views import end_alerts
    from .views import revoke, selected
    from workspaces.edition import EditionRefused
    from workspaces.errors import ProviderDenied
    from .audit_sink import session_ended
    record_login(request, operation)
    session_ended(request, selected(request), operation.replace('login.', 'session-'))
    end_alerts(selected(request), request.session.session_key)
    try:
        revoke(request, reason='session-expired')
    except (ProviderDenied, OSError):
        pass
    except EditionRefused as exc:
        # Note: the session still ends; a lost session.ended hook shows in the log.
        import logging
        logging.getLogger(__name__).error('Session end revocation refused: %s', exc)
    logout(request)


def _wants_json(request):
    return (request.path.startswith('/api/') or request.content_type == 'application/json'
            or 'X-CSRFToken' in request.headers or 'application/json' in request.headers.get('Accept', ''))


# CASA 6.6.1: a sign-out or session-end answer asks the browser to delete this site's cached pages and stored items
# (local storage, session storage, IndexedDB, Cache Storage and service workers), and it expires each cookie of this
# site by name. It does not send "cookies": a browser applies that to the whole registrable domain, so a sign-out at
# one host would also sign people out of the other hosts under the same domain.
# A browser guard, not a security boundary: the server ends the session itself.
CLEAR_SITE_DATA = '"cache", "storage"'
EXPIRED = 'Thu, 01 Jan 1970 00:00:00 GMT'


def site_cookies():
    """Each cookie that this site sets, with the attributes it is set with: (name, path, domain, secure, httponly,
    samesite). The session and CSRF cookies, Django's message cookie and, in a tree with extensions, the proof
    cookie of a sign-in again (the named part ``sign_in_marks``).
    The page's ``dezk_last_sign_in`` cookie is not here: it holds only the method and the name of the last sign-in that
    the person chose to keep on this device (frontend/src/last-sign-in.ts), and it stays after sign-out."""
    cookies = [
        (settings.SESSION_COOKIE_NAME, settings.SESSION_COOKIE_PATH, settings.SESSION_COOKIE_DOMAIN,
         settings.SESSION_COOKIE_SECURE, settings.SESSION_COOKIE_HTTPONLY, settings.SESSION_COOKIE_SAMESITE),
        (settings.CSRF_COOKIE_NAME, settings.CSRF_COOKIE_PATH, settings.CSRF_COOKIE_DOMAIN,
         settings.CSRF_COOKIE_SECURE, settings.CSRF_COOKIE_HTTPONLY, settings.CSRF_COOKIE_SAMESITE),
        # django.contrib.messages.storage.cookie.CookieStorage sets it with the session cookie's attributes.
        (getattr(settings, 'MESSAGE_COOKIE_NAME', 'messages'), '/', settings.SESSION_COOKIE_DOMAIN,
         settings.SESSION_COOKIE_SECURE, settings.SESSION_COOKIE_HTTPONLY, settings.SESSION_COOKIE_SAMESITE)]
    marks = extension_marks()
    proof = getattr(marks, 'PROOF_COOKIE', None)
    if proof:
        cookies.append((proof, '/', None, settings.SESSION_COOKIE_SECURE, True, 'Lax'))
    return cookies


def cleared(response):
    """The response with the CASA 6.6.1 ``Clear-Site-Data`` header and each cookie of this site expired."""
    response['Clear-Site-Data'] = CLEAR_SITE_DATA
    for name, path, domain, secure, httponly, samesite in site_cookies():
        response.set_cookie(name, '', max_age=0, expires=EXPIRED, path=path, domain=domain, secure=secure,
                            httponly=httponly, samesite=samesite)
    return response


# The sign-in page says why a session ended.
ENDED_REASONS = {'idle': 'You were signed out because you were inactive.',
                 'maximum': 'You were signed out because your session reached its maximum length.',
                 'admin': None, 'signed-out': 'You are signed out.'}


def ended_text(reason):
    """The text of an ended reason; the administrator text is a text of tenancy.edition_text."""
    from .edition_text import text
    return ENDED_REASONS[reason] or text('sign_in.ended_admin')


def _ended(request, ended=None):
    reason = ended if ended in ENDED_REASONS else None
    if _wants_json(request):
        return cleared(JsonResponse({'error': 'Your sign-in has ended. Reload this page and sign in again.',
                                     **({'reason': reason} if reason else {})}, status=401))
    response = redirect_to_login(request.get_full_path())
    if reason:
        response['Location'] += '&' + urlencode({'reason': reason})
    return cleared(response)


def api_login_required(view):
    """Like login_required, but a signed-out caller gets 401 JSON instead of a redirect.

    API clients read JSON endpoints with their own session and must see that
    the session ended; a redirect to the sign-in page looked like any other
    failure. This changes only the answer to a signed-out request, not who may
    call the view.
    """
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'error': 'signed-out', 'login_url': reverse('login')}, status=401)
        return view(request, *args, **kwargs)
    return wrapped


def _counts_as_activity(request):
    if request.path == ACTIVITY_PATH:
        return True
    if request.method in ('GET', 'HEAD', 'OPTIONS'):
        return request.headers.get('Sec-Fetch-Dest') == 'document'
    return request.path not in PASSIVE_PATHS and not request.path.startswith(PASSIVE_PREFIXES)


class SessionLimitMiddleware:
    """Enforce ADR 0098's idle and absolute limits. A process of an extension with its own sign-in pages uses a
    subclass that gives :meth:`sign_in_path` and :meth:`ended` for them."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            response = self.get_response(request)
            self._enforce_concurrent_if_open(request)
            return response
        now = _now()
        data = request.session
        reason = ended_by(data, now)
        if reason is None:
            from .session_limits import bind, needs_binding
            # A session takes its company's limits once, and again when it
            # selects another company. One lookup then; none on later requests.
            if needs_binding(data):
                from .views import selected
                member = selected(request)
                bind(data, str(member.pk) if member else None, member.organization_id if member else None)
                reason = ended_by(data, now)
        if reason is not None:
            preserved = self.preserved_sign_in_flow(request)
            end_session(request)
            for key, value in preserved.items():
                request.session[key] = value
            return self.get_response(request) if self.sign_in_path(request.path) else self.ended(request, reason)
        if _counts_as_activity(request) and now - data[AUTH_SEEN] >= SEEN_WRITE_SECONDS:
            data[AUTH_SEEN] = now
        from .session_limits import of_session, session_expiry
        if of_session(data)[1] is None and data.get_expiry_date().timestamp() - now < settings.SESSION_COOKIE_AGE / 2:
            data.set_expiry(session_expiry(now, None, now=now))
        response = self.get_response(request)
        marks = self._enforce_concurrent_if_open(request)
        return response if marks is None else marks.responding(request, response)

    @staticmethod
    def _enforce_concurrent_if_open(request):
        marks = extension_marks()
        if marks is None and getattr(request, 'user', None) is not None and request.user.is_authenticated:
            should_enforce = bool(getattr(request, '_enforce_concurrent_session', False))
            request._enforce_concurrent_session = False
            pending = bool(request.session.get('_pending_concurrent_limit'))
            if should_enforce or pending:
                from .sign_in_step import step_required
                if step_required(request):
                    if not pending:
                        request.session['_pending_concurrent_limit'] = True
                else:
                    request.session.pop('_pending_concurrent_limit', None)
                    if not request.session.session_key or request.session.modified:
                        request.session.save()
                    from .session_limits import enforce_concurrent_limit
                    from .views import selected
                    member = selected(request)
                    if member is not None:
                        enforce_concurrent_limit(member, keep_session_key=request.session.session_key)
        return marks

    def preserved_sign_in_flow(self, request):
        if not self.sign_in_path(request.path):
            return {}
        part = extension_methods()
        keys_for = getattr(part, 'callback_flow_keys', None)
        keys = keys_for(request.path) if callable(keys_for) else ()
        return {key: request.session[key] for key in keys if key in request.session}

    def sign_in_path(self, path):
        """Whether ``path`` is a sign-in page, which an ended session still reaches."""
        return is_sign_in_path(path)

    def ended(self, request, reason):
        """The answer to a request whose session ended for ``reason``."""
        return _ended(request, ended=reason)


def extension_marks():
    """The extension part for sign-in session marks, or None in the open edition."""
    from workspaces.extensions import provided
    return provided('sign_in_marks')


def _marked(request, *, again):
    marks = extension_marks()
    if marks is not None:
        marks.signed_in(request=request, again=again)


def limits(request):
    """Template context: the idle limit the page paces its activity reports by."""
    from .session_limits import of_session
    session = getattr(request, 'session', None)
    idle = of_session(session)[0] if session is not None else settings.SIGN_IN_IDLE_SECONDS
    return {'sign_in_idle_seconds': '' if idle is None else idle}


def remaining(request):
    """The seconds left before this session's idle and maximum limits (None when off)."""
    from .session_limits import of_session
    idle, absolute = of_session(request.session)
    now = _now()
    return {'idle_limit': idle,
            'idle_remaining': None if idle is None else max(0, int(request.session.get(AUTH_SEEN, now) + idle - now)),
            'maximum_remaining': None if absolute is None else max(0, int(request.session.get(AUTH_AT, now) + absolute - now))}


@never_cache
@require_POST
def activity(request):
    """The page reports member input here; the middleware records it."""
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Your sign-in has ended. Reload this page and sign in again.'}, status=401)
    return JsonResponse(remaining(request))


@never_cache
def session_limits(request):
    """How long this session has left. Reading it is not activity."""
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed.'}, status=405)
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Your sign-in has ended. Reload this page and sign in again.'}, status=401)
    return JsonResponse(remaining(request))


def username_digest(username):
    normalized = (username or '').strip().casefold().encode('utf-8', 'replace')[:512]
    return hmac.new(settings.SECRET_KEY.encode(), b'sign-in-failure:' + normalized, hashlib.sha256).hexdigest()


def client_address(request):
    """The client address that the per-address limit counts, or ''.

    A non-loopback peer is the client. Behind the loopback edge every request
    shares one peer, so a shared limit would lock everyone out; there the edge's
    replaced address is used, only in the trusted edge mode. The edge sets it from a non-loopback socket
    peer, or from the front header that the install trusts. An application
    guard: it selects a throttle count, never an identity.
    """
    trusted = settings.PASSWORD_RECOVERY_TRUSTED_EDGE
    return recovery_address(request.META.get('REMOTE_ADDR', ''),
                            request.META.get('HTTP_X_DEZK_CLIENT_ADDRESS', ''), trusted_edge=trusted)


def username_throttled(username, now=None, *, address):
    """Whether this (username, address) pair reached ``USERNAME_FAILURES``, or the username
    reached ``USERNAME_GLOBAL_FAILURES`` across addresses (each address capped at
    ``USERNAME_FAILURES`` so one address cannot lock out others). An application guard."""
    since = (now or timezone.now()) - FAILURE_WINDOW
    counts = dict(
        SignInFailure.objects.filter(created_at__gte=since, username_digest=username_digest(username))
        .values_list('address').annotate(n=Count('id'))
    )
    if counts.get(address, 0) >= USERNAME_FAILURES:
        return True
    return sum(min(count, USERNAME_FAILURES) for count in counts.values()) >= USERNAME_GLOBAL_FAILURES


def code_throttled(username, now=None):
    """Whether the code step of this username refused ``CODE_FAILURES`` codes in the window. An application guard."""
    since = (now or timezone.now()) - FAILURE_WINDOW
    return SignInFailure.objects.filter(created_at__gte=since, username_digest=username_digest(username),
                                        method='password_totp').count() >= CODE_FAILURES


def address_throttled(address, now=None):
    since = (now or timezone.now()) - FAILURE_WINDOW
    return bool(address) and SignInFailure.objects.filter(created_at__gte=since, address=address
                                                          ).count() >= ADDRESS_FAILURES


def record_failure(username, address, method='password'):
    digest = username_digest(username)
    SignInFailure.objects.create(username_digest=digest, address=address, method=method)
    # ADR 0103: best effort, and never the username itself.
    from .audit_sink import sign_in_refused
    sign_in_refused(digest, address, method)


def purge_failures(*, now, limit=20000, batch=5000):
    """Delete refused sign-ins older than MAX_DAYS (92 days), in bounded batches.
    Returns the number deleted."""
    from .record_purges import MAX_DAYS
    old = SignInFailure.objects.filter(created_at__lt=now - timedelta(days=MAX_DAYS))
    deleted = 0
    while deleted < limit:
        ids = list(old.values_list('pk', flat=True)[:min(batch, limit - deleted)])
        if not ids:
            break
        deleted += SignInFailure.objects.filter(pk__in=ids).delete()[0]
    return deleted


ADMIN_SIGN_IN = 'admin_sign_in'


class PasswordSignInForm(AuthenticationForm):
    """Resolve an email or legacy username, then require the account password."""

    username = UsernameField(label='Email or username', max_length=254)

    def clean(self):
        from .password_identity import resolve
        from .models import User
        identifier = self.cleaned_data.get('username')
        address = client_address(self.request) if self.request is not None else ''
        user = resolve(identifier)
        key = user.get_username() if user is not None else identifier
        limited = identifier is not None and address_throttled(address)
        if limited or (identifier is not None and (
                username_throttled(identifier, address=address) or username_throttled(key, address=address))):
            auth_metric_outcome(self.request,'rate_limited')
            # Every refused attempt is still recorded so the offending address stays throttled, while
            # per-address counting with a capped global limit prevents single-IP lockout DoS (owner, 2026-12-20).
            record_failure(key, address)
            raise self.get_invalid_login_error()
        try:
            if identifier is not None and user is None:
                # Match the ordinary missing-user password-hash work.
                User().set_password(self.cleaned_data.get('password'))
                raise self.get_invalid_login_error()
            if user is not None:
                self.cleaned_data['username'] = user.get_username()
            return super().clean()
        except forms.ValidationError:
            if identifier is not None:
                record_failure(key, address)
            raise

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        from .password_identity import admin_sign_in_required, permitted
        if not permitted(user):
            auth_metric_outcome(self.request,'policy_refused')
            # The password was right, so saying why reveals nothing to a stranger.
            if admin_sign_in_required(user):
                raise forms.ValidationError('Administrators need another sign-in.', code=ADMIN_SIGN_IN)
            raise self.get_invalid_login_error()
