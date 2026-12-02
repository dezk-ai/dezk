"""Closed activation for connector reads as host tools, default off.

This mirrors the browser tool gate of ADR 0030: configuration alone never turns the
tools on. Activation requires the dispatch binding to match the configured owner,
generation, and run exactly, and requires the launcher to supply live trusted
objects. A socket path in a configuration file is not a running service, and a
grant handle in a configuration file is not a resolvable grant, so neither is
accepted as evidence that the connector chain is present.

Nothing here grants provider authority. The connector service, the custody process
and the authority service each deny on their own.
"""
import re

from .firecracker import ProviderDenied
from .identifiers import canonical_uuid
from .mcp_tools import EFFECT_CLASSES, declaration, tool_checked, tool_name

CONFIGURATION_FIELDS = frozenset({'enabled', 'provider', 'socket', 'owner', 'generation', 'run',
                                  'grant_handle', 'grant_version'})
# ADR 0077 step two: a remote MCP connector's entry names the connector's
# label, the offered tool records and their effect classes; its grant is the
# subject's bearer token for the label, or none for a `none` registration.
MCP_PROVIDER = 'mcp'
MCP_FIELDS = CONFIGURATION_FIELDS | {'label', 'tools', 'effects'}


def _uuid(value, what):
    return canonical_uuid(value, ProviderDenied, f'Invalid connector tool {what}.')


def connector_tool_configuration(value):
    """Validate the closed configuration; absent or disabled is the default.

    docs/editions.md: the core checks a remote MCP connector's entry. An entry of another provider is checked by
    the host calls of its connector kind; the core refuses it."""
    if value is None:
        return {'enabled': False}
    if isinstance(value, dict) and value.get('provider') == MCP_PROVIDER and value.get('enabled') is True:
        return mcp_tool_configuration(value)
    if (not isinstance(value, dict) or set(value) - CONFIGURATION_FIELDS - {'operations'}
            or value.get('enabled') is True or set(value) - {'enabled'} and value.get('enabled') is not False):
        raise ProviderDenied('Invalid connector tool configuration.')
    return {'enabled': False}


def mcp_tool_configuration(value):
    """The closed configuration of one remote MCP connector's tools for a turn."""
    if not isinstance(value, dict) or set(value) != MCP_FIELDS or value.get('enabled') is not True:
        raise ProviderDenied('Invalid connector tool configuration.')
    if not isinstance(value['socket'], str) or not value['socket']:
        raise ProviderDenied('Invalid connector tool socket.')
    owner = value['owner']
    if not isinstance(owner, dict) or set(owner) != {'tenant', 'subject', 'workspace'}:
        raise ProviderDenied('Invalid connector tool owner.')
    if type(value['generation']) is not int or value['generation'] < 1:
        raise ProviderDenied('Invalid connector tool generation.')
    label = value['label']
    if not isinstance(label, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', label):
        raise ProviderDenied('Invalid connector tool label.')
    if (value['grant_handle'] is None) != (value['grant_version'] is None):
        raise ProviderDenied('Invalid connector tool grant.')
    grant = None
    if value['grant_handle'] is not None:
        if type(value['grant_version']) is not int or value['grant_version'] < 1:
            raise ProviderDenied('Invalid connector tool grant version.')
        grant = {'handle': _uuid(value['grant_handle'], 'grant handle'), 'grant_version': value['grant_version']}
    tools = value['tools']
    if not isinstance(tools, list) or not tools or len(tools) > 256:
        raise ProviderDenied('Invalid connector tool operations.')
    tools = [tool_checked(tool) for tool in tools]
    names = [tool['name'] for tool in tools]
    if len(set(names)) != len(names) or any(not tool['offerable'] for tool in tools):
        raise ProviderDenied('Invalid connector tool operations.')
    effects = value['effects']
    if (not isinstance(effects, dict) or set(effects) != set(names)
            or any(effect not in EFFECT_CLASSES for effect in effects.values())):
        raise ProviderDenied('Invalid connector tool effect classes.')
    return {'enabled': True, 'provider': MCP_PROVIDER, 'label': label, 'socket': value['socket'],
            'owner': {key: _uuid(owner[key], 'owner') for key in ('tenant', 'subject', 'workspace')},
            'generation': value['generation'], 'run': _uuid(value['run'], 'run'),
            'grant': grant, 'tools': tools, 'effects': dict(effects)}


def native_mcp_tools(value, binding, *, protocol_version):
    """ADR 0230: the tools the guest's own MCP client may declare for one
    registered MCP server it reaches through the route proxy: Hermes's name of each enabled,
    offerable operation of this subject, mapped to the declaration the model sees and the
    operation's host tool name. The route proxy re-derives the owner, the offered operations
    and the credential for each call, logs it, and gives an approved write's outcome to the audit sink; this is the
    round's application guard."""
    configured = connector_tool_configuration(value)
    if (not configured['enabled'] or configured['provider'] != MCP_PROVIDER
            or type(protocol_version) is not int or protocol_version != 2 or type(binding) is not dict
            or any(configured[key] != binding.get(key) for key in ('owner', 'generation', 'run'))):
        raise ProviderDenied('Host connector tool dispatch binding denied.')
    label, tools, colliding = configured['label'], {}, set()
    for record in configured['tools']:
        declared = declaration(label, record, configured['effects'][record['name']], proxy=True)
        if declared is None:
            continue
        name = declared['function']['name']
        # Hermes registers neither of two operations whose names sanitise alike.
        if name in tools:
            colliding.add(name)
        tools[name] = {'declaration': declared, 'host_name': tool_name(label, record['name']),
                       'read': configured['effects'][record['name']] == 'read',
                       'label': label, 'tool': record['name'], 'socket': configured['socket']}
    return {name: tool for name, tool in tools.items() if name not in colliding}
