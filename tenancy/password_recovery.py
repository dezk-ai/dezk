"""Public password recovery with opaque replies and a bounded mail queue.

These are application guards. Recovery changes no tenant membership. Password hashing invalidates previous
sessions through Django and the existing publication checks. A staff account has no recovery here.
CASA 2.2.2: after the new password commits, recovery also deletes the user's web sessions at once and retires every
active connector grant of the user (the refresh tokens of its connections), so the member connects again.
"""
import hashlib
import hmac
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.views import INTERNAL_RESET_SESSION_TOKEN, PasswordResetConfirmView
from django.core.mail import send_mail
from django.db import DatabaseError, close_old_connections, transaction
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .edition_text import text
from .models import ConnectorGrant, Membership, Organization, PasswordRecoveryThrottle, User
from .password_identity import recoverable, resolve
from .recovery_address import recovery_address
from .sign_in import client_address

log = logging.getLogger(__name__)
WINDOW = timedelta(hours=1)
GLOBAL_LIMIT, ADDRESS_LIMIT, EMAIL_LIMIT = 100, 20, 5
MAIL_CAPACITY = 8
_pending = threading.BoundedSemaphore(MAIL_CAPACITY)
_executor_lock = threading.Lock()
_executor = None


class RecoveryRequestForm(forms.Form):
    email = forms.EmailField(label='Account email', max_length=254,
        widget=forms.EmailInput(attrs={'autocomplete': 'email', 'autofocus': True}))


def _digest(value):
    return hmac.new(settings.SECRET_KEY.encode(), b'password-recovery:' + value.encode(), hashlib.sha256).hexdigest()


def _origin():
    origin = urlsplit(settings.PUBLIC_ORIGIN)
    if (origin.scheme != 'https' or not origin.hostname or origin.username or origin.password
            or origin.path not in ('', '/') or origin.query or origin.fragment):
        return None
    return settings.PUBLIC_ORIGIN.rstrip('/')


def available():
    return bool(settings.EMAIL_HOST and _origin())


@transaction.atomic
def reserve_request(email, address, *, now=None):
    """The global row serializes all bucket updates across web workers."""
    address = recovery_address(address)
    if not address:
        return False
    now = now or timezone.now()
    specs = [('global', GLOBAL_LIMIT), (f'address:{address}', ADDRESS_LIMIT),
             (f'email:{email.strip().casefold()[:254]}', EMAIL_LIMIT)]
    admitted = []
    for key, limit in specs:
        digest = _digest(key)
        PasswordRecoveryThrottle.objects.get_or_create(key=digest, defaults={'window_started': now})
        row = PasswordRecoveryThrottle.objects.select_for_update().get(pk=digest)
        if now - row.window_started >= WINDOW:
            row.window_started, row.count, row.next_allowed = now, 0, None
        if row.count >= limit or row.next_allowed is not None and row.next_allowed > now:
            return False
        admitted.append((key, row))
    # A later refusal must not consume any earlier bucket's allowance.
    for key, row in admitted:
        row.count += 1
        if key.startswith('email:'):
            row.next_allowed = now + timedelta(minutes=1)
        row.save(update_fields=['window_started', 'count', 'next_allowed'])
    # Keys contain no raw address or email. Keep only recent limit buckets.
    PasswordRecoveryThrottle.objects.filter(window_started__lt=now - WINDOW * 2).delete()
    return True


def deliver_mail(email):
    """Only the trusted existing account email receives a recovery link."""
    from .audit_sink import composed, emit, records
    if not available():
        return
    composer = records()
    user = resolve(email)
    if user is None or user.email.strip().casefold() != email.strip().casefold() or not recoverable(user):
        return
    path = reverse('password-recovery-confirm', kwargs={
        'uidb64': urlsafe_base64_encode(force_bytes(user.pk)), 'token': default_token_generator.make_token(user)})
    link = _origin() + path
    record = composed('password.recovery-link', {'user': str(user.pk), 'request': uuid4().hex}, composer)
    emit({**record, 'outcome': 'reserved'}, required=True)
    try:
        sent = send_mail(f'Reset your {settings.PRODUCT_NAME} password',
            f'Use this private link to choose a new {settings.PRODUCT_NAME} password:\n\n' + link +
            '\n\nThis link expires in one hour and works once. Changing your password ends previous sessions and disconnects your connected apps.\n'
            + text('recovery.mail_unchanged') +
            'If you did not request this, ignore this email.\n',
            settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False)
        emit({**record, 'outcome': 'succeeded' if sent == 1 else 'failed'})
    except Exception:
        emit({**record, 'outcome': 'unknown'})
        raise


def _deliver_queued(email):
    try:
        close_old_connections()
        deliver_mail(email)
    except Exception as exc:
        log.warning('Password recovery mail unavailable: %s', type(exc).__name__)
    finally:
        close_old_connections()
        _pending.release()


def schedule_mail(email):
    """Every admitted address takes the same non-blocking queue path."""
    global _executor
    if not _pending.acquire(blocking=False):
        log.warning('Password recovery mail queue is full.')
        return
    try:
        with _executor_lock:
            if _executor is None:
                _executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='password-recovery')
            _executor.submit(_deliver_queued, email)
    except RuntimeError:
        _pending.release()
        log.warning('Password recovery mail queue is unavailable.')


@never_cache
@sensitive_post_parameters('email')
@require_http_methods(['GET', 'POST'])
def request_recovery(request):
    form = RecoveryRequestForm(request.POST if request.method == 'POST' else None)
    if request.method == 'POST' and form.is_valid():
        # The one edge header and its per-install setting, as sign-in reads them.
        address = client_address(request)
        try:
            admitted = reserve_request(form.cleaned_data['email'], address)
        except DatabaseError:
            admitted = False
            log.warning('Password recovery request limits are unavailable.')
        if admitted and available():
            transaction.on_commit(lambda: schedule_mail(form.cleaned_data['email']))
        return redirect('password-recovery-sent')
    response = render(request, 'tenancy/password_recovery.html', {'mode': 'request', 'form': form,
        'available': available()})
    response['Referrer-Policy'] = 'same-origin'
    return response


@never_cache
@require_http_methods(['GET'])
def recovery_sent(request):
    return render(request, 'tenancy/password_recovery.html', {'mode': 'sent'})


@method_decorator(sensitive_post_parameters(), name='dispatch')
class RecoveryConfirmView(PasswordResetConfirmView):
    template_name = 'tenancy/password_recovery.html'
    success_url = reverse_lazy('password-recovery-complete')

    def get_user(self, uidb64):
        user = super().get_user(uidb64)
        return user if recoverable(user) else None

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), 'mode': 'confirm'}

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        # Token-free forms need same-origin Referer/Origin for HTTPS CSRF.
        response['Referrer-Policy'] = ('same-origin'
            if kwargs.get('token') == self.reset_url_token else 'no-referrer')
        return response

    @transaction.atomic
    def form_valid(self, form):
        from .audit_sink import composed, records, reserve_then_record
        composer = records()
        # Match company policy writers' lock order before the user password row.
        companies = Membership.objects.filter(user_id=self.user.pk).values('organization_id')
        list(Organization.objects.select_for_update().filter(pk__in=companies).order_by('pk'))
        user = User.objects.select_for_update().get(pk=self.user.pk)
        token = self.request.session.get(INTERNAL_RESET_SESSION_TOKEN)
        if not recoverable(user) or not self.token_generator.check_token(user, token):
            self.validlink = False
            return self.render_to_response(self.get_context_data())
        current_form = SetPasswordForm(user, self.request.POST)
        if not current_form.is_valid():
            return self.form_invalid(current_form)
        reserve_then_record(composed('password.reset', {'user': str(user.pk)}, composer))
        # Lock memberships in pk order to serialize with connector grant writes, then persist every
        # active grant as revoking before commit so it cannot be used even if custody retirement fails.
        list(Membership.objects.select_for_update().filter(user_id=user.pk).order_by('pk'))
        grant_ids = list(
            ConnectorGrant.objects.select_for_update()
            .filter(subject__user_id=user.pk, status=ConnectorGrant.Status.ACTIVE)
            .order_by('pk')
            .values_list('pk', flat=True)
        )
        if grant_ids:
            ConnectorGrant.objects.filter(pk__in=grant_ids).update(
                status=ConnectorGrant.Status.REVOKING, revoked_at=timezone.now())
        transaction.on_commit(lambda: end_access_after_reset(user.pk))
        return super().form_valid(current_form)


def end_access_after_reset(user_id):
    """CASA 2.2.2: end every web session and retire every revoking connector grant of the user whose password was
    reset. It runs after the commit, because custody and the connector service check the committed rows. Grants are
    already persisted as revoking so use is denied immediately; any grant whose retirement is not confirmed stays
    revoking and is retried by the member sweep until confirmed."""
    from .member_deletion import retire_grants
    from .session_end import end_web_sessions
    for member in Membership.objects.filter(user_id=user_id):
        end_web_sessions(member)
    grants = ConnectorGrant.objects.filter(
        subject__user_id=user_id,
        status=ConnectorGrant.Status.REVOKING,
    ).select_related('subject').order_by('pk')
    try:
        result = retire_grants(grants)
    except Exception as exc:  # noqa: BLE001 - the password is already changed; the sweep retries revoking grants
        log.warning('Password reset: connector grants pending retirement: %s', type(exc).__name__)
        return
    if result['grants_pending']:
        log.warning('Password reset: %d connector grants pending retirement.', result['grants_pending'])


@never_cache
@require_http_methods(['GET'])
def recovery_complete(request):
    return render(request, 'tenancy/password_recovery.html', {'mode': 'complete'})
