"""Tenant security setup under ADR 0102.

docs/editions.md decision 1: an extension may give other sign-in setups and other memberships that reach the
Security page (the named part ``security_page``). This module keeps the authenticator policy and the policy change
record of both editions. These are application guards.
"""
import logging
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from control_plane.web_extensions import required_offered, view as extension_view

from .enrollment import EnrollmentDenied
from .models import Membership, Organization, SignInPolicyChange
from .sign_in import available_memberships

# The key of the view module of an extension's provider setup in the web registry.
_PROVIDER_SETUP = 'provider_setup'


class SetupDenied(Exception):
    """A fixed refusal whose message is safe to show the administrator."""


def _actor_name(member):
    return 'tenant:' + member.user.get_username()


def security_part():
    """The named part ``security_page`` of a tree with extensions, or None in an open tree."""
    from workspaces.edition import COMMERCIAL, open_tree
    if open_tree():
        return None
    from workspaces.extensions import provided
    return provided('security_page', {'DEZK_EDITION': COMMERCIAL})


def security_member(request, now=None):
    """The request's security administrator membership, or None. An extension may admit other statuses of
    membership and end one that is no longer current (the named part ``security_page``)."""
    if not request.user.is_authenticated:
        return None
    now = now or timezone.now()
    from .roles import acting_statuses, role_query
    page = security_part()
    candidates = available_memberships(Membership.objects.filter(
        role_query([Membership.Role.SECURITY_ADMIN]),user=request.user,status__in=acting_statuses()
    ).select_related('organization', 'user').distinct(), request)
    # A selected company shows only its own settings; without a selection the oldest one is shown.
    from .views import selected
    company = selected(request)
    member = (candidates.order_by('created_at', 'pk').first() if company is None
              else candidates.filter(organization_id=company.organization_id).first())
    if member is not None and page is not None and not page.current_member(member, now):
        return None
    return member


# Invitations and the sign-in policy -------------------------------------------

def invite(member, email, role=Membership.Role.MEMBER):
    from .enrollment import InvitationSignInDenied, issue_invitation
    try:
        return issue_invitation(organization=member.organization, actor=member.user, email=email,
                                expires_at=timezone.now() + timedelta(days=7), role=role)
    except InvitationSignInDenied as error:
        raise SetupDenied(str(error)) from None
    except EnrollmentDenied:
        raise SetupDenied('That invitation could not be created.') from None


def authenticator_settable():
    """Whether this server can require a password and a code: it has the seed custody that checks a code, or the
    named part ``security_page`` of a tree with extensions says that its launch may set the policy now. An open tree
    has no such part, so it needs the custody. An application guard."""
    from .sign_in_factor import offered
    page = security_part()
    return bool(offered() or (page is not None and page.authenticator_policy_settable()))


def set_authenticator_required(member, required, request=None):
    """ADR 0245: require a password and a code for every member, or stop requiring them.

    The change takes effect at each member's next page: a password session no longer
    reaches the company and goes to the code step. Only a password invitation adds a password.
    An extension's provider setup decides the change of a company that its sign-in provider signs in."""
    from .models import SIGN_IN_PASSWORD_TOTP
    if required and not authenticator_settable():
        raise SetupDenied('Authenticator sign-in is not available on this server.')
    target = SIGN_IN_PASSWORD_TOTP if required else Organization.SignInPolicy.PASSWORD_ALLOWED
    with transaction.atomic():
        row = Organization.objects.select_for_update().get(pk=member.organization_id)
        if required_offered(_PROVIDER_SETUP, 'set_authenticator'):
            # An extension's provider setup decides a change of a company that its
            # provider signs in, in this lock (its view module of the provider setup).
            extension_view(_PROVIDER_SETUP).set_authenticator(row, member, required, request, target)
            return row
        # The open edition has no sign-in provider: a company that stores the provider-only policy keeps it.
        if row.sign_in_policy == Organization.SignInPolicy.FEDERATED_ONLY:
            raise SetupDenied('This session cannot change the sign-in policy. This keeps a stolen '
                              'session from opening password sign-in.')
        if row.sign_in_policy != target:
            _change_policy(row, member, target)
    return row


def _change_policy(row, member, target):
    """Set the locked company's sign-in policy, record the change, and alert the other administrators."""
    previous, row.sign_in_policy = row.sign_in_policy, target
    row.save(update_fields=['sign_in_policy'])
    change = SignInPolicyChange.objects.create(organization=row, actor=member, operator=_actor_name(member),
                                               reason='Security settings', previous=previous, current=target)
    transaction.on_commit(lambda: alert_policy_change(change, member))


def alert_policy_change(change, actor):
    """One alert to each other active security administrator and owner of the company.

    It is a notification only, not a security boundary: it is best effort after the commit, and the
    change never waits for it. Each recipient's alert has its own source, so a repeat of one change
    posts nothing new."""
    if not settings.ALERT_NOTIFIER_SOCKET:
        return 0
    from .assistant_routines import _post
    from .people import display_name
    from .roles import role_query
    label = lambda value: Organization(sign_in_policy=value).sign_in_policy_label
    text = (f'{display_name(actor.user)} changed how members sign in, from "{label(change.previous)}" '
            f'to "{label(change.current)}". Open Security to check it.')[:200]
    recipients = Membership.objects.filter(
        role_query([Membership.Role.SECURITY_ADMIN]), organization_id=change.organization_id,
        status=Membership.Status.ACTIVE, user__is_active=True).exclude(pk=actor.pk).distinct()
    sent = 0
    for person in recipients:
        try:
            _post({'action': 'alerts.post', 'owner': {'tenant': str(change.organization_id), 'subject': str(person.pk)},
                   'kind': 'sign-in-policy', 'routine': str(uuid.uuid5(change.pk, str(person.pk))), 'run': 1,
                   'text': text, 'severity': 'warning'})
            sent += 1
        except Exception as error:  # noqa: BLE001 - an alert is best effort
            logging.getLogger(__name__).warning('Sign-in policy alert not delivered: %s', type(error).__name__)
    return sent
