"""Company conversation retention (ADR 0147 slice 4).

A security administrator writes immutable retention revisions; the offline
retention run reads them from this database. docs/editions.md (owner decision of
2026-11-25): only an extension places and releases record holds; the open
edition has none.
Every check here is an application guard in the control plane.
"""
from django.core.exceptions import ValidationError
from django.db import transaction

from . import entitlements
from .models import Membership, Organization, RetentionPolicy

ADMIN_ROLES = (Membership.Role.SECURITY_ADMIN,)
MINIMUM_DAYS = 90
# The longest period of a company in the open edition. An extension may give a company's maximum
# (tenancy.entitlements.retention_maximum).
MAXIMUM_DAYS = 3650
# The default period; a company without a retention revision keeps this period.
DEFAULT_DAYS = 90


def current(organization):
    return RetentionPolicy.objects.filter(organization=organization).order_by('-revision').first()


def maximum_days(organization):
    return entitlements.retention_maximum(organization, MAXIMUM_DAYS)


def _reason(value):
    if type(value) is not str or not value.strip() or len(value) > 500:
        raise ValidationError('Give a reason of at most 500 characters.')
    return value.strip()


def _administrator(member, organization):
    member = Membership.objects.select_for_update().filter(
        pk=getattr(member, 'pk', None), organization=organization, status=Membership.Status.ACTIVE).first()
    if member is None or not member.has_any_role(ADMIN_ROLES):
        raise ValidationError('Only a security administrator can change retention.')
    return member


@transaction.atomic
def save_period(member, *, conversation_days, reason, expected_revision):
    """Write one retention revision; a downgrade's longer period stays until changed."""
    if member is None:
        raise ValidationError('Only a security administrator can change retention.')
    organization = Organization.objects.select_for_update().get(pk=member.organization_id)
    member = _administrator(member, organization)
    previous = current(organization)
    if expected_revision != (None if previous is None else previous.revision):
        raise ValidationError('The retention period changed. Reload before saving.')
    highest = maximum_days(organization)
    if type(conversation_days) is not int or not MINIMUM_DAYS <= conversation_days <= highest:
        raise ValidationError(f'The period must be a whole number of days from {MINIMUM_DAYS} to {highest}.')
    return RetentionPolicy.objects.create(
        organization=organization, revision=1 if previous is None else previous.revision + 1,
        conversation_days=conversation_days, reason=_reason(reason), created_by=member)
