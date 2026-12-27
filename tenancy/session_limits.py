"""Each company's sign-in session limits (ADR 0098 amendment).

A security administrator chooses how long an idle session lasts and how long
any session lasts, from closed choices. The platform ceilings in the settings
bound both, and an operator may only lower the ceilings.

A session keeps the limits of its company in its own data, next to its sign-in
stamps, so the check on each request reads no row. The middleware writes them
once for a session, again when it selects another company, and a saved
change rewrites every live session of the company at once. These are
application guards over the Django session; none is a boundary.
"""
from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

AUTH_LIMITS = 'auth_limits'
MEMBERSHIP_KEY = 'company_membership'
IDLE_CHOICES = (None, 30 * 60, 60 * 60, 4 * 60 * 60, 8 * 60 * 60, 24 * 60 * 60, 48 * 60 * 60)
ABSOLUTE_CHOICES = (None, 12 * 60 * 60, 24 * 60 * 60, 7 * 24 * 60 * 60, 30 * 24 * 60 * 60)
ADMIN_ROLES = ('security_admin',)


def _min_limit(*values):
    present = [value for value in values if value is not None]
    return min(present) if present else None


def _valid_limit(value):
    return value is None or (type(value) is int and value > 0)


def bounded(idle, absolute):
    """The limits that apply: never over a ceiling, and finite idle never over finite maximum."""
    absolute = _min_limit(absolute, settings.SIGN_IN_ABSOLUTE_CEILING)
    idle = _min_limit(idle, settings.SIGN_IN_IDLE_CEILING)
    if idle is not None and absolute is not None:
        idle = min(idle, absolute)
    return idle, absolute


def session_expiry(signed_in, absolute, now=None):
    """The session expiry timestamp: fixed from sign-in when limited, rolling cookie age when off."""
    if absolute is not None:
        return datetime.fromtimestamp(signed_in + absolute, tz=dt_timezone.utc)
    base = now if now is not None else timezone.now().timestamp()
    return datetime.fromtimestamp(base + settings.SESSION_COOKIE_AGE, tz=dt_timezone.utc)


def current(organization_id):
    from .models import SessionLimitPolicy
    return SessionLimitPolicy.objects.filter(organization_id=organization_id).order_by('-revision').first()


def for_company(organization_id):
    policy = current(organization_id)
    if policy is None:
        return bounded(settings.SIGN_IN_IDLE_SECONDS, settings.SIGN_IN_ABSOLUTE_SECONDS)
    return bounded(policy.idle_seconds, policy.absolute_seconds)


def of_session(data):
    """The limits a session holds; the platform defaults when it names no company.
    A malformed value fails closed: the session is then past both limits."""
    value = data.get(AUTH_LIMITS)
    if value is None:
        return bounded(settings.SIGN_IN_IDLE_SECONDS, settings.SIGN_IN_ABSOLUTE_SECONDS)
    if (type(value) is not list or len(value) != 3
            or not _valid_limit(value[1]) or not _valid_limit(value[2])):
        return 0, 0
    return bounded(value[1], value[2])


def membership_of(data):
    """The membership a session is signed in to: its selected company, or the one
    its limits were bound to when it selected none."""
    membership = data.get(MEMBERSHIP_KEY)
    if type(membership) is str and membership:
        return membership
    held = data.get(AUTH_LIMITS)
    return held[0] if type(held) is list and len(held) == 3 and type(held[0]) is str and held[0] else None


def needs_binding(data):
    """True when a session holds no limits, or limits of another company than it names."""
    held, membership = data.get(AUTH_LIMITS), data.get(MEMBERSHIP_KEY)
    return not (type(held) is list and len(held) == 3 and (membership is None or held[0] == membership))


def bind(session, membership=None, organization_id=None):
    """Give a session the limits of its company (the defaults with none) and an expiry at
    its maximum (or rolling cookie age when off). It changes nothing when the session already
    holds those limits."""
    signed_in = session.get('auth_at')
    if type(signed_in) not in (int, float):
        return False
    idle, absolute = (for_company(organization_id) if organization_id is not None
                      else bounded(settings.SIGN_IN_IDLE_SECONDS, settings.SIGN_IN_ABSOLUTE_SECONDS))
    value = [membership if organization_id is not None else None, idle, absolute]
    if session.get(AUTH_LIMITS) == value:
        return False
    session[AUTH_LIMITS] = value
    session.set_expiry(session_expiry(signed_in, absolute))
    return True


def apply_to_company(organization_id):
    """Rewrite the limits of every live session of the company. A shorter limit then
    ends a session that is past it at its next request; a longer one lets it run on."""
    from django.contrib.sessions.models import Session
    from .models import Membership, SessionMembership
    from .session_store import SessionStore
    memberships = {str(pk) for pk in Membership.objects.filter(organization_id=organization_id).values_list('pk', flat=True)}
    keys = list(SessionMembership.objects.filter(membership__in=memberships).values_list('session_key', flat=True))
    live = Session.objects.filter(session_key__in=keys, expire_date__gt=timezone.now()).values_list('session_key', flat=True)
    changed = 0
    for key in live:
        store = SessionStore(session_key=key)
        membership = membership_of(store)
        if membership in memberships and bind(store, membership, organization_id):
            store.save()
            changed += 1
    return changed


def _choices(listed, ceiling, effective):
    """The listed choices under a ceiling ("Off" only without one), plus the value in force.
    An operator ceiling can bound a saved or default value to one that is not listed; showing
    it keeps the page from silently selecting another value."""
    choices = (list(listed) if ceiling is None
               else [value for value in listed if value is not None and value <= ceiling])
    if effective not in choices:
        choices.append(effective)
    return sorted(choices, key=lambda value: -1 if value is None else value)


def view(organization_id):
    policy = current(organization_id)
    idle, absolute = for_company(organization_id)
    return {'revision': None if policy is None else policy.revision, 'idle_seconds': idle, 'absolute_seconds': absolute,
            'idle_choices': _choices(IDLE_CHOICES, settings.SIGN_IN_IDLE_CEILING, idle),
            'absolute_choices': _choices(ABSOLUTE_CHOICES, settings.SIGN_IN_ABSOLUTE_CEILING, absolute),
            'default': {'idle_seconds': settings.SIGN_IN_IDLE_SECONDS, 'absolute_seconds': settings.SIGN_IN_ABSOLUTE_SECONDS},
            'saved_at': '' if policy is None else policy.created_at.isoformat()}


@transaction.atomic
def save_limits(member, *, idle_seconds, absolute_seconds, expected_revision):
    from .models import Membership, Organization, SessionLimitPolicy
    from .roles import has_any_role
    Organization.objects.select_for_update().filter(pk=member.organization_id).first()
    current_member = Membership.objects.select_for_update().filter(pk=member.pk).first()
    if current_member is None or not has_any_role(current_member, ADMIN_ROLES):
        raise ValidationError('Only a security administrator can change sign-in sessions.')
    # The value in force is accepted too, so saving the page unchanged works under a ceiling.
    in_force_idle, in_force_absolute = for_company(member.organization_id)
    if ((idle_seconds is not None and type(idle_seconds) is not int)
            or (idle_seconds not in IDLE_CHOICES and idle_seconds != in_force_idle)
            or (absolute_seconds is not None and type(absolute_seconds) is not int)
            or (absolute_seconds not in ABSOLUTE_CHOICES and absolute_seconds != in_force_absolute)):
        raise ValidationError('Choose a listed inactivity limit and maximum session length.')
    if (settings.SIGN_IN_IDLE_CEILING is not None
            and (idle_seconds is None or idle_seconds > settings.SIGN_IN_IDLE_CEILING)):
        raise ValidationError('This deployment does not allow sessions that long.')
    if (settings.SIGN_IN_ABSOLUTE_CEILING is not None
            and (absolute_seconds is None or absolute_seconds > settings.SIGN_IN_ABSOLUTE_CEILING)):
        raise ValidationError('This deployment does not allow sessions that long.')
    if idle_seconds is not None and absolute_seconds is not None and idle_seconds > absolute_seconds:
        raise ValidationError('The inactivity limit cannot be longer than the maximum session length.')
    policy = current(member.organization_id)
    if (policy.revision if policy else None) != expected_revision:
        raise ValidationError('Someone else changed sign-in sessions. Reload and try again.')
    SessionLimitPolicy.objects.create(organization_id=member.organization_id, revision=(policy.revision if policy else 0) + 1,
                                      idle_seconds=idle_seconds, absolute_seconds=absolute_seconds, created_by=current_member)
    transaction.on_commit(lambda: apply_to_company(member.organization_id))
