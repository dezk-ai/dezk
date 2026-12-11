"""Pending invitations: list and revoke.

The People tab and the administrative assistant (ADR 0155) share these
rules. Revoking ends an invitation at once by setting its expiry to now.
A revoked link is then refused like any expired link. The actor and
the invitation go to the audit sink. These are
application guards, not security boundaries.
"""
from uuid import UUID

from django.core.exceptions import ValidationError
from django.utils import timezone

from .capability_contract import Capability as C


def invitation_path(secret):
    """The path of an invitation link. The open edition has no sign-in provider, so each of its invitations
    opens the password page. An extension with a sign-in provider may name the route of its own invitation sign-in
    (the view module ``sign_in_provider``)."""
    from urllib.parse import urlencode
    from django.urls import reverse
    from control_plane.web_extensions import required_offered, view
    name = (view('sign_in_provider').invitation_route() if required_offered('sign_in_provider', 'invitation_route')
            else None)
    return reverse(name or 'password-invitation') + '?' + urlencode({'invitation': secret})


def provider_invitations():
    """Whether this server offers an invitation that a sign-in provider accepts. Only an extension gives provider
    sign-in (the view module ``sign_in_provider``), so the open edition answers False. An application guard."""
    from control_plane.web_extensions import required_offered, view
    return (required_offered('sign_in_provider', 'invitations_offered')
            and view('sign_in_provider').invitations_offered() is True)
from .models import Membership, Organization, CohortInvitation
from .people import display_name


def pending_invitations(organization_id, now=None):
    """A company's invitations that can still be accepted, oldest first.
    The first administrator's setup invitation belongs to the operator."""
    return CohortInvitation.objects.filter(organization_id=organization_id, accepted_at__isnull=True,
                                          owner_setup=False, expires_at__gt=now or timezone.now())


def _roles(invitation):
    labels = dict(Membership.Role.choices)
    return [labels.get(role, role) for role in (invitation.roles or [invitation.role])]


def pending_rows(organization_id, now=None):
    """The People tab's rows: no token digest, only what an administrator reads."""
    from .models import Team
    rows = list(pending_invitations(organization_id, now).select_related('invited_by').order_by('created_at', 'id')[:200])
    group_ids = {gid for row in rows for gid in (row.groups or ())}
    names = ({str(pk): name for pk, name in Team.objects.filter(
        organization_id=organization_id, active=True, pk__in=group_ids).values_list('pk', 'name')}
        if group_ids else {})
    return [{'id': str(row.pk), 'email': row.email, 'roles': _roles(row),
             'groups': [names[gid] for gid in (row.groups or ()) if gid in names],
             'invited_by': display_name(row.invited_by),
             'created_at': row.created_at.isoformat(), 'expires_at': row.expires_at.isoformat()} for row in rows]


def revoke_invitation(actor, invitation_id, now=None, *, audit=True):
    """Revoke one pending invitation of the actor's company inside the
    caller's transaction. A foreign, unknown, accepted, or expired invitation
    raises CohortInvitation.DoesNotExist, so another company's invitation
    appears not to exist. The change goes to the audit sink before it commits;
    a confirmed assistant proposal passes ``audit=False`` because its own
    outcome already covers the effect. Returns the invitation."""
    from .audit_sink import composed, records, reserve_then_record
    composer = records() if audit else None
    now = now or timezone.now()
    Organization.objects.select_for_update().get(pk=actor.organization_id)
    actor = Membership.objects.select_for_update().get(pk=actor.pk, status=Membership.Status.ACTIVE)
    if not actor.has_capability(C.PEOPLE):
        raise ValidationError('Your current roles do not allow that.')
    try:
        key = UUID(str(invitation_id))
    except ValueError:
        raise CohortInvitation.DoesNotExist from None
    invitation = pending_invitations(actor.organization_id, now).select_for_update().get(pk=key)
    if audit:
        reserve_then_record(composed('invitation.revoke', {'tenant': str(actor.organization_id),
                                                           'member': str(actor.pk), 'invitation': str(invitation.pk)},
                                     composer))
    invitation.expires_at = now
    invitation.save(update_fields=['expires_at'])
    return invitation


def provider_name(organization):
    """The name of the company's active sign-in provider, or ''. Only the view module of an extension's sign-in
    provider has one (docs/editions.md); the open edition has none. A tree with extensions that lacks it refuses
    (``EditionRefused``), so the password narrowing of an invitation never takes the open answer."""
    from control_plane.web_extensions import required_offered, view
    if not required_offered('sign_in_provider', 'invitation_provider'):
        return ''
    # Note: an answer that is not a str refuses, so a lost provider name never drops the password narrowing.
    from workspaces.extensions import exact
    return exact(view('sign_in_provider').invitation_provider(organization), 'text', 'the sign-in provider name')


def invitation_sign_in(organization):
    """What a default People invitation link opens, for its wording: the active company
    provider's name, 'password' under the authenticator policy with no active provider (the link
    then opens only the password page), or '' for the edition's default sign-in, which the page names
    (docs/editions.md)."""
    from .models import SIGN_IN_PASSWORD_TOTP
    provider = provider_name(organization)
    if provider:
        return provider
    return 'password' if organization.sign_in_policy == SIGN_IN_PASSWORD_TOTP else ''
