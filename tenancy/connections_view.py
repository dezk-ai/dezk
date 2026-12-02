"""Credential-free page data for the member's personal Connections drawer.

The home view selects the member and grants; action views reauthorize every POST.
This serializer grants no authority and never includes custody or token material.
An extension may add its own providers, fields and history hints (``connections.snapshot``,
workspaces/extensions.py); the open drawer lists the company's MCP servers only.
"""
from django.urls import reverse

from control_plane.web_extensions import url
from workspaces.extensions import around


def grant_row(row):
    """One connection of an MCP server in the drawer. An extension may give its own fields of each connection
    (``connections.snapshot``)."""
    return {
        'id': str(row.pk), 'label': row.label, 'name': row.connection_label,
        'account': row.account, 'status': row.status, 'offered': row.offered,
        'rename': reverse('connector-grant-rename', args=[row.pk]),
        'revoke': reverse('connector-grant-revoke', args=[row.pk]),
    }


def connections_snapshot(context):
    return around('connections.snapshot', _snapshot)(context)


def _snapshot(context):
    providers = []
    for item in context['mcp_connectors']:
        providers.append({
            'id': item['label'], 'name': item['label'], 'kind': 'mcp', 'enabled': item.get('enabled', True),
            'unavailable_reason': item.get('unavailable_reason', ''),
            'connect_unavailable_reason': item.get('connect_unavailable_reason', ''),
            'origin': item['origin'], 'operations': item['operations'], 'personal': item['per_user'],
            'revision': item.get('revision'),
            # A personal server connects with a pasted key. An extension that serves other connect routes gives
            # their links (``connections.snapshot``).
            'connect': url('mcp-grant-connect', item['label'])
                       if item['per_user'] and item.get('enabled', True) and not item.get('connect_unavailable_reason') else None,
            'grants': [grant_row(g) for g in item['grants']],
        })
    return {
        'selected': context['selected'] is not None,
        'member': str(context['selected'].pk) if context['selected'] is not None else None,
        'refresh': reverse('settings-panel-data', args=['connections']),
        'slots': context['connection_slots'],
        'providers': providers,
        'mcp_budget': context.get('mcp_budget'),
        'history': [{'provider': g.get_provider_display(), 'account': g.account, 'status': g.get_status_display(),
                     'hint': '', 'at': g.granted_at.isoformat()} for g in context['connector_history']],
    }
