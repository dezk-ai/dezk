"""Company MCP connector registration and company plugin management views."""
import json
from django.conf import settings
from django.core.exceptions import ValidationError
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from workspaces.errors import ProviderDenied
from .models import Connector, Team
from .connector_grants import grant_binding, mcp_token_socket
from .connector_endpoints import KINDS_KNOWN, connector_summaries, credential_mode_choices, current_connector, describe_connector_test, discover_connector, kind_choices, last_connector_test, register_connector, remove_connector, set_connector_enabled, set_connector_operations, test_connector_endpoint, trust_store_choices
from .capability_contract import Capability as C
from .teams import team_names
from .view_session import selected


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
        from . import views as _views
        try:
            _views.custody({'action': 'retire', 'handle': str(grant.handle),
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
