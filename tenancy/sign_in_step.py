"""ADR 0245: the code step of a password sign-in, and enrollment at first sign-in.

A password session reaches only what a password alone reaches. This page upgrades it to
`password_totp` after an authenticator code or a recovery code. These are application guards.
"""
import base64
import hashlib
import hmac
from io import BytesIO

from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from workspaces.sign_in_seed_contract import CODE_DIGITS

from . import sign_in_factor as factor
from .models import CohortInvitation
from .password_identity import factor_memberships, factor_required
from .audit_sink import AuditUnavailable
from .session_limits import AUTH_LIMITS
from .sign_in import AUTH_AT, AUTH_SEEN, _now, address_throttled, client_address, code_throttled, method_of, record_failure, set_method, username_throttled

METHOD = 'password_totp'
# The page to return to after the code step: a local path that the sign-in page validated.
NEXT = 'second_factor_next'
# The first administrator of a company starts at the setup to-do list of the Admin Overview.
SETUP_LIST = '#drawer=settings&tab=overview'
# CASA 1.3.1: the time of the authenticator code after which this session may make new recovery codes once.
RENEW = 'second_factor_renew'
RENEW_SECONDS = 600
# Opaque HMAC marker of the unconfirmed setup handle shown in this session; holds neither the seed nor the raw handle.
SETUP = 'second_factor_setup'


def keep_next(request, target):
    """Keep the validated return path of the password step for the code step; an empty one keeps nothing."""
    request.session.pop(NEXT, None)
    if target:
        request.session[NEXT] = target


def _next(request):
    target = request.session.pop(NEXT, None)
    if type(target) is str and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()},
                                                               require_https=request.is_secure()):
        return target
    return reverse('home')


@sensitive_variables('uri', 'buffer')
def _qr(uri):
    import qrcode
    from qrcode.image.svg import SvgPathImage
    buffer = BytesIO()
    qrcode.make(uri, image_factory=SvgPathImage, box_size=8, border=2).save(buffer)
    return 'data:image/svg+xml;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')


def _account(user):
    return user.email or user.get_username()


def _setup_token(handle):
    """Opaque marker for one unconfirmed setup key; holds neither the seed nor the raw custody handle."""
    return hmac.new(settings.SECRET_KEY.encode(), f'second-factor-setup:{handle}'.encode(),
                    hashlib.sha256).hexdigest()[:32]


def _setup(request, *, error=''):
    member = factor_memberships(request.user).select_related('user').order_by('created_at', 'pk').first()
    uri = factor.begin(member)
    key = uri.split('secret=', 1)[1].split('&', 1)[0]
    unconfirmed = factor.pending(request.user)
    token = _setup_token(unconfirmed.handle) if unconfirmed is not None else ''
    if token:
        request.session[SETUP] = token
    else:
        request.session.pop(SETUP, None)
    return _page(request, 'enroll', error=error, qr=_qr(uri), setup_key=key, setup_token=token)


def _page(request, mode, status=200, **context):
    response = render(request, 'tenancy/second_factor.html',
                      {'mode': mode, 'email': _account(request.user), **context}, status=status)
    # same-origin: with no-referrer a browser sends Origin: null, and the CSRF check refuses the form.
    response['Referrer-Policy'] = 'same-origin'
    return response


def _finish(request):
    from .activity import record_login
    # An extension may end a membership's setup at its first code (the named part ``security_page``).
    from .security_setup import security_part
    page = security_part()
    if page is not None:
        page.finish_setup(request.user)
    # A new session key: the upgraded session is not the one that a stolen password opened.
    request.session.cycle_key()
    # The password-only session reached no company, so its limits name none. The next
    # request binds them to the company, which also lets a reset find this session.
    request.session.pop(AUTH_LIMITS, None)
    request.session.pop(SETUP, None)
    set_method(request, METHOD)
    # The sign-in ends at this step, so its time counts from here (a sign-in again before a change, CASA 2.4.1).
    now = _now()
    request.session[AUTH_AT] = now
    request.session[AUTH_SEEN] = now
    from .session_limits import bind
    from .views import selected
    member = selected(request)
    bind(request.session, str(member.pk) if member else None, member.organization_id if member else None)
    record_login(request, 'login.started', METHOD)


def _refused(request):
    record_failure(request.user.get_username(), client_address(request), METHOD)


def _renew(request):
    """CASA 1.3.1: new recovery codes, once, within 10 minutes of the authenticator code of this sign-in."""
    started = request.session.pop(RENEW, None)
    if method_of(request) != METHOD or type(started) not in (int, float) or not 0 <= _now() - started <= RENEW_SECONDS:
        return redirect('home')
    try:
        codes = factor.renew_recovery_codes(request.user)
    except (factor.FactorUnavailable, AuditUnavailable):
        return _page(request, 'unavailable', status=503)
    if codes is None:
        return redirect('home')
    return _page(request, 'recovery', codes=codes, expires=factor.recovery_expiry(request.user), next=_next(request))


@never_cache
@login_required
@sensitive_post_parameters('code')
def second_factor(request):
    user = request.user
    if request.method == 'POST' and request.POST.get('action') == 'renew':
        return _renew(request)
    if method_of(request) != 'password' or not factor_required(user):
        return redirect('home')
    address = client_address(request)
    if address_throttled(address) or username_throttled(user.get_username(), address=address) or code_throttled(user.get_username()):
        return _page(request, 'limited', status=429)
    code = request.POST.get('code', '').strip()
    try:
        if factor.active(user) is not None:
            if request.method != 'POST':
                return _page(request, 'code')
            authenticator = len(code) == CODE_DIGITS and code.isdigit()
            accepted = factor.verify(user, code) if authenticator else factor.use_recovery_code(user, code)
            if accepted:
                _finish(request)
                # CASA 1.3.1: in the last 30 days of the recovery codes, or when none is left, an authenticator
                # code (never a recovery code) lets the member make new codes once.
                if authenticator and factor.renewal_due(user):
                    request.session[RENEW] = _now()
                    return _page(request, 'renew', expires=factor.recovery_expiry(user),
                                 next=_next(request))
                return redirect(_next(request))
            _refused(request)
            return _page(request, 'code', error='That code was not accepted.')
        unconfirmed = factor.pending(user)
        current_token = _setup_token(unconfirmed.handle) if unconfirmed is not None else ''
        if request.method == 'POST' and request.POST.get('action') == 'rescan':
            return _setup(request)
        if request.method != 'POST':
            # Keep an unconfirmed setup key that this session already showed so a reload or second tab
            # does not silently invalidate the QR code the member is scanning.
            session_token = request.session.get(SETUP)
            if current_token and type(session_token) is str and hmac.compare_digest(session_token, current_token):
                return _page(request, 'retry', setup_token=current_token, already_shown=True)
            return _setup(request)
        shown_token = request.POST.get('setup', '')
        if shown_token and (not current_token or not hmac.compare_digest(shown_token, current_token)):
            # A newer setup page replaced the unconfirmed key shown in this tab.
            return _page(request, 'retry', setup_token=current_token, replaced=True,
                         error='A newer setup page replaced this setup key. '
                               'Enter the code from the newer page, or scan a new setup code.')
        codes = factor.confirm(user, code)
        if codes is None:
            _refused(request)
            # The app keeps the first seed, so the member tries again without a second scan.
            return _page(request, 'retry', error='That code was not accepted.', setup_token=current_token)
        _finish(request)
        return _page(request, 'recovery', codes=codes, expires=factor.recovery_expiry(user), next=_next(request))
    except (factor.FactorUnavailable, AuditUnavailable):
        return _page(request, 'unavailable', status=503)


def _already_accepted_redirect(request, secret):
    """If this signed-in user already accepted this exact invitation (e.g. double submit or Back),
    send them forward instead of stranding them on a 403 error."""
    if not request.user.is_authenticated or not isinstance(secret, str) or not 20 <= len(secret) <= 256:
        return None
    from .enrollment import _digest
    if CohortInvitation.objects.filter(token_sha256=_digest(secret), accepted_by=request.user).exists():
        if method_of(request) == 'password' and factor_required(request.user):
            return redirect('second-factor')
        return redirect('home')
    return None


@never_cache
@sensitive_post_parameters('password', 'confirm')
def password_invitation(request):
    """ADR 0245: an invited member of a company on the authenticator policy sets a password."""
    from .enrollment import EnrollmentDenied, accept_password_invitation, invitation_digest
    secret = request.POST.get('invitation') or request.GET.get('invitation', '')
    error = ''
    if request.method != 'POST':
        try:
            invitation_digest(secret)  # A used, expired or unknown link shows no password form.
        except EnrollmentDenied:
            resumed = _already_accepted_redirect(request, secret)
            if resumed is not None:
                return resumed
            return render(request, 'tenancy/enrollment_denied.html', {
                'auth_snapshot': {'mode': 'invitation-unavailable', 'loginUrl': reverse('login')}}, status=403)
    if request.method == 'POST':
        password = request.POST.get('password', '')
        if password != request.POST.get('confirm', ''):
            error = 'The passwords do not match.'
        else:
            try:
                enrollment = accept_password_invitation(secret, password)
            except ValidationError as exc:
                error = ' '.join(exc.messages)
            except (EnrollmentDenied, CohortInvitation.DoesNotExist):
                resumed = _already_accepted_redirect(request, secret)
                if resumed is not None:
                    return resumed
                return render(request, 'tenancy/enrollment_denied.html', {
                    'auth_snapshot': {'mode': 'invitation-unavailable', 'loginUrl': reverse('login')}}, status=403)
            else:
                login(request, enrollment.user, backend='django.contrib.auth.backends.ModelBackend')
                set_method(request, 'password')
                request.session['company_membership'] = str(enrollment.membership.pk)
                if CohortInvitation.objects.filter(accepted_by=enrollment.user, owner_setup=True).exists():
                    keep_next(request, reverse('home') + SETUP_LIST)
                return redirect('second-factor')
    # same-origin: the form posts here, and the secret never leaves the origin.
    response = render(request, 'tenancy/password_invitation.html', {'invitation': secret, 'error': error},
                      status=400 if error else 200)
    response['Referrer-Policy'] = 'same-origin'
    return response
