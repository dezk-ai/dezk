"""ADR 0149 role-set application guards; trusted memberships supply identity."""
from contextlib import contextmanager
from contextvars import ContextVar

from django.db.models import Q

LEGACY_ROLES = frozenset({'member','hold_owner','security_admin','billing_admin','auditor','network_admin'})
ROLE_CATALOG = LEGACY_ROLES | {'company_owner', 'company_admin', 'activity_viewer'}


def checked_roles(value):
    if (type(value) is not list or not value or len(value) > len(ROLE_CATALOG)
            or any(not isinstance(role, str) or role not in ROLE_CATALOG for role in value)
            or value != sorted(set(value))):
        from django.core.exceptions import ValidationError
        raise ValidationError('Choose a sorted, unique set of supported roles.')
    return value


def assigned_roles(member):
    """MembershipRole rows are the only role form."""
    try:
        return checked_roles(sorted(item.role for item in member.role_assignments.all()))
    except Exception as exc:
        from django.core.exceptions import ValidationError
        if isinstance(exc, ValidationError):
            return []
        raise


# The current rows a safe request has read, by membership and company.
_request_rows = ContextVar('tenancy_request_membership_rows', default=None)


@contextmanager
def request_rows():
    """Read each membership's current row once in this scope. ADR 0149: a
    capability snapshot is request-local display data, so only a safe (GET or HEAD)
    request opens this scope; a write keeps a fresh read at every check."""
    token = _request_rows.set({})
    try:
        yield
    finally:
        _request_rows.reset(token)


class RequestRowsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method not in ('GET', 'HEAD'):
            return self.get_response(request)
        with request_rows():
            return self.get_response(request)


def current_membership(member):
    """The membership's current row with its user, company and roles, or None in a
    locked company. Each call reads it, except once per safe request."""
    from .models import Membership
    rows, key = _request_rows.get(), (member.pk, member.organization_id)
    if rows is not None and key in rows:
        return rows[key]
    current = Membership.objects.filter(pk=member.pk, organization_id=member.organization_id,
        organization__locked_at__isnull=True).select_related('user', 'organization').prefetch_related('role_assignments').first()
    if rows is not None:
        rows[key] = current
    return current


def acting_statuses():
    """The membership statuses that act for a company where a caller asks for them: active, and the statuses that
    an extension adds (the named part ``security_page``)."""
    from .security_setup import security_part
    page = security_part()
    return ('active',) if page is None else tuple(page.SECURITY_STATUSES)


def has_any_role(member, roles):
    current = current_membership(member)
    return current is not None and holds_any_role(current, roles)


def holds_any_role(current, roles):
    """`has_any_role` for a membership row that the caller has just read, with
    its user and company, from an unlocked company. It reads no row itself, so a
    caller that reads many members at once uses the same composition."""
    if not current.user.is_active or current.status != 'active':
        return False
    effective = set(assigned_roles(current))
    if 'company_owner' in effective:
        effective.add('security_admin')
    return bool(effective.intersection(roles))


def role_query(roles):
    """Closed role-row predicate; callers retain tenant/status scope.

    The join returns one membership row for each matching role row, so a
    caller that counts or lists members adds `.distinct()` or uses `Exists`."""
    roles = set(roles)
    if not roles <= ROLE_CATALOG:
        raise ValueError('Unknown role query.')
    effective = roles | ({'company_owner'} if 'security_admin' in roles else set())
    return Q(role_assignments__role__in=effective)
