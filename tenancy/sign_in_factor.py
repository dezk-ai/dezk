"""ADR 0245: a user's authenticator and recovery codes.

The seed stays in `site-login` custody. This process holds it only to show it once at
enrollment, and custody answers a code check with a time step, so no valid code reaches
this process either. A row is CREATING until custody confirms creation and RETIRING
while custody retires it. Only ACTIVE permits a code check. Each privileged effect sends
its outcome to the edition's audit sink. The outcome contains no seed or code.
These are application guards. Custody is the separate process that holds the seed.
"""
import base64
from datetime import timedelta
from secrets import choice, token_bytes
from urllib.parse import quote
import uuid

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from workspaces.errors import ProviderDenied
from workspaces.service_rpc import rpc
from workspaces.sign_in_seed_contract import CODE_DIGITS, CODE_PERIOD_SECONDS, CUSTODY_CLASS, SIGN_IN_REASON

from .models import Membership, SignInFactor, SignInRecoveryCode

SEED_BYTES = 20
RECOVERY_CODES = 10
# No 0, O, 1, I or L: a member copies these codes by hand.
RECOVERY_ALPHABET = '23456789ABCDEFGHJKMNPQRSTUVWXYZ'
RECOVERY_LENGTH = 10
# CASA 1.3.1 (owner, 2026-12-11; ASVS 2.6 look-up secrets): a recovery code expires a year after it is made. In the
# last 30 days, or when no code is left, the code step offers new codes after an authenticator code.
RECOVERY_LIFETIME = timedelta(days=365)
RECOVERY_RENEW_WINDOW = timedelta(days=30)
FIELD = 'seed'
KEY_VERSION = 1


class FactorUnavailable(Exception):
    """The requested factor change could not complete."""


def available():
    """ADR 0245, an internal change: whether a custody holds sign-in authenticator seeds (the custody of an extension, or the
    open store)."""
    return bool(settings.SIGN_IN_FACTOR_CUSTODY_SOCKET)


def custody(request):
    if not available():
        raise ProviderDenied('The sign-in factor custody is not configured.')
    return rpc(settings.SIGN_IN_FACTOR_CUSTODY_SOCKET, request, expected_uid=settings.SIGN_IN_FACTOR_CUSTODY_UID)


def factor_secret_authorized(operation, binding_value, handle, *, reason=None, dispatch_owner=None, bot=None):
    """ADR 0245: the answer for a sign-in factor seed, or None when the handle is no factor's.
    The open edition's `site-login` store asks only this question; None refuses there."""
    owner = binding_value['owner']
    factor = SignInFactor.objects.filter(
        handle=handle, user_id=binding_value['item'], tenant=owner['tenant'], subject=owner['subject']).first()
    if factor is None:
        return None
    if binding_value['field'] != 'seed':
        return False
    if operation == 'resolve':
        return reason == SIGN_IN_REASON and factor.state == 'active' and factor.user.is_active
    return (operation, factor.state) in (('create', 'creating'), ('retire', 'retiring'))


def offered():
    return available()


def binding(factor):
    return {'class': CUSTODY_CLASS, 'owner': {'tenant': str(factor.tenant), 'subject': str(factor.subject)},
            'key_version': KEY_VERSION, 'item': str(factor.user_id), 'field': FIELD}


def _record(factor, kind, composer, request=None):
    """The record of one factor event from its identifier outcome fields (:func:`tenancy.audit_sink.composed`)."""
    from .audit_sink import composed
    return composed(kind, {'tenant': str(factor.tenant), 'member': str(factor.subject), 'user': str(factor.user_id),
                           'request': request or uuid.uuid4().hex}, composer)


def _retire(factor, composer, *, replace_unconfirmed=False):
    """Retire this handle. Enrollment can replace only an unconfirmed handle."""
    from .audit_sink import emit
    record = _record(factor, 'factor.retire', composer)
    row = SignInFactor.objects.filter(pk=factor.pk, handle=factor.handle)
    eligible = row.filter(confirmed_at__isnull=True) if replace_unconfirmed else row
    with transaction.atomic():
        if not eligible.update(state='retiring', confirmed_at=None):
            raise FactorUnavailable
        SignInRecoveryCode.objects.filter(factor=factor).delete()
        emit({**record, 'outcome': 'reserved'}, required=True)
    # Custody checks the committed RETIRING row through a separate connection.
    try:
        custody({'action': 'retire', 'handle': str(factor.handle), 'binding': binding(factor)})
    except (ProviderDenied, OSError):
        if not replace_unconfirmed:
            emit({**record, 'outcome': 'unknown'})
            raise FactorUnavailable from None
        # An unconfirmed seed may never have been created. Removing the row revokes its handle.
        outcome = 'unknown'
    else:
        outcome = 'succeeded'
    with transaction.atomic():
        # The user is the primary key. Lock this handle until its cascading delete finishes.
        retiring = row.select_for_update().first()
        if retiring is not None:
            retiring.delete()
    emit({**record, 'outcome': outcome})


def active(user):
    """The user's confirmed factor, or None."""
    return SignInFactor.objects.filter(user=user, state='active', confirmed_at__isnull=False).first()


def pending(user):
    """The user's unconfirmed factor ready for a code, or None."""
    return SignInFactor.objects.filter(user=user, state='active', confirmed_at__isnull=True).first()


@sensitive_variables('seed', 'encoded')
def begin(member):
    """Start enrollment and return the one-time setup link. It replaces an unfinished one."""
    from .audit_sink import emit, records
    composer = records()
    user = member.user
    current = SignInFactor.objects.filter(user=user).first()
    if current is not None:
        _retire(current, composer, replace_unconfirmed=True)
    with transaction.atomic():
        factor, created = SignInFactor.objects.get_or_create(user=user, defaults={
            'tenant': member.organization_id, 'subject': member.pk, 'state': 'creating'})
        if not created:
            raise FactorUnavailable
        record = _record(factor, 'factor.create', composer)
        emit({**record, 'outcome': 'reserved'}, required=True)
    seed = token_bytes(SEED_BYTES)
    try:
        custody({'action': 'create', 'handle': str(factor.handle), 'binding': binding(factor),
                 'secret': base64.b64encode(seed).decode('ascii')})
    except (ProviderDenied, OSError):
        emit({**record, 'outcome': 'unknown'})
        raise FactorUnavailable from None
    pending = SignInFactor.objects.filter(pk=factor.pk, handle=factor.handle, state='creating')
    if not pending.update(state='active'):
        emit({**record, 'outcome': 'failed'})
        raise FactorUnavailable
    emit({**record, 'outcome': 'succeeded'})
    encoded = base64.b32encode(seed).decode('ascii').rstrip('=')
    label = quote(f'Dezk:{user.email or user.get_username()}', safe=':')
    return (f'otpauth://totp/{label}?secret={encoded}&issuer=Dezk'
            f'&digits={CODE_DIGITS}&period={CODE_PERIOD_SECONDS}')


def _step(factor, code):
    """The time step that this code matches, for a step after the last accepted one."""
    from .audit_sink import emit, records
    composer = records()
    if type(code) is not str or len(code) != CODE_DIGITS or not code.isdigit():
        return None
    request = uuid.uuid4()
    record = _record(factor, 'factor.check', composer, request.hex)
    emit({**record, 'outcome': 'reserved'}, required=True)
    try:
        answer = custody({'action': 'resolve', 'handle': str(factor.handle), 'binding': binding(factor),
                          'reason': SIGN_IN_REASON, 'request': str(request), 'code': code, 'after': factor.last_step})
        if type(answer) is not dict or set(answer) != {'step'} or (
                answer['step'] is not None and type(answer['step']) is not int):
            raise ProviderDenied('Invalid code check.')
    except (ProviderDenied, OSError):
        emit({**record, 'outcome': 'failed'})
        raise FactorUnavailable from None
    emit({**record, 'outcome': 'read' if answer['step'] is not None else 'refused'})
    return answer['step']


def _claimable(factor, step):
    # A conditional update accepts a code once, also under two concurrent requests.
    return SignInFactor.objects.filter(pk=factor.pk, handle=factor.handle, state='active', last_step__lt=step)


def _recovery_code():
    return ''.join(choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_LENGTH))


def confirm(user, code):
    """Finish enrollment with one code. Returns the recovery codes once, or None."""
    from .audit_sink import records, reserve_then_record
    composer = records()
    factor = pending(user)
    if factor is None:
        return None
    step = _step(factor, code)
    if step is None:
        return None
    with transaction.atomic():
        if not _claimable(factor, step).filter(confirmed_at__isnull=True).update(
                confirmed_at=timezone.now(), last_step=step):
            return None
        reserve_then_record(_record(factor, 'factor.confirm', composer))
        codes = [_recovery_code() for _ in range(RECOVERY_CODES)]
        SignInRecoveryCode.objects.bulk_create(
            [SignInRecoveryCode(factor=factor, digest=make_password(value)) for value in codes])
    return codes


def verify(user, code):
    """Accept a current authenticator code once."""
    factor = active(user)
    if factor is None:
        return False
    step = _step(factor, code)
    return step is not None and _claimable(factor, step).update(last_step=step) == 1


def recovery_expiry(user, now=None):
    """When the first of this user's unused, current recovery codes expires, or None when none is left."""
    now = now or timezone.now()
    factor = active(user)
    if factor is None:
        return None
    first = SignInRecoveryCode.objects.filter(factor=factor, used_at__isnull=True,
                                              created_at__gt=now - RECOVERY_LIFETIME).order_by('created_at').first()
    return None if first is None else first.created_at + RECOVERY_LIFETIME


def renewal_due(user, now=None):
    """Whether the code step offers new recovery codes: the codes expire within 30 days, or none is left."""
    now = now or timezone.now()
    if active(user) is None:
        return False
    expiry = recovery_expiry(user, now)
    return expiry is None or expiry - now <= RECOVERY_RENEW_WINDOW


def renew_recovery_codes(user):
    """Replace every recovery code of the active factor with new ones, and return them once, or None."""
    from .audit_sink import records, reserve_then_record
    composer = records()
    factor = active(user)
    if factor is None:
        return None
    codes = [_recovery_code() for _ in range(RECOVERY_CODES)]
    with transaction.atomic():
        reserve_then_record(_record(factor, 'factor.renew', composer))
        SignInRecoveryCode.objects.filter(factor=factor).delete()
        SignInRecoveryCode.objects.bulk_create(
            [SignInRecoveryCode(factor=factor, digest=make_password(value)) for value in codes])
    return codes


def use_recovery_code(user, code):
    """Accept one unused recovery code once, if it is less than a year old (CASA 1.3.1)."""
    from .audit_sink import emit, records
    composer = records()
    factor = active(user)
    if factor is None or type(code) is not str or len(code) > RECOVERY_LENGTH * 2:
        return False
    value = code.replace('-', '').replace(' ', '').upper()
    record = _record(factor, 'factor.recovery', composer)
    emit({**record, 'outcome': 'reserved'}, required=True)
    with transaction.atomic():
        current = timezone.now() - RECOVERY_LIFETIME
        for row in SignInRecoveryCode.objects.select_for_update().filter(factor=factor, used_at__isnull=True,
                                                                         created_at__gt=current):
            if check_password(value, row.digest):
                row.used_at = timezone.now()
                row.save(update_fields=['used_at'])
                emit({**record, 'outcome': 'succeeded'})
                return True
    emit({**record, 'outcome': 'refused'})
    return False


def _others(target):
    """A current membership of this user in another company: its administrators did not agree."""
    from .roles import acting_statuses
    return Membership.objects.filter(user=target.user, status__in=acting_statuses()).exclude(
        organization_id=target.organization_id).exists()


def reset(actor, target):
    """A security administrator or company owner resets a colleague's factor.

    Nobody resets their own, or an email account would replace the second factor. A user
    with a membership in another company is refused. The next sign-in enrolls."""
    from .audit_sink import records
    from .session_end import end_web_sessions
    composer = records()
    if actor.organization_id != target.organization_id:
        raise ValidationError('Choose a member of your company.')
    if actor.user_id == target.user_id:
        raise ValidationError('Another administrator must reset your authenticator.')
    if Membership.Role.COMPANY_OWNER in target.assigned_roles and not actor.has_role(Membership.Role.COMPANY_OWNER):
        # The rule of member_status.checked_target; otherwise a reset and an email recovery take over the owner.
        raise ValidationError('Only a company owner manages another owner.')
    if _others(target):
        raise ValidationError('This person also belongs to another company. Ask whoever runs Dezk for your company to reset their authenticator.')
    factor = SignInFactor.objects.filter(user=target.user).first()
    if factor is None:
        raise ValidationError('This person has no authenticator.')
    _retire(factor, composer)
    end_web_sessions(target)
