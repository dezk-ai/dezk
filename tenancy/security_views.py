"""Security settings pages (ADR 0102).

The server-rendered page remains available as a fallback for the React island. Both form and JSON writes live under
``/company/`` and need the current session and its CSRF token.
"""
import re

from .company_control_guards import read_only_connectors
from .company_controls import security_snapshot as controls_snapshot
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.contrib.auth import update_session_auth_hash
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import company_logo
from . import recent_sign_in
from . import security_setup as setup
from .browser_automation import newest_profile
from .computer_features import (apps_enabled as inbound_apps_enabled, disable_inbound_apps, enable_inbound_apps,
                                ready as device_files_ready)
from .edition_features import hidden_security_cards, require_page_action, snapshot as feature_snapshot, table as feature_table
from .models import Membership, Organization, SignInPolicyChange
from .sign_in import method_of
from .bootstrap_view import offered_slots
from .capability_contract import Capability as C
from workspaces.extensions import contribute
from workspaces.firecracker import ProviderDenied

# docs/editions.md amendment of 2026-11-26: the open Security page actions. Any other action exists only where
# an offered feature group lists it (tenancy.edition_features), and the named part ``security_page`` of the providers
# registry does it; an action that is neither answers 404.
# CASA 2.4.1 (owner 2026-12-09): the sign-in policy actions of this page; an extension checks its own.
SIGN_IN_AGAIN_ACTIONS = frozenset({'authenticator-on', 'authenticator-off'})
OPEN_ACTIONS = frozenset({'operations-policy-initialize', 'security-settings-preview', 'security-profile-apply', 'logo',
                          'logo-remove', 'invite', 'authenticator-on', 'authenticator-off', 'inbound-apps-enable',
                          'inbound-apps-disable', 'inbound-app-stop', 'mcp-read-only-attest'})
MAX_EMAIL_INVITES = 20
# docs/editions.md: the sections and actions of the page that the open edition does not have come from the named part
# ``security_page`` of the providers registry: its context entries, its snapshot sections, its setup steps and its
# sign-in domains, providers and gated features. The tree decides: an open tree has no part, so its page has
# only the open values, and a tree with extensions and without the part refuses (workspaces.extensions.provided).
# The open text of an invitation mail that the mail service did not take.
INVITATION_REFUSED = '. Check the mail service or recipient permission.'


def _extension_page():
    return setup.security_part()


def _invitation_addresses(value):
    """Validate the complete bounded batch before creating any invitation."""
    if not isinstance(value, str) or len(value) > 4096:
        raise setup.SetupDenied('Enter up to 20 email addresses.')
    pieces = [part.lower() for part in re.split(r'[,\s]+', value.strip()) if part]
    addresses = list(dict.fromkeys(pieces))
    if not addresses or len(addresses) > MAX_EMAIL_INVITES:
        raise setup.SetupDenied('Enter up to 20 email addresses.')
    try:
        for address in addresses:
            validate_email(address)
    except ValidationError:
        raise setup.SetupDenied('Check the email addresses and try again.') from None
    return addresses


def _invitation_refused():
    page = _extension_page()
    return INVITATION_REFUSED if page is None else page.INVITATION_REFUSED


def _listed_apps(organization):
    from .inbound_apps import listed
    return listed(organization)


def _page_context(request, member, *, notice=None, error=None, preview=None, values=None):
    organization = member.organization
    history = sorted(
        [(c.created_at, c.operator, f'{c.previous} → {c.current}') for c in SignInPolicyChange.objects.filter(
            organization=organization)]
        # An extension may add the changes of its own rules (``security.history``).
        + list(contribute('security.history', organization=organization)),
        reverse=True)[:50]
    page = _extension_page()
    extension = {} if page is None else page.context(request, member)
    return {
        'member': member, 'selected': member, 'organization': organization,
        # Whether this server can require a password and a code (security_setup.authenticator_settable).
        'authenticator_offered': setup.authenticator_settable(),
        'device_files_admin': member.status == Membership.Status.ACTIVE and member.has_role(Membership.Role.SECURITY_ADMIN),
        'device_files_ready': device_files_ready(newest_profile(organization)),
        'operations_policy_missing': newest_profile(organization) is None,
        'inbound_apps_enabled': inbound_apps_enabled(newest_profile(organization)),
        'inbound_apps': _listed_apps(organization), 'history': history,
        'logo': company_logo.current(organization),
        'notice': notice or request.session.pop('security_notice', None),
        'error': error, 'preview': preview, 'values': values or {}, 'roles': (
            (Membership.Role.MEMBER, 'Member'), (Membership.Role.SECURITY_ADMIN, 'Security administrator')),
        'invitation_email_enabled': settings.PILOT_INVITATION_EMAIL,
        'invite_status': request.method == 'POST' and request.POST.get('action') == 'invite',
        'extension_page': page, **extension,
    }


def _page(request, member, *, notice=None, error=None, preview=None, values=None, status=200):
    # docs/editions.md: a launch that serves another variant of this page names its template on the request.
    template = getattr(request, '_security_template', 'tenancy/security.html')
    return render(request, template, _page_context(
        request, member, notice=notice, error=error, preview=preview, values=values), status=status)


def _snapshot(context):
    """Credential-free Security page data; one-time values stay in effect replies."""
    organization = context['organization']
    page = {
        'schema': 1,
        # docs/editions.md: the feature groups of this edition, and the cards of the groups that it does not offer.
        'features': feature_snapshot(), 'hidden_cards': hidden_security_cards(),
        # docs/editions.md amendment of 2026-11-26: the frontend slot entries that this edition offers; the page
        # without the bootstrap shell records them. Display data only.
        'extensions': {'offered': offered_slots(context)},
        # An extension may add its own sections (``security.reading``).
        **contribute('security.reading', member=context['member']),
        'model_access': context['member'].has_capability(C.SECURITY),
        'security_profiles': controls_snapshot(context['member']) if context['member'].has_capability(C.SECURITY) else {'available': False},
        'operations_policy': {'available': context['device_files_admin'],
                              'missing': context['operations_policy_missing'],
                              'ready': context['device_files_ready']},
        'inbound_apps': {'available': context['device_files_admin'],
                         'enabled': context['inbound_apps_enabled'],
                         'apps': context['inbound_apps'],
                         'ready': context['device_files_ready']},
        'organization': {'name': organization.name, 'sign_in_policy': organization.sign_in_policy,
                         'sign_in_policy_label': organization.sign_in_policy_label,
                         'authenticator_offered': context['authenticator_offered']},
        'roles': [{'key': key, 'label': label} for key, label in context['roles']],
        'invitation_email_enabled': settings.PILOT_INVITATION_EMAIL,
        'logo_url': (reverse('company-logo') + '?v=' + context['logo'].sha256[:12]
                     if context['logo'] else None),
        'history': [{'when': when.isoformat(), 'who': who, 'what': what}
                    for when, who, what in context['history']],
    }
    if context['extension_page'] is not None:
        return context['extension_page'].snapshot(context, page)
    # ADR 0157, open (docs/editions.md 2c): the MCP connectors of the read-only attestation of the company controls.
    member = context['member']
    if member.status == Membership.Status.ACTIVE and member.has_capability(C.SECURITY):
        page['read_only_connectors'] = read_only_connectors(member)
    return page


def _no_action(member, action, post):
    """A Security page action that no extension serves does not exist."""
    raise Http404


def _extension_action(request, member, action, post, api):
    """An action that an offered feature group lists: the named part ``security_page`` does it and gives its notice,
    or a response that the view returns as it is."""
    page = _extension_page()
    if page is None:
        raise Http404
    return page.action(request, member, action, post, api=api, page=_page, one_time=_one_time_json,
                       snapshot=lambda: _snapshot(_page_context(request, member)), no_action=_no_action)


@never_cache
@require_http_methods(['GET', 'POST'])
def security(request):
    member = setup.security_member(request)
    if member is None:
        raise Http404
    if request.method == 'GET':
        return _page(request, member)
    api = getattr(request, '_security_api', False)
    action, post = getattr(request, '_page_action', request.POST.get('action', '')), request.POST
    # docs/editions.md: an action that is not open and that no offered feature group lists does not exist.
    if action not in OPEN_ACTIONS:
        require_page_action(action)
    if action in SIGN_IN_AGAIN_ACTIONS and not recent_sign_in.is_recent(request):
        # CASA 2.4.1: a sign-in policy change needs a recent sign-in; nothing is changed.
        return recent_sign_in.refusal(request, reverse('security'), json=api)
    try:
        if action not in OPEN_ACTIONS:
            outcome = _extension_action(request, member, action, post, api)
            if isinstance(outcome, HttpResponse):
                return outcome
            notice = outcome
        elif action == 'operations-policy-initialize':
            from .operations_policy import initialize
            try:
                created = initialize(member)
            except ValidationError as exc:
                raise setup.SetupDenied(' '.join(exc.messages)) from None
            notice = ('Company operations policy initialized. Choose which computer features to enable below.'
                      if created else 'The company already has an operations policy. No settings were changed.')
        elif action in ('security-settings-preview', 'security-profile-apply'):
            # docs/editions.md 2c: each control is open; the apply action saves the controls, and
            # tenancy.company_controls.apply refuses a preset where none is offered.
            from . import company_controls
            try:
                if action == 'security-settings-preview':
                    return JsonResponse({'security_preview': company_controls.preview(
                        member, post.get('profile', ''), settings_only=True)})
                company_controls.apply(member, post.get('token', ''), post.get('reason', ''))
                notice = 'Company security settings saved. Check runtime status before relying on the change.'
            except ValidationError as exc:
                raise setup.SetupDenied(' '.join(exc.messages)) from None
        elif action == 'logo':
            try:
                company_logo.save(member, request.FILES.get('logo'))
            except company_logo.LogoDenied as exc:
                raise setup.SetupDenied(str(exc)) from None
            notice = 'Your company logo is saved.'
        elif action == 'logo-remove':
            company_logo.remove(member)
            notice = 'Your company logo is removed.'
        elif action == 'inbound-app-stop':
            from .inbound_apps import administrator_stop, halt_notice
            try:
                row = administrator_stop(member, post.get('app', ''))
            except (ValidationError, ProviderDenied) as exc:
                raise setup.SetupDenied(' '.join(getattr(exc, 'messages', None) or ['The app could not be stopped.'])) from None
            notice = f'{row.name} is stopped. Its link no longer works.' + halt_notice(row, request, "the member's")
        elif action == 'invite':
            role = post.get('role', Membership.Role.MEMBER)
            if role not in (Membership.Role.MEMBER, Membership.Role.SECURITY_ADMIN):
                raise setup.SetupDenied('Choose a role.')
            from .enrollment import InvitationDeliveryDenied, email_invitation
            from .invitations import invitation_path  # docs/editions.md: the open edition's link opens the password page.
            addresses = _invitation_addresses(post.get('email', ''))
            if settings.PILOT_INVITATION_EMAIL:
                accepted, refused = [], []
                for address in addresses:
                    try:
                        with transaction.atomic():
                            invitation, secret = setup.invite(member, address, role)
                            link = request.build_absolute_uri(invitation_path(secret))
                            email_invitation(invitation, link)
                    except (setup.SetupDenied, InvitationDeliveryDenied):
                        refused.append(address)
                    else:
                        accepted.append(address)
                notice = ('Mail provider accepted invitation' + ('s' if len(accepted) != 1 else '')
                          + ' for: ' + ', '.join(accepted) + '.') if accepted else None
                error = ('No invitation was created for: ' + ', '.join(refused)
                         + _invitation_refused()) if refused else None
                if not accepted:
                    if api:
                        return JsonResponse({'error': error, 'refused': refused}, status=400)
                    return _page(request, member, error=error, values=post, status=400)
                if api:
                    return JsonResponse({'notice': notice, 'error': error, 'refused': refused,
                                         'snapshot': _snapshot(_page_context(request, member))})
                return _page(request, member, notice=notice, error=error)
            if len(addresses) != 1:
                raise setup.SetupDenied('Create one invitation link at a time when email delivery is off.')
            with transaction.atomic():
                invitation, secret = setup.invite(member, addresses[0], role)
                link = request.build_absolute_uri(invitation_path(secret))
            if api:
                return _one_time_json(request, member, 'invitation', link)
            response = _page(request, member, notice='Send this invitation link now; it is shown once: ' + link)
            response['Referrer-Policy'] = 'same-origin'
            return response
        elif action in ('authenticator-on', 'authenticator-off'):
            setup.set_authenticator_required(member, action == 'authenticator-on', request)
            # An extension's sign-in setup may change the password with the policy; this session stays valid under
            # the new hash, with a new session key.
            member.user.refresh_from_db()
            update_session_auth_hash(request, member.user)
            if action == 'authenticator-on' and method_of(request) == 'password':
                # This session no longer reaches the company until a code does.
                step = reverse('second-factor')
                return JsonResponse({'redirect': step}) if api else redirect(step)
            notice = ('Each member enters a code from an authenticator app after their password. '
                      'They set up the app at their next sign-in.' if action == 'authenticator-on'
                      else 'Members sign in with a password alone again.')
        elif action in ('inbound-apps-enable', 'inbound-apps-disable'):
            change, notice = {
                'inbound-apps-enable': (enable_inbound_apps, 'Inbound apps can now be enabled for selected '
                                        'groups. Members approve each app before it is shared.'),
                'inbound-apps-disable': (disable_inbound_apps, 'Inbound apps are off for everyone. Every app is '
                                         'stopped and group choices are saved for later.'),
            }[action]
            try:
                change(member)
            except ValidationError as exc:
                raise setup.SetupDenied(' '.join(exc.messages)) from None
        elif action == 'mcp-read-only-attest':
            # ADR 0157: an attested read-only MCP connector meets the read-only review control of the company.
            from . import company_control_guards
            revision = post.get('revision', '')
            if not revision.isdigit():
                raise setup.SetupDenied('Invalid connector attestation fields.')
            try:
                company_control_guards.attest_read_only(member, label=post.get('label', ''), revision=int(revision))
            except ValidationError as exc:
                raise setup.SetupDenied(' '.join(exc.messages)) from None
            notice = ('The connector\'s tools marked Read are attested read-only. The platform cannot check this; '
                      'it is recorded with your name.')
        else:
            raise setup.SetupDenied('Unknown action.')
    except setup.SetupDenied as exc:
        if api:
            return JsonResponse({'error': str(exc)}, status=400)
        return _page(request, member, error=str(exc), values=post, status=400)
    if api:
        # An action saves through its own locked row (for example the sign-in policy), so the
        # member's organization loaded before it is stale; the reply snapshot reads the saved state.
        member.organization.refresh_from_db()
        return JsonResponse({'notice': notice, 'snapshot': _snapshot(_page_context(request, member))})
    request.session['security_notice'] = notice
    return redirect('security')


def _one_time_json(request, member, kind, value, **extra):
    member.organization.refresh_from_db()  # An internal issue, as above
    response = JsonResponse({'one_time': {'kind': kind, 'value': value, **extra},
                             'snapshot': _snapshot(_page_context(request, member))})
    response['Referrer-Policy'] = 'no-referrer'
    return response


@never_cache
@require_http_methods(['GET'])
def security_api(request):
    member = setup.security_member(request)
    if member is None:
        raise Http404
    return JsonResponse(_snapshot(_page_context(request, member)))


@never_cache
@require_http_methods(['POST'])
def security_api_action(request, action):
    if action not in OPEN_ACTIONS and action not in feature_table('page_actions'):
        raise Http404
    request._security_api = True
    request._page_action = action
    return security(request)
