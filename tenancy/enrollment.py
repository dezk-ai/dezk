"""Invitation and returning identity binding.

This application guard creates control-plane identity records.
It does not authenticate the claims of a federated sign-in, publish data-plane authority, or admit a run.
An extension may refuse an invitation address (``invitation.issuing``). An extension that adds a way to sign in
joins its members through :func:`_join`; the open edition has none.
"""
import logging

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as datetime_timezone
import hashlib
import secrets

from django.db import transaction
from django.conf import settings
from django.core.mail import send_mail
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone

from workspaces.extensions import required_veto
from workspaces.models import Workspace

from .models import (INVITATION_ROLE_SET, SIGN_IN_PASSWORD_TOTP, Membership, Organization, CohortInvitation,
                     User)
from .capability_contract import Capability as C
from .roles import acting_statuses
from .edition_text import text


INVITATION_BYTES = 32
# CASA 1.1.2: a system-generated invitation, sign-up or setup code expires within 48 hours.
MAX_INVITATION_LIFETIME = timedelta(hours=48)
log = logging.getLogger(__name__)


class EnrollmentDenied(Exception):
    """A fixed denial that does not disclose invitation or tenant existence."""


class InvitationSignInDenied(EnrollmentDenied):
    """An authorized inviter chose an email outside the configured sign-in."""


class InvitationDeliveryDenied(Exception):
    """The new invitation was not confirmed by the configured mail provider."""


@dataclass(frozen=True)
class Enrollment:
    user: User
    membership: Membership
    workspace: Workspace


def normalize_email(value):
    if not isinstance(value, str):
        raise EnrollmentDenied("Enrollment is unavailable.")
    canonical = value.strip().lower()
    try:
        validate_email(canonical)
    except ValidationError:
        raise EnrollmentDenied("Enrollment is unavailable.") from None
    return canonical


_email = normalize_email


def enrollment_digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


_digest = enrollment_digest


def invitation_digest(secret, *, now=None):
    """Validate a presented secret and return only its stored digest."""
    now = now or timezone.now()
    if not isinstance(secret, str) or not 20 <= len(secret) <= 256:
        raise EnrollmentDenied("Enrollment is unavailable.")
    digest = _digest(secret)
    if not CohortInvitation.objects.filter(
            token_sha256=digest, accepted_at__isnull=True, expires_at__gt=now).exists():
        raise EnrollmentDenied("Enrollment is unavailable.")
    return digest


def _checked_groups(organization, groups):
    """Validate optional initial group ids for an invitation."""
    if groups is None:
        return []
    from uuid import UUID
    from .models import Team
    if type(groups) is not list or len(groups) > 500:
        raise EnrollmentDenied('Choose active company groups.')
    try:
        ids = [str(UUID(value)) for value in groups]
        if ids != groups or len(set(ids)) != len(ids):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise EnrollmentDenied('Choose active company groups.') from None
    if not ids:
        return []
    found = Team.objects.filter(organization=organization, active=True, pk__in=ids).count()
    if found != len(ids):
        raise EnrollmentDenied('Choose active company groups.')
    return sorted(ids)


@transaction.atomic
def issue_invitation(*, organization, actor, email, expires_at, now=None, role=Membership.Role.MEMBER, roles=None,
                     groups=None, password=False):
    """Return an invitation and its one-time secret after tenant-role checks.
    ``role`` is the membership the invitee lands in (ADR 0082); it must be one
    of the tenant roles, and the security administrator chose it.
    ``groups`` is an optional list of active company group ids assigned when
    the invitee joins; assigning initial groups requires security permission.
    ``password`` sends the invitee to the password page; only a company on the
    authenticator policy accepts it."""
    now = now or timezone.now()
    from .roles import ROLE_CATALOG,checked_roles
    if (not isinstance(organization, Organization) or not isinstance(actor, User)
            or not isinstance(role, str) or role not in ROLE_CATALOG):
        raise EnrollmentDenied("Enrollment is unavailable.")
    if roles is not None:
        try:
            roles = checked_roles(roles)
        except ValidationError:
            raise EnrollmentDenied('Enrollment is unavailable.') from None
    if Membership.Role.COMPANY_OWNER in (roles or [role]):
        raise EnrollmentDenied('Ownership is assigned separately.')
    locked = Organization.objects.select_for_update().get(pk=organization.pk)
    authorized = Membership.objects.select_for_update().filter(
        organization=organization,
        user=actor,
        status__in=acting_statuses(),
    ).first()
    if (not authorized or not authorized.has_capability(C.PEOPLE,acting=True) or not isinstance(expires_at, datetime)
            or not timezone.is_aware(expires_at)
            or not now < expires_at <= now + MAX_INVITATION_LIFETIME):
        raise EnrollmentDenied("Enrollment is unavailable.")
    chosen_roles = roles or [role]
    if set(chosen_roles)-{'member'} and not authorized.has_capability(C.ROLES,acting=True):
        raise EnrollmentDenied('Privileged invitation roles require role-management permission.')
    if groups is not None and (type(groups) is not list or groups) and not authorized.has_capability(C.SECURITY, acting=True):
        raise EnrollmentDenied('Assigning initial groups requires security administration permission.')
    chosen_groups = _checked_groups(organization, groups)
    # An extension's role that only its own workflow assigns is never invited.
    from .role_authoring import workflow_roles
    for workflow_role, refusal in workflow_roles().items():
        if workflow_role in chosen_roles:
            raise EnrollmentDenied(refusal)
    # docs/editions.md: a role that this edition does not offer grants nothing, so no invitation stores it.
    from .edition_features import offers_role
    if not all(offers_role(value) for value in chosen_roles):
        raise EnrollmentDenied('Choose one of the listed roles.')
    email = _email(email)
    if password is not False and (password is not True or locked.sign_in_policy != SIGN_IN_PASSWORD_TOTP):
        raise InvitationSignInDenied('A password invitation needs Password and authenticator app sign-in '
                                     'on the Security page. No invitation was created.')
    # An extension's sign-in may admit only some addresses. This checks address eligibility, not identity.
    refusal = required_veto('invitation.issuing', organization=organization, authorized=authorized, email=email)
    if refusal is not None:
        raise InvitationSignInDenied(refusal)
    secret = secrets.token_urlsafe(INVITATION_BYTES)
    invitation = CohortInvitation.objects.create(
        organization=organization,
        email=email,
        token_sha256=_digest(secret),
        invited_by=actor,
        expires_at=expires_at,
        role=INVITATION_ROLE_SET if roles is not None else role,
        roles=roles or [],
        groups=chosen_groups,
        issued_role_revision=(authorized.role_revision if (set(chosen_roles) - {'member'} or chosen_groups) else None),
        password_sign_in=password,
    )
    return invitation, secret


def email_invitation(invitation, link):
    """Ask the configured provider to accept one address-bound invitation."""
    if not settings.EMAIL_HOST:
        raise InvitationDeliveryDenied('Invitation email is unavailable.')
    message = (
        f'{invitation.organization.name} invited you to {settings.PRODUCT_NAME}.\n\n'
        f'{text("invitations.mail_link")}\n{link}\n\n'
        'The link can be used once and expires at '
        f'{invitation.expires_at.astimezone(datetime_timezone.utc):%Y-%m-%d %H:%M} UTC.\n'
        + text('invitations.mail_return') +
        'If you did not expect this invitation, ignore this email.\n'
    )
    try:
        sent = send_mail(f'Your {settings.PRODUCT_NAME} invitation', message,
                         settings.DEFAULT_FROM_EMAIL, [invitation.email], fail_silently=False)
    except Exception as exc:
        smtp_error = getattr(exc, 'smtp_error', b'')
        if isinstance(smtp_error, bytes):
            smtp_error = smtp_error.decode('utf-8', errors='replace')
        log.warning('Invitation mail refused: %s, SMTP %s, %s',
                    type(exc).__name__, getattr(exc, 'smtp_code', 'unknown'), str(smtp_error)[:256])
        raise InvitationDeliveryDenied('Invitation email could not be sent.') from exc
    if sent != 1:
        raise InvitationDeliveryDenied('Invitation email could not be sent.')


def join_invitation(invitation, user, now):
    """Make this user the invited member and use the invitation once."""
    # ADR 0150: a deleted membership is a record, never resolved again.
    membership = Membership.objects.exclude(status=Membership.Status.DELETED).filter(
        organization=invitation.organization, user=user).first()
    created = membership is None
    if created:
        # An extension may refuse a new member (``member.adding``); a tree with extensions that lacks its hook
        # refuses the join (audit 17 P2H-11).
        from workspaces.extensions import required_veto
        refusal = required_veto('member.adding')
        if refusal is not None:
            raise EnrollmentDenied(refusal)
        # A role-set invitation writes its rows below through replace_roles.
        membership = Membership.objects.create(
            organization=invitation.organization, user=user, status=Membership.Status.ACTIVE,
            roles=[] if invitation.roles else [invitation.role])
    if not created and membership.status != Membership.Status.ACTIVE:
        raise EnrollmentDenied("Enrollment is unavailable.")
    if created and not invitation.owner_setup and not invitation.roles:
        inviter=Membership.objects.select_for_update().filter(organization=invitation.organization,user=invitation.invited_by,
            status__in=acting_statuses()).first()
        if (inviter is None or not inviter.has_capability(C.PEOPLE,acting=True)
                or invitation.role != 'member' and invitation.issued_role_revision is not None
                and inviter.role_revision != invitation.issued_role_revision
                or invitation.role != 'member' and not inviter.has_capability(C.ROLES,acting=True)):
            raise EnrollmentDenied('Invitation authority changed.')
    if created and invitation.roles:
        from .roles import checked_roles
        from .role_authoring import replace_roles
        from .models import MembershipRoleChange
        roles=checked_roles(invitation.roles)
        if Membership.Role.COMPANY_OWNER in roles:
            raise EnrollmentDenied('Ownership is assigned separately.')
        inviter = Membership.objects.select_for_update().filter(
            organization=invitation.organization, user=invitation.invited_by,
            status__in=acting_statuses()).first()
        if inviter is None:
            raise EnrollmentDenied('Invitation authority changed.')
        if (not inviter.has_capability(C.PEOPLE,acting=True)
                or set(roles)-{'member'} and inviter.role_revision!=invitation.issued_role_revision):
            raise EnrollmentDenied('Invitation authority changed.')
        if set(roles)-{'member'} and not inviter.has_capability(C.ROLES,acting=True):
            raise EnrollmentDenied('Invitation authority changed.')
        previous=replace_roles(membership,roles)
        MembershipRoleChange.objects.create(organization=membership.organization,membership=membership,actor=inviter,
            previous=previous,current=roles,revision=membership.role_revision)
    if invitation.groups:
        from publication.models import AuthorityRecord
        from publication.services import reserve_authority_change
        from .groups import _refuse_group_change, active_memberships
        from .models import PolicyTeamMembership, Team
        inviter = Membership.objects.select_for_update().filter(
            organization=invitation.organization, user=invitation.invited_by,
            status__in=acting_statuses()).first()
        if (inviter is None or not inviter.has_capability(C.SECURITY, acting=True)
                or (invitation.issued_role_revision is not None
                    and inviter.role_revision != invitation.issued_role_revision)):
            raise EnrollmentDenied('Invitation authority changed.')
        expected_groups = set(invitation.groups)
        teams = list(Team.objects.select_for_update().filter(
            organization=invitation.organization, active=True, pk__in=expected_groups).order_by('pk'))
        if len(teams) != len(expected_groups):
            raise EnrollmentDenied('Invitation group is no longer active.')
        for team in teams:
            prior = sorted(str(value) for value in active_memberships(team, now).values_list('subject_id', flat=True))
            if str(membership.pk) in prior:
                continue
            members = sorted(set(prior) | {str(membership.pk)})
            try:
                _refuse_group_change(invitation.organization_id, team, set(members), set(members), now)
            except ValidationError:
                raise EnrollmentDenied('Invitation group assignment is unavailable.') from None
            record = reserve_authority_change(
                organization_id=invitation.organization_id,
                kind=AuthorityRecord.Kind.RESTRICTION,
                payload={
                    'schema': 1, 'operation': 'policy-group-update', 'actor': str(inviter.pk),
                    'group': str(team.pk), 'previous_revision': team.revision,
                    'previous_name': team.name, 'name': team.name,
                    'previous_members': prior, 'members': members,
                },
            )
            team.revision = record.revision
            team.save(update_fields=['revision'])
            PolicyTeamMembership.objects.create(
                team=team, subject=membership, revision=record.revision, starts_at=now,
            )
    if created and invitation.owner_setup:
        # The open first administrator exists before its owner set-up invitation (tenancy.first_administrator), so
        # only an extension's owner set-up makes a new member here (the named part ``security_page``).
        from .security_setup import security_part
        page = security_part()
        if page is None:
            raise EnrollmentDenied('Invalid owner setup invitation.')
        page.owner_joined(invitation, membership)
    if not Workspace.objects.filter(subject=membership).exists():
        # An extension may bound the workspaces of a company.
        from .company_lock import workspace_limit
        capacity = workspace_limit()
        if capacity is not None:
            organization = Organization.objects.select_for_update().get(pk=invitation.organization_id)
            try:
                capacity.check_workspace_capacity(organization)
            except capacity.CapacityDenied:
                raise EnrollmentDenied("Enrollment is unavailable.") from None
    workspace, _ = Workspace.objects.get_or_create(subject=membership)
    invitation.accepted_at = now
    invitation.accepted_by = user
    invitation.save(update_fields=("accepted_at", "accepted_by"))
    return Enrollment(user, membership, workspace)


_join = join_invitation


@transaction.atomic
def accept_password_invitation(secret, password, *, now=None):
    """ADR 0245: join a company on the authenticator policy with a new password.

    The link went to the invited address, so holding it shows control of that address.
    The password alone reaches nothing: the code step follows."""
    from django.contrib.auth.password_validation import validate_password
    from .invitations import provider_name
    now = now or timezone.now()
    invitation = CohortInvitation.objects.select_for_update().select_related("organization").get(
        token_sha256=invitation_digest(secret, now=now))
    if (invitation.accepted_at is not None or invitation.organization.locked_at is not None
            or invitation.organization.sign_in_policy != SIGN_IN_PASSWORD_TOTP
            # Where an extension's sign-in provider signs in the company, only an invitation that chose a
            # password takes one.
            or (not invitation.password_sign_in and provider_name(invitation.organization))):
        raise EnrollmentDenied("Enrollment is unavailable.")
    existing_users = list(User.objects.select_for_update().filter(email__iexact=invitation.email).order_by('pk'))
    if existing_users:
        # A Community Edition install's first administrator exists before the world serves;
        # its owner set-up invitation gives that account its first password, once.
        from .first_administrator import provisioned_owner
        membership = provisioned_owner(invitation)
        if membership is not None:
            validate_password(password, membership.user)
            membership.user.set_password(password)
            membership.user.save(update_fields=["password"])
            invitation.accepted_at, invitation.accepted_by = now, membership.user
            invitation.save(update_fields=("accepted_at", "accepted_by"))
            return Enrollment(membership.user, membership, Workspace.objects.get(subject=membership))
        # ADR 0150: a deleted membership is a record, never resolved again. When every existing
        # account for this address belongs only to deleted memberships, retire their passwords so
        # a re-invited member can create a new account cleanly without password ambiguity.
        has_deleted_only = all(
            not old.is_staff and not old.is_superuser
            and Membership.objects.filter(user=old, status=Membership.Status.DELETED).exists()
            and not Membership.objects.filter(user=old).exclude(status=Membership.Status.DELETED).exists()
            for old in existing_users
        )
        if not has_deleted_only:
            raise EnrollmentDenied("Enrollment is unavailable.")
        for old in existing_users:
            if old.has_usable_password():
                old.set_unusable_password()
                old.save(update_fields=["password"])
    user = User(username="member_" + secrets.token_hex(24), email=invitation.email)
    validate_password(password, user)
    user.set_password(password)
    user.save()
    return _join(invitation, user, now)
