"""Company lock under ADR 0109.

An operator locks a company to end every member's access and unlocks it to restore sign-in. An extension may also
bound the workspaces of a company (``workspace_limit()``, the part ``enrollment_limits``). These are application guards in the
control plane; ending edge authority rides the existing publication path.
"""
from django.db import transaction
from django.utils import timezone

from .models import Membership, Organization
from .operator_actions import ConsoleDenied, checked_reason, operator_account, operator_history


def _locked_row(organization):
    return Organization.objects.select_for_update().get(pk=organization.pk)


def lock(*, organization, operator, reason, now=None):
    operator_account(operator)
    reason = checked_reason(reason)
    history = operator_history()
    with transaction.atomic():
        row = _locked_row(organization)
        if row.locked_at is not None:
            return False
        row.locked_at, row.locked_by, row.lock_reason = now or timezone.now(), operator, reason
        row.save(update_fields=['locked_at', 'locked_by', 'lock_reason'])
        history(action='organization.lock', organization=row, operator=operator, reason=reason, detail={})
    # Alerts are ended at once; edge authority ends on the next publication cycle.
    from .alert_views import end_alerts
    for member in Membership.objects.filter(organization=row):
        end_alerts(member)
    return True


def unlock(*, organization, operator, reason):
    operator_account(operator)
    reason = checked_reason(reason)
    history = operator_history()
    with transaction.atomic():
        row = _locked_row(organization)
        if row.locked_at is None:
            return False
        if row.deleted_at is not None:
            raise ConsoleDenied('A deleted company stays locked.')
        detail = {'locked_at': row.locked_at.isoformat(), 'locked_by': row.locked_by, 'lock_reason': row.lock_reason}
        row.locked_at, row.locked_by, row.lock_reason = None, '', ''
        row.save(update_fields=['locked_at', 'locked_by', 'lock_reason'])
        history(action='organization.unlock', organization=row, operator=operator, reason=reason, detail=detail)
    return True


def workspace_limit():
    """The workspace limit part of an extension, or None in the open edition."""
    from workspaces.extensions import provided
    return provided('enrollment_limits')
