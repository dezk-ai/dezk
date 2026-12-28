"""The first administrator of a Community Edition install (docs/editions.md).

The open installer names the first company administrator by email.
The launcher makes that account before the world serves, so the world has its one launch owner:
an active company owner with a computer and no usable password.
It then issues one owner set-up invitation of ADR 0245 for that account.
The invitation secret is shown once; the database keeps only its SHA-256 digest.
The invitation opens the password page, and the code step enrols the authenticator.
The account takes a password only through that invitation, once, before its first sign-in.

These are application guards. They make no new boundary and no audit claim (docs/editions.md decision 5).
"""
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from workspaces.models import Workspace

from .enrollment import EnrollmentDenied, _digest, _email
from .models import SIGN_IN_PASSWORD_TOTP, CohortInvitation, Membership, Organization, User
from .operator_actions import operator_history

# A short life: the operator prints the link at the end of the install and gives it to the administrator.
SETUP_LINK_LIFETIME = timedelta(hours=24)


def _issue(organization, operator, email, now):
    secret = secrets.token_urlsafe(32)
    CohortInvitation.objects.create(organization=organization, email=email, token_sha256=_digest(secret),
                                    invited_by=operator, expires_at=now + SETUP_LINK_LIFETIME,
                                    role=Membership.Role.SECURITY_ADMIN, owner_setup=True, password_sign_in=True)
    return secret


def provision(organization, *, email, operator, now=None):
    """Make the first administrator of a new company and return ``(membership, workspace, secret)``.

    The company has no member yet, and it uses password and authenticator sign-in.
    ``operator`` is the install's active staff account, which records the invitation."""
    from .role_authoring import initialize_owner
    now = now or timezone.now()
    history = operator_history()
    try:
        email = _email(email)
    except EnrollmentDenied:
        raise EnrollmentDenied('A valid administrator email is required.') from None
    with transaction.atomic():
        organization = Organization.objects.select_for_update().get(pk=organization.pk)
        if (not operator.is_staff or not operator.is_active
                or Membership.objects.filter(organization=organization).exists()
                or User.objects.filter(email__iexact=email).exists()):
            raise EnrollmentDenied('The company already has members, or the address has an account.')
        if organization.sign_in_policy != SIGN_IN_PASSWORD_TOTP:
            organization.sign_in_policy = SIGN_IN_PASSWORD_TOTP
            organization.save(update_fields=['sign_in_policy'])
        user = User(username='member_' + secrets.token_hex(24), email=email)
        user.set_unusable_password()
        user.save()
        membership = Membership.objects.create(organization=organization, user=user, status=Membership.Status.ACTIVE,
                                               roles=[Membership.Role.SECURITY_ADMIN])
        initialize_owner(membership)
        workspace = Workspace.objects.create(subject=membership, desired_state='awake', authority_revision=1)
        secret = _issue(organization, operator, email, now)
        history(action='administrator.provision', organization=organization, operator=operator.get_username(),
                reason='Community Edition install', detail={'administrator': email})
    return membership, workspace, secret


def _unset(membership):
    user = membership.user
    return (membership.status == Membership.Status.ACTIVE and user.is_active and not user.is_staff
            and not user.is_superuser and not user.has_usable_password() and user.last_login is None)


def reissue(membership, *, operator, now=None):
    """End the open set-up invitations of a first administrator who has not set a password, and
    return a new secret. An administrator who set a password asks another administrator instead."""
    now = now or timezone.now()
    history = operator_history()
    with transaction.atomic():
        membership = Membership.objects.select_for_update().select_related('user', 'organization').get(pk=membership.pk)
        if not operator.is_staff or not operator.is_active or not _unset(membership):
            raise EnrollmentDenied('The first administrator has already set a password.')
        CohortInvitation.objects.filter(organization=membership.organization, owner_setup=True,
                                        accepted_at__isnull=True, expires_at__gt=now).update(expires_at=now)
        secret = _issue(membership.organization, operator, membership.user.email, now)
        history(action='administrator.reissue', organization=membership.organization, operator=operator.get_username(),
                reason='Community Edition install', detail={'administrator': membership.user.email})
    return secret


def reset_authenticator(membership, *, operator):
    """Remove the first administrator's authenticator and end their sessions, for root on the install's own host.

    Another administrator does this on the People page; this path is for an administrator who is alone. The next
    sign-in needs the password and then sets up a new authenticator. The launcher has no custody socket, so the row
    turns RETIRING and the next enrollment retires the handle. Returns False when there is no authenticator."""
    from .models import SignInFactor, SignInRecoveryCode
    from .session_end import end_web_sessions
    history = operator_history()
    with transaction.atomic():
        membership = Membership.objects.select_related('user', 'organization').get(pk=membership.pk)
        if not operator.is_staff or not operator.is_active:
            raise EnrollmentDenied('The install operator account must be an active staff account.')
        if not SignInFactor.objects.filter(user=membership.user).exclude(state='retiring').update(
                state='retiring', confirmed_at=None):
            return False
        SignInRecoveryCode.objects.filter(factor_id=membership.user_id).delete()
        history(action='sign-in.factor.reset', organization=membership.organization, operator=operator.get_username(),
                reason='Community Edition install host', detail={'membership': str(membership.pk)})
    end_web_sessions(membership)
    return True


def provisioned_owner(invitation):
    """The provisioned first administrator that this locked owner set-up invitation names, or None.

    Only an operator's owner set-up password invitation qualifies, for the one account with that
    address: the active company owner of the invitation's company and of no other company, with
    no usable password and no sign-in yet."""
    if (not invitation.owner_setup or not invitation.password_sign_in
            or invitation.role != Membership.Role.SECURITY_ADMIN
            or not invitation.invited_by.is_staff or not invitation.invited_by.is_active):
        return None
    users = list(User.objects.select_for_update().filter(email__iexact=invitation.email)[:2])
    if len(users) != 1:
        return None
    memberships = list(Membership.objects.select_for_update().select_related('user').filter(user=users[0])[:2])
    if (len(memberships) != 1 or memberships[0].organization_id != invitation.organization_id
            or not _unset(memberships[0]) or not memberships[0].has_role(Membership.Role.COMPANY_OWNER)):
        return None
    return memberships[0]
