"""Closed browser-tool configuration for the model worker (ADR 0030).

The launcher adds one entry to a run's worker configuration only after the
host browser tool service accepted that run's binding. The entry names the
service socket and its kernel uid; it carries no window, policy or reviewer.
The worker declares the five tools only when the run's grant ceiling holds
``bot:dispatch``. An entry may also name closed guest relay features
(``browser_tool_contract``); ``browser-console-v2`` adds the issue tools. Path strings and a static hostname document never
activate anything: the legacy dependency form still denies.
"""
from copy import deepcopy
from uuid import UUID

from .browser_console import (BROWSER_FEATURES, BrowserToolClient, browser_host_tools,
                              checked_browser_features)
from .firecracker import ProviderDenied

CAPABILITY = 'bot:dispatch'
ENTRY_FIELDS = frozenset({'enabled', 'owner', 'generation', 'run', 'service'})
# An entry for an image without relay features omits the field.
OPTIONAL_ENTRY_FIELDS = frozenset({'features'})


def browser_tool_configuration(value=None):
    if value is None:
        return {'enabled': False}
    if type(value) is not dict or type(value.get('enabled')) is not bool:
        raise ProviderDenied('Invalid host browser tool configuration.')
    if not value['enabled']:
        if set(value) != {'enabled'}:
            raise ProviderDenied('Invalid host browser tool configuration.')
        return {'enabled': False}
    try:
        if not ENTRY_FIELDS <= set(value) <= ENTRY_FIELDS | OPTIONAL_ENTRY_FIELDS:
            raise ValueError
        if 'features' in value:
            features = value['features']
            # Closed, sorted and unique; an unknown feature fails closed.
            if (type(features) is not list or not features
                    or any(type(item) is not str or item not in BROWSER_FEATURES for item in features)
                    or features != sorted(set(features))):
                raise ValueError
            checked_browser_features(features)
        owner = value['owner']
        if type(owner) is not dict or set(owner) != {'tenant', 'subject', 'workspace'}:
            raise ValueError
        for identifier in (*owner.values(), value['run']):
            if type(identifier) is not str or str(UUID(identifier)) != identifier:
                raise ValueError
        if type(value['generation']) is not int or not 1 <= value['generation'] < 2**63:
            raise ValueError
        service = value['service']
        if (type(service) is not dict or set(service) != {'socket', 'uid'}
                or type(service['socket']) is not str or not service['socket'].startswith('/')
                or type(service['uid']) is not int or service['uid'] < 0):
            raise ValueError
    except (ValueError, TypeError, AttributeError, ProviderDenied) as exc:
        raise ProviderDenied('Invalid host browser tool configuration.') from exc
    return deepcopy(value)


def worker_entry(binding, service, features=()):
    """The closed entry a launcher adds after the service accepted the run."""
    entry = {'enabled': True, 'owner': deepcopy(binding['owner']),
             'generation': binding['generation'], 'run': binding['run'],
             'service': deepcopy(service)}
    if features:
        entry['features'] = sorted(set(features))
    return browser_tool_configuration(entry)


def published_browser_tools(value, binding, *, protocol_version, dependencies=None,
                            client=BrowserToolClient):
    """Default off; declare the tools only for this exact owner-bound bot run.

    The five original tools are declared for every image; the entry's closed
    features add the tools the workspace's guest relay supports.
    """
    if dependencies is not None:
        # Paths, stores and a static policy are not a running authenticated
        # service; only a launcher-issued service entry activates the tools.
        raise ProviderDenied('Host browser tool activation dependencies unavailable.')
    configured = browser_tool_configuration(value)
    if not configured['enabled']:
        return None
    if (type(protocol_version) is not int or protocol_version != 2
            or type(binding) is not dict
            or any(configured[key] != binding.get(key) for key in ('owner', 'generation', 'run'))):
        raise ProviderDenied('Host browser tool dispatch binding denied.')
    ceiling = binding.get('ceiling')
    if type(ceiling) is not list or CAPABILITY not in ceiling:
        # The run has no bot dispatch authority: no tool is declared.
        return None
    service = configured['service']
    return browser_host_tools(client(service['socket'], service_uid=service['uid']),
                              features=configured.get('features', ()))
