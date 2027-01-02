"""Personal web shell; conversation content and desktop streams live elsewhere."""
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
from django.views.decorators.http import require_GET, require_POST

from workspaces.service_rpc import rpc
from workspaces.edition import EditionRefused
from workspaces.extensions import check_guard, required_around, required_run
from workspaces.errors import ProviderDenied
from workspaces.model_protocol import MAX_ROUNDS, MAX_RUN_SECONDS, MIN_ROUND_LIMIT, MIN_RUN_SECONDS
from workspaces.models import Workspace
from .company_tabs import labelled
from .edition_features import offered_roles
from .computer_credential_preflight import credential_route
from .models import SIGN_IN_PASSWORD_TOTP, Connector, ConnectorGrant, Membership, ModelEndpoint, Organization, SignInFactor
from .connector_endpoints import (
    ENDPOINT_ROLES as ENDPOINT_ROLES,
    check_verified_mcp_connector,
    member_mcp_budget,
    member_mcp_connectors,
    verify_mcp_token,
)
from workspaces.mcp_transport import PROTOCOL_REVISIONS
from workspaces.model_endpoint import CONTEXT_TOKENS, KNOWN_OUTPUT_LIMITS, OUTPUT_TOKENS
from .model_endpoints import KIND_DESCRIPTIONS
from .model_provider_keys import KEY_ROLES as KEY_ROLES, current_key
from .model_selection import (
    current_model_selection,
    selection_available,
)
from .hostname_policy import current_hostname_policy
from .policy import WorkspaceOperation
from .company_control_guards import denies as control_denies
from .mcp_write_approvals import configured as mcp_write_approvals_configured
from .audit_sink import AuditUnavailable
from . import recent_sign_in
from .sign_in import ADMIN_SIGN_IN, PasswordSignInForm, method_reaches, sign_in_again
from .company_logo import current as current_logo
from .people import display_name
from .capability_contract import Capability as C
from .connector_grants import checked_label, custody, grant_binding, mcp_token_socket, store_grant
from .teams import memberships_in_force, subject_memberships_in_force


# docs/editions.md decision 1: an extension may observe the sign-in outcomes; the open edition observes none.
from workspaces.metric_hooks import auth_observed as auth_metric_observed, auth_outcome as auth_metric_outcome



# Re-exported domain view modules for URL and caller compatibility.
from .view_session import (
    _served_mode_context,
    memberships,
    selected,
    _policy_team_rows,
)
from .views_network import (
    _parse_network_post as _parse_network_post,
    _network_preview as _network_preview,
    network_policy_delta as network_policy_delta,
    hostname_policy_update as hostname_policy_update,
    _network_observation_action as _network_observation_action,
    network_observation_start as network_observation_start,
    network_observation_enforce as network_observation_enforce,
    network_observation_withdraw as network_observation_withdraw,
    network_observation_report as network_observation_report,
    network_panel_snapshot,
)
from .views_models import (
    model_key_register as model_key_register,
    model_key_disable as model_key_disable,
    model_selection_update as model_selection_update,
    model_key_rename as model_key_rename,
    model_key_delete as model_key_delete,
    model_key_default as model_key_default,
    _named_key_action as _named_key_action,
    _endpoint_new_key as _endpoint_new_key,
    model_key_rebind as model_key_rebind,
    _sampling as _sampling,
    _turn_limit as _turn_limit,
    model_endpoint_update as model_endpoint_update,
    model_endpoint_enable as model_endpoint_enable,
    model_endpoint_remove as model_endpoint_remove,
    model_endpoint_test as model_endpoint_test,
    model_endpoint_tune as model_endpoint_tune,
    _parse_tuned_changes as _parse_tuned_changes,
    model_endpoint_tune_apply as model_endpoint_tune_apply,
    model_endpoint_discover as model_endpoint_discover,
    _model_endpoint_rows,
)
from .views_connectors import (
    _connector_catalog_context,
    _connector_answer as _connector_answer,
    connector_endpoint_update as connector_endpoint_update,
    _connector_result as _connector_result,
    _connector_name as _connector_name,
    connector_discover as connector_discover,
    connector_remove as connector_remove,
    connector_operations as connector_operations,
    _posted_name_rules as _posted_name_rules,
    _write_tools_text as _write_tools_text,
    _audience_text as _audience_text,
    connector_enable as connector_enable,
    connector_endpoint_test as connector_endpoint_test,
    _connector_rows as _connector_rows,
    _plugin_declaration as _plugin_declaration,
    _plugin_answer as _plugin_answer,
    company_plugin_add as company_plugin_add,
    company_plugin_update as company_plugin_update,
    company_plugin_enable as company_plugin_enable,
    _skill_description as _skill_description,
    _plugin_audience_text as _plugin_audience_text,
)
from .views_frames import (
    desktop_frame as desktop_frame,
    page_frame as page_frame,
    html_frame as html_frame,
)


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


def _assistant_available(member, workspace=None):
    from .admin_assistant_views import available
    from .assistant_bots import ADMIN, enabled, qualifies
    chat_configured = bool(
        settings.BOT_CHAT_CONFIGURED
        and workspace is not None
        and workspace.observed_state not in (Workspace.State.DELETED, Workspace.State.SUSPENDED)
    )
    return bool(available(member) and enabled() and chat_configured and ADMIN in qualifies(member))


def _assistant_bots(member):
    from .assistant_bots import enabled, qualifies
    return bool(enabled() and member is not None and qualifies(member))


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
    member = selected(request)
    if member is None:
        # An extension may have a membership that resolves no workspace and whose page is Security (the named part
        # ``security_page``).
        from .security_setup import security_part
        page = security_part()
        if page is not None and page.setup_membership(request) is not None:
            return redirect('security')
        # A role granted during a password session ends that session's reach.
        from .password_identity import admin_sign_in_required
        from .sign_in import cleared, end_session, method_of
        from .sign_in_step import step_required
        if step_required(request):
            return redirect('second-factor')
        if method_of(request) == 'password' and admin_sign_in_required(request.user):
            end_session(request)
            return cleared(redirect(reverse('login') + '?reason=admin'))
    return render(request, 'tenancy/app_shell.html', {'selected': member})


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
    assistant_available = _assistant_available(member, workspace)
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
    org_model_selection = current_model_selection(member.organization) if member else None
    model_selection = org_model_selection if company_tabs else None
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
        'model_key': current_key(member.organization) if member and 'models' in company_tabs else None,
        'openai_model_key': current_key(member.organization, 'openai') if member and 'models' in company_tabs else None,
        'openai_api_model_key': current_key(member.organization, 'openai-api') if member and 'models' in company_tabs else None,
        'bedrock_model_key': current_key(member.organization, 'aws-bedrock') if member and 'models' in company_tabs else None,
        'settings_notice': settings_notice,
        'room_notice': room_notice,
        'connector_result': connector_result,
        # docs/editions.md: the entries that an extension adds to the page context of the connector pages.
        **extended('connector_context', {}, {}, request),
        'can_select_model': can_select_model,
        'model_selection': model_selection,
        'model_selection_available': selection_available(org_model_selection),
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
                                  'rounds': (MIN_ROUND_LIMIT, MAX_ROUNDS), 'run_seconds': (MIN_RUN_SECONDS, MAX_RUN_SECONDS)},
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


@require_POST
@login_required
def select_company(request):
    # A switch needs a second company: a member of one company has no company to switch to, and the view refuses.
    # Only an extension's page offers the switch (its bootstrap entry); the route is one path of the core.
    try:
        chosen = Membership._meta.pk.to_python(request.POST.get('membership'))
    except ValidationError:
        raise Http404 from None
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
    request._enforce_concurrent_session = True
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


def enrollment_denied_page(request):
    return render(request, 'tenancy/enrollment_denied.html', {
        'auth_snapshot': {
            'mode': 'invitation-unavailable',
            'loginUrl': reverse('login'),
        },
    }, status=403)


_enrollment_denied_page = enrollment_denied_page


_display = display_name


def _people(member):
    """The tenant's memberships and roles for the People tab (ADR 0082): each
    row carries what the editor needs, and says whether it is the viewer's own
    membership or the last active security administrator, which the editor
    leaves alone."""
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
    from workspaces.models import Workspace
    members = list(Membership.objects.filter(organization_id=member.organization_id)
                   .select_related('user').prefetch_related('role_assignments').order_by('created_at')[:4096])
    deleted_ids = [row.pk for row in members if row.status == Membership.Status.DELETED]
    unfreed_deleted = (set(Workspace.objects.filter(subject_id__in=deleted_ids)
                           .exclude(observed_state=Workspace.State.DELETED)
                           .values_list('subject_id', flat=True))
                       if deleted_ids else set())
    for row in members:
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
                     'computer_freed': row.status != Membership.Status.DELETED or row.pk not in unfreed_deleted,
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


def people_editor(request, capability=C.PEOPLE):
    """The People tab's writer: an active member of the selected company who
    holds ``capability``. Everyone else sees nothing there."""
    member = selected(request)
    if member is None or not member.has_capability(capability):
        raise Http404
    return member


_people_editor = people_editor


def people_locked_actor(actor, capability=C.PEOPLE):
    """Serialize membership edits per company and recheck the acting admin."""
    Organization.objects.select_for_update().get(pk=actor.organization_id)
    try:
        current = Membership.objects.select_for_update().get(
            pk=actor.pk, organization_id=actor.organization_id,
            status=Membership.Status.ACTIVE)
        if not current.has_capability(capability):
            raise Http404
        return current
    except Membership.DoesNotExist:
        raise Http404 from None


_people_locked_actor = people_locked_actor


def people_done(request, text):
    request.session['settings_notice'] = text
    request.session['settings_tab'] = 'people'
    return redirect('home')


_people_done = people_done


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
        try:
            roles = json.loads(request.POST['roles'])
        except (ValueError, TypeError):
            return _people_done(request, 'Invalid invitation roles.')
    groups = None
    if 'groups' in request.POST:
        try:
            groups = json.loads(request.POST['groups'])
        except (ValueError, TypeError):
            return _people_done(request, 'Invalid invitation groups.')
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
    except Membership.DoesNotExist:
        raise Http404 from None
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
        if request.POST.get('enabled') not in {'true', 'false'}:
            raise ValidationError('Choose add or remove owner.')
        target = Membership.objects.get(pk=UUID(request.POST.get('membership', '')), organization=actor.organization)
        roles = set(target.assigned_roles)
        if request.POST['enabled'] == 'true':
            roles.add(Membership.Role.COMPANY_OWNER)
        else:
            roles.discard(Membership.Role.COMPANY_OWNER)
        set_roles(actor, target.pk, roles=sorted(roles or {'member'}), expected_revision=int(request.POST.get('expected_role_revision', '-1')),
            ownership=True, acknowledged=request.POST.get('acknowledged') == 'true')
    except Membership.DoesNotExist:
        raise Http404 from None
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
        raise Http404 from None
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
            raise Http404 from None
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


def connector_notice(request, text, *, ok=False):
    """A Connections action's result. A page that posts it in place asks for JSON and gets the
    text with the fresh snapshot, so the page keeps its scroll and shows the text beside the
    control. A plain form post or a provider's redirect still lands on the home page."""
    if 'application/json' in request.headers.get('Accept', ''):
        return JsonResponse({'notice': text, 'ok': ok,
                             'connections': home_context(request)['connections_snapshot']})
    request.session['connector_notice'] = text
    return redirect('home')


_notice = connector_notice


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
        raise Http404 from None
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
            verified = verify_mcp_token(member.organization, label, token)
        except ProviderDenied as exc:
            raise ValidationError(str(exc) + ' Nothing was stored.') from None
        try:
            store_grant(member, token.encode(), ['mcp'], '', provider=label, replaces=replaces, label=name,
                        before_publish=lambda locked: check_verified_mcp_connector(locked, verified))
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


def after_grant_revoked(record):
    from .connector_grants import resolve_reconnect_alerts
    resolve_reconnect_alerts(record.subject, [record])
    required_run('grant.revoked', record=record)


_after_grant_revoked = after_grant_revoked
