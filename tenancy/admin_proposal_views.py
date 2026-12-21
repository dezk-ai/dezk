"""ADR 0155: the website page where an administrator reviews and confirms one
proposal the administrative assistant prepared.

Only the proposal's initiating administrator sees it; anyone else gets a 404.
A confirmation is a POST under /company/, so it needs CSRF and a signed-in
session; ADR 0098 (2026-10-30) removed the recent sign-in check. The model has
no route to this page's POST. Application guards, not boundaries.

The owner (2026-10-23, ADR 0155 amendment "Inline confirmation"): the Admin
assistant's chat card asks this same view for JSON. A GET answers the same
preview values that the page renders, built from the stored proposal; a POST
runs the same checks and the same confirmation. Only the format differs.
"""
from contextlib import nullcontext

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import recent_sign_in
from .admin_command_service import KeyInputRefused, MembershipPrincipal, TypedConfirmationRefused, confirm, discard, execute
from .admin_commands import _ACTION_CODE, Action, AdminCommandError, Failure, _added, _added_map, _kinds, message as failure_message
from .views import selected

TITLES = {
    'invite_members': 'Invite members',
    'revoke_invitation': 'Revoke an invitation',
    'set_group_models': "Change a group's models",
    'set_company_model': 'Change the company model',
    'set_member_status': 'Change a member status',
    'set_member_roles': "Change a member's roles",
    'save_group': 'Change a group',
    'set_connector': 'Change a connector',
    'set_plugin': 'Change a plugin',
    'set_skill_state': 'Change a skill',
    'set_network_hosts': 'Change network access',
    'set_network_addresses': 'Change group IP endpoint access',
    'set_connector_tools': 'Change enabled connector tools',
    'register_connector': 'Add an MCP server',
    'discover_connector_tools': 'Discover the tools of an MCP server',
    'create_announcement': 'Create an announcement',
    'edit_announcement': 'Change an announcement',
    'cancel_announcement': 'Cancel an announcement',
    'end_announcement': 'End an announcement now',
    'set_model_rate': "Change the company's price for a model",
    'add_model': 'Add a company model',
    'apply_model_tuning': 'Apply tuned model settings',
    'set_model_limits': 'Change model limits',
    'set_model_status': 'Change model status',
}
LABELS = {
    'invite': 'Invite', 'role': 'Role', 'expires_days': 'Invitation expires after', 'expires_hours': 'Invitation expires after',
    'allowed_models': 'Allowed models', 'default_model': 'Default model', 'transport': 'Model transport',
    'local_model': 'Local model', 'endpoint': 'Endpoint',
    'status': 'Status', 'roles': 'Roles', 'name': 'Name', 'members': 'Members', 'model': 'Model',
    'enabled': 'Enabled', 'audience_names': 'Who can use it', 'state': 'State', 'hosts': 'Hosts',
    'addresses': 'IP endpoint grants', 'tools': 'Enabled tools', 'origin': 'Server origin',
    'path': 'Endpoint path', 'authentication': 'Authentication',
    'group': 'Group', 'revision': 'Saved revision',
    'title': 'Title', 'message': 'Text', 'importance': 'Importance', 'start': 'Start', 'end': 'End',
    'popup': 'Popup', 'repeat': 'Popup repeats',
    'rates': 'Price per million tokens', 'provider': 'Provider', 'base_url': 'Server URL',
    'context_tokens': 'Context window', 'max_output_tokens': 'Maximum response',
    'strict_tool_rules': 'Strict tool rules', 'check_ending': 'Check before ending', 'x_search': 'Built-in X search',
    'skill_list': 'Skill list', 'effort': 'Effort', 'cache_warmup': 'Cache warm-up', 'reads_images': 'Reads images',
}
RECEIPTS = {
    'pending': 'Saved. Agents follow it within a few minutes.',
    'next_turn': 'Saved. Agents answer with this model from their next turn.',
    'announcement': 'Saved. Open apps show the change within about 15 seconds.',
    'announcement_draft': 'Saved as a draft. Members do not see a draft.',
    'announcement_upcoming': 'Scheduled. Members see it from its start.',
}
HIDDEN = {Failure.NOT_FOUND, Failure.INVALID_ARGUMENTS, Failure.NOT_PERMITTED}
# These setup forms use normal website confirmation without invoking the optional assistant. docs/editions.md: the
# open edition has none; an admin tool kind names the actions that it adds.
WEBSITE_CONFIRMATIONS = _added('WEBSITE_CONFIRMATIONS', str)
# docs/editions.md: the session values that an applied action of an admin tool kind sets, so that the Admin page
# shows its outcome: {action: (session key, outcome field, settings tab)}. The open edition has none.
CONFIRMED_SESSION = _added_map('CONFIRMED_SESSION', str)
# docs/editions.md: the actions whose confirmation needs a login from the authenticated request. The code of the admin
# tool kind (`confirm_login`) gives it in the transaction of the confirmation. The open edition has none.
CONFIRM_LOGINS = _added('CONFIRM_LOGINS', str)
# docs/editions.md: the flags of the card that an admin tool kind adds, {card field: (action, outcome state, page
# heading)}. A flag is true when a proposal of the action has an outcome with that state, and the applied page then
# shows the heading in place of "Done.". The open edition has none.
APPLIED_FLAGS = _added_map('APPLIED_FLAGS', str)
# ADR 0209 section 4: the mark of a proposal prepared after workspace content, and the warning of
# its typed confirmation. Fixed text; the page never shows the content itself.
# ADR 0209: the labels of the server's outside-content kinds, phase 1 and the computer's in phase 2.
from .assistant_skills import KIND_LABELS as OUTSIDE_LABELS  # noqa: E402
TYPED_WARNING = 'That content can tell the assistant what to propose.'


def _outside(preview):
    """The plain kinds of workspace content a marked proposal was prepared after, or an empty list."""
    kinds = preview.get('outside_content')
    if not isinstance(kinds, list):
        return []
    return [OUTSIDE_LABELS[kind] for kind in kinds if kind in OUTSIDE_LABELS]


def _typed(action, preview):
    """The phrase a marked proposal needs, or ''. A stored phrase of an action that no longer needs one
    (a price change before an internal issue) is ignored, as the service ignores it."""
    from .admin_command_service import TYPED_PHRASES
    phrase = preview.get('typed_confirmation') if _outside(preview) else None
    return phrase if phrase and TYPED_PHRASES.get(action) == phrase else ''


def _kind_code(action):
    """docs/editions.md: the code of the admin tool kind that adds the proposal action ``action``, or None for an
    open action. The code may give ``proposal_text(key, value)`` and ``proposal_target(target)``, the page texts of
    its own fields and targets, or None for the open text."""
    try:
        member = Action(action)
    except ValueError:
        return None
    return _kinds(member) if member in _ACTION_CODE else None


def _text(key, value, code=None):
    given = None if code is None or not hasattr(code, 'proposal_text') else code.proposal_text(key, value)
    if given is not None:
        return given
    if key == 'expires_days':
        return f'{value} days'
    if key == 'expires_hours':
        return f'{value} hours'
    if key == 'rates':
        if not isinstance(value, dict):
            # The company has no own price: its default rates apply, or none (the consequence line says which).
            return 'No company price'
        usd = lambda micro: '$' + f'{micro / 1_000_000:,.6f}'.rstrip('0').rstrip('.') if micro % 10_000 else f'${micro / 1_000_000:,.2f}'
        return (f"{usd(value['input'])} in · {usd(value['output'])} out · {usd(value['cache_read'])} cache read · "
                f"{usd(value['cache_write'])} cache write")
    if key in ('context_tokens', 'max_output_tokens') and isinstance(value, int):
        return f'{value:,} tokens'
    if key == 'skill_list' and isinstance(value, str):
        return {'described': 'Full list', 'matches': 'Names plus matches'}.get(value, value)
    if key == 'effort' and value == '':
        return 'Model default'
    if key in ('strict_tool_rules', 'check_ending', 'x_search', 'cache_warmup', 'reads_images') and isinstance(value, bool):
        return 'On' if value else 'Off'
    if key == 'provider' and isinstance(value, str):
        return {'anthropic': 'Anthropic', 'openai': 'OpenAI', 'openai_compatible': 'OpenAI-compatible',
                'ollama': 'Ollama', 'llama-server': 'llama.cpp (llama-server)'}.get(value, value)
    if key == 'roles' and isinstance(value, list):
        from .models import Membership
        labels = dict(Membership.Role.choices)
        return ', '.join(labels.get(role, role) for role in value) or 'None'
    if key in ('state', 'status') and isinstance(value, str):
        return value.replace('_', ' ').capitalize()
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    if value is None or value == '':
        return 'Not set' if key != 'allowed_models' else 'Company catalog'
    if key == 'addresses' and isinstance(value, list):
        return '; '.join(f"{r['cidr']} {r['protocol'].upper()} {r['port_start']}–{r['port_end']}" for r in value) or 'None'
    if key == 'tools' and isinstance(value, list):
        return ', '.join(f"{tool['name']} ({tool['effect']})" for tool in value) or 'None'
    if isinstance(value, list):
        return ', '.join(str(item) for item in value) or 'None'
    return str(value)


def _when(value):
    """An expiry as `18:03 UTC on 12 October 2026`."""
    from datetime import datetime, timezone
    try:
        moment = datetime.fromisoformat(value).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return ''
    return f'{moment:%H:%M} UTC on {moment.day} {moment:%B %Y}'


def _rows(preview):
    from .edition_text import text
    code = _kind_code(preview.get('action'))
    labels = {**LABELS, **text('admin.proposal_labels')}
    before, after = preview.get('before') or {}, preview.get('after') or {}
    if (preview.get('action') == 'set_model_limits'
            and isinstance(before.get('models'), list) and isinstance(after.get('models'), list)):
        rows = []
        multi = len(after['models']) > 1
        for prev, nxt in zip(before['models'], after['models'], strict=False):
            if not isinstance(prev, dict) or not isinstance(nxt, dict):
                continue
            prefix = f"{nxt.get('name', nxt.get('model', ''))} · " if multi else ''
            for field in ('context_tokens', 'max_output_tokens'):
                if field in nxt:
                    rows.append({'label': f'{prefix}{labels[field]}',
                                 'before': _text(field, prev.get(field), code) if field in prev else '',
                                 'after': _text(field, nxt.get(field), code),
                                 'before_tools': None, 'after_tools': None})
        return rows
    keys = [key for key in after if key in labels] + [key for key in before if key in labels and key not in after]
    return [{'label': labels[key], 'before': _text(key, before.get(key), code) if key in before else '',
             'after': _text(key, after.get(key), code) if key in after else '',
             'before_tools': before.get(key) if key == 'tools' else None,
             'after_tools': after.get(key) if key == 'tools' else None} for key in keys]


def _target(preview):
    target = preview.get('target') or {}
    code = _kind_code(preview.get('action'))
    given = None if code is None or not hasattr(code, 'proposal_target') else code.proposal_target(target)
    if given is not None:
        return given
    if 'name' in target:
        return target['name']
    if 'model' in target:
        return target['model']
    return ''


DISCARDED = 'You discarded this proposal. Nothing was changed.'
# The values that the chat card receives: the page's own values, never model text outside the stored proposal.
CARD_FIELDS = ('title', 'target', 'rows', 'show_before', 'reason', 'consequence', 'warning', 'delta', 'notice',
               *APPLIED_FLAGS, 'uncertain', 'state', 'expires_at', 'message', 'saved', 'invited', 'links',
               'emailed', 'outside', 'typed_phrase', 'typed_warning', 'key_entry')


def _wants_json(request):
    return 'application/json' in request.headers.get('Accept', '')


def _values(receipt, *, links=(), emailed=(), message=''):
    """The review values of one stored proposal, for the page and the chat card alike."""
    preview = receipt['preview']
    outcome = receipt.get('outcome') or {}
    if receipt['state'] == 'refused' and not message:
        message = outcome.get('detail') or failure_message(Failure(outcome['failure']))
    if receipt['state'] == 'expired' and not message:
        message = DISCARDED if outcome.get('discarded') else failure_message(Failure.EXPIRED)
    rows = _rows(preview)
    from .edition_text import text
    title = TITLES.get(preview.get('action')) or text('admin.proposal_titles').get(preview.get('action'),
                                                                                   'Administrative change')
    if preview.get('action') == 'save_group' and 'group' not in (preview.get('target') or {}):
        title = 'Create a group'
    flags = {field: receipt['action'] == action and outcome.get('state') == state
             for field, (action, state, _) in APPLIED_FLAGS.items()}
    saved = RECEIPTS.get(outcome.get('publication'), '')
    if receipt['state'] == 'applied' and outcome.get('key_name'):
        saved = (saved + ' ' if saved else '') + f'Saved API key "{outcome["key_name"]}".'
    return {
        'title': title, 'target': _target(preview),
        # A new thing has no current value, so the page shows no "Now" column.
        'rows': rows, 'show_before': any(row['before'] for row in rows),
        'reason': preview.get('reason', ''), 'consequence': preview.get('consequence', ''),
        'warning': preview.get('warning', ''), 'delta': preview.get('delta', ''),
        # ADR 0208: the notice as members see it; the template escapes every value.
        'notice': preview.get('notice') if isinstance(preview.get('notice'), dict) else None,
        **flags, 'done': next((APPLIED_FLAGS[field][2] for field, flag in flags.items() if flag), 'Done.'),
        'uncertain': outcome.get('failure') == Failure.UNKNOWN_OUTCOME.value,
        'state': receipt['state'], 'expires_at': _when(receipt['expires_at']), 'message': message,
        'saved': saved, 'invited': outcome.get('invited', []),
        'links': links, 'emailed': emailed,
        'outside': _outside(preview),
        'typed_phrase': _typed(receipt['action'], preview),
        'typed_warning': TYPED_WARNING,
        'key_entry': (preview.get('key_entry')
                      if receipt['state'] == 'pending' and isinstance(preview.get('key_entry'), dict) else None),
        'discarded': bool(receipt['state'] == 'expired' and outcome.get('discarded')),
    }


def _page(request, receipt, *, status=200, links=(), emailed=(), message=''):
    values = _values(receipt, links=links, emailed=emailed, message=message)
    if _wants_json(request):
        card = {key: values[key] for key in CARD_FIELDS}
        card['state'] = 'discarded' if values['discarded'] else values['state']
        card['links'], card['emailed'], card['invited'] = list(links), list(emailed), list(values['invited'])
        response = JsonResponse(card, status=status)
    else:
        response = render(request, 'tenancy/admin_proposal.html', values, status=status)
    response['Referrer-Policy'] = 'same-origin'
    return response


def _deliver(request, issued):
    """Email each new invitation; a link that was not emailed is shown once."""
    from .enrollment import InvitationDeliveryDenied, email_invitation
    links, emailed = [], []
    for invitation, secret in issued:
        from .invitations import invitation_path
        url = request.build_absolute_uri(invitation_path(secret))
        if settings.PILOT_INVITATION_EMAIL:
            try:
                email_invitation(invitation, url)
            except InvitationDeliveryDenied:
                pass
            else:
                emailed.append(invitation.email)
                continue
        links.append({'email': invitation.email, 'url': url})
    return links, emailed


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def proposal(request, token):
    member = selected(request)
    if member is None:
        raise Http404
    principal = MembershipPrincipal(member)
    try:
        receipt = execute(principal, {'schema': 1, 'operation': 'admin.result', 'arguments': {'proposal': token}})
    except AdminCommandError as error:
        if error.code in HIDDEN:
            raise Http404 from None
        raise
    if not settings.ADMIN_ASSISTANT_ENABLED and receipt['action'] not in WEBSITE_CONFIRMATIONS:
        raise Http404
    if request.method == 'GET':
        return _page(request, receipt)
    # ADR 0209: only a marked high-risk proposal takes the typed phrase; for any other it is an unknown field.
    typed_required = bool(_typed(receipt['action'], receipt['preview']))
    key_entry_allowed = (receipt['state'] == 'pending' and receipt['action'] == Action.ADD_MODEL.value
                         and isinstance(receipt['preview'].get('key_entry'), dict))
    allowed_fields = {'csrfmiddlewaretoken', *(('typed_confirmation',) if typed_required else ()),
                      *(('api_key', 'api_key_name') if key_entry_allowed else ())}
    if set(request.POST) - allowed_fields:
        return _page(request, receipt, status=400, message=failure_message(Failure.INVALID_ARGUMENTS))
    typed = request.POST.get('typed_confirmation') if typed_required else None
    key_input = ({'secret': request.POST.get('api_key', ''), 'name': request.POST.get('api_key_name', '')}
                 if key_entry_allowed and request.POST.get('api_key', '').strip() else None)
    if receipt['action'] == Action.SET_MEMBER_ROLES.value and not recent_sign_in.is_recent(request):
        # CASA 2.4.1: a role change needs a recent sign-in, as on the People page; nothing is applied.
        return recent_sign_in.refusal(request, request.path)
    try:
        stepped = receipt['action'] in CONFIRM_LOGINS
        with transaction.atomic() if stepped else nullcontext():
            # Only this authenticated adapter may supply identity.
            login = _kinds(Action(receipt['action'])).confirm_login(request, member, token, receipt) if stepped else None
            receipt, issued = confirm(principal, token, login=login, typed=typed, key_input=key_input)
    except (TypedConfirmationRefused, KeyInputRefused) as error:
        return _page(request, receipt, status=400, message=str(error))
    except AdminCommandError as error:
        if error.code in HIDDEN:
            raise Http404 from None
        return _page(request, receipt, status=503, message=str(error))
    finally:
        if key_input is not None:
            key_input['secret'] = ''
    if receipt['action'] in CONFIRMED_SESSION and receipt['state'] == 'applied':
        # The Admin page shows this for the administrator to confirm, as its own search does.
        key, field, tab = CONFIRMED_SESSION[receipt['action']]
        request.session[key] = receipt['outcome'][field]
        request.session['settings_tab'] = tab
    links, emailed = _deliver(request, issued)
    return _page(request, receipt, links=links, emailed=emailed)


@never_cache
@login_required
@require_http_methods(['POST'])
def proposal_discard(request, token):
    """The owner (2026-10-23): close a pending proposal without applying it.
    Only its initiating administrator reaches it; anyone else gets a 404. It
    needs the CSRF token and changes no setting."""
    member = selected(request)
    if member is None:
        raise Http404
    if set(request.POST) - {'csrfmiddlewaretoken'}:
        raise Http404
    try:
        principal = MembershipPrincipal(member)
        if not settings.ADMIN_ASSISTANT_ENABLED:
            saved = execute(principal, {'schema': 1, 'operation': 'admin.result', 'arguments': {'proposal': token}})
            if saved['action'] not in WEBSITE_CONFIRMATIONS:
                raise Http404
        receipt = discard(principal, token)
    except AdminCommandError as error:
        if error.code in HIDDEN:
            raise Http404 from None
        raise
    if not _wants_json(request):
        return redirect('admin-proposal', token=token)
    return _page(request, receipt)
