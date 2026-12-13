"""
URL configuration for control_plane project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.urls import path
from tenancy import public_pages, company_logo, egress_request_views, release_notes, security_views, setup_todo_views, retention_views, session_limit_views, bot_model, colleagues
from tenancy import service_health, admin_assistant_views, assistant_routine_views, assistant_skill_views, admin_proposal_views, views, group_views, bootstrap_view, appearance_view, pwa_views, alert_views, vm_recovery, skill_hub_views
from control_plane.web_templates import release_asset
from control_plane import web_extensions
from tenancy import csrf_views, sign_in_step
from tenancy import web_search_views
from tenancy import assistant_bot_views

from tenancy import mcp_write_approvals, inbound_apps, sign_in, computer_sizes, rooms

from tenancy import published_pages
from tenancy import model_access_views, activity_settings, activity_view, voice_settings


from tenancy import password_recovery
from tenancy import about_view
from tenancy import announcement_views

urlpatterns = [
    path('api/announcements', announcement_views.active, name='announcements-active'),
    path('api/announcements/dismiss', announcement_views.dismiss, name='announcements-dismiss'),
    path('company/announcements/', announcement_views.company_manage, name='announcements-manage'),
    path('accounts/password/recovery/', password_recovery.request_recovery, name='password-recovery'),
    path('accounts/password/recovery/sent/', password_recovery.recovery_sent, name='password-recovery-sent'),
    path('accounts/password/recovery/complete/', password_recovery.recovery_complete, name='password-recovery-complete'),
    path('accounts/password/recovery/<uidb64>/<token>/', password_recovery.RecoveryConfirmView.as_view(), name='password-recovery-confirm'),
    path('csrf-token', csrf_views.csrf_token, name='csrf-token'),
    path("web-assets/<str:release>/<path:name>", release_asset, name="web-release-asset"),
    path("company/groups", group_views.groups, name="company-groups"),
    path("connectors/mcp/approvals", mcp_write_approvals.pending, name="mcp-write-approvals"),
    path("connectors/mcp/approvals/decide", mcp_write_approvals.decide, name="mcp-write-decide"),
    path("connectors/mcp/approvals/forget", mcp_write_approvals.forget, name="mcp-write-forget"),
    path("connectors/mcp/approvals/mark-read", mcp_write_approvals.mark_read, name="mcp-write-mark-read"),
    path('', views.home, name='home'),
    path('settings/panels/<str:panel>/data', views.settings_panel_data, name='settings-panel-data'),
    path('about/', public_pages.about, name='public-about'),
    path('privacy/', public_pages.privacy, name='public-privacy'),
    path('terms/', public_pages.terms, name='public-terms'),
    path('brand/logo.png', public_pages.logo, name='public-logo'),
    path('updates/', release_notes.updates, name='updates'),
    path('notices/', about_view.third_party_notices, name='about-notices'),
    path('skills/', skill_hub_views.hub, name='skills-hub'),
    path('skills/catalog.json', skill_hub_views.catalog_json, name='skills-catalog-json'),
    path('skills/text.json', skill_hub_views.skill_text, name='skills-text-json'),
    path('skills/public.json', skill_hub_views.public_json, name='skills-public-json'),
    path('skills/hub-copy', skill_hub_views.hub_copy, name='skills-hub-copy'),
    path('api/bootstrap', bootstrap_view.bootstrap, name='api-bootstrap'),
    path('api/service-health', service_health.probe, name='service-health'),
    path('account/appearance', appearance_view.update, name='account-appearance'),
    path('account/pane-layouts', appearance_view.pane_layouts, name='account-pane-layouts'),
    path('account/files-preferences', appearance_view.files_preferences, name='account-files-preferences'),
    path('account/bot-order', appearance_view.bot_order_preferences, name='account-bot-order'),
    path('account/template-skills', appearance_view.template_skills_preferences, name='account-template-skills'),
    path('account/getting-started', appearance_view.getting_started_claim, name='account-getting-started'),
    path('api/session/activity', sign_in.activity, name='session-activity'),
    path('api/session/limits', sign_in.session_limits, name='session-limits'),
    path('sw.js', pwa_views.service_worker, name='service-worker'),
    path('manifest.webmanifest', pwa_views.manifest, name='web-manifest'),
    path('api/alerts/key', alert_views.key, name='alerts-key'),
    path('api/alerts/subscribe', alert_views.subscribe, name='alerts-subscribe'),
    path('api/alerts/unsubscribe', alert_views.unsubscribe, name='alerts-unsubscribe'),
    path('api/alerts/history', alert_views.history, name='alerts-history'),
    path('api/alerts/read', alert_views.mark_read, name='alerts-read'),
    path('api/alerts/delete', alert_views.delete, name='alerts-delete'),
    path('api/alerts/delete_all', alert_views.delete_all, name='alerts-delete-all'),
    path('api/alerts/<uuid:event>', alert_views.resolve, name='alerts-resolve'),
    path('accounts/login/', views.PlatformLoginView.as_view(), name='login'),
    path('accounts/second-factor/', sign_in_step.second_factor, name='second-factor'),
    path('accounts/invitation/password/', sign_in_step.password_invitation, name='password-invitation'),
    path('company/security/', security_views.security, name='security'),
    path('company/security/api/', security_views.security_api, name='security-api'),
    path('company/setup/api/', setup_todo_views.setup_todos_api, name='setup-todos-api'),
    path('company/assistant/proposals/<str:token>/', admin_proposal_views.proposal, name='admin-proposal'),
    path('company/assistant/proposals/<str:token>/discard/', admin_proposal_views.proposal_discard,
         name='admin-proposal-discard'),
    path('company/assistant/api/', admin_assistant_views.assistant_api, name='admin-assistant-api'),
    # Each assistant's routines, for their own member only.
    path('company/assistant/skills/', assistant_skill_views.admin_skills, name='admin-assistant-skills'),
    path('company/assistant/routines/', assistant_routine_views.admin_routines, name='admin-assistant-routines'),
    path('company/assistant/routines/<str:identifier>/', assistant_routine_views.admin_routine,
         name='admin-assistant-routine'),
    # ADR 0209 phase 2: the page relays each answered call of an assistant bot; 404 while the setting is off.
    path('company/assistant/call/', assistant_bot_views.admin_call, name='admin-assistant-call'),
    path('company/assistant/bot-state/', assistant_bot_views.admin_state, name='admin-assistant-bot-state'),
    path('company/retention/api/', retention_views.retention_api, name='retention-api'),
    path('company/sign-in-sessions/api/', session_limit_views.session_limits_api, name='session-limits-api'),
    path('account/model/api/', bot_model.model_api, name='bot-model-api'),
    path('account/colleagues/api/', colleagues.colleagues_api, name='colleagues-api'),
    path('company/security/api/<slug:action>/', security_views.security_api_action,
         name='security-api-action'),
    path('company/logo', company_logo.logo, name='company-logo'),
    path('company/people/invite', views.people_invite, name='people-invite'),
    path('company/people/invitations/revoke', views.people_invitation_revoke, name='people-invitation-revoke'),
    path('company/people/roles',views.people_roles,name='people-roles'),
    path('company/model-access',model_access_views.model_access,name='model-access'),
    path('company/people/ownership',views.people_ownership,name='people-ownership'),
    path('company/people/computer-size', computer_sizes.people_computer_size, name='people-computer-size'),
    path('company/people/computer-reset', vm_recovery.people_reset_computer, name='people-computer-reset'),
    path('company/computer-size', computer_sizes.company_computer_size, name='company-computer-size'),
    path('company/activity-settings', activity_settings.company_activity_settings, name='company-activity-settings'),
    path('company/voice-settings', voice_settings.company_voice_settings, name='company-voice-settings'),
    path('api/speech/transcribe', voice_settings.speech_transcribe, name='speech-transcribe'),
    # ADR 0305 slice 2: only the chat edge reaches these routes; scripts/desktop_edge.py refuses them from a browser.
    path('api/speech/speak', voice_settings.speech_speak, name='speech-speak'),
    path('api/speech/stream-session', voice_settings.speech_stream_session, name='speech-stream-session'),
    path('api/speech/stream-finish', voice_settings.speech_stream_finish, name='speech-stream-finish'),
    path('company/activity-view/people', activity_view.company_activity_people, name='company-activity-people'),
    path('company/people/status', views.people_status, name='people-status'),
    # ADR 0133: tenant bot rooms.
    path('company/rooms/create', rooms.room_create, name='room-create'),
    path('company/rooms/join', rooms.room_join, name='room-join'),
    path('company/rooms/leave', rooms.room_leave, name='room-leave'),
    path('company/rooms/delete', rooms.room_delete, name='room-delete'),
    path('company/rooms/remove-member', rooms.room_remove_member, name='room-remove-member'),
    path('company/rooms/add-member', rooms.room_add_member, name='room-add-member'),
    path('company/rooms/invite-bot', rooms.room_invite_bot, name='room-invite-bot'),
    path('company/rooms/accept-bot', rooms.room_accept_bot, name='room-accept-bot'),
    path('company/rooms/decline-bot', rooms.room_decline_bot, name='room-decline-bot'),
    path('company/rooms/remove-bot', rooms.room_remove_bot, name='room-remove-bot'),
    path('company/rooms/instructions', rooms.room_instructions, name='room-instructions'),
    path('company/rooms/bot-profile', rooms.room_bot_profile, name='room-bot-profile'),
    path('company/rooms/snapshot', rooms.room_snapshot, name='room-snapshot'),
    path('company/connector-calls', views.company_connector_calls, name='company-connector-calls'),
    path('company/network-policy', views.hostname_policy_update,
         name='hostname-policy-update'),
    path('company/network-policy/preview', views.network_policy_delta,
         name='network-policy-preview'),
    path('company/network-policy/observe', views.network_observation_start,
         name='network-observation-start'),
    path('company/network-policy/observe/enforce', views.network_observation_enforce,
         name='network-observation-enforce'),
    path('company/network-policy/observe/withdraw', views.network_observation_withdraw,
         name='network-observation-withdraw'),
    path('company/network-policy/observe/report', views.network_observation_report,
         name='network-observation-report'),
    path('company/network-policy/egress-requests/decide', egress_request_views.decide,
         name='egress-request-decide'),
    path('company/model-key', views.model_key_register, name='model-key-register'),
    path('company/model-key/disable', views.model_key_disable, name='model-key-disable'),
    path('company/model-key/rebind', views.model_key_rebind, name='model-key-rebind'),
    path('company/model-key/rename', views.model_key_rename, name='model-key-rename'),
    path('company/model-key/default', views.model_key_default, name='model-key-default'),
    path('company/model-key/delete', views.model_key_delete, name='model-key-delete'),
    path('company/model-selection', views.model_selection_update, name='model-selection-update'),
    path('company/connector-endpoint', views.connector_endpoint_update, name='connector-endpoint-update'),
    path('company/connector-endpoint/test', views.connector_endpoint_test, name='connector-endpoint-test'),
    # ADR 0080 amendment 2026-10-24: the company web search entry and its key.
    path('company/web-search', web_search_views.save, name='web-search-save'),
    path('company/web-search/key', web_search_views.key, name='web-search-key'),
    path('company/web-search/key/remove', web_search_views.remove_key, name='web-search-key-remove'),
    path('company/web-search/key/test', web_search_views.test_key, name='web-search-key-test'),
    path('company/connector/<slug:label>/enable', views.connector_enable, name='connector-enable'),
    path('company/connector/<slug:label>/discover', views.connector_discover, name='connector-discover'),
    path('company/connector/<slug:label>/operations', views.connector_operations, name='connector-operations'),
    path('company/connector/<slug:label>/remove', views.connector_remove, name='connector-remove'),
    path('company/plugin', views.company_plugin_add, name='company-plugin-add'),
    path('company/plugin/<slug:name>/enable', views.company_plugin_enable, name='company-plugin-enable'),
    path('company/plugin/<slug:name>/update', views.company_plugin_update, name='company-plugin-update'),
    path('company/model-endpoint', views.model_endpoint_update, name='model-endpoint-update'),
    path('company/model-endpoint/<uuid:endpoint>/enable', views.model_endpoint_enable, name='model-endpoint-enable'),
    path('company/model-endpoint/<uuid:endpoint>/remove', views.model_endpoint_remove, name='model-endpoint-remove'),
    path('company/model-endpoint/test', views.model_endpoint_test, name='model-endpoint-test'),
    path('company/model-endpoint/tune', views.model_endpoint_tune, name='model-endpoint-tune'),
    path('company/model-endpoint/tune/apply', views.model_endpoint_tune_apply, name='model-endpoint-tune-apply'),
    path('company/model-endpoint/discover', views.model_endpoint_discover, name='model-endpoint-discover'),
    path('accounts/logout/', views.sign_out, name='logout'),
    path('account/apps/', inbound_apps.apps, name='inbound-apps'),
    path('account/apps/api/', inbound_apps.apps_api, name='inbound-apps-api'),
    # The company's members-only apps, and a pane's visit to one of them.
    path('apps/visit', inbound_apps.visit_api, name='inbound-app-visit'),
    path('account/apps/api/<str:action>/', inbound_apps.apps_api_action, name='inbound-apps-api-action'),
    path('account/apps/<uuid:app>/stop', inbound_apps.stop_app, name='inbound-app-stop'),
    path('account/apps/<uuid:app>/rotate', inbound_apps.rotate_app, name='inbound-app-rotate'),
    path('apps/approve/<uuid:pending>', inbound_apps.approve, name='inbound-app-approve'),
    path('company/select/', views.select_company, name='select-company'),
    path('desktop/authorize', views.authorize_desktop, name='desktop-authorize'),
    path('workspace/recover', vm_recovery.recover, name='workspace-recover'),
    path('chat/authorize', views.authorize_chat, name='chat-authorize'),
    path('desktop/frame/', views.desktop_frame, name='desktop-frame'),
    path('pages/frame/', views.page_frame, name='page-frame'),
    path('files/run-frame/', views.html_frame, name='html-frame'),
    # Published interactive pages; the public document and the owner's controls.
    path('p/<str:page_id>/', published_pages.public_page, name='published-page'),
    path('p/<str:page_id>/file', published_pages.public_file, name='published-file'),
    path('p/<str:page_id>/slides', published_pages.public_slides, name='published-slides'),
    path('p/<str:page_id>/version', published_pages.public_version, name='published-version'),
    path('pages/published/api/', published_pages.pages_api, name='published-pages-api'),
    path('pages/published/api/publish', published_pages.publish_api, name='published-page-publish'),
    path('pages/published/api/publish-file', published_pages.publish_file_api, name='published-file-publish'),
    path('pages/published/api/<uuid:page>/<str:action>', published_pages.page_action_api, name='published-page-action'),
    path('pages/company/<uuid:page>', published_pages.company_page_api, name='published-page-company'),
    path('pages/company/<uuid:page>/file', published_pages.company_file, name='published-file-company'),
    path('pages/company/<uuid:page>/slides', published_pages.company_slides, name='published-slides-company'),
    path('pages/company/<uuid:page>/version', published_pages.company_version, name='published-version-company'),
    path('connectors/mcp/<slug:label>/connect', views.mcp_grant_connect, name='mcp-grant-connect'),
    path('connectors/<uuid:grant>/revoke', views.connector_grant_revoke, name='connector-grant-revoke'),
    path('connectors/<uuid:grant>/rename', views.connector_grant_rename, name='connector-grant-rename'),
]
# docs/editions.md (amendment of 2026-11-26): the URL patterns of the web registry, after the open ones; none in the open edition.
urlpatterns += web_extensions.urlpatterns()

# Handles database availability failures from views and authentication middleware.
handler500 = 'control_plane.availability.server_error'
