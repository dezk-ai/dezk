"""Shared membership selection and policy-team row helpers for tenancy views."""
from django.utils import timezone
from .models import Membership, Team
from .people import display_name as _display
from .connector_endpoints import team_connectors
from .hostname_policy import served_modes
from .sign_in import available_memberships
from .teams import memberships_in_force


def _served_mode_context():
    """The single served mode ('' when several or any) and every served mode, sorted."""
    served = served_modes()
    return {'egress_served_mode': next(iter(served)) if served is not None and len(served) == 1 else '',
            'egress_served_modes': sorted(served or ())}


def memberships(request):
    return available_memberships(Membership.objects.filter(
        user=request.user, status=Membership.Status.ACTIVE).select_related('organization'), request)


def selected(request):
    choices = memberships(request)
    identifier = request.session.get('company_membership')
    if identifier:
        found = choices.filter(pk=identifier).first()
        if found is not None:
            return found
        # A deleted membership replaced by a new active membership in the same organization
        # may recover a stale session pointer; suspended, unknown, or cross-tenant IDs fail closed.
        deleted_org = Membership.objects.filter(
            pk=identifier, user=request.user, status=Membership.Status.DELETED
        ).values_list('organization_id', flat=True).first()
        if deleted_org is None:
            return None
        return choices.filter(organization_id=deleted_org).order_by('created_at').first()
    return choices.order_by('created_at').first()


def _policy_team_rows(member):
    """The tenant's policy teams with their current members and, under ADR
    0077, the connectors each receives, for the Network tab."""
    now = timezone.now()
    rows = []
    received = team_connectors(member.organization)
    for team in Team.objects.filter(organization_id=member.organization_id, active=True).order_by('name'):
        names = sorted({_display(row.subject.user) for row in memberships_in_force(
            now, team=team).select_related('subject__user')})
        rows.append({'name': team.name, 'members': names, 'connectors': received.get(str(team.pk), [])})
    return rows
