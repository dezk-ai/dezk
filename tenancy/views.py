"""Personal web shell; conversation content and desktop streams live elsewhere."""
import base64
import hashlib
import json
import logging
import time
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables
from django.db import transaction
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.core.exceptions import NON_FIELD_ERRORS
from django.http import Http404, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_POST

from workspaces.service_rpc import rpc
from workspaces.edition import EditionRefused
from workspaces.extensions import check_guard, required_around, required_run
from workspaces.firecracker import ProviderDenied
from workspaces.model_protocol import DEFAULT_RUN_SECONDS, MAX_ROUNDS, MAX_RUN_SECONDS, MIN_ROUND_LIMIT
from workspaces.model_family import SAMPLING_FIELDS
from workspaces.models import Workspace
from .company_tabs import labelled
from .edition_features import enabled, offered_roles
from .computer_credential_preflight import credential_route
from .models import SIGN_IN_PASSWORD_TOTP, Connector, ConnectorGrant, Membership, ModelEndpoint, Organization, SignInFactor, Team
from .connector_endpoints import (
    ENDPOINT_ROLES,
    KINDS_KNOWN,
    connector_summaries,
    credential_mode_choices,
    current_connector,
    describe_connector_test,
    discover_connector,
    kind_choices,
    last_connector_test,
    member_mcp_budget,
    member_mcp_connectors,
    register_connector,
    remove_connector,
    set_connector_enabled,
    set_connector_operations,
    team_connectors,
    test_connector_endpoint,
    trust_store_choices,
    verify_mcp_token,
)
from workspaces.mcp_transport import PROTOCOL_REVISIONS
from workspaces.model_endpoint import CONTEXT_TOKENS, KNOWN_OUTPUT_LIMITS, OUTPUT_TOKENS
from .model_endpoints import (
    KIND_DESCRIPTIONS,
    describe_test,
    endpoint_summaries,
    is_current,
    register_model_endpoint,
    revise_model_endpoint,
    remove_model_endpoint,
    set_enabled,
    test_model_endpoint,
    needs_test,
    proposed_target,
    record_test,
    validated_probe,
)
from .model_provider_keys import KEY_ROLES, current_key, disable_key, make_default, register_key, rename_key
from .model_selection import (
    SELECTION_ROLES,
    current_model_selection,
    select_model,
    selection_available,
)
from .hostname_policy import (
    create_hostname_policy,
    current_hostname_policy,
    parse_hostname_lines,
    parse_team_grants,
)
from .address_policy import (
    merge_ipv4_tcp_rules,
    merge_team_ipv4_tcp_grants,
    parse_ipv4_tcp_rules,
    parse_team_ipv4_tcp_grants,
)
from .policy import WorkspaceOperation
from .company_control_guards import denies as control_denies
from .mcp_write_approvals import configured as mcp_write_approvals_configured
from .hostname_policy import served_modes
from .audit_sink import AuditUnavailable
from . import recent_sign_in
from .sign_in import ADMIN_SIGN_IN, PasswordSignInForm, available_memberships, method_reaches, sign_in_again
from .company_logo import current as current_logo
from .people import display_name
from .capability_contract import Capability as C
from .teams import memberships_in_force, subject_memberships_in_force, team_names


# docs/editions.md decision 1: an extension may observe the sign-in outcomes; the open edition observes none.
from workspaces.metric_hooks import auth_observed as auth_metric_observed, auth_outcome as auth_metric_outcome


class PlatformLoginView(LoginView):
    template_name = 'tenancy/login.html'
    authentication_form = PasswordSignInForm

    def post(self,request,*args,**kwargs):
        with auth_metric_observed(request,'password'):
            return super().post(request,*args,**kwargs)

    def form_valid(self, form):
        user = form.get_user()
        current = self.request.user
        from .password_identity import factor_required
        if factor_required(user):
            # ADR 0245: the password session reaches only what a password alone reaches
            # until the code step upgrades it.
            super().form_valid(form)
            from .activity import record_login
            record_login(self.request, 'login.started', 'password')
            auth_metric_outcome(self.request,'success')
            # The code step returns to the page that asked for this sign-in (a sign-in again before a change).
            from .sign_in_step import keep_next
            keep_next(self.request, self.get_redirect_url())
            return redirect('second-factor')
        if current.is_authenticated and current.pk == user.pk:
            member = selected(self.request)
            from .password_identity import member_needs_admin_sign_in
            if member is not None and member_needs_admin_sign_in(member):
                # A password never confirms a session of a company administrator.
                self.admin_required = True
                auth_metric_outcome(self.request,'policy_refused')
                return self.form_invalid(form)
            if member is not None and not method_reaches('password', member.organization):
                # A password never confirms a session of a company whose sign-in policy
                # a password does not reach; the session stays as it was.
                self.password_refused = True
                auth_metric_outcome(self.request,'policy_refused')
                return self.form_invalid(form)
        if sign_in_again(self.request, user, 'password'):
            # ADR 0098 amendment, 2026-10-07: the same member signs in again; the session data stays under a new key.
            from .activity import record_login
            record_login(self.request, 'login.reauthenticated', 'password')
            auth_metric_outcome(self.request,'success')
            return redirect(self.get_success_url())
        response = super().form_valid(form)
        from .activity import record_login
        record_login(self.request, 'login.started', 'password')
        # A sign-in that a flow of an extension started returns to that flow (``session.resume``).
        from .sign_in_resume import pending_resume_url
        resumed = pending_resume_url(self.request.session)
        auth_metric_outcome(self.request,'success')
        return redirect(resumed) if resumed else response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['public_pages'] = settings.PUBLIC_PRODUCT_PAGES
        from .bootstrap_view import extended, sign_in_offered
        from .password_recovery import available as recovery_available
        # docs/editions.md (amendment of 2026-11-26): an extension adds the addresses of its ways to sign in (the part
        # 'sign_in' of tenancy.bootstrap_view.extended), the page flags of its own sign-in options, and their slot
        # entries.
        context['auth_snapshot'] = extended('sign_in', {
            'mode': 'login',
            # Recovery shows only where the install can send its link (an open install without a mail host).
            'passwordResetUrl': reverse('password-recovery') if recovery_available() else '',
            'username': context['form']['username'].value() or '',
            'invalid': bool(context['form'].errors),
            # docs/editions.md: the open edition has one company and no screen that adds one. An extension
            # may add the address of a page of its own (the part 'sign_in').
            'extensions': {'offered': sign_in_offered()},
        }, context, self.request)
        if getattr(self, 'password_refused', False):
            context['auth_snapshot']['invalid'] = False
            # The page says so (tenancy/login.html). An extension whose sign-in page shows the refusal in its own
            # words adds its entry (the part 'sign_in_refused').
            context['password_refused'] = True
            context['auth_snapshot'] = extended('sign_in_refused', context['auth_snapshot'], context, self.request)
        if getattr(self, 'admin_required', False) or context['form'].has_error(NON_FIELD_ERRORS, ADMIN_SIGN_IN):
            context['auth_snapshot']['invalid'] = False
            context['auth_snapshot']['adminRequired'] = True
        from .sign_in import ENDED_REASONS, ended_text
        ended = self.request.GET.get('reason')
        if ended in ENDED_REASONS and not self.request.user.is_authenticated:
            # The sign-in page says why the session ended, and clears the session's stored items (CASA 6.6.1).
            context['auth_snapshot']['ended'] = ended_text(ended)
            context['auth_snapshot']['clearStorage'] = True
        elif ended == recent_sign_in.REASON and self.request.user.is_authenticated:
            # CASA 2.4.1: a sensitive change sent this signed-in member here to sign in again.
            context['auth_snapshot']['ended'] = recent_sign_in.MESSAGE
        return context


def _served_mode_context():
    """The single served mode ('' when several or any) and every served mode, sorted."""
    served = served_modes()
    return {'egress_served_mode': next(iter(served)) if served is not None and len(served) == 1 else '',
            'egress_served_modes': sorted(served or ())}


def memberships(request):
    return available_memberships(Membership.objects.filter(
        user=request.user, status=Membership.Status.ACTIVE).select_related('organization'), request)


def _assistant_available(member):
    from .admin_assistant_views import available
    return available(member)


def _assistant_bots(member):
    from .assistant_bots import enabled, qualifies
    return bool(enabled() and member is not None and qualifies(member))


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


def session_digest(request):
    if not request.session.session_key:
        request.session.save()
    return hashlib.sha256(request.session.session_key.encode()).hexdigest()


def published_csrf(request):
    # One login-bound token is shared by published desktop and chat enrollment.
    # Opening another tab must not invalidate existing data-plane streams.
    token = request.session.get('published_csrf')
    if token is None:
        token = get_token(request)
        request.session['published_csrf'] = token
    return token


def enrolled_csrf(request, enrollment):
    """The login's published token: its enrollment's, which a later authorization keeps.

    The page authorizes from several parts at once. A request that read
    the session before another saved its token makes a token of its own; it answers
    with the enrollment's token instead, and the session takes it again."""
    if request.session.get('published_csrf') != enrollment.csrf:
        request.session['published_csrf'] = enrollment.csrf
    return enrollment.csrf


def _active_group_names(member, now=None):
    now = now or timezone.now()
    return sorted({row.team.name for row in subject_memberships_in_force(member, now).select_related('team')})


def publish(request, operation):
    if not settings.DESKTOP_AUTHORITY_SOCKET:
        raise ProviderDenied('Desktop service is not configured.')
    # A halt waits for the computer to end the app's program.
    wait = 12 if (settings.NODE_AUTHORITY_ENABLED and operation.get('action') == 'revoke'
                  or operation.get('action') == 'app.halt') else 8
    result = rpc(settings.DESKTOP_AUTHORITY_SOCKET, operation, wait=wait)
    if not isinstance(result, dict) or result.get('confirmed') is not True:
        raise ProviderDenied('Desktop authority publication is unconfirmed.')
    return result


def revoke(request, reason='logout'):
    revision = tenant = None
    if (settings.DESKTOP_RENEWAL_ENABLED or settings.BOT_CHAT_CONFIGURED) and request.session.session_key:
        from publication.desktop import revoke_desktop
        # Commit the renewal barrier before attempting best-effort live delivery.
        enrollment = revoke_desktop(session_digest(request), reason=reason)
        if settings.NODE_AUTHORITY_ENABLED and enrollment is not None:
            from publication.desktop import restriction_hwm
            tenant = enrollment.membership.organization_id
            revision = restriction_hwm(tenant)
    if settings.DESKTOP_AUTHORITY_SOCKET and request.session.session_key:
        if settings.NODE_AUTHORITY_ENABLED:
            if revision is not None and revision > 0:
                publish(request, {'action': 'revoke', 'session_digest': session_digest(request),
                                  'restriction_revision': revision, 'tenant': str(tenant)})
        else:
            publish(request, {'action': 'revoke', 'session_digest': session_digest(request)})
        # The session's visits to members-only apps end with it, whether or not it had a computer.
        try:
            publish(request, {'action': 'app.visit.end', 'end': {'by': 'session', 'value': session_digest(request)}})
        except (ProviderDenied, OSError, TimeoutError):
            pass
    if request.session.session_key:
        # An extension may end the grants of the session that signs out (``session.ended``). The core steps above only
        # narrow access, so they always run first; a tree with extensions that lacks the hook then refuses
        # (EditionRefused, audit 17 P2H-8), and the sign-out logs the refusal and still ends the session.
        from workspaces.extensions import required_run
        required_run('session.ended', request=request)


@never_cache
@login_required
def home(request):
    # ADR 0084 standalone entry, step 4b (2026-10-17): the home route serves
    # only the standalone shell. Installed desktop apps open `/?client=standalone`,
    # so a `client` query is accepted and ignored. Every request the shell makes
    # is authorized as before.
    if selected(request) is None:
        # An extension may have a membership that resolves no workspace and whose page is Security (the named part
        # ``security_page``).
        from .security_setup import security_part
        page = security_part()
        if page is not None and page.setup_membership(request) is not None:
            return redirect('security')
        # A role granted during a password session ends that session's reach.
        from .password_identity import admin_sign_in_required, factor_required
        from .sign_in import cleared, end_session, method_of
        if method_of(request) == 'password' and factor_required(request.user):
            return redirect('second-factor')
        if method_of(request) == 'password' and admin_sign_in_required(request.user):
            end_session(request)
            return cleared(redirect(reverse('login') + '?reason=admin'))
    return render(request, 'tenancy/app_shell.html', {'selected': selected(request)})


# Settings panels `settings_panel_data` answers (chat UI performance review,
# 2026-10-09). The template page that fetched them on demand was removed in
# ADR 0084 step 4b; the bootstrap carries every snapshot.
DEFERRED_PANELS = ('network', 'connectors')


def _connections_context(member):
    """Personal display data only; selected membership comes from the session.
    An extension adds its providers to the snapshot (``connections.snapshot``, tenancy/connections_view.py)."""
    return {
        'selected': member,
        'connection_slots': _connection_slots(member) if member else None,
        # A connection that gives the agents no tool is not a personal connection, so the history leaves it out.
        'connector_history': [grant for grant in ConnectorGrant.objects.filter(subject=member).exclude(
            status=ConnectorGrant.Status.ACTIVE).order_by('-granted_at')
            if _slots_by_provider().get(grant.provider, 1)] if member else [],
        'mcp_connectors': member_mcp_connectors(member) if member and mcp_token_socket() else [],
        'mcp_budget': member_mcp_budget(member) if member and mcp_token_socket() else None,
    }


def _models_page_notices(organization, selection):
    """docs/editions.md: the notices that an extension adds to Admin › Models (the providers part of the lookup below). An open
    tree has none. A tree with extensions whose part is missing or malformed refuses (``EditionRefused``); it never shows the
    page without them."""
    from workspaces.edition import EditionRefused, open_tree
    from workspaces.extensions import provided
    notices = provided('model_notices')
    if notices is None and open_tree():
        return []
    if not callable(notices):
        raise EditionRefused('A part of this edition is malformed.')
    return notices(organization, selection=selection)


def home_context(request):
    """The bootstrap's data for the selected member; consumes one-time notices."""
    member = selected(request)
    from .invitations import provider_invitations
    from .capabilities import capabilities
    permissions = capabilities(member)
    workspace = Workspace.objects.filter(subject=member).first() if member else None
    hostname_policy = current_hostname_policy(member.organization) if member else None
    can_register_keys = bool(member and (C.MODELS in permissions)) and settings.MODEL_PROVIDER_KEYS_ENABLED
    can_administer_network = bool(member and (C.NETWORK in permissions))
    # ADR 0076: the Company drawer's tabs, each rendered only for a role that
    # may act on it. The security administrator's tabs (Models, Connectors,
    # People) need no custody socket; the keys form inside Models does.
    can_select_model = bool(member and (C.MODELS in permissions))
    settings_notice = request.session.pop('settings_notice', None)
    room_notice = request.session.pop('room_notice', None)
    network_notice = request.session.pop('network_notice', None)
    settings_tab = request.session.pop('settings_tab', None)
    # A connector action's notice is shown on its card, not above the tabs.
    connector_result = request.session.pop('connector_result', None)
    if isinstance(connector_result, dict) and settings_notice:
        connector_result = {**connector_result, 'text': settings_notice}
        settings_notice = None
    else:
        connector_result = None
    assistant_available = _assistant_available(member)
    # docs/editions.md: the open tabs. An extension adds the tabs of its own pages, each at its place, as entries of
    # the bootstrap part ``company_tabs`` (tenancy.bootstrap_view.extended); the open edition has no other tab.
    from .bootstrap_view import extended
    # The part may also widen the open Overview and Network conditions, which its context gives as ``overview`` and
    # ``network``.
    overview = can_administer_network or can_register_keys or can_select_model
    company_tabs = [name for name, allowed in extended('company_tabs', {
        'overview': overview,
        'models': can_select_model,
        # ADR 0305: dictation and the browser voices that read replies aloud.
        'voice': can_select_model,
        'connectors': bool(member and (C.CATALOG in permissions)), 'skills': bool(member and (C.CATALOG in permissions)),
        'network': can_administer_network, 'people': bool(member and (C.PEOPLE in permissions)),
        'groups': bool(member and (C.GROUPS in permissions)),
        # ADR 0178: presence and retention of the activity view, set by security administrators.
        'activity': bool(member and (C.SECURITY in permissions)),
        # 2026-09-28: the Security page's settings are also an Admin tab.
        'security': bool(member) and member.has_role(Membership.Role.SECURITY_ADMIN),
    }, {'selected': member, 'company_capabilities': permissions, 'admin_assistant': assistant_available,
        'overview': overview, 'network': can_administer_network}).items() if allowed]
    # The drawer opens on the tab the last action concerned; otherwise Overview.
    if settings_tab not in company_tabs:
        settings_tab = 'network' if network_notice and 'network' in company_tabs else 'overview'
    model_selection = current_model_selection(member.organization) if company_tabs else None
    context = {
        'memberships': memberships(request), 'selected': member,
        'company_capabilities': permissions, 'workspace': workspace,
        # ADR 0155: the administrative assistant, shown as a special bot in the rail.
        'admin_assistant': assistant_available,
        # ADR 0209 phase 2: the assistants as bots on the member's computer, behind ASSISTANT_BOTS_ENABLED.
        'assistant_bots': _assistant_bots(member),
        # The company's logo, if it has one.
        'company_logo': current_logo(member.organization if member else None),
        'desktop_configured': bool(settings.DESKTOP_AUTHORITY_SOCKET),
        'desktop_renewable': settings.DESKTOP_RENEWAL_ENABLED,
        'alerts_enabled': bool(member and settings.ALERT_NOTIFIER_SOCKET),
        'desktop_locked_down': bool(member and control_denies(
            member.organization, WorkspaceOperation.BROWSER_WINDOW, desktop=True)),
        **_connections_context(member),
        'mcp_write_approvals': mcp_write_approvals_configured(),
        'mcp_protocol': ' or '.join(PROTOCOL_REVISIONS),
        'connector_notice': request.session.pop('connector_notice', None),
        # An extension may offer an invitation that a sign-in provider accepts (tenancy.company_view).
        'provider_invitations': provider_invitations(),
        'connector_call_sources': sorted(settings.CONNECTOR_CALL_LOG_SOCKETS),
        'can_administer_network': can_administer_network,
        'can_register_keys': can_register_keys,
        'can_open_settings': bool(company_tabs),
        'company_tabs': company_tabs, 'company_tab_items': labelled(company_tabs),
        'company_tab': settings_tab,
        'models_task': request.session.pop('models_task', 'choose'),
        'model_endpoint_draft': request.session.pop('model_endpoint_draft', None),
        'model_key': current_key(member.organization) if member else None,
        'openai_model_key': current_key(member.organization, 'openai') if member else None,
        'openai_api_model_key': current_key(member.organization, 'openai-api') if member else None,
        'settings_notice': settings_notice,
        'room_notice': room_notice,
        'connector_result': connector_result,
        # docs/editions.md: the entries that an extension adds to the page context of the connector pages.
        **extended('connector_context', {}, {}, request),
        'can_select_model': can_select_model,
        'model_selection': model_selection,
        'model_selection_available': selection_available(model_selection),
        # ADR 0076: the tenant's registered endpoints, each with its last test;
        # the Test button posts to the registry.
        'model_endpoints': _model_endpoint_rows(member) if can_select_model else [],
        # docs/editions.md: the notices that an extension adds to Admin › Models; an open tree has none.
        'models_page_notices': (_models_page_notices(member.organization, model_selection)
                                if can_select_model else []),
        'model_kinds': ([{'value': value, 'label': label, 'description': KIND_DESCRIPTIONS.get(value, '')}
                         for value, label in ModelEndpoint.Kind.choices] if can_select_model else []),
        'model_endpoint_bounds': {'context': CONTEXT_TOKENS, 'output': OUTPUT_TOKENS, 'known_output': KNOWN_OUTPUT_LIMITS,
                                  # ADR 0289: the platform bounds of a model's round limit and run time.
                                  'rounds': (MIN_ROUND_LIMIT, MAX_ROUNDS), 'run_seconds': (DEFAULT_RUN_SECONDS, MAX_RUN_SECONDS)},
        'model_tests_offered': bool(settings.MODEL_SELECTION_REGISTRY_SOCKET),
        **_served_mode_context(),
        **_connector_catalog_context(member, company_tabs, bool(member and (C.CATALOG in permissions))),
        'policy_teams': (_active_group_names(member) if company_tabs else []),
        'policy_team_rows': _policy_team_rows(member) if can_administer_network else [],
        'people': _people(member) if member and (C.PEOPLE in permissions) else [],
        'membership_roles': offered_roles(Membership.Role.choices),
        'computer_size': _computer_size_context(member),
        'hostname_policy': hostname_policy,
        'network_notice': network_notice,
        'role': member.get_role_display() if member else '',
        # The name the page shows: a full name, else the sign-in email (a
        # provider-bound login's username is an opaque identifier), else the username.
        'display_name': display_name(request.user),
        'user_timezone': request.user.timezone,
    }
    context['computers_snapshot'] = {
        'desktop': {
            'configured': context['desktop_configured'], 'renewable': context['desktop_renewable'],
            'locked_down': context['desktop_locked_down'], 'provisioned': workspace is not None,
            'state': workspace.get_observed_state_display() if workspace is not None else 'Not provisioned',
            'resources': settings.DESKTOP_RESOURCES,
        },
        'recovery': ({'url': reverse('workspace-recover'), 'memberId': str(member.pk)}
                     if workspace is not None and context['desktop_configured'] else None),
    }
    from .connections_view import connections_snapshot
    context['connections_snapshot'] = connections_snapshot(context)
    from .rooms import rooms_snapshot
    context['rooms_snapshot'] = rooms_snapshot(member)
    from .connector_catalog_view import connector_catalog_snapshot
    context['connector_catalog_snapshot'] = connector_catalog_snapshot(context)
    # A result for a card the page does not show (a new connector the form
    # refused) stays above the tabs, where it is the only place to see it.
    snapshot, result = context['connector_catalog_snapshot'], context.get('connector_result')
    if result and (snapshot is None or result['label'] not in {row['label'] for row in snapshot['rows']}):
        context['settings_notice'], context['connector_result'] = result['text'], None
        if snapshot is not None:
            snapshot['result'] = None
    from .company_plugins_view import company_plugins_snapshot
    context['company_plugins_snapshot'] = company_plugins_snapshot(context, member)
    from .network_view import network_snapshot
    context['network_snapshot'] = network_snapshot(context)
    from .company_view import company_snapshot
    context['company_snapshot'] = company_snapshot(context, request.user)
    from .models_view import models_snapshot, current_model_label, model_setup_snapshot
    context['models_snapshot'] = models_snapshot(context, member)
    context['model_setup_snapshot'] = model_setup_snapshot(context)
    context['models_current_label'] = current_model_label(context) if context['models_snapshot'] else ''
    from .models_view import current_review_label
    context['models_review_label'] = current_review_label(member.organization) if context['models_snapshot'] else ''
    if 'groups' in company_tabs:
        from .group_views import group_snapshot
        try:
            context['groups_snapshot'] = group_snapshot(member)
        except ValidationError as exc:
            context['groups_snapshot'] = None
            context['settings_notice'] = ' '.join(exc.messages)
    else:
        context['groups_snapshot'] = None
    from .activity_settings import snapshot as activity_snapshot
    context['activity_snapshot'] = activity_snapshot(member) if 'activity' in company_tabs else None
    # ADR 0305: the Voice tab of Admin.
    from .voice_settings import snapshot as voice_snapshot
    context['voice_snapshot'] = voice_snapshot(member) if 'voice' in company_tabs else None
    # The Security tab reads and writes through the Security page's own API.
    context['security_snapshot'] = ({'api': reverse('security-api')}
                                    if 'security' in company_tabs else None)
    return context


def _parse_network_post(member, post):
    """The company editor's posted fields as `create_hostname_policy` keyword arguments.

    Address fields are posted all together or not at all; when absent, the
    saved address rules are carried forward unchanged. Raises ValidationError.
    """
    current = current_hostname_policy(member.organization)
    address_field_names = (
        "company_address_grants", "company_address_restrictions",
        "company_address_locks", "team_address_grants")
    address_field_count = sum(name in post for name in address_field_names)
    if address_field_count not in (0, len(address_field_names)):
        raise ValidationError("Address policy input is incomplete.")
    address_fields_posted = address_field_count == len(address_field_names)
    if address_fields_posted:
        address_grants = parse_ipv4_tcp_rules(
            post["company_address_grants"], "Company address grants")
        address_restrictions = parse_ipv4_tcp_rules(
            post["company_address_restrictions"], "Company address restrictions")
        address_locks = parse_ipv4_tcp_rules(
            post["company_address_locks"], "Company address locks")
        team_address_grants = parse_team_ipv4_tcp_grants(
            member.organization, post["team_address_grants"])
    else:
        address_grants = current.company_address_grants if current else []
        address_restrictions = current.company_address_restrictions if current else []
        address_locks = current.company_address_locks if current else []
        team_address_grants = current.team_address_grants if current else {}
    return dict(
        mode=post.get("mode", ""),
        company_defaults=parse_hostname_lines(post.get("company_defaults", "")),
        company_restrictions=parse_hostname_lines(post.get("company_restrictions", "")),
        company_locks=parse_hostname_lines(post.get("company_locks", "")),
        team_grants=parse_team_grants(post.get("team_grants", "{}")),
        company_address_grants=(merge_ipv4_tcp_rules(
            current.company_address_grants if current else [], address_grants,
            "Company address grants") if address_fields_posted else address_grants),
        company_address_restrictions=(merge_ipv4_tcp_rules(
            current.company_address_restrictions if current else [], address_restrictions,
            "Company address restrictions") if address_fields_posted else address_restrictions),
        company_address_locks=(merge_ipv4_tcp_rules(
            current.company_address_locks if current else [], address_locks,
            "Company address locks") if address_fields_posted else address_locks),
        team_address_grants=(merge_team_ipv4_tcp_grants(
            member.organization, current.team_address_grants if current else {},
            team_address_grants) if address_fields_posted else team_address_grants),
    )


def _network_preview(member, post):
    """The ADR 0120 delta for a posted company or group network form.

    A post carrying `hostnames` is the group editor's form; any other post is
    the company editor's. Returns `(delta, membership)`.
    """
    from .group_views import network_candidate
    from .network_delta import candidate_document, policy_delta
    if 'hostnames' in post:
        candidate, membership = network_candidate(member, post)
        if candidate is None:
            from workspaces.hostname_policy import delta as compiled_delta
            return compiled_delta({}, {}, at=0), None
        return policy_delta(member.organization, candidate, membership=membership), membership
    candidate = candidate_document(member.organization, **_parse_network_post(member, post))
    return policy_delta(member.organization, candidate), None


@never_cache
@require_POST
@login_required
def network_policy_delta(request):
    """The delta a save of the posted form would produce, with its confirmation token.

    The editors post the form here before the save; the save path recomputes
    the delta and requires the token back. An application guard (ADR 0120).
    """
    member = selected(request)
    if member is None or not member.has_capability(C.NETWORK):
        raise Http404
    from .network_delta import confirm_token
    try:
        result, _ = _network_preview(member, request.POST)
    except ValidationError as exc:
        return JsonResponse({'error': '; '.join(exc.messages)}, status=400)
    return JsonResponse({'delta': result, 'confirm': confirm_token(result)})


@never_cache
@require_POST
@login_required
def hostname_policy_update(request):
    member = selected(request)
    if member is None or not member.has_capability(C.NETWORK):
        raise Http404
    from .models import Organization
    from .network_delta import CONFIRM_NOTICE, candidate_document, confirmed, plain_summary, policy_delta, refusal_message
    try:
        with transaction.atomic():
            # The tenant lock `create_hostname_policy` takes, taken first so the
            # delta is compared with the policy the save will replace.
            organization = Organization.objects.select_for_update().get(pk=member.organization_id)
            fields = _parse_network_post(member, request.POST)
            result = policy_delta(organization, candidate_document(organization, **fields))
            if result['refused']:
                raise ValidationError(refusal_message(result))
            if not confirmed(request.POST.get('confirm', ''), result):
                raise ValidationError(CONFIRM_NOTICE)
            document = create_hostname_policy(member, **fields, delta_counts=result['counts'])
        request.session["network_notice"] = (
            f"Network rules saved: {plain_summary(document.delta_counts)}. Computers follow them within a few minutes.")
    except ValidationError as exc:
        request.session["network_notice"] = "; ".join(exc.messages)
    return redirect("home")


def _network_observation_action(request, action):
    """ADR 0120 observe mode: start, enforce, or withdraw the tenant's one
    observed candidate; the enforced policy is untouched until enforce."""
    from .network_observation import (
        candidate_from_post, current_observation, enforce_observation,
        start_observation, withdraw_observation,
    )
    member = selected(request)
    if member is None or not member.has_capability(C.NETWORK):
        raise Http404
    try:
        if action == 'start':
            current = current_hostname_policy(member.organization)
            row = start_observation(member, **candidate_from_post(member.organization, request.POST, current))
            request.session["network_notice"] = (
                f"Trial rules are running beside your current rules until "
                f"{timezone.localdate(row.expires_at).isoformat()}. Nothing is blocked by the trial; "
                "apply or cancel it below.")
        else:
            row = current_observation(member.organization)
            if row is None:
                raise ValidationError("No trial is running.")
            if action == 'enforce':
                row = enforce_observation(member, row)
                request.session["network_notice"] = (
                    "The trial rules are now your network rules. Computers follow them within a few minutes.")
            else:
                withdraw_observation(member, row)
                request.session["network_notice"] = "The trial was canceled. Your current rules are unchanged."
    except ValidationError as exc:
        request.session["network_notice"] = "; ".join(exc.messages)
    return redirect("home")


@never_cache
@require_POST
@login_required
def network_observation_start(request):
    return _network_observation_action(request, 'start')


@never_cache
@require_POST
@login_required
def network_observation_enforce(request):
    return _network_observation_action(request, 'enforce')


@never_cache
@require_POST
@login_required
def network_observation_withdraw(request):
    return _network_observation_action(request, 'withdraw')


@never_cache
@require_GET
@login_required
def network_observation_report(request):
    """ADR 0120 observe mode: the node's bounded report of admitted flows the
    observed candidate would deny. `rows` is empty with `unavailable` when
    the deployment names no observation service or it did not answer."""
    from .network_observation import current_observation, fetch_report
    member = selected(request)
    if member is None or not member.has_capability(C.NETWORK):
        raise Http404
    row = current_observation(member.organization)
    if row is None:
        return JsonResponse({'error': 'No candidate is being observed.'}, status=404)
    report = fetch_report(row)
    return JsonResponse({'candidate_digest': row.candidate_digest, 'observed_revision': row.base_revision + 1,
                         'since': timezone.localtime(row.started_at).isoformat(), **report})


@never_cache
@require_POST
@login_required
def model_key_register(request):
    """ADR 0070: a security administrator pastes the tenant's Anthropic key once.
    It goes to model-provider custody; the page keeps the handle and never sees
    the bytes again."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS) or not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise Http404
    secret = request.POST.get('api_key', '')
    saved = None
    try:
        try:
            # ADR 0199: `model_key` rotates that named key; `name` adds a new one.
            # Blank labels keep the rotated key's labels, or use the new name.
            from .model_provider_keys import current_version, named_key_checked
            rotated = request.POST.get('model_key') or None
            named = named_key_checked(member, rotated) if rotated else None
            previous = current_version(named) if named else None
            fallback = named.name if named else request.POST.get('name', '')
            record = register_key(member, secret,
                                  provider_workspace=request.POST.get('provider_workspace', '').strip()
                                  or (previous.provider_workspace if previous else fallback),
                                  key_id=request.POST.get('key_id', '').strip()
                                  or (previous.key_id if previous else fallback),
                                  provider=request.POST.get('provider', 'anthropic'), named_key=rotated,
                                  name=request.POST.get('name') if 'name' in request.POST else None)
        except ValidationError as exc:
            notice = '; '.join(exc.messages)
        except (ProviderDenied, OSError):
            # Also reached when the new key was stored but the old one could not be retired.
            notice = ("We couldn't finish saving the key. Check the key "
                                                  "shown below; if it is not the new one, try again in a minute. "
                                                  "If it keeps failing, ask whoever runs Dezk for your company.")
        else:
            from .model_endpoints import stale_key_endpoints
            stale = stale_key_endpoints(member.organization, record.named_key)
            saved = str(record.named_key.pk)
            notice = (
                f'{record.get_provider_display()} key {record.key_id} saved as {record.named_key.name}, '
                f'version {record.key_version}.'
                + (f' {len(stale)} model{"s" if len(stale) != 1 else ""} still use the previous version. '
                   'Choose Save models with the new version to move them.' if stale else ''))
    finally:
        del secret
    request.session['models_task'] = 'keys'
    request.session['settings_tab'] = 'models'
    if 'application/json' in request.headers.get('Accept', ''):
        # The page's in-place form reads this request's own result: the key that it saved, or its refusal. The
        # session would give it to whichever tab or background read fetched the bootstrap first.
        return JsonResponse({'notice': notice, 'saved_key': saved})
    request.session['settings_notice'] = notice
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_key_disable(request):
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS) or not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise Http404
    try:
        record = disable_key(member, provider=request.POST.get('provider', 'anthropic'),
                             named_key=request.POST.get('model_key') or None)
        request.session['settings_notice'] = (f'{record.named_key.name} key {record.key_id} retired. Models using it are unavailable '
                                              'until you rotate it or choose another key for them.')
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    except (ProviderDenied, OSError):
        request.session['settings_notice'] = "We couldn't confirm the key was removed. It is switched off for now; choose Retire again to finish."
    request.session['models_task'] = 'keys'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_selection_update(request):
    """ADR 0074: a security administrator selects one of the company's
    registered models (ADR 0200: no built-in choice remains). The choice is a
    new immutable revision; the runtime reads it before the next turn."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    try:
        record = select_model(member, transport=request.POST.get('transport', ''),
                              local_model=request.POST.get('local_model', ''),
                              endpoint=request.POST.get('endpoint') or None)
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        notice = f'Company default set to {record.endpoint.name}. It applies from the next turn for agents that follow this default.'
        if selection_available(record) is False:
            notice += " This model isn't available for your company. Agents that follow this default cannot answer until you choose an available model."
        request.session['settings_notice'] = notice
    request.session['models_task'] = 'choose'
    request.session['settings_tab'] = 'models'
    return redirect('home')


def _connector_catalog_context(member, company_tabs, can_select_model):
    """The catalog's rows and form choices: the page's, and a connector
    action's JSON answer, which the page applies without reloading."""
    return {
        'connector_endpoints': _connector_rows(member) if company_tabs else [],
        # ADR 0077: the catalog form's choices; the tenant's active teams are
        # the Network tab's, and a connector's audience names them.
        'connector_kinds': kind_choices() if can_select_model else [],
        'connector_credential_modes': credential_mode_choices() if can_select_model else [],
        'connector_teams': ([{'id': str(team.pk), 'name': team.name} for team in Team.objects.filter(
            organization_id=member.organization_id, active=True).order_by('name')] if can_select_model else []),
        'trust_stores': trust_store_choices() if can_select_model else [],
        'private_origin_offered': settings.CONNECTOR_PRIVATE_ALLOWED,
    }


def network_panel_snapshot(member):
    """The Network panel's snapshot for `member`, as the home page embeds it."""
    from .network_view import network_snapshot
    return network_snapshot({
        'company_tabs': ['network'], 'selected': member,
        'hostname_policy': current_hostname_policy(member.organization),
        **_served_mode_context(),
        'policy_team_rows': _policy_team_rows(member)})


@never_cache
@require_GET
@login_required
def settings_panel_data(request, panel):
    """One deferred settings panel's snapshot, as the home page would have
    embedded it. The role checks are the home page's own: a member whose role
    has no such tab, or no selected membership, is answered not found."""
    member = selected(request)
    if member is not None and panel not in (*DEFERRED_PANELS, 'connections'):
        # docs/editions.md: an extension may answer a panel of its own (the part 'panel_data' of
        # tenancy.bootstrap_view.extended); the open edition has none, so it answers not found.
        from .bootstrap_view import extended
        answer = extended('panel_data', {}, {'selected': member, 'panel': panel})
        if not answer:
            raise Http404
        return JsonResponse(answer)
    if member is not None and panel == 'connections':
        from .connections_view import connections_snapshot
        return JsonResponse(connections_snapshot(_connections_context(member)))
    if member is None or panel not in DEFERRED_PANELS:
        raise Http404
    if panel == 'network':
        # docs/editions.md: an extension may let another member read the panel of its own network feature (the part
        # ``network_panel``); an application guard, and the panel answers only what that member may see.
        from .bootstrap_view import extended
        if not extended('network_panel', {'allowed': member.has_capability(C.NETWORK)}, {'selected': member})['allowed']:
            raise Http404
        snapshot = network_panel_snapshot(member)
    else:
        if not member.has_capability(C.CATALOG):
            raise Http404
        from .connector_catalog_view import connector_catalog_snapshot
        snapshot = connector_catalog_snapshot({
            'company_tabs': ['connectors'], 'selected': member, 'connector_result': None,
            **_connector_catalog_context(member, ['connectors'], True)})
    return JsonResponse(snapshot)


def _connector_answer(request, member):
    """A connector action's answer. The page sends its actions with
    `Accept: application/json` and applies the result and the fresh catalog in
    place: a reload reset the scroll and lost the card that acted
    (2026-09-23). A plain form post still reloads the page onto its card."""
    if 'application/json' not in request.headers.get('Accept', ''):
        return redirect('home')
    from .bootstrap_view import extended
    from .connector_catalog_view import connector_catalog_snapshot
    text = request.session.pop('settings_notice', None)
    result = request.session.pop('connector_result', None)
    request.session.pop('settings_tab', None)
    result = {**result, 'text': text} if isinstance(result, dict) and text else (
        {'label': '', 'ok': False, 'action': '', 'text': text} if text else None)
    can_select_model = member.has_capability(C.CATALOG)
    context = {'company_tabs': ['connectors'] if can_select_model else [], 'selected': member,
               **extended('connector_context', {}, {}, request),
               **_connector_catalog_context(member, ['connectors'] if can_select_model else [], can_select_model)}
    snapshot = connector_catalog_snapshot(context)
    if snapshot is not None:
        snapshot['result'] = result
    return JsonResponse({'result': result, 'catalog': snapshot})


@never_cache
@require_POST
@login_required
def connector_endpoint_update(request):
    """ADR 0075 and ADR 0077: a security administrator registers, edits or
    disables a catalog connector by label. The registration is a new
    immutable revision; the connector service reads it before the next call
    and the audience applies at the next turn's grant."""
    member = selected(request)
    if member is None or not member.has_capability(C.CATALOG):
        raise Http404
    label = request.POST.get('label', '') or request.POST.get('provider', '')
    # The page registers MCP servers only (product decision 2026-09-18).
    kind = request.POST.get('kind', '') or 'mcp'
    audience = 'everyone' if request.POST.get('audience', 'everyone') == 'everyone' else request.POST.getlist('teams')
    # An MCP revision saved from the origin form keeps its enabled operations;
    # they are enabled from the row's discovered tools (`connector_operations`).
    operations = (request.POST.getlist('operations') if 'operations_listed' in request.POST and kind != 'mcp'
                  else None)
    try:
        record = register_connector(
            member, label=label, kind=kind, origin=request.POST.get('origin', ''),
            path=request.POST.get('path', ''), credential_mode=request.POST.get('credential_mode') or None,
            addresses=request.POST.get('addresses', ''), ca=request.POST.get('ca') or 'system',
            allow_private=request.POST.get('allow_private') == 'on', operations=operations, audience=audience,
            enabled=request.POST.get('enabled') == 'on', route=request.POST.get('route'))
    except ValidationError as exc:
        _connector_result(request, label, '; '.join(exc.messages), ok=False)
    else:
        state = 'enabled' if record.enabled else 'disabled'
        next_step = ('' if record.kind != 'mcp' else
                     (' Next: discover its tools from the row and enable the operations agents may call.'
                      if not record.tools else ''))
        if record.route != Connector.Route.DIRECT_HOST:
            # Only a route with a transport saves, and its transport gives the next step of its notice.
            from workspaces.connector_manifest import route_transport
            next_step = route_transport(record.route).saved_step(next_step)
        _connector_result(request, label, (
            f'Saved {_connector_name(record)}: {record.origin}, {state}, '
            f'for {_audience_text(record)}. Agents use it from their next reply.' + next_step), ok=True)
    request.session['settings_tab'] = 'connectors'
    return _connector_answer(request, member)


def _connector_result(request, label, text, *, ok, action=''):
    """The notice of a connector action, and the card it concerns: the page
    reopens on that card and shows the result there, because a result at the
    top of the drawer was never seen from a card further down (2026-09-23)."""
    request.session['settings_notice'] = text
    if isinstance(label, str) and 0 < len(label) <= 32:
        request.session['connector_result'] = {'label': label, 'ok': ok is True, 'action': action}


def _connector_name(record):
    return f'{record.label} ({KINDS_KNOWN.get(record.kind, {}).get("label", record.kind)})'


@never_cache
@require_POST
@login_required
def connector_discover(request, label):
    """ADR 0077 step two, registration step (b): discover the MCP server's
    tools onto a new revision; an optional token is used for this discovery
    only and kept nowhere."""
    member = selected(request)
    if member is None or not member.has_capability(C.CATALOG):
        raise Http404
    record = current_connector(member.organization, label) if isinstance(label, str) and len(label) <= 32 else None
    if record is None or record.kind != 'mcp':
        raise Http404
    token = request.POST.get('token', '')
    token = token.strip() if isinstance(token, str) else ''
    if token and (not 8 <= len(token) <= 4096 or any(ord(c) < 33 or ord(c) > 126 for c in token)):
        _connector_result(request, label, 'That is not a bearer token (paste the token value only). Nothing was discovered.',
                          ok=False)
        request.session['settings_tab'] = 'connectors'
        return _connector_answer(request, member)
    token = token or None
    try:
        try:
            record, summary = discover_connector(member, record, token)
        finally:
            del token
    except ValidationError as exc:
        _connector_result(request, label, '; '.join(exc.messages), ok=False)
    else:
        server = ' '.join(v for v in (summary['server'].get('name', ''), summary['server'].get('version', '')) if v)
        text = (f'{_connector_name(record)}: found {summary["tools"]} tool'
                f'{"s" if summary["tools"] != 1 else ""}' + (f' from {server}' if server else '') + '.')
        if summary['suspended']:
            text += (' Paused because they changed on the server: ' + ', '.join(summary['suspended'])
                     + '; review them and turn them back on.')
        if summary.get('enabled_by_default'):
            # Every new tool is turned on, Read or Write by its default.
            count = len(summary['enabled_by_default'])
            writes = sum(1 for op in summary['enabled_by_default'] if record.effects.get(op) == 'write')
            text += (f' Turned on {count} new tool{"s" if count != 1 else ""}'
                     + (f'; {writes} marked Write ask the member each time' if writes else '')
                     + '. Turn off any tool agents must not use.')
        text += ' Enable the operations agents may call below.' if not record.operations else ''
        _connector_result(request, label, text, ok=True)
    request.session['settings_tab'] = 'connectors'
    return _connector_answer(request, member)


@never_cache
@require_POST
@login_required
def connector_remove(request, label):
    """Remove a registered MCP server and revoke its members' stored tokens."""
    member = selected(request)
    if member is None or not member.has_capability(C.CATALOG):
        raise Http404
    record = current_connector(member.organization, label) if isinstance(label, str) and len(label) <= 32 else None
    if record is None or record.kind != 'mcp' or record.removed:
        raise Http404

    def retire(grant):
        if not mcp_token_socket():
            return
        try:
            custody({'action': 'retire', 'handle': str(grant.handle),
                     'binding': grant_binding(grant.subject, grant.provider, grant.grant_version)})
        except (ProviderDenied, OSError):
            raise ValidationError("A member's saved token couldn't be removed, so the connector was not removed. "
                                  'Try again in a minute.') from None

    try:
        record, revoked = remove_connector(member, record, retire)
    except ValidationError as exc:
        _connector_result(request, label, '; '.join(exc.messages), ok=False)
    else:
        _connector_result(request, label, (
            f'{_connector_name(record)} removed: no agent can use its tools, '
            f'and {revoked} saved member token{"s were" if revoked != 1 else " was"} deleted.'), ok=True)
    request.session['settings_tab'] = 'connectors'
    return _connector_answer(request, member)


@never_cache
@require_POST
@login_required
def connector_operations(request, label):
    """ADR 0077 step two: enable exactly the checked discovered operations,
    each with its effect class, on a new revision."""
    member = selected(request)
    if member is None or not member.has_capability(C.CATALOG):
        raise Http404
    record = current_connector(member.organization, label) if isinstance(label, str) and len(label) <= 32 else None
    if record is None or record.kind != 'mcp':
        raise Http404
    # The list names the revision it was loaded from; a newer one is not undone.
    shown = request.POST.get('revision')
    shown = int(shown) if isinstance(shown, str) and shown.isdigit() and len(shown) <= 9 else (None if shown is None else 0)
    operations = request.POST.getlist('operations')
    # A tool posted without a choice takes its default: Read when the server marks
    # it read-only or its name reads like a read, else Write (ADR 0127).
    effects = {op: request.POST['effect:' + op] for op in operations if 'effect:' + op in request.POST}
    try:
        record = set_connector_operations(member, record, operations, effects, shown=shown,
                                          names=_posted_name_rules(request.POST, operations))
    except ValidationError as exc:
        _connector_result(request, label, '; '.join(exc.messages), ok=False)
    else:
        _connector_result(request, label, (
            f'Saved {_connector_name(record)}: '
            + (f'{len(record.operations)} tool{"s" if len(record.operations) != 1 else ""} turned on '
               f'({", ".join(record.operations)}).' if record.operations else 'no tool turned on.')
            + _write_tools_text(record)
            + ' Agents use the change from their next reply.'), ok=True)
    request.session['settings_tab'] = 'connectors'
    return _connector_answer(request, member)


def _posted_name_rules(post, operations):
    """The one name rule that the tool list posts for each Write tool, or None from an older page.
    `mcp_names.rules_checked` checks the shape and the tools when the list is saved."""
    if 'name_rules' not in post:
        return None
    rules = {}
    for op in operations:
        argument, read = post.get('name_argument:' + op, '').strip(), post.get('name_tool:' + op, '').strip()
        if not argument and not read:
            continue
        try:
            fixed = json.loads(post.get('name_fixed:' + op, '').strip() or '{}')
        except ValueError:
            raise ValidationError(f'{op}: the other arguments must be a JSON object.') from None
        if not isinstance(fixed, dict):
            raise ValidationError(f'{op}: the other arguments must be a JSON object.')
        field = post.get('name_field:' + op, '').strip()
        rules[op] = [{'argument': argument, 'tool': read,
                      'arguments': {**fixed, post.get('name_place:' + op, '').strip(): '{value}'},
                      'find': {'field': field.split('.')} if field else {'line': True}}]
    return rules


def _write_tools_text(record):
    writes = sum(1 for op in record.operations if record.effects.get(op) == 'write')
    if not writes:
        return ''
    return f' {writes} marked Write: the member approves each use.'


def _audience_text(record):
    if record.audience == Connector.EVERYONE:
        return 'everyone'
    return 'teams ' + ', '.join(team_names(record.organization_id, record.team_ids))


@never_cache
@require_POST
@login_required
def connector_enable(request, label):
    """ADR 0077: a revision that only flips the enabled flag of a current connector."""
    member = selected(request)
    if member is None or not member.has_capability(C.CATALOG):
        raise Http404
    record = current_connector(member.organization, label) if isinstance(label, str) and len(label) <= 32 else None
    if record is None:
        raise Http404
    try:
        record = set_connector_enabled(member, record, request.POST.get('enabled') == 'on')
    except ValidationError as exc:
        _connector_result(request, label, '; '.join(exc.messages), ok=False)
    else:
        _connector_result(request, label, (
            f'Saved {_connector_name(record)}: '
            + ('enabled.' if record.enabled else 'disabled; agents stop using its tools from their next reply.')), ok=True)
    request.session['settings_tab'] = 'connectors'
    return _connector_answer(request, member)


def _plugin_declaration(request):
    """The declared surface from the form: tools as a JSON list, hooks as checkboxes."""
    text = request.POST.get('tools', '').strip() or '[]'
    try:
        tools = json.loads(text)
    except ValueError:
        raise ValidationError('Tools must be a JSON list of {name, description, parameters, action_class}.') from None
    audience = 'everyone' if request.POST.get('audience', 'everyone') == 'everyone' else request.POST.getlist('teams')
    return tools, request.POST.getlist('hooks'), audience


def _plugin_answer(request, notice):
    request.session['settings_notice'] = notice
    request.session['settings_tab'] = 'skills'
    return redirect('home')


@never_cache
@require_POST
@login_required
def company_plugin_add(request):
    """ADR 0096: a security administrator uploads a plugin archive with its
    declared tools and hooks, for everyone or for named teams. The host scans
    it and reads its manifest before anything is saved."""
    from .company_plugins import register_company_plugin, unpack_archive
    from workspaces.skill_hub import SkillHub, SkillHubRefused, SkillHubUnavailable
    member = selected(request)
    if member is None or not member.has_capability(C.CATALOG):
        raise Http404
    hub = SkillHub(settings.SKILL_HUB) if settings.SKILL_HUB else None
    upload = request.FILES.get('archive')
    try:
        if upload is None:
            raise ValidationError('Choose a zip archive of the plugin.')
        from .company_plugins import MAX_ARCHIVE_BYTES
        if upload.size > MAX_ARCHIVE_BYTES:
            raise ValidationError(f'Upload a zip archive of at most {MAX_ARCHIVE_BYTES // (1024 * 1024)} MiB.')
        files = unpack_archive(upload.read())
        tools, hooks, audience = _plugin_declaration(request)
        record = register_company_plugin(
            member, files=files, tools=tools, hooks=hooks, audience=audience,
            enabled=request.POST.get('enabled', 'on') == 'on', acknowledged=request.POST.get('acknowledged') == 'on',
            scan=hub.scan_plugin if hub is not None else None)
    except SkillHubRefused as exc:
        return _plugin_answer(request, str(exc))
    except SkillHubUnavailable:
        return _plugin_answer(request, 'The plugin scanner did not answer; try again in a moment.')
    except (ValidationError, ProviderDenied) as exc:
        return _plugin_answer(request, '; '.join(exc.messages) if isinstance(exc, ValidationError) else str(exc))
    return _plugin_answer(request, (
        f'Plugin {record.name} saved for {_plugin_audience_text(record)} (safety scan: {record.scan_verdict}). '
        'Agents get it from their next reply.'))


@never_cache
@require_POST
@login_required
def company_plugin_update(request, name):
    """ADR 0096: a revision of a current plugin with a changed declaration,
    audience or enabled flag; its files and scan are kept."""
    from .company_plugins import current_company_plugin, update_company_plugin
    member = selected(request)
    if member is None or not member.has_capability(C.CATALOG):
        raise Http404
    record = current_company_plugin(member.organization, name) if isinstance(name, str) and len(name) <= 64 else None
    if record is None:
        raise Http404
    try:
        tools, hooks, audience = _plugin_declaration(request)
        record = update_company_plugin(member, record, tools=tools, hooks=hooks, audience=audience,
                                       enabled=request.POST.get('enabled') == 'on')
    except ValidationError as exc:
        return _plugin_answer(request, '; '.join(exc.messages))
    return _plugin_answer(request, f'Plugin {record.name} saved for '
                                   f'{_plugin_audience_text(record)}, ' + ('enabled.' if record.enabled else 'disabled.'))


@never_cache
@require_POST
@login_required
def company_plugin_enable(request, name):
    """ADR 0096: a revision that only flips the enabled flag of a current plugin."""
    from .company_plugins import current_company_plugin, set_company_plugin_enabled
    member = selected(request)
    if member is None or not member.has_capability(C.CATALOG):
        raise Http404
    record = current_company_plugin(member.organization, name) if isinstance(name, str) and len(name) <= 64 else None
    if record is None:
        raise Http404
    try:
        record = set_company_plugin_enabled(member, record, request.POST.get('enabled') == 'on')
    except ValidationError as exc:
        return _plugin_answer(request, '; '.join(exc.messages))
    return _plugin_answer(request, f'Plugin {record.name} saved: '
                                   + ('enabled.' if record.enabled else 'disabled; agents stop using it from their next reply.'))


def _skill_description(text):
    from workspaces.skill_frontmatter import description_of
    return description_of(text) or 'No description.'


def _plugin_audience_text(record):
    from .company_plugins import audience_names
    from .models import CompanyPlugin
    if record.audience == CompanyPlugin.EVERYONE:
        return 'everyone'
    return 'teams ' + ', '.join(audience_names(record))


@never_cache
@require_POST
@login_required
def model_key_rename(request):
    """ADR 0199: rename a named key; presentation only."""
    return _named_key_action(request, lambda member, key: f'Key renamed to {rename_key(member, key, request.POST.get("name", "")).name}.')


@never_cache
@require_POST
@login_required
def model_key_delete(request):
    """Delete a named key that no current model uses and that is not the default."""
    from .model_provider_keys import delete_key
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS) or not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise Http404
    try:
        named = delete_key(member, request.POST.get('model_key', ''))
        request.session['settings_notice'] = f'{named.name} key deleted. Its name is free to use again.'
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    except (ProviderDenied, OSError):
        request.session['settings_notice'] = "We couldn't confirm the key was retired, so it was not deleted. Try Delete again."
    request.session['models_task'] = 'keys'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_key_default(request):
    """ADR 0199: make a named key the default of its type."""
    def change(member, key):
        named = make_default(member, key)
        return (f'{named.name} is now the default {named.get_provider_display()} key. '
                'Models keep the key they already use.')
    return _named_key_action(request, change)


def _named_key_action(request, action):
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS) or not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise Http404
    try:
        request.session['settings_notice'] = action(member, request.POST.get('model_key', ''))
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    request.session['models_task'] = 'keys'
    request.session['settings_tab'] = 'models'
    return redirect('home')


def _endpoint_new_key(member, request):
    """ADR 0199: register the key typed in the model form; its type follows the
    form's server type and URL. Returns the new named key's id. If custody
    refuses, nothing is stored and the form shows why."""
    from workspaces.model_endpoint import endpoint_key_provider
    from .model_endpoints import _registered_base_url
    provider = endpoint_key_provider(request.POST.get('kind', ''),
                                     _registered_base_url(request.POST.get('kind', ''), request.POST.get('base_url', '')))
    if provider is None or not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise ValidationError('This server type does not use a key.')
    secret = request.POST.get('new_key', '')
    name = request.POST.get('new_key_name', '')
    try:
        record = register_key(member, secret, provider=provider, name=name,
                              provider_workspace=request.POST.get('new_key_workspace', '') or name,
                              key_id=request.POST.get('new_key_id', '') or name)
    except (ProviderDenied, OSError):
        raise ValidationError("We couldn't save the new key. Nothing was stored. Try again in a minute.") from None
    finally:
        del secret
    return str(record.named_key_id)


@never_cache
@require_POST
@login_required
def model_key_rebind(request):
    """ADR 0199: one new revision for each model on an earlier version of a named key."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS) or not settings.MODEL_PROVIDER_KEYS_ENABLED:
        raise Http404
    from .model_endpoints import rebind_to_current_version
    try:
        saved, refused = rebind_to_current_version(member, request.POST.get('model_key', ''))
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        parts = [f'Saved {len(saved)} model{"s" if len(saved) != 1 else ""} with the new key version'
                 + (f': {", ".join(record.name for record in saved)}.' if saved else '.')]
        parts += [f'{record.name} was not saved: {reason}' for record, reason in refused]
        request.session['settings_notice'] = ' '.join(parts)
    request.session['models_task'] = 'keys'
    request.session['settings_tab'] = 'models'
    return redirect('home')


def _sampling(post):
    """ADR 0289: the sampling fields of the form, None when it has none; a value that is not a number is kept
    as text, so that the save refuses it."""
    if not any(f'sampling_{name}' in post for name in SAMPLING_FIELDS):
        return None
    chosen = {}
    for name in SAMPLING_FIELDS:
        text = post.get(f'sampling_{name}', '').strip()
        if text:
            try:
                chosen[name] = int(text) if name == 'top_k' else float(text)
            except ValueError:
                chosen[name] = text
    return chosen


def _turn_limit(value):
    """ADR 0289: a round limit or run time field: None when the form has none, 0 when empty, -1 when not a number."""
    if value is None:
        return None
    value = value.strip()
    return 0 if value == '' else int(value) if value.isascii() and value.isdigit() and len(value) <= 4 else -1


@never_cache
@require_POST
@login_required
def model_endpoint_update(request):
    """ADR 0076: a security administrator registers a model endpoint (or a new
    revision of one, by label). The runtime serves it once selected."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    task = 'manage'
    try:
        # ADR 0199: `model_key` is a named key id, `new` for a key typed in this
        # form, or empty for none. Without the field, the legacy check box applies.
        choice = request.POST.get('model_key')
        use_key = request.POST.get('use_key') == 'on' if choice is None else choice != ''
        if choice == 'new':
            choice = _endpoint_new_key(member, request)
        values = dict(kind=request.POST.get('kind', ''), base_url=request.POST.get('base_url', ''),
                      model=request.POST.get('model', ''), context_tokens=request.POST.get('context_tokens', ''),
                      max_output_tokens=request.POST.get('max_output_tokens', ''),
                      use_key=use_key, enabled=request.POST.get('enabled') == 'on', model_key=choice or None,
                      effort=request.POST.get('effort'),
                      # ADR 0289: 'on' or 'off'; a form without the field keeps the saved setting.
                      prompt_cache=None if request.POST.get('prompt_cache') is None
                      else request.POST.get('prompt_cache') == 'on',
                      # ADR 0289: '' for Default; a form without the field keeps the saved choice.
                      family=request.POST.get('family'),
                      reads_images=None if request.POST.get('reads_images') is None
                      else request.POST.get('reads_images') == 'on',
                      # ADR 0289: empty for the family's; a form without the field keeps the saved value.
                      round_limit=_turn_limit(request.POST.get('round_limit')),
                      run_seconds=_turn_limit(request.POST.get('run_seconds')),
                      sampling=_sampling(request.POST),
                      # ADR 0289: 'on' or 'off'; a form without the field keeps the saved setting.
                      strict_tool_rules=None if request.POST.get('strict_tool_rules') is None
                      else request.POST.get('strict_tool_rules') == 'on',
                      # ADR 0289: 'described' or 'matches'; a form without the field keeps the saved choice.
                      skill_list=request.POST.get('skill_list'),
                      # ADR 0290: empty for the platform default; a form without the field keeps the saved value.
                      compact_at=_turn_limit(request.POST.get('compact_at')),
                      # ADR 0289 section 8: 'on' or 'off'; a form without the field keeps the saved setting.
                      cache_warmup=None if request.POST.get('cache_warmup') is None
                      else request.POST.get('cache_warmup') == 'on',
                      # 'on' or 'off'; a form without the field keeps the saved setting.
                      check_ending=None if request.POST.get('check_ending') is None
                      else request.POST.get('check_ending') == 'on',
                      # Empty for no limit; a form without the field keeps the saved value.
                      correction_limit=_turn_limit(request.POST.get('correction_limit')))
        endpoint = request.POST.get('endpoint', '')
        previous = None
        if endpoint:
            previous = ModelEndpoint.objects.filter(
                pk=endpoint, organization=member.organization).select_related('key').first()
            if previous is None:
                raise Http404
        # An enabled save is tested with the exact proposed connection and key before
        # it is saved; a failed or unfinished Test saves nothing. A disabled save and a
        # display-name change make no provider request.
        probed, result = False, None
        if needs_test(previous, **values):
            target, probed = proposed_target(member, previous=previous, kind=values['kind'],
                                             base_url=values['base_url'], model=values['model'],
                                             use_key=values['use_key'], model_key=values['model_key'])
            result = validated_probe(member, target, replacing=previous is not None)
        if previous is not None:
            record = revise_model_endpoint(member, previous,
                display_name=request.POST.get('label', previous.name), probed=probed, **values)
        else:
            record = register_model_endpoint(
                member, label=request.POST.get('label', ''), probed=probed,
                probed_thinking=result.get('thinking') if isinstance(result, dict) else None, **values)
        if result is not None and record != previous:
            record_test(member, record, result)
    except ValidationError as exc:
        task = 'add'
        request.session['settings_notice'] = '; '.join(exc.messages)
        # Only non-secret endpoint fields survive the redirect.
        request.session['model_endpoint_draft'] = {
            'organization': str(member.organization_id),
            'values': {name: request.POST.get(name, '')[:limit] for name, limit in (
                ('endpoint', 36), ('label', 64), ('kind', 16), ('base_url', 253),
                ('model', 512), ('context_tokens', 16), ('max_output_tokens', 16),
                ('use_key', 3), ('enabled', 3), ('auto_tune', 3), ('model_key', 36), ('new_key_name', 64), ('effort', 8),
                ('prompt_cache', 3), ('family', 32), ('reads_images', 3), ('round_limit', 4),
                ('run_seconds', 4), *((f'sampling_{name}', 8) for name in SAMPLING_FIELDS),
                ('strict_tool_rules', 3), ('skill_list', 16), ('compact_at', 3), ('cache_warmup', 3),
                ('check_ending', 3), ('correction_limit', 3))},
            'error': '; '.join(exc.messages)}
        if '@' in request.session['model_endpoint_draft']['values']['base_url']:
            request.session['model_endpoint_draft']['values']['base_url'] = ''
    else:
        state = 'enabled' if record.enabled else 'disabled'
        from .model_endpoints import recorded_digest
        # The save's Test records an Ollama model's digest when the server reports one.
        note = (' Choose Test once before you select it.'
                if record.kind == ModelEndpoint.Kind.OLLAMA and not recorded_digest(record) else '')
        if endpoint and record.pk == previous.pk:
            note = ' Only the display name changed. The model connection and API key are unchanged.'
        elif endpoint:
            from .model_endpoints import selectable
            note += (' Agents that used it now use these settings.' if selectable(record)[0]
                     else ' Agents keep the previous settings until these can be chosen.')
        request.session['settings_notice'] = (
            f'Saved model {record.name}: {record.get_kind_display()}, '
            f'{record.model} at {record.base_url}, {state}.{note}')
        if (previous is None and record.enabled and request.POST.get('auto_tune') == 'on'
                and settings.MODEL_SELECTION_REGISTRY_SOCKET):
            from .model_endpoint_tuning import _tuning_unsupported, tune_and_apply_model_endpoint
            if not _tuning_unsupported(record):
                try:
                    tune_test, revised, applied, apply_error = tune_and_apply_model_endpoint(member, record=record)
                except ValidationError as exc:
                    request.session['settings_notice'] += f' Automatic tuning did not run: {"; ".join(exc.messages)}'
                else:
                    if tune_test.outcome != 'reachable':
                        request.session['settings_notice'] += ' Automatic tuning did not run because connectivity did not pass.'
                    else:
                        summary = (tune_test.generation.get('tuning') or {}).get('message') or ''
                        if applied:
                            noun = 'setting' if len(applied) == 1 else 'settings'
                            request.session['settings_notice'] += (
                                f' {summary} Applied {len(applied)} recommended {noun} (revision {revised.revision}).'
                            )
                        elif apply_error:
                            request.session['settings_notice'] += (
                                f' {summary} Could not apply recommendations automatically: {apply_error}'
                            )
                        elif summary:
                            request.session['settings_notice'] += f' {summary}'
    request.session['models_task'] = task
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_endpoint_enable(request, endpoint):
    """A revision that only flips the enabled flag of a current endpoint."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    record = ModelEndpoint.objects.filter(pk=endpoint, organization=member.organization).select_related('key').first()
    if record is None:
        raise Http404
    try:
        enabled, probed = request.POST.get('enabled') == 'on', False
        if enabled:
            # Enabling is tested with the key the new revision binds.
            target, probed = proposed_target(
                member, previous=record, kind=record.kind, base_url=record.base_url, model=record.model,
                use_key=record.key is not None, model_key=record.key.named_key_id if record.key is not None else None)
            result = validated_probe(member, target, replacing=True)
        record = set_enabled(member, record, enabled, probed=probed)
        if enabled:
            record_test(member, record, result)
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        request.session['settings_notice'] = (
            f'Saved model {record.name}: '
            + ('enabled.' if record.enabled else 'disabled. If your company or a group uses it, choose another model.'))
    request.session['models_task'] = 'manage'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_endpoint_remove(request, endpoint):
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    record = ModelEndpoint.objects.filter(pk=endpoint, organization=member.organization).first()
    if record is None:
        raise Http404
    try:
        remove_model_endpoint(member, record)
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        request.session['settings_notice'] = (
            f'Removed model {record.name}. History and API keys are kept. '
            'Choose another model for any company, group, agent or review setting that used it.')
    request.session['models_task'] = 'manage'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_endpoint_test(request):
    """ADR 0076: check connectivity, then optionally send the fixed test
    prompt through the administrative service and record both results."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    record = ModelEndpoint.objects.filter(pk=request.POST.get('endpoint') or None,
                                          organization=member.organization).first()
    if record is None:
        raise Http404
    try:
        test = test_model_endpoint(member, record=record, generate=request.POST.get('prompt') == '1')
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        summary = describe_test(test)
        if request.POST.get('prompt') == '1':
            if test.outcome != 'reachable':
                summary = f'Connectivity failed. {summary} The prompt was not sent.'
            elif test.generation.get('status') == 'passed':
                summary = 'Connectivity passed. Test prompt passed. The model response is shown below.'
            else:
                summary = 'Connectivity passed. Test prompt did not pass. ' + test.generation.get('message', '')
        request.session['settings_notice'] = f'Test of {record.name}: {summary}'
    request.session['models_task'] = 'manage'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_endpoint_tune(request):
    """ADR 0310: run bounded synthetic tuning probes and store ergonomic recommendations."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    record = ModelEndpoint.objects.filter(pk=request.POST.get('endpoint') or None,
                                          organization=member.organization).first()
    if record is None:
        raise Http404
    from .model_endpoint_tuning import tune_and_apply_model_endpoint, tune_model_endpoint
    auto_apply = request.POST.get('auto_apply') == '1'
    try:
        if auto_apply:
            test, revised, applied, apply_error = tune_and_apply_model_endpoint(member, record=record)
        else:
            test, revised, applied, apply_error = tune_model_endpoint(member, record=record), record, [], ''
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        if test.outcome != 'reachable':
            summary = f'Connectivity failed. {describe_test(test)} Tuning did not run.'
        else:
            summary = (test.generation.get('tuning') or {}).get('message') or test.generation.get('message', '')
            if applied:
                noun = 'setting' if len(applied) == 1 else 'settings'
                summary = f'{summary} Applied {len(applied)} recommended {noun} (revision {revised.revision}).'
            elif apply_error:
                summary = f'{summary} Could not apply recommendations automatically: {apply_error}'
        request.session['settings_notice'] = f'Tuning of {revised.name}: {summary}'
    request.session['models_task'] = 'manage'
    request.session['settings_tab'] = 'models'
    return redirect('home')


def _parse_tuned_changes(post):
    """Parse administrator-checked tuning recommendations from POST data."""
    from .model_endpoint_tuning import TUNABLE_FIELDS
    selected_fields = post.getlist('apply_fields')
    changes = {}
    for field in selected_fields:
        if field not in TUNABLE_FIELDS:
            raise ValidationError('Only ergonomic model settings may be applied from tuning.')
        raw = post.get(f'tune_{field}')
        if field in ('strict_tool_rules', 'check_ending', 'cache_warmup', 'reads_images'):
            if raw not in ('on', 'off', 'true', 'false'):
                raise ValidationError(f'Invalid value for {field}.')
            changes[field] = raw in ('on', 'true')
        elif field == 'max_output_tokens':
            cleaned = (raw or '').strip()
            if not cleaned or len(cleaned) > 10 or not cleaned.isascii() or not cleaned.isdigit():
                raise ValidationError('Invalid value for max_output_tokens.')
            changes[field] = int(cleaned)
        else:
            if raw is None:
                raise ValidationError(f'Missing value for {field}.')
            changes[field] = raw.strip()
    return changes


@never_cache
@require_POST
@login_required
def model_endpoint_tune_apply(request):
    """ADR 0310: apply administrator-confirmed ergonomic recommendations as a new immutable revision."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    record = ModelEndpoint.objects.filter(pk=request.POST.get('endpoint') or None,
                                          organization=member.organization).first()
    if record is None:
        raise Http404
    from .model_endpoint_tuning import apply_tuned_settings
    try:
        raw_revision = (request.POST.get('revision') or '').strip()
        if not raw_revision.isdigit():
            raise ValidationError('That model was changed since this page loaded. Reload and try again.')
        changes = _parse_tuned_changes(request.POST)
        revised = apply_tuned_settings(member, record, revision=int(raw_revision), changes=changes)
    except ValidationError as exc:
        request.session['settings_notice'] = '; '.join(exc.messages)
    else:
        noun = 'setting' if len(changes) == 1 else 'settings'
        request.session['settings_notice'] = (
            f'Applied {len(changes)} tuned {noun} to {revised.name} (revision {revised.revision}).'
        )
    request.session['models_task'] = 'manage'
    request.session['settings_tab'] = 'models'
    return redirect('home')


@never_cache
@require_POST
@login_required
def model_endpoint_discover(request):
    """List models offered by a candidate provider through the model-selection registry."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    from .model_endpoints import discover_provider_models
    try:
        result = discover_provider_models(
            member,
            kind=request.POST.get('kind', ''),
            base_url=request.POST.get('base_url', ''),
            model_key_id=request.POST.get('model_key', ''),
        )
    except ValidationError as exc:
        return JsonResponse({'outcome': 'error', 'models': [], 'message': '; '.join(exc.messages)}, status=400)
    return JsonResponse(result)


@never_cache
@require_POST
@login_required
def connector_endpoint_test(request):
    """ADR 0076: reach the connector's origin as the service would, without any
    member's token, and record the fixed outcome."""
    member = selected(request)
    if member is None or not member.has_capability(C.CATALOG):
        raise Http404
    label = request.POST.get('label', '') or request.POST.get('provider', '')
    try:
        test = test_connector_endpoint(member, provider=label)
    except ValidationError as exc:
        _connector_result(request, label, '; '.join(exc.messages), ok=False)
    else:
        name = _connector_name(test.connector) if test.connector is not None else test.provider
        _connector_result(request, test.provider, f'Test of {name} at {test.origin}: {describe_connector_test(test)}',
                          ok=test.outcome == 'reachable', action='test')
    request.session['settings_tab'] = 'connectors'
    return _connector_answer(request, member)


@require_POST
@login_required
def select_company(request):
    # A switch needs a second company: a member of one company has no company to switch to, and the view refuses.
    # Only an extension's page offers the switch (its bootstrap entry); the route is one path of the core.
    try:
        chosen = Membership._meta.pk.to_python(request.POST.get('membership'))
    except ValidationError:
        raise Http404
    choices = list(memberships(request))
    member = next((item for item in choices if item.pk == chosen), None)
    if member is None or len(choices) < 2:
        raise Http404
    # Do not switch company while retirement of the old attachment is uncertain.
    try:
        revoke(request, reason='company-switch')
    except (ProviderDenied, OSError):
        return JsonResponse({'error': 'Desktop release is not confirmed. Try again.'}, status=503)
    from .activity import record_login
    from .alert_views import end_alerts
    record_login(request, 'login.company-left')
    end_alerts(selected(request))
    request.session.cycle_key()
    request.session['company_membership'] = str(member.pk)
    record_login(request, 'login.company-entered')
    request.session['desktop_epoch'] = request.session.get('desktop_epoch', 0) + 1
    return redirect('home')


@never_cache
@require_POST
@login_required
def authorize_desktop(request):
    try:
        if request.content_type != 'application/json' or len(request.body) > 1024 or json.loads(request.body) != {}:
            return JsonResponse({'error': 'Unsupported desktop request.'}, status=400)
    except (ValueError, UnicodeError):
        return JsonResponse({'error': 'Unsupported desktop request.'}, status=400)
    member = selected(request)
    if member is None:
        raise Http404
    if control_denies(member.organization, WorkspaceOperation.BROWSER_WINDOW, desktop=True):
        return JsonResponse(
            {'error': 'Desktop access is turned off in the company security settings.'},
            status=403,
        )
    workspace = Workspace.objects.filter(subject=member).exclude(
        observed_state__in=[Workspace.State.DELETED, Workspace.State.SUSPENDED]).first()
    if workspace is None:
        raise Http404
    csrf = get_token(request)
    if settings.DESKTOP_RENEWAL_ENABLED:
        csrf = published_csrf(request)
        from publication.desktop import enroll_desktop
        from publication.services import LeaseDenied
        try:
            csrf = enrolled_csrf(request, enroll_desktop(request, member, workspace, csrf))
        except LeaseDenied as exc:
            return _enrollment_denied(request, exc, 'Desktop eligibility unavailable.')
        # The independent publisher observes this enrollment asynchronously.
        # Repeated authorization requests are not eligibility refreshes.
        return JsonResponse({'csrf': csrf, 'renewable': True, 'eligibility_pending': True})
    epoch = request.session.get('desktop_epoch', 1)
    request.session['desktop_epoch'] = epoch
    binding = {
        'session_digest': session_digest(request), 'csrf': csrf,
        'owner': {'tenant': str(member.organization_id), 'subject': str(member.pk), 'workspace': str(workspace.pk)},
        'epoch': epoch, 'policy_revisions': {'workspace': workspace.authority_revision},
        'deadline': min(time.time() + 30, request.session.get_expiry_date().timestamp()),
    }
    try:
        publish(request, {'action': 'publish', 'record': binding})
    except (ProviderDenied, OSError):
        return JsonResponse({'error': 'Desktop service unavailable. No access was granted.'}, status=503)
    return JsonResponse({'csrf': csrf})


@never_cache
@require_POST
@login_required
def authorize_chat(request):
    # Enrollment carries identity only. Chat bodies are routed by the edge to
    # the data plane and never enter this view or the control-plane database.
    if not settings.BOT_CHAT_CONFIGURED:
        raise Http404
    try:
        body = json.loads(request.body) if request.content_type == 'application/json' and len(request.body) <= 1024 else None
        if not isinstance(body, dict) or set(body) - {'timezone'}:
            return JsonResponse({'error': 'Unsupported chat authorization.'}, status=400)
    except (ValueError, UnicodeError):
        return JsonResponse({'error': 'Unsupported chat authorization.'}, status=400)
    member = selected(request)
    # ADR 0071: the page reports the browser's IANA zone with each authorization;
    # a known zone is kept on the person, an unknown or missing one changes nothing.
    from workspaces.timezones import zone_name
    reported = zone_name(body.get('timezone'))
    if member is not None and reported is not None and request.user.timezone != reported:
        request.user.timezone = reported
        request.user.save(update_fields=['timezone'])
    workspace = Workspace.objects.filter(subject=member).exclude(
        observed_state__in=[Workspace.State.DELETED, Workspace.State.SUSPENDED]).first() if member else None
    if workspace is None:
        raise Http404
    from publication.desktop import enroll_desktop
    from publication.services import LeaseDenied
    csrf = published_csrf(request)
    try:
        csrf = enrolled_csrf(request, enroll_desktop(request, member, workspace, csrf))
    except LeaseDenied as exc:
        return _enrollment_denied(request, exc, 'Chat eligibility unavailable.')
    return JsonResponse({'csrf': csrf, 'eligibility_pending': True, 'scope': chat_pointer_scope(member)})


def chat_pointer_scope(member):
    """An opaque, stable name for the selected membership, under which the page
    files the conversation it last had open. One browser can sign in as several
    people; without it the page reopened another account's conversation, which
    the edge rightly answers as not found (2026-09-25). It is a page convenience,
    not authorization: every read is still authorized by the edge."""
    from django.utils.crypto import salted_hmac
    return salted_hmac('agent-platform.chat-pointer-scope', str(member.pk)).hexdigest()[:24]


def _enrollment_denied(request, exc, message):
    # A login whose enrollment has ended (its session limit passed, or it was
    # revoked) can never be re-enrolled: the page must ask for a new sign-in,
    # not wait. The Django session is ended here too, so a reload lands on the
    # sign-in page instead of the same retired login (a cookie kept across a
    # restart looked signed in forever). Anything else is the publisher
    # catching up, and 503 says retry.
    if 'retired login' in str(exc):
        from .activity import record_login
        record_login(request, 'login.ended')
        logout(request)
        from .sign_in import cleared
        return cleared(JsonResponse({'error': 'Your sign-in has ended. Sign in again.', 'signed_out': True}, status=401))
    return JsonResponse({'error': message}, status=503)


def sign_out_session(request):
    """Sign the member out: record it, end alerts, retire the login's edge authority, then log out.
    Returns whether the retirement was confirmed."""
    from .activity import record_login
    record_login(request, 'login.signed-out')
    from .audit_sink import session_ended
    session_ended(request, selected(request), 'signed-out')
    from .alert_views import end_alerts
    end_alerts(selected(request), request.session.session_key)
    confirmed = True
    try:
        revoke(request)
    except (ProviderDenied, OSError):
        confirmed = False
    except EditionRefused as exc:
        # Note: a tree that lost its session.ended hook refuses after the narrowing steps of revoke(); the
        # sign-out still ends the session here, and the refusal shows in the log.
        import logging
        logging.getLogger(__name__).error('Sign-out revocation refused: %s', exc)
        confirmed = False
    logout(request)
    return confirmed


@never_cache
@require_POST
@login_required
def sign_out(request):
    from .sign_in import cleared
    if not sign_out_session(request):
        # The session ended here too; only the retirement of its edge authority is unconfirmed.
        return cleared(render(request, 'tenancy/signed_out.html', {
            'auth_snapshot': {'mode': 'signed-out', 'loginUrl': reverse('login')},
        }, status=503))
    # CASA 6.6.1: the browser deletes this site's cached pages and stored items (``Clear-Site-Data``), the answer
    # expires each cookie of this site by name (``cleared``), and the sign-in page clears the stored items itself
    # (``clearStorage``) for a browser that ignores the header.
    # A browser guard, not a security boundary.
    return cleared(redirect(reverse('login') + '?reason=signed-out'))


def _enrollment_denied_page(request):
    return render(request, 'tenancy/enrollment_denied.html', {
        'auth_snapshot': {
            'mode': 'invitation-unavailable',
            'loginUrl': reverse('login'),
        },
    }, status=403)


@never_cache
@xframe_options_sameorigin
def desktop_frame(request):
    # Public code only. The opaque-origin frame receives no cookies or authority.
    response = render(request, 'tenancy/desktop_frame.html')
    # WebKit matches 'self' in a sandboxed frame against its opaque origin, so
    # the frame's own script and style were refused in Safari and the Ubuntu
    # app (2026-09-25); the platform origin is named beside 'self'. The host is
    # the one ALLOWED_HOSTS admitted; behind the edge the scheme is https.
    scheme = 'https' if request.META.get('HTTP_X_FORWARDED_PROTO') == 'https' else request.scheme
    origin = f'{scheme}://{request.get_host()}'
    response['Content-Security-Policy'] = (
        f"default-src 'none'; script-src 'self' {origin}; style-src 'self' {origin}; img-src data: blob:; "
        "connect-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
    return response


@never_cache
@xframe_options_sameorigin
@require_GET
def page_frame(request):
    """ADR 0224: the fixed document that runs a bot's interactive page.

    Public code only: the chat page sends the compiled module and its data in
    one message after the frame says it is ready. The sandbox gives the frame an
    opaque origin, with no cookie, storage or network. The import map that
    names the runtime is the one inline script, allowed by its hash. The
    frontend build writes it (page_runtime.html) with literal static tags."""
    from django.template import TemplateDoesNotExist
    from django.template.loader import render_to_string
    try:
        importmap = render_to_string('tenancy/page_runtime.html').strip()
        names = json.loads(importmap)['imports']
    except (TemplateDoesNotExist, ValueError, TypeError, KeyError):
        raise Http404 from None
    if set(names) != {'react', 'react/jsx-runtime', 'page-kit'} or '<' in importmap:
        raise Http404
    digest = base64.b64encode(hashlib.sha256(importmap.encode('utf-8')).digest()).decode('ascii')
    response = render(request, 'tenancy/page_frame.html', {'importmap': importmap})
    scheme = 'https' if request.META.get('HTTP_X_FORWARDED_PROTO') == 'https' else request.scheme
    origin = f'{scheme}://{request.get_host()}'
    response['Content-Security-Policy'] = (
        f"sandbox allow-scripts; default-src 'none'; script-src 'self' {origin} blob: 'sha256-{digest}'; "
        f"style-src 'self' {origin} 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; "
        "frame-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
    return response


@never_cache
@xframe_options_sameorigin
@require_GET
def html_frame(request):
    """The fixed document that runs an HTML file after the member chooses to run it.

    Public code only: the chat page sends the file in one message. An HTML file has inline
    scripts and can need dynamic code, so the policy allows both, and the file is untrusted
    code. The sandbox gives the frame an opaque origin, with no cookie, storage or network."""
    response = render(request, 'tenancy/html_frame.html')
    scheme = 'https' if request.META.get('HTTP_X_FORWARDED_PROTO') == 'https' else request.scheme
    origin = f'{scheme}://{request.get_host()}'
    response['Content-Security-Policy'] = (
        f"sandbox allow-scripts; default-src 'none'; script-src 'self' {origin} blob: 'unsafe-inline' 'unsafe-eval'; "
        f"style-src 'self' {origin} 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; "
        "frame-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
    return response


# The connector grant store helpers that the views below use (pasted MCP keys in the open secret store).

from .connector_grants import (checked_label, custody, grant_binding,  # noqa: E402
                               mcp_token_socket, store_grant)


_display = display_name


def _model_endpoint_rows(member):
    rows = endpoint_summaries(member.organization)
    for row in rows:
        row['test_text'] = describe_test(row['last_test'])
    return rows


def _connector_rows(member):
    from workspaces.extensions import around
    from .connector_endpoints import route_refusal
    available = around('connector.route', lambda record=None: False)
    rows = connector_summaries(member.organization)
    for row in rows:
        test = last_connector_test(member.organization, row['label'])
        tested_route = test.connector.route if test and test.connector else Connector.Route.DIRECT_HOST
        if tested_route != row['route']:
            test = None
        row['last_test'] = test
        row['test_text'] = describe_connector_test(test)
        refusal = route_refusal(row['source'])
        if refusal and not available():
            row['last_test'] = None
            row['test_text'] = refusal
    return rows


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


def _people(member):
    """The tenant's memberships and roles for the People tab (ADR 0082): each
    row carries what the editor needs, and says whether it is the viewer's own
    membership or the last active security administrator, which the editor
    leaves alone."""
    from .member_deletion import computer_freed
    now = timezone.now()
    rows = []
    # The values that an extension reads once for every row of the page (the part ``people_row``).
    page = {}
    from .role_authoring import active_role_members
    from .bootstrap_view import extended
    administrators = active_role_members(member.organization,[Membership.Role.SECURITY_ADMIN]).count()
    owners = active_role_members(member.organization,[Membership.Role.COMPANY_OWNER]).count()
    owner_editor = member.has_role(Membership.Role.COMPANY_OWNER)
    role_editor = member.has_capability(C.ROLES)
    factored = set(SignInFactor.objects.filter(user_id__in=Membership.objects.filter(
        organization_id=member.organization_id).values('user_id')).values_list(
        'user_id', flat=True)) if member.has_capability(C.SECURITY) else set()
    # One query for every member's active teams, not one per member.
    teams_of = {}
    for subject_id, name in memberships_in_force(
            now, subject__organization_id=member.organization_id,
            team__organization_id=member.organization_id).values_list('subject_id', 'team__name'):
        teams_of.setdefault(subject_id, set()).add(name)
    for row in Membership.objects.filter(organization_id=member.organization_id).select_related('user').prefetch_related('role_assignments').order_by('created_at')[:4096]:
        teams = sorted(teams_of.get(row.pk, ()))
        row_roles=set(row.assigned_roles)
        last_administrator = (bool(row_roles&{Membership.Role.SECURITY_ADMIN,Membership.Role.COMPANY_OWNER}) and row.user.is_active
                              and row.status == Membership.Status.ACTIVE and administrators == 1)
        owner = Membership.Role.COMPANY_OWNER in row_roles
        # docs/editions.md: an extension adds the entries of its own roles to a row (the bootstrap part
        # ``people_row`` of tenancy.bootstrap_view.extended), at their places; the open edition has none.
        rows.append(extended('people_row', {'id': str(row.pk), 'name': _display(row.user), 'email': row.user.email,
                     # ADR 0245: a security administrator resets a colleague's authenticator.
                     'factor_resettable': (row.pk != member.pk and row.user_id in factored
                                           and (not owner or member.has_role(Membership.Role.COMPANY_OWNER))),
                     # ADR 0139: the member's own size, empty when it follows the default.
                     'computer_size': row.computer_size,
                     'role': row.get_role_display(),'roles':row.assigned_roles,'role_revision':row.role_revision,
                     'ownership_editable':owner_editor,'last_owner':owner and row.status==Membership.Status.ACTIVE and owners==1,
                     'role_editable': role_editor and row.pk != member.pk and (not owner or owner_editor) and not last_administrator and row.status != Membership.Status.DELETED,
                     'status': row.get_status_display(), 'status_value': row.status, 'teams': teams,
                     'computer_freed': row.status != Membership.Status.DELETED or computer_freed(row),
                     # ADR 0150: a deleted member has no controls; nothing about them changes again.
                     'editable': (row.pk != member.pk and not last_administrator and (not owner or owner_editor)
                                  and (role_editor or not row_roles-{'member'})
                                  and row.status != Membership.Status.DELETED)},
            {'selected': member, 'row': row, 'row_roles': row_roles, 'owner_editor': owner_editor,
             'role_editor': role_editor, 'page': page}))
    return rows


def _computer_size_context(member):
    """ADR 0139: the viewer's own computer size and, for the People tab, the catalog and default."""
    if member is None:
        return None
    from .computer_sizes import APPLIES, catalog_choices, describe, effective_size
    return {'own': describe(effective_size(member)), 'own_default': not member.computer_size,
            'default': member.organization.default_computer_size, 'choices': catalog_choices(),
            'applies': APPLIES}


def _people_editor(request, capability=C.PEOPLE):
    """The People tab's writer: an active member of the selected company who
    holds ``capability``. Everyone else sees nothing there."""
    member = selected(request)
    if member is None or not member.has_capability(capability):
        raise Http404
    return member


def _people_locked_actor(actor, capability=C.PEOPLE):
    """Serialize membership edits per company and recheck the acting admin."""
    from .models import Organization
    Organization.objects.select_for_update().get(pk=actor.organization_id)
    try:
        current = Membership.objects.select_for_update().get(
            pk=actor.pk, organization_id=actor.organization_id,
            status=Membership.Status.ACTIVE)
        if not current.has_capability(capability):raise Http404
        return current
    except Membership.DoesNotExist:
        raise Http404


def _people_done(request, text):
    request.session['settings_notice'] = text
    request.session['settings_tab'] = 'people'
    return redirect('home')


def _people_authority_unavailable():
    from django.http import HttpResponse
    return HttpResponse('The membership change could not be confirmed. Refresh before trying again.',
                        status=503, content_type='text/plain; charset=utf-8')


@never_cache
@login_required
@require_POST
def people_invite(request):
    """Invite a person into a chosen role from the People tab (ADR 0082); the
    invitation itself is ADR 0059's, shown once."""
    member = _people_editor(request)
    # A company on password and authenticator sign-in invites without a sign-in provider.
    from .invitations import invitation_path, provider_invitations
    if not provider_invitations() and member.organization.sign_in_policy != SIGN_IN_PASSWORD_TOTP:
        raise Http404
    from .enrollment import EnrollmentDenied, InvitationSignInDenied, issue_invitation
    # An extension's sign-in provider may let the administrator choose the sign-in of an invitation (its view
    # module ``sign_in_provider``); the open edition has one sign-in, so it takes no such field.
    from control_plane.web_extensions import required_offered, view
    chooses = required_offered('sign_in_provider', 'invitation_password')
    fields = {'csrfmiddlewaretoken','email','role','roles','groups'} | ({'sign_in'} if chooses else set())
    if set(request.POST)-fields or any(len(request.POST.getlist(k))!=1 for k in request.POST):
        return _people_done(request,'Invalid invitation fields.')
    password = view('sign_in_provider').invitation_password(request.POST.get('sign_in')) if chooses else False
    if password is None:
        return _people_done(request, 'Choose one of the listed sign-in methods.')
    role = request.POST.get('role', Membership.Role.MEMBER)
    from .edition_features import offers_role
    from .roles import ROLE_CATALOG
    roles = None
    if 'roles' in request.POST:
        try:roles=json.loads(request.POST['roles'])
        except (ValueError,TypeError):return _people_done(request,'Invalid invitation roles.')
    groups = None
    if 'groups' in request.POST:
        try:groups=json.loads(request.POST['groups'])
        except (ValueError,TypeError):return _people_done(request,'Invalid invitation groups.')
    # docs/editions.md: each listed role is one that this edition offers.
    chosen = roles if type(roles) is list else [role]
    if role not in ROLE_CATALOG - {Membership.Role.COMPANY_OWNER} or any(type(value) is str and not offers_role(value) for value in chosen):
        return _people_done(request, 'Choose one of the listed roles.')
    email_raw = request.POST.get('email', '').strip().lower()
    if email_raw and Membership.objects.exclude(status=Membership.Status.DELETED).filter(
            organization=member.organization, user__email__iexact=email_raw).exists():
        return _people_done(request, f'{email_raw} is already a member of this company.')
    try:
        from .audit_sink import AuditUnavailable
        from .invitations import pending_invitations, revoke_invitation
        now = timezone.now()
        with transaction.atomic():
            new_invitation, secret = issue_invitation(
                organization=member.organization, actor=request.user, email=request.POST.get('email', ''),
                expires_at=now + timedelta(hours=24), role=role, roles=roles,
                password=password, groups=groups, now=now)
            if email_raw:
                prior_ids = list(pending_invitations(member.organization_id, now)
                                 .filter(email__iexact=email_raw)
                                 .exclude(pk=new_invitation.pk)
                                 .values_list('pk', flat=True))
                for prior_id in prior_ids:
                    revoke_invitation(member, prior_id, now=now)
    except InvitationSignInDenied as error:
        return _people_done(request, str(error))
    except EnrollmentDenied as error:
        return _people_done(request, str(error))
    except AuditUnavailable:
        return _people_done(request, 'Audit service unavailable; prior invitation could not be replaced.')
    invitation_url = request.build_absolute_uri(invitation_path(secret))
    invited_role = ', '.join(Membership.Role(value).label for value in roles) if roles else Membership.Role(role).label
    response = render(request, 'tenancy/invitation_created.html', {
        'invitation_url': invitation_url,
        'invited_role': invited_role,
        'auth_snapshot': {
            'mode': 'invitation-created',
            'invitationUrl': invitation_url,
            'invitedRole': invited_role,
            'homeUrl': reverse('home'),
        },
    })
    response['Referrer-Policy'] = 'no-referrer'
    return response


@never_cache
@login_required
@require_POST
def people_invitation_revoke(request):
    """Revoke one pending invitation from the People tab."""
    member = _people_editor(request)
    from .invitations import revoke_invitation
    from .models import CohortInvitation
    if set(request.POST) - {'csrfmiddlewaretoken', 'invitation'} or len(request.POST.getlist('invitation')) != 1:
        return _people_done(request, 'Invalid invitation fields.')
    try:
        with transaction.atomic():
            invitation = revoke_invitation(member, request.POST['invitation'])
    except (CohortInvitation.DoesNotExist, Membership.DoesNotExist):
        return _people_done(request, 'That invitation is no longer pending.')
    except ValidationError as error:
        return _people_done(request, error.messages[0])
    return _people_done(request, f'Revoked the invitation for {invitation.email}. Its link no longer works.')


@never_cache
@login_required
@require_POST
def people_roles(request):
    from .role_authoring import set_roles
    actor = _people_editor(request, C.ROLES)
    if not recent_sign_in.is_recent(request):
        return recent_sign_in.refusal(request, reverse('home'))
    try:
        if set(request.POST)-{'csrfmiddlewaretoken','membership','expected_role_revision','roles','acknowledged'} or any(len(request.POST.getlist(k))!=1 for k in request.POST):
            raise ValidationError('Invalid role-set fields.')
        set_roles(actor,UUID(request.POST.get('membership','')),roles=json.loads(request.POST.get('roles','null')),
            expected_revision=int(request.POST.get('expected_role_revision','-1')), acknowledged=request.POST.get('acknowledged')=='true')
    except Membership.DoesNotExist:raise Http404
    except (ProviderDenied, OSError):
        return _people_authority_unavailable()
    except (ValidationError,ValueError,TypeError) as exc:
        return _people_done(request,'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Invalid role set.')
    return _people_done(request,'Roles saved. They take effect within a few minutes.')


@never_cache
@login_required
@require_POST
def people_ownership(request):
    from .role_authoring import set_roles
    actor = _people_editor(request, C.ROLES)
    if not recent_sign_in.is_recent(request):
        return recent_sign_in.refusal(request, reverse('home'))
    try:
        if set(request.POST)-{'csrfmiddlewaretoken','membership','expected_role_revision','enabled','acknowledged'} or any(len(request.POST.getlist(k))!=1 for k in request.POST):
            raise ValidationError('Invalid ownership fields.')
        if request.POST.get('enabled') not in {'true','false'}:raise ValidationError('Choose add or remove owner.')
        target=Membership.objects.get(pk=UUID(request.POST.get('membership','')),organization=actor.organization)
        roles=set(target.assigned_roles)
        if request.POST['enabled']=='true':roles.add(Membership.Role.COMPANY_OWNER)
        else:roles.discard(Membership.Role.COMPANY_OWNER)
        set_roles(actor,target.pk,roles=sorted(roles or {'member'}),expected_revision=int(request.POST.get('expected_role_revision','-1')),
            ownership=True,acknowledged=request.POST.get('acknowledged')=='true')
    except Membership.DoesNotExist:raise Http404
    except (ProviderDenied, OSError):
        return _people_authority_unavailable()
    except (ValidationError,ValueError,TypeError) as exc:
        return _people_done(request,'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Invalid ownership settings.')
    return _people_done(request,'Company ownership change recorded.')


@never_cache
@login_required
@require_POST
def people_status(request):
    """Suspend, reactivate, or delete a membership (ADR 0082, ADR 0150). A
    suspended member's sessions end on the publisher's next cycle; their
    history is kept. Only a suspended member is deleted, with their email
    typed to confirm, and never while a hold covers them."""
    action = request.POST.get('action', '')
    if action == 'factor-reset':
        return _people_factor_reset(request)
    actor = _people_editor(request, C.PEOPLE)
    if action == 'free':
        return _people_free(request, actor)
    if action not in ('suspend', 'reactivate', 'delete'):
        raise Http404
    status = {'suspend': Membership.Status.SUSPENDED, 'reactivate': Membership.Status.ACTIVE,
              'delete': Membership.Status.DELETED}[action]
    if action == 'delete':
        # The record composer resolves before the deletion, not after it.
        from .audit_sink import records
        records()
    try:
        if action != 'delete':
            from .member_status import change_member_status
            target, changed = change_member_status(actor, request.POST.get('membership', ''), status)
            if not changed:
                return _people_done(request, f'{_display(target.user)} is already {Membership.Status(status).label.lower()}.')
        else:
            from .member_deletion import delete_member
            target, changed = delete_member(actor, request.POST.get('membership', ''), request.POST.get('confirm', ''))
            if not changed:
                return _people_done(request, f'{_display(target.user)} is already {Membership.Status(status).label.lower()}.')
    except (ValueError, Membership.DoesNotExist):
        raise Http404
    except (ProviderDenied, OSError):
        return _people_authority_unavailable()
    except ValidationError as exc:
        return _people_done(request, '; '.join(exc.messages))
    if action == 'delete':
        return _people_done(request, f'{_display(target.user)} is deleted. ' + _freed_notice(target, actor))
    return _people_done(request, f'{_display(target.user)} is {Membership.Status(status).label.lower()}. '
                                 + {'suspend': 'They are signed out now.',
                                    'reactivate': 'They can sign in again.'}[action])


def _people_factor_reset(request):
    """ADR 0245: a security administrator resets a colleague's authenticator."""
    from . import sign_in_factor
    actor = _people_editor(request, C.SECURITY)
    try:
        # A value that is not an identifier names no member; the filter alone raises on it.
        membership = UUID(request.POST.get('membership', ''))
    except ValueError:
        raise Http404 from None
    target = Membership.objects.filter(pk=membership, organization_id=actor.organization_id,
                                       ).select_related('user').first()
    if target is None:
        raise Http404
    if not recent_sign_in.is_recent(request):
        return recent_sign_in.refusal(request, reverse('home'))
    try:
        sign_in_factor.reset(actor, target)
    except ValidationError as exc:
        return _people_done(request, '; '.join(exc.messages))
    except (sign_in_factor.FactorUnavailable, AuditUnavailable):
        return _people_authority_unavailable()
    return _people_done(request, f'{_display(target.user)} sets up a new authenticator at their next sign-in.')


def _freed_notice(target, actor):
    """ADR 0150 slice 2: ask the host to free the computer and say what happened."""
    from .edition_text import text
    from .member_deletion import free_computer
    if free_computer(target, actor) == 'freed':
        return 'Their computer is deleted; its storage is reclaimed later. ' + text('people.freed_records')
    return 'Freeing their computer is pending; use Retry on their card. ' + text('people.pending_records')


def _people_free(request, actor):
    """Retry freeing a deleted member's computer."""
    from .audit_sink import records
    records()
    with transaction.atomic():
        actor = _people_locked_actor(actor)
        try:
            target = Membership.objects.select_related('user').get(
                pk=UUID(str(request.POST.get('membership', ''))), organization=actor.organization,
                status=Membership.Status.DELETED)
        except (ValueError, Membership.DoesNotExist):
            raise Http404
    return _people_done(request, f'{_display(target.user)}: ' + _freed_notice(target, actor))


@never_cache
@login_required
def company_connector_calls(request):
    """ADR 0069: what the tenant's bots asked each connector and what came back,
    read from the connector service's call log, filtered there to this tenant's
    subjects, paged by row id. Nothing is written."""
    member = selected(request)
    # docs/editions.md decision 1: a security administrator (or the owner) reads the plain call log. An extension
    # may name another capability for it (the named part ``added_grants``); the open edition has none.
    from workspaces.extensions import provided
    grants = provided('added_grants')
    capability = None if grants is None else grants.call_log_capability()
    if member is None or not member.has_capability(capability or C.SECURITY):
        raise Http404
    provider = request.GET.get('provider', '')
    if provider not in settings.CONNECTOR_CALL_LOG_SOCKETS:
        raise Http404
    try:
        # ``before`` pages newest first (0 is the newest); ``after`` oldest first.
        window = ({'before': max(0, int(request.GET['before']))} if 'before' in request.GET
                  else {'after': max(0, int(request.GET.get('after', '0')))})
        limit = min(200, max(1, int(request.GET.get('limit', '100'))))
    except ValueError:
        return JsonResponse({'error': 'invalid cursor'}, status=400)
    members = {str(row.pk): display_name(row.user)
               for row in Membership.objects.filter(organization=member.organization).select_related('user')[:4096]}
    try:
        from .connector_log import configured_peer
        peer = configured_peer(provider)
        if peer is None:
            raise ProviderDenied('Connector log peer identity unavailable.')
        reply = rpc(peer[0], {
            'action': 'calls', 'tenant': str(member.organization_id), 'subjects': list(members),
            **window, 'limit': limit}, expected_uid=peer[1])
    except (ProviderDenied, OSError):
        return JsonResponse({'error': 'The connector call log is unavailable.'}, status=503)
    if not isinstance(reply, dict) or not isinstance(reply.get('records'), list):
        return JsonResponse({'error': 'The connector call log answered badly.'}, status=502)
    records = []
    for row in reply['records'][:limit]:
        if not isinstance(row, dict) or not isinstance(row.get('owner'), dict):
            return JsonResponse({'error': 'The connector call log answered badly.'}, status=502)
        records.append({**row, 'member': members.get(str(row['owner'].get('subject')), '')})
    return JsonResponse({'provider': provider, 'records': records, 'cursor': reply.get('cursor', next(iter(window.values()))),
                         'more': bool(reply.get('more'))})


def _notice(request, text, *, ok=False):
    """A Connections action's result. A page that posts it in place asks for JSON and gets the
    text with the fresh snapshot, so the page keeps its scroll and shows the text beside the
    control. A plain form post or a provider's redirect still lands on the home page."""
    if 'application/json' in request.headers.get('Accept', ''):
        return JsonResponse({'notice': text, 'ok': ok,
                             'connections': home_context(request)['connections_snapshot']})
    request.session['connector_notice'] = text
    return redirect('home')


# The host lanes a turn carries beside its connections: schedule.propose,
# schedule.list and schedule.cancel, and (ADR 0120) egress.propose and
# egress.list, when the launcher offers them.
HOST_LANE_SLOTS = 5


def _slots_by_provider():
    """The tool slots of one offered connection, by provider. docs/editions.md: an extension gives the providers
    whose connection does not use one slot (the part ``grant_slots``): more than one, or none for a connection that
    gives the agents no tool. An open connection uses one slot. Note: only an open tree, whose part is
    None, has no such provider; a part that is not a mapping of provider names to whole slot counts refuses."""
    from collections.abc import Mapping
    from workspaces.edition import EditionRefused
    from workspaces.extensions import provided
    slots = provided('grant_slots')
    if slots is None:
        return {}
    if (not isinstance(slots, Mapping)
            or any(not isinstance(name, str) or type(count) is not int or count < 0 for name, count in slots.items())):
        raise EditionRefused('The grant_slots part is malformed.')
    return slots


def _connection_slots(member):
    """How many of the round's tool slots the member's offered connections
    use: the slots of each offered connection (``grant_slots``; an MCP server
    its own tools), plus the host's own lanes."""
    from workspaces.model_broker import MAX_TOOLS
    families = _slots_by_provider()
    used = HOST_LANE_SLOTS
    for grant in ConnectorGrant.objects.filter(subject=member, status=ConnectorGrant.Status.ACTIVE, offered=True):
        used += families.get(grant.provider, 1)
    return {'used': used, 'bound': MAX_TOOLS}


def _reconnect_target(member, request, provider):
    """The member's active grant a token form was submitted to replace, or None
    to add a connection (ADR 0082). A grant that is not the member's, not this
    provider's, or no longer active is a stale form: nothing is replaced."""
    value = request.POST.get('reconnect') or None
    if value is None:
        return None
    grant = ConnectorGrant.objects.filter(subject=member, pk=value, provider=provider,
                                         status=ConnectorGrant.Status.ACTIVE).first()
    if grant is None:
        raise ProviderDenied('That connection is no longer active. Start again.')
    return grant.pk




@never_cache
@require_POST
@login_required
def mcp_grant_connect(request, label):
    """ADR 0077 step two: a member pastes a bearer token for a per-user MCP
    connector once; it is verified by opening a session against the
    registered server and handed to custody under the connector's label. The
    page never sees it again and the bot never does."""
    member = selected(request)
    if member is None or not mcp_token_socket():
        raise Http404
    try:
        replaces = _reconnect_target(member, request, label)
    except ProviderDenied as exc:
        return _notice(request, str(exc))
    try:
        return _notice(request, mcp_token_connect(member, label, request.POST.get('token', ''),
                                                  name=request.POST.get('name', ''), replaces=replaces), ok=True)
    except LookupError:
        raise Http404
    except ValidationError as exc:
        return _notice(request, exc.messages[0])


@sensitive_variables('token')
def mcp_token_connect(member, label, token, *, name='', replaces=None):
    """Verify and keep a member's personal bearer token for a `per-user` MCP server.

    Shared by Connections and the pages of an extension. The token goes to delegated-token
    custody under the connector label and the route proxy adds it on the host
    (ADR 0230); no page or bot sees it again. Returns the notice text; raises
    ValidationError with the member's message, or LookupError for a server the
    member is not offered.
    """
    offered = next((row for row in member_mcp_connectors(member) if row['label'] == label and row['per_user']), None)
    if offered is None or offered.get('route') != Connector.Route.DIRECT_HOST:
        # The legacy direct-host form must never verify or publish a token of another route.
        raise LookupError(label)
    if offered['sign_in'] != 'token':
        raise ValidationError('This server uses sign-in, so it takes no pasted token. Nothing was stored.')
    token = token.strip() if isinstance(token, str) else ''
    if not 8 <= len(token) <= 4096 or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ValidationError('That is not a bearer token (paste the token value only). Nothing was stored.')
    try:
        # A name outside the connection name rule is the member's mistake, so it gets the rule
        # before the server sees the token. It is not a failure of the secure store.
        name = checked_label(name or '')
    except ProviderDenied as exc:
        raise ValidationError(str(exc) + ' Nothing was stored.') from None
    try:
        try:
            verify_mcp_token(member.organization, label, token)
        except ProviderDenied as exc:
            raise ValidationError(str(exc) + ' Nothing was stored.') from None
        try:
            store_grant(member, token.encode(), ['mcp'], '', provider=label, replaces=replaces, label=name)
        except (ProviderDenied, OSError) as exc:
            logging.getLogger(__name__).warning('The MCP key for %s was not stored: %s', label, store_refusal(exc))
            raise ValidationError("We couldn't save your connection just now. "
                                  "Nothing was saved; try again in a minute.") from None
    finally:
        del token
    return f'{label} is connected for your account.'


def store_refusal(exc):
    """Why a grant store refused, for the service log: the exception class, the closed denial code, the
    service, action and phase of a refused host call, and the fixed host text of a local refusal. It never holds
    a token, a request body or an upstream payload."""
    parts = [type(exc).__name__]
    diagnostic = getattr(exc, 'diagnostic', None)
    if isinstance(diagnostic, dict) and isinstance(diagnostic.get('code'), str):
        parts.append('code=' + diagnostic['code'][:40])
    for field in ('rpc_service', 'rpc_action', 'rpc_phase', 'rpc_error_class'):
        value = getattr(exc, field, None)
        if isinstance(value, str):
            parts.append(f'{field[4:]}={value[:64]}')
    if type(exc) is ProviderDenied and not hasattr(exc, 'rpc_service'):
        # A local refusal of store_grant: a fixed host sentence.
        parts.append(str(exc)[:120])
    return ' '.join(parts)


@never_cache
@login_required
@require_POST
def connector_grant_rename(request, grant):
    """Name a connection (ADR 0082): the bot's tools carry the name when the
    member has several connections to the provider; it applies to the next
    turn. The row is the member's own, and active."""
    member = selected(request)
    if member is None:
        raise Http404
    row = ConnectorGrant.objects.filter(pk=grant, subject=member, status=ConnectorGrant.Status.ACTIVE).first()
    if row is None:
        raise Http404
    try:
        row.label = checked_label(request.POST.get('name', ''))
    except ProviderDenied as exc:
        return _notice(request, str(exc))
    row.save(update_fields=['label'])
    return _notice(request, f'The connection is named {row.connection_label}. Agents see it from their next turn.', ok=True)






@never_cache
@require_POST
@login_required
@credential_route
def connector_grant_revoke(request, grant):
    # A grant exists only where custody keeps its token; revocation retires it
    # there whichever provider (launcher-configured or tenant-registered) it is for.
    if not mcp_token_socket():
        raise Http404
    record = ConnectorGrant.objects.filter(pk=grant, subject__in=memberships(request),
                                          status=ConnectorGrant.Status.ACTIVE).select_related('subject').first()
    if record is None:
        raise Http404
    text, ok = required_around('grant.revoking', _revoke_here)(request, record)
    return _notice(request, text, ok=ok)


def _revoke_here(request, record):
    """Revoke a grant here only; an extension may also revoke it at its provider (``grant.revoking``)."""
    if not revoke_token_grant(record):
        return 'Revocation is not confirmed. Try again.', False
    return 'The connection is revoked here. Provider-side revocation was not requested.', True


def revoke_token_grant(record):
    """Retire an active grant's token in custody, then mark it revoked; False if unconfirmed. A provider kind that
    revokes at its provider does its own revocation.

    Shared by Connections and the pages of an extension.
    """
    # The grant.revoked guard runs after the revocation, so a tree with extensions that lacks it refuses first.
    check_guard('grant.revoked', 'notify')
    try:
        custody({'action': 'retire', 'handle': str(record.handle),
                 'binding': grant_binding(record.subject, record.provider, record.grant_version)})
    except (ProviderDenied, OSError):
        return False
    ConnectorGrant.objects.filter(pk=record.pk).update(
        status=ConnectorGrant.Status.REVOKED, revoked_at=timezone.now(),
        provider_revocation=ConnectorGrant.ProviderRevocation.NONE)
    _after_grant_revoked(record)
    return True


def _after_grant_revoked(record):
    from .connector_grants import resolve_reconnect_alerts
    resolve_reconnect_alerts(record.subject, [record])
    required_run('grant.revoked', record=record)
