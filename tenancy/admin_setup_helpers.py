"""An internal change setup helpers of the website assistant: the MCP connector read and tools
choice, the cursor pages, and the network address grant candidate of the egress policy.

docs/editions.md: these helpers are open, so Community connector and egress policy editing work. An admin tool kind
may add fields to the connector read (its advisor ``connector_read``).
"""
import base64
import json
import ipaddress
from copy import deepcopy

from django.core.exceptions import ValidationError

from .admin_commands import AdminCommandError, Failure
from .models import Connector


def connector(member, label, revision=None):
    from .connector_endpoints import current_connector
    record = current_connector(member.organization, label)
    if record is None or record.kind != Connector.Kind.MCP or record.removed:
        raise AdminCommandError(Failure.NOT_FOUND)
    if revision is not None and record.revision != revision:
        raise AdminCommandError(Failure.STALE_REVISION)
    return record


def page(items, revision, cursor=None, size=16):
    offset = 0
    if cursor is not None:
        try:
            parsed = json.loads(base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4)))
            if (type(parsed) is not dict or set(parsed) != {'revision', 'offset'}
                    or type(parsed['revision']) is not int or type(parsed['offset']) is not int
                    or not 0 <= parsed['offset'] <= len(items)):
                raise ValueError
            if parsed['revision'] != revision:
                raise AdminCommandError(Failure.STALE_REVISION)
            offset = parsed['offset']
        except (ValueError, TypeError, UnicodeError):
            raise AdminCommandError(Failure.INVALID_ARGUMENTS) from None
    result = {'rows': items[offset:offset + size], 'total': len(items)}
    if offset + size < len(items):
        result['cursor'] = base64.urlsafe_b64encode(json.dumps({'revision': revision, 'offset': offset + size}).encode()).decode().rstrip('=')
    return result


def connector_view(member, label, cursor=None, include_schemas=False):
    record = connector(member, label)
    from .admin_commands import admin_kinds
    tools = []
    for raw in record.tools:
        tool = {key: deepcopy(value) for key, value in raw.items() if key != 'input_schema' or include_schemas}
        tool['description'] = tool.get('description', '')[:256]
        tools.append(tool)
    metadata = page(tools, record.revision, cursor, size=4 if include_schemas else 16)
    return {'label': record.label, 'revision': record.revision, 'route': record.route,
            'origin': record.origin, 'path': record.path, 'enabled': record.enabled,
            'protocol_revision': record.protocol_revision, 'operations': list(record.operations),
            'effects': dict(record.effects), 'tools': metadata['rows'], 'tool_count': metadata['total'],
            **({'cursor': metadata['cursor']} if 'cursor' in metadata else {}),
            'suspended': list(record.suspended),
            **{key: value for kind in admin_kinds() if 'connector_read' in kind.get('advisors', {})
               for key, value in kind['advisors']['connector_read'](member).items()}}


def tools_preview(member, record, changes):
    from .connector_endpoints import _mcp_operations
    if not record.tools:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Discover this connector before selecting tools.')
    try:
        _mcp_operations(record, changes['operations'], changes['effects'], record.label)
    except ValidationError:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Select only discovered, offerable tools and supported effects.') from None
    return {'target': {'name': f'connector {record.label}'},
            'before': {'tools': [{'name': op, 'effect': record.effects.get(op, 'read')} for op in sorted(record.operations)]},
            'after': {'tools': [{'name': op, 'effect': changes['effects'][op]} for op in changes['operations']]},
            'warning': 'These tools become available to the connector audience using each member’s own credentials.',
            'consequence': 'Agents follow the confirmed tool set within a few minutes.'}


def address_candidate(member, call):
    from .admin_command_service import _team, _network_fields, _expected
    from .hostname_policy import current_hostname_policy
    from .network_delta import candidate_document, policy_delta, confirm_token, refusal_message
    from .address_policy import _key
    document = current_hostname_policy(member.organization)
    if document is None:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Save a network policy on the Network tab first.')
    _expected(document.revision, call)
    team = _team(member.organization_id, call.arguments['target'])
    fields = _network_fields(document)
    before = fields['team_address_grants'].get(str(team.pk), [])
    rules = {_key(rule): rule for rule in before}
    changes = call.arguments['changes']
    from django.conf import settings
    from workspaces.network_platform_ranges import platform_ranges
    from workspaces.hostname_policy import HostnamePolicyError
    try:
        excluded = [ipaddress.ip_network(cidr) for cidr in platform_ranges(tuple(settings.NETWORK_PLATFORM_RANGES))]
        for rule in changes['add']:
            network = ipaddress.ip_network(rule['cidr'])
            if any(network.version == blocked.version and network.overlaps(blocked) for blocked in excluded):
                raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'This grant overlaps an excluded platform address range.')
    except HostnamePolicyError:
        raise AdminCommandError(Failure.UNAVAILABLE) from None
    rules.update({_key(rule): rule for rule in changes['add']})
    for rule in changes['remove']:
        rules.pop(_key(rule), None)
    after = [rules[key] for key in sorted(rules)]
    if after:
        fields['team_address_grants'][str(team.pk)] = after
    else:
        fields['team_address_grants'].pop(str(team.pk), None)
    try:
        result = policy_delta(member.organization, candidate_document(member.organization, **fields))
    except ValidationError:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'The address grant cannot be applied to this policy.') from None
    if result['refused']:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, refusal_message(result))
    return document, fields, result, confirm_token(result), team.name, before, after
