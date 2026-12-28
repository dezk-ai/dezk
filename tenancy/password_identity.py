"""Password identifiers select one existing user; they never bind a provider identity."""
from django.conf import settings
from django.contrib.auth.hashers import UNUSABLE_PASSWORD_PREFIX
from django.db.models import Q
from django.utils import timezone

from .capabilities import ROLE_CAPABILITIES
from .models import SIGN_IN_PASSWORD_TOTP, Membership, Organization, User
from .roles import role_query

# A role that carries any company capability needs a sign-in with a second factor.
ADMIN_ROLES = frozenset(role for role, capabilities in ROLE_CAPABILITIES.items() if capabilities)


def resolve(identifier):
    if type(identifier) is not str or not identifier.strip() or len(identifier) > 254:
        return None
    identifier = identifier.strip()
    # Separate federated users cannot authenticate or recover through a password.
    # Do not filter by membership or active state: two password users stay ambiguous.
    matches = list(User.objects.filter(Q(username=identifier) | Q(email__iexact=identifier))
                   .exclude(password__startswith=UNUSABLE_PASSWORD_PREFIX).order_by('pk')[:2])
    return matches[0] if len(matches) == 1 else None


def without_admins(memberships):
    """The memberships that a password alone may reach. A membership in another status stays."""
    if settings.ADMIN_PASSWORD_SIGN_IN:
        return memberships
    return memberships.exclude(Q(status__in=_coded_statuses()) & role_query(ADMIN_ROLES))


def _coded_statuses():
    """The statuses in which an administrator needs a code. CASA 3.3.1: a setup account needs one too, except on
    the enrollment-only launch of an install, which has no seed custody, no agent and no member data."""
    return ((Membership.Status.ACTIVE,) if settings.PILOT_BOOTSTRAP_ONLY
            else (Membership.Status.ACTIVE, Membership.Status.SETUP))


def _provider_codes():
    """Whether a provider sign-in of an administrator needs a code. The enrollment-only launch of an install asks for
    none, also from an active administrator: it has no seed custody and opens no company page. The full launch checks
    the same session again at its next request."""
    return not (settings.ADMIN_PASSWORD_SIGN_IN or settings.PILOT_BOOTSTRAP_ONLY)


def without_unproved_admins(memberships):
    """CASA 3.3.1: the memberships that a provider sign-in without a second factor may reach. A server with no seed
    custody checks no code, so it opens no administrator membership either."""
    if not _provider_codes():
        return memberships
    return memberships.exclude(Q(status__in=_coded_statuses()) & role_query(ADMIN_ROLES))


def admins_awaiting_code(memberships):
    """CASA 3.3.1: the memberships that ``without_unproved_admins`` leaves out."""
    if not _provider_codes():
        return memberships.none()
    return memberships.filter(Q(status__in=_coded_statuses()) & role_query(ADMIN_ROLES)).distinct()


def _current(user, now):
    """The memberships that a password reaches: an active one, or what an extension gives (the named part
    ``security_page``)."""
    from .security_setup import security_part
    page = security_part()
    reach = Q(status=Membership.Status.ACTIVE) if page is None else page.password_reach(now)
    return Membership.objects.filter(reach, user=user, organization__locked_at__isnull=True)


def _password_candidates(user, now):
    return _current(user, now).filter(organization__sign_in_policy=Organization.SignInPolicy.PASSWORD_ALLOWED)


def factor_memberships(user, *, now=None):
    """ADR 0245: the memberships that need a code: a company on the authenticator policy,
    and an administrator in a password-allowed company."""
    now = now or timezone.now()
    rows = _current(user, now)
    needed = Q(organization__sign_in_policy=SIGN_IN_PASSWORD_TOTP)
    if not settings.ADMIN_PASSWORD_SIGN_IN:
        needed |= Q(organization__sign_in_policy=Organization.SignInPolicy.PASSWORD_ALLOWED,
                    status__in=_coded_statuses()) & role_query(ADMIN_ROLES)
    return rows.filter(needed).distinct()


def factor_required(user):
    """Whether this user finishes a password sign-in with a code, where custody can hold one."""
    from .sign_in_factor import offered
    return offered() and factor_memberships(user).exists()


def password_memberships(user, *, now=None):
    return without_admins(_password_candidates(user, now or timezone.now()))


def permitted(user):
    return user.is_active and user.has_usable_password() and (password_memberships(user).exists() or factor_required(user))


def admin_sign_in_required(user):
    """True when only an administrator role keeps this active user from a password sign-in."""
    now = timezone.now()
    return (user.is_active and not settings.ADMIN_PASSWORD_SIGN_IN and not factor_required(user)
            and not password_memberships(user, now=now).exists() and _password_candidates(user, now).exists())


def member_needs_admin_sign_in(member):
    from .sign_in_factor import offered
    return (not settings.ADMIN_PASSWORD_SIGN_IN and not offered() and member.status == Membership.Status.ACTIVE
            and member.has_any_role(ADMIN_ROLES))


def recoverable(user):
    # A staff account has no recovery here.
    if user is None or user.is_staff or user.is_superuser or not user.email or not permitted(user):
        return False
    match = resolve(user.email)
    return match is not None and match.pk == user.pk
