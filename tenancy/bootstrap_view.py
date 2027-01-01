"""The standalone client's bootstrap (ADR 0084 standalone entry, 2026-09-25).

It returns, as JSON, the data the template home page embeds today, built by the
same code under the same role checks. It adds no data to any member and no
authority: it is an application guard over the authenticated Django session.
"""
import re

from django.conf import settings
from django.http import JsonResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import dateformat, timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from control_plane import build_info
from workspaces.extensions import registry
from workspaces.models import Workspace
from .activity_settings import notice as activity_notice
from .capability_contract import Capability as C
from .company_view import logo_url
from .models import Membership
from .company_control_guards import interactive_pages, page_link_policy
from .published_pages import file_permits, permits as published_pages_permit
from .member_hooks import shell_fields as hook_fields
from .edition_features import snapshot as feature_snapshot
from .voice_settings import shell as voice_shell

SNAPSHOTS = (
    ('connections', 'connections_snapshot'), ('company', 'company_snapshot'),
    ('model_setup', 'model_setup_snapshot'), ('models', 'models_snapshot'),
    ('connector_catalog', 'connector_catalog_snapshot'),
    ('company_plugins', 'company_plugins_snapshot'), ('network', 'network_snapshot'),
    ('groups', 'groups_snapshot'), ('activity', 'activity_snapshot'), ('security', 'security_snapshot'),
    ('rooms', 'rooms_snapshot'), ('voice', 'voice_snapshot'),
)



def saved_pane_layouts(member):
    """ADR 0178: the member's named pane layouts, or none."""
    from .models import PaneLayouts
    row = PaneLayouts.objects.filter(membership=member).only('layouts').first()
    return row.layouts if row is not None and isinstance(row.layouts, list) else []

def current_bundle():
    """The bundle the current web release's shell loads."""
    match = re.search(r"chat-assets/(chat-[\w-]+\.js)", render_to_string('tenancy/chat_assets.html'))
    return match.group(1) if match else ''


def _member(context):
    member = context['selected']
    if member is None:
        return None
    from .appearance_view import (LAYOUT, bot_order, confirm_trash, getting_started_due, interface_mode,
                                  template_skills_done, text_preferences)
    text_size, font = text_preferences(member)
    from .computer_sizes import describe, effective_size
    return {'computer_setup': {'size': describe(effective_size(member)),
                'setup_url': (reverse('home') + '?computer_member=' + str(member.pk)
                              + '&computer_size=large#drawer=settings&tab=people') if member.has_capability(C.SIZES) else None},
            'display_name': context['display_name'], 'role': context['role'],
            'organization': member.organization.name, 'timezone': context['user_timezone'] or '',
            # The standalone header shows the logo the template shows.
            'logo_url': logo_url(context['company_logo']),
            # One wide layout; a stored 'focus' from before is reported as the workspace layout.
            'appearance': {'theme': member.appearance_theme, 'layout': LAYOUT,
                           # The member's text size (a percentage) and font style.
                           'text_size': text_size, 'font': font, 'interface_mode': interface_mode(member),
                           'url': reverse('account-appearance'),
                           # ADR 0178: the member's named pane layouts.
                           'pane_layouts': saved_pane_layouts(member),
                           'pane_layouts_url': reverse('account-pane-layouts'),
                           # ADR 0188 amendment (2026-10-21): whether Files asks before Move to Trash.
                           'confirm_trash': confirm_trash(member),
                           'files_preferences_url': reverse('account-files-preferences'),
                           # The member's own order of their bot list.
                           'bot_order': bot_order(member), 'bot_order_url': reverse('account-bot-order'),
                           'template_skills_done': template_skills_done(member),
                           'template_skills_url': reverse('account-template-skills'),
                           # The page makes a new member's "Getting Started" agent once.
                           'getting_started_due': getting_started_due(member),
                           'getting_started_url': reverse('account-getting-started')}}


def _sign_in_method(request):
    """The member-facing sign-in method of this session: password, or None for any other method. A web extension that
    adds a sign-in method gives its name (``extended``)."""
    from .sign_in import AUTH_METHOD
    return {'password': 'password', 'password_totp': 'password'}.get(request.session.get(AUTH_METHOD))


def _account(request, context):
    member = context['selected']
    return extended('account', {
        'email': request.user.email or request.user.get_username(),
        # How this session signed in, so the page can offer the same way next time on this device.
        'sign_in_method': _sign_in_method(request),
        'memberships': [{'id': str(item.pk), 'organization': item.organization.name,
                         'role': item.get_role_display(), 'selected': member is not None and item.pk == member.pk}
                        for item in context['memberships']],
        'logout_url': reverse('logout'),
        # The one policy page, where this deployment serves it.
        'privacy_url': reverse('public-privacy') if settings.PUBLIC_PRODUCT_PAGES else None,
        'vm_recovery_url': reverse('workspace-recover') if context['workspace'] is not None else None,
        'announcements_url': reverse('announcements-manage') if member and member.has_capability(C.PEOPLE) else None,
    }, context, request)


# The owner confirmed the holder and the year on 2026-10-20.
COPYRIGHT = '\u00a9 2026 Equ Digital Inc.'


def _about(request, context):
    """The About box. The build facts come from the deploy step's file;
    the person, company, and roles come from this session's own selected membership only.
    docs/editions.md: an extension can give the build facts with its own further facts (the part 'about' of
    :func:`extended`)."""
    member = context['selected']
    labels = dict(Membership.Role.choices)
    build = build_info.shown(build_info.read())
    return extended('about', {
        'product': settings.PRODUCT_NAME,
        'description': 'AI assistants that work with your company\u2019s tools under your company\u2019s own controls.',
        'copyright': COPYRIGHT,
        'notices_url': reverse('about-notices') + '?client=standalone',
        'build': build,
        'person': {'name': context['display_name'], 'email': request.user.email or request.user.get_username()},
        'company': member.organization.name if member is not None else None,
        'roles': [labels[role] for role in member.assigned_roles] if member is not None else [],
    }, context, request)


def _model_selection_detail(context):
    """The Models tab's "Technical details" table, as the template renders it.

    Step 4a (2026-10-17): present only when the member has the Models tab,
    which is the template's condition; it is display data and grants nothing.
    """
    if 'models' not in context['company_tabs']:
        return None
    selection = context['model_selection']
    if selection is None or selection.transport != 'endpoint' or selection.created_by is None:
        # ADR 0200: no usable selection is no company model.
        from .model_selection import no_model_text
        return {'default': True, 'text': no_model_text(),
                'revision': selection.revision if selection is not None else None}
    user = selection.created_by.user
    return {'default': False, 'revision': selection.revision, 'transport': selection.get_transport_display(),
            'selected_at': dateformat.format(timezone.localtime(selection.created_at), 'M j, H:i'),
            'selected_by': user.get_full_name() or user.email}


def offered_slots(context):
    """docs/editions.md (amendment of 2026-11-26): the frontend slot entries that the server offers, by slot name.

    A web extension may give a ``bootstrap`` callable. It takes the page context and answers slot names with entry
    identifiers. The context is the bootstrap shell's or the Security page's (``security_views._snapshot``). The entries are merged in registry order, and each identifier shows once. The open edition has no
    web extension, so it offers no entry. This is display data only: the server guards each route and action.
    """
    offered = {}
    for entry in registry('web').entries():
        for slot, ids in (entry['bootstrap'](context) if 'bootstrap' in entry else {}).items():
            listed = offered.setdefault(slot, [])
            listed.extend(key for key in ids if key not in listed)
    return offered


def sign_in_offered():
    """The slot entries that the sign-in page offers: only those of its ``sign-in.option`` slot (frontend/src/auth.tsx).
    The page has no member, so each extension answers with the context None. Display data only."""
    return {slot: ids for slot, ids in offered_slots(None).items() if slot == 'sign-in.option'}


# The place of the entries that an extension puts before each open entry of a part (:func:`extended`).
FIRST = ''


def extended(part, fields, context, request=None):
    """docs/editions.md (amendment of 2026-11-26): ``fields``, the open entries of one part of the bootstrap (account,
    shell or notices) or of a page snapshot, with the entries that the web extensions add.

    A web extension may give a ``bootstrap_fields`` callable. It takes the part, the page context and the request (None
    for the shell), and answers ``(after, entries)`` pairs. The entries go after the open entry ``after``, before each
    open entry when ``after`` is :data:`FIRST`, or at the end when ``after`` is None; an entry with a name that the
    part holds replaces that value in its place. So an extension keeps the order of its entries in the response. The
    open edition has no web extension, so each part has only its open entries. This is display data only: the server
    guards each route and action.
    """
    for entry in registry('web').entries():
        for after, added in (entry['bootstrap_fields'](part, context, request) if 'bootstrap_fields' in entry else ()):
            if after is None:
                fields.update(added)
                continue
            items = list(fields.items())
            at = 0 if after == FIRST else [name for name, _ in items].index(after) + 1
            fields = dict(items[:at] + list(added.items()) + [item for item in items[at:] if item[0] not in added])
    return fields


def _shell(context):
    member = context['selected']
    workspace = context['workspace']
    return extended('shell', {
        # docs/editions.md: the feature groups of extensions that this edition offers; display data only.
        'features': feature_snapshot(),
        # docs/editions.md (amendment of 2026-11-26): the frontend slot entries that this edition offers; display data only.
        'extensions': {'offered': offered_slots(context)},
        'chat': bool(settings.BOT_CHAT_CONFIGURED and workspace is not None
                     and workspace.observed_state not in (Workspace.State.DELETED, Workspace.State.SUSPENDED)),
        # ADR 0097: whether this deployment runs the alert notifier.
        'alerts': bool(settings.ALERT_NOTIFIER_SOCKET),
        'desktop': context['computers_snapshot']['desktop'],
        # ADR 0133: every active member may open the Rooms drawer.
        'rooms': context.get('rooms_snapshot') is not None,
        # ADR 0224: whether the chat page runs a bot's interactive page; display data only.
        'pages': bool(member is not None and interactive_pages(member.organization)),
        # ADR 0224: company link policy for clickable dashboard links; display data only.
        'page_links': page_link_policy(member) if member is not None else None,
        # Whether a member may publish a shown page at a public link; display data only.
        'page_publishing': bool(member is not None and published_pages_permit(member)),
        # ADR 0280: whether a member may share a shown file that is not a page; display data only.
        'file_sharing': bool(member is not None and file_permits(member)),
        # docs/editions.md: the member entries that the hooks of an extension add (tenancy/member_hooks.py).
        **hook_fields(member),
        # ADR 0305: the browser voices that read-aloud may use; display data only.
        'voice': voice_shell(member),
        # ADR 0155: the administrative assistant's rail entry.
        'admin_assistant': bool(context.get('admin_assistant')),
        # ADR 0209 phase 2: the page relays the assistant bots' answered calls.
        'assistant_bots': bool(context.get('assistant_bots')),
        # ADR 0178: every member sees what activity viewers see of them, and never who viewed.
        'activity_notice': activity_notice(member.organization) if member is not None else None,
        # The capabilities home_context already read; no second membership and role query.
        'activity': bool(member is not None and C.ACTIVITY in context['company_capabilities']),
        'settings': context['can_open_settings'], 'company_tabs': context['company_tabs'],
        'company_tab_labels': dict(context['company_tab_items']),
        'company_tab': context['company_tab'], 'models_task': context['models_task'],
        'models_current_label': context.get('models_current_label', ''),
        'models_review_label': context.get('models_review_label', ''),
        'model_selection_available': context['model_selection_available'],
        'model_selection_detail': _model_selection_detail(context),
        'mcp_write_approvals': ({'list': reverse('mcp-write-approvals'), 'decide': reverse('mcp-write-decide'),
                                 'forget': reverse('mcp-write-forget'), 'mark_read': reverse('mcp-write-mark-read')}
                                if context['mcp_write_approvals'] else None),
    }, context)


def _start_computer(request, context):
    """True once after an interactive sign-in, when a company is selected.

    The page then asks the existing Files start route, which checks the owner, admission, audit and
    capacity, and does not restart an awake or starting computer. A reload finds the mark gone.
    The mark stays until a company is selected. It grants nothing.
    """
    from .sign_in import START_COMPUTER
    member, desktop = context['selected'], context['computers_snapshot']['desktop']
    if member is None or not request.session.pop(START_COMPUTER, False):
        return False
    return bool(settings.BOT_CHAT_CONFIGURED and desktop['configured'] and desktop['provisioned']
                and not desktop['locked_down'])


@never_cache
@require_GET
def bootstrap(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'signed-out', 'login_url': reverse('login')}, status=401)
    from .views import home_context
    context = home_context(request)
    from .announcements import owner_context
    return JsonResponse({
        'schema': 1,
        'announcements': {'feed_url': reverse('announcements-active'), 'dismiss_url': reverse('announcements-dismiss'),
                          'context': owner_context(member=context['selected']) if context['selected'] else ''},
        'bundle': current_bundle(),
        'member': _member(context),
        'account': _account(request, context),
        'about': _about(request, context),
        'shell': _shell(context),
        'start_computer': _start_computer(request, context),
        'notices': extended('notices', {'connector': context['connector_notice'], 'settings': context['settings_notice'],
                                        'rooms': context['room_notice'], 'network': context['network_notice'],
                                        'connector_result': context['connector_result']}, context),
        'snapshots': {name: context[key] for name, key in SNAPSHOTS if context.get(key) is not None},
    })
