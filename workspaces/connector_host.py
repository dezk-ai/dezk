"""Run the connector service as a host process behind its own socket.

ADR 0004 places connectors in a service with its own process boundary, reached
through the broker, holding no control-plane database and no guest channel. This
module composes that boundary: it builds a provider table from closed host
configuration, admits only the broker's identity by kernel peer credentials, and
answers dispatch and revocation questions by asking a separate authority service
rather than deciding them itself.

Three identities are involved and none of them is this process's to widen. The
broker calls the connector socket. The connector service calls the custody socket
for the subject's delegated token and the audit socket for its reservations. A
separate authority service, which is the only party holding control-plane state,
answers whether a dispatch is active and whether a revocation may proceed.

This module grants no authority. Every callback it installs is an rpc to a service
that denies on its own.
"""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_EXCEPTION
from contextlib import contextmanager, ExitStack
from copy import deepcopy
import os
import re
from pathlib import Path
import threading
import time
from typing import Protocol
import resource
import signal
import sys
from uuid import UUID

from .connector_call_log import ConnectorCallLog
from .connector_manifest import MCP_PROVIDER, kind_call, kind_of, manifests, service_parts
from .connector_service import QuotaLedger
from .service_rpc import RefusalLog, rpc, serve, split_endpoint
from .retention import maintain_all
from .errors import ProviderDenied

# ADR 0077 step two: one service for every remote MCP connector, following
# the catalog per call; it has no manifest of its own (MCP_PROVIDER, the core connector kind).
# ADR 0080: host-relayed web search, with the company's key from its own
# custody instance; it reads the company entry through the endpoint registry.
WEB_SEARCH_PROVIDER = 'web-search'
WEB_SEARCH_SERVER_THREADS = 8
MCP_MIN_CALL_SLOTS = 8
MCP_UI_HEADROOM_THREADS = 4


def _proxy_workers(providers):
    from .connector_proxy_service import MAX_WORKERS
    counts = []
    for entry in providers.values():
        proxy = entry.get('proxy')
        workers = proxy.get('workers') if isinstance(proxy, dict) else None
        if type(workers) is int and workers > 0:
            counts.append(min(workers, MAX_WORKERS))
    return max(counts, default=0)


def _mcp_call_slots(proxy_workers):
    return max(MCP_MIN_CALL_SLOTS, proxy_workers)


def _server_threads(config, proxy_workers):
    if config['provider'] == WEB_SEARCH_PROVIDER:
        return WEB_SEARCH_SERVER_THREADS
    if config['provider'] == MCP_PROVIDER:
        return _mcp_call_slots(proxy_workers) + MCP_UI_HEADROOM_THREADS
    return None


def service_providers():
    """The connector service providers: each connector kind with a service of its own, then the MCP and web search
    services. docs/editions.md: the open edition has only the MCP and web search services."""
    return tuple(manifests()) + (MCP_PROVIDER, WEB_SEARCH_PROVIDER)


READ_CAPABILITY = 'connector:read:'
# The amendment of ADR 0127: an approved MCP tool write asks for this
# capability, which the workspace profile classes as a connector write.
WRITE_CAPABILITY = 'connector:write:'
# docs/editions.md: an extension adds its own actions (``added_actions``) and further fields of a ``proxy`` request,
# each with its check (``proxy_fields``). The open edition adds none, so it refuses any other action and a ``proxy``
# request with any other field.
AUTHORITY_ACTIONS = ('dispatch', 'revoke', 'proxy')
TOKEN_GRANT_CLASS = re.compile(r'[a-z][a-z0-9-]{0,31}')
SCOPE = re.compile(r'[a-z][a-z.]{0,63}')
SERVICE_REQUIRED_FIELDS = {'provider', 'socket', 'audit', 'custody', 'authority', 'quota', 'allowed_uid'}
# docs/editions.md: the connector kinds and route transports of an extension add their own sections
# (`connector_manifest.service_sections`).
SERVICE_OPTIONAL_FIELDS = {'transport', 'provenance', 'policy', 'call_log', 'call_log_export_uid',
                           'endpoints', 'writes', 'alerts_uid', 'approvals', 'proxy'}
ENDPOINTS_FIELDS = {'registry', 'registry_uid', 'ca_choices', 'private_allowed'}
WEB_SEARCH_FIELDS = {'provider', 'socket', 'audit', 'custody', 'authority', 'quota', 'allowed_uid',
                     'call_log', 'call_log_export_uid', 'endpoints', 'transport', 'alerts_uid', 'test_uid',
                     'searxng', 'dezk'}


def checked_socket(value, what):
    if not isinstance(value, str) or not value:
        raise ProviderDenied(f'Invalid connector {what} socket.')
    if '#' in value:
        split_endpoint(value)
    return value


_socket = checked_socket


def checked_uuid(value, what):
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ProviderDenied(f'Invalid connector authority {what}.') from None
    return value


_uuid = checked_uuid


def checked_owner(value):
    if not isinstance(value, dict) or set(value) != {'tenant', 'subject', 'workspace'}:
        raise ProviderDenied('Invalid connector authority owner.')
    return {key: _uuid(value[key], 'owner') for key in ('tenant', 'subject', 'workspace')}


_owner = checked_owner


class ConnectorAuthority:
    """Answers the two questions the connector service may not answer itself.

    `dispatch_active(owner, dispatch, capability)` returns True only for a current
    admitted dispatch whose ceiling allows the capability. `revocation_allowed(
    owner, request, grant)` returns True only for a revocation the control plane
    recorded. Both are supplied by trusted host code; this core validates shapes,
    admits one caller identity, and never widens either answer.
    """

    def __init__(self, dispatch_active, revocation_allowed, *, allowed_uid=0, proxy_authority=None,
                 added_actions=None, proxy_fields=None, grant_fields=None):
        for callback in (dispatch_active, revocation_allowed):
            if not callable(callback):
                raise ProviderDenied('Connector authority callbacks required.')
        added = {**(added_actions or {}), **(proxy_fields or {}), **(grant_fields or {})}
        if (proxy_authority is not None and not callable(proxy_authority)
                or not all(callable(item) for item in added.values())
                or set(added_actions or {}) & set(AUTHORITY_ACTIONS)
                or set(proxy_fields or {}) & {'action', 'owner', 'generation', 'grant', 'scope', 'dispatch', 'turn'}
                or set(grant_fields or {}) & {'handle', 'grant_version'}):
            raise ProviderDenied('Connector authority callbacks required.')
        self.dispatch_active = dispatch_active
        self.revocation_allowed = revocation_allowed
        self.proxy_authority = proxy_authority
        # An extension's further request fields of the `proxy` action and the further fields of its answer's grant,
        # each with its check (docs/editions.md). The open edition has none.
        self.added_actions, self.proxy_fields = dict(added_actions or {}), dict(proxy_fields or {})
        self.grant_fields = dict(grant_fields or {})
        self.allowed_uid = allowed_uid

    def handle(self, req, uid):
        if uid != self.allowed_uid:
            raise ProviderDenied('Connector authority caller denied.')
        action = req.get('action') if isinstance(req, dict) else None
        if type(action) is str and action in self.added_actions:
            return self.added_actions[action](req)
        if action not in AUTHORITY_ACTIONS:
            raise ProviderDenied('Invalid connector authority request.')
        if req['action'] == 'proxy':
            # ADR 0230: the route proxy's question, keyed by the owner and
            # generation its gateway bound; the answer is the current run and grant.
            # At most one further field of an extension is named.
            # ADR 0263: a host call names its dispatch, with generation 0, because it has no computer.
            # ADR 0300: a guest request with several turns in its generation names its `turn`.
            choice = {key: req[key] for key in ('dispatch', 'turn', *self.proxy_fields) if key in req}
            if (self.proxy_authority is None or set(req) - set(choice) != {'action', 'owner', 'generation', 'grant', 'scope'}
                    or len(set(choice) - {'dispatch', 'turn'}) > 1 or {'dispatch', 'turn'} <= set(choice)
                    or not all(check(choice[key]) for key, check in self.proxy_fields.items() if key in choice)
                    or type(req['generation']) is not int
                    or not (req['generation'] == 0 if 'dispatch' in choice else 1 <= req['generation'] < 2**63)
                    or (req['grant'] is not None and (not isinstance(req['grant'], str)
                                                      or TOKEN_GRANT_CLASS.fullmatch(req['grant']) is None))
                    or (req['scope'] is not None and (not isinstance(req['scope'], str)
                                                      or SCOPE.fullmatch(req['scope']) is None))):
                raise ProviderDenied('Invalid connector authority request.')
            # A null grant asks for the current dispatch alone: an MCP server that needs no credential.
            for key in ('dispatch', 'turn'):
                if key in choice:
                    choice[key] = _uuid(choice[key], key)
            answer = self.proxy_authority(_owner(req['owner']), req['generation'], req['grant'], req['scope'], **choice)
            if answer is None:
                return None
            grant = answer.get('grant') if isinstance(answer, dict) else None
            if (not isinstance(answer, dict) or set(answer) - {'read_only'} != {'dispatch', 'grant'}
                    or answer.get('read_only', True) is not True
                    or (req['grant'] is None) != (grant is None)
                    or grant is not None and (not isinstance(grant, dict)
                                              or set(grant) != {'handle', 'grant_version', *self.grant_fields}
                                              or type(grant['grant_version']) is not int or grant['grant_version'] < 1
                                              or not all(check(grant[key]) is True
                                                         for key, check in self.grant_fields.items()))):
                raise ProviderDenied('Invalid connector authority answer.')
            return {'dispatch': _uuid(answer['dispatch'], 'dispatch'),
                    # ADR 0260 section 6: the route proxy refuses a write of this dispatch.
                    **({'read_only': True} if 'read_only' in answer else {}),
                    'grant': None if grant is None else {'handle': _uuid(grant['handle'], 'grant'),
                                                         'grant_version': grant['grant_version'],
                                                         **{key: grant[key] for key in self.grant_fields}}}
        if req['action'] == 'dispatch':
            if set(req) != {'action', 'owner', 'dispatch', 'capability'}:
                raise ProviderDenied('Invalid connector authority request.')
            capability = req['capability']
            if not isinstance(capability, str) or not capability.startswith((READ_CAPABILITY, WRITE_CAPABILITY)):
                raise ProviderDenied('Invalid connector authority capability.')
            return self.dispatch_active(_owner(req['owner']), _uuid(req['dispatch'], 'dispatch'),
                                        capability) is True
        if set(req) != {'action', 'owner', 'request', 'grant'}:
            raise ProviderDenied('Invalid connector authority request.')
        grant = req['grant']
        if (not isinstance(grant, dict) or set(grant) != {'handle', 'grant_version'}
                or type(grant['grant_version']) is not int or grant['grant_version'] < 1):
            raise ProviderDenied('Invalid connector authority grant.')
        return self.revocation_allowed(_owner(req['owner']), _uuid(req['request'], 'request'),
                                       {'handle': _uuid(grant['handle'], 'grant'),
                                        'grant_version': grant['grant_version']}) is True


def proxy_authority_client(socket_path):
    """The route proxy's authority callback, as calls to the authority service (ADR 0230)."""
    socket_path = _socket(socket_path, 'authority')

    def authority(owner, generation, provider, grant_class, scope, **choice):
        answer = rpc(socket_path, {'action': 'proxy', 'owner': dict(owner), 'generation': generation,
                                   'grant': grant_class, 'scope': scope, **choice})
        if answer is None:
            raise ProviderDenied('Connector route authority denied.')
        return answer
    return authority


def authority_callbacks(socket_path):
    """The connector service's revocation question, as a call to the authority service."""
    socket_path = _socket(socket_path, 'authority')

    def revoke_authorize(owner, request, grant):
        return rpc(socket_path, {'action': 'revoke', 'owner': dict(owner), 'request': request,
                                 'grant': dict(grant)}) is True
    return revoke_authorize


BOOKKEEPING_REFUSAL = 'Connector bookkeeping database required.'


def open_bookkeeping(quota, call_log_path, factory, resources):
    """The provider's quota ledger and call log on its PostgreSQL bookkeeping database.

    ADR 0198: without that database the service refuses; it never falls back to SQLite.
    """
    if factory is None:
        raise ProviderDenied(BOOKKEEPING_REFUSAL)
    from .connector_quota_postgresql import PostgreSQLQuotaRecords
    ledger = QuotaLedger.from_records(PostgreSQLQuotaRecords(factory.open_backend()),
                                      quota['limits'], headroom=quota.get('headroom', 0.2))
    resources.callback(ledger.close)
    call_log = None
    if call_log_path is not None:
        call_log = ConnectorCallLog.from_records(factory.open_backend())
        resources.callback(call_log.close)
    return ledger, call_log


_bookkeeping = open_bookkeeping


def build_service(config, *, initialize=False, transport=None, recovery=None, writes=None, bookkeeping_factory=None,
                  **kind_options):
    """Compose one connector service from closed host configuration.

    `transport` (the web search providers) is injectable so a fixture can supply local doubles. `kind_options` go
    unchanged to the service of a connector kind that has its own (``service``); the MCP and web search services
    take none. A connector kind's own service has no transport since ADR 0266
    slice 6: its reads run in the route proxy. `writes` is the approval card service of the entry's
    `writes` section (`provider_core`).
    """
    if not isinstance(config, dict):
        raise ProviderDenied('Invalid connector service configuration.')
    if config.get('provider') == WEB_SEARCH_PROVIDER:
        return build_web_search_service(config, initialize=initialize, transport=transport,
                                        recovery=recovery, writes=writes,
                                        bookkeeping_factory=bookkeeping_factory)
    from .connector_manifest import service_sections
    if (not SERVICE_REQUIRED_FIELDS <= set(config)
            or set(config) - (SERVICE_REQUIRED_FIELDS | SERVICE_OPTIONAL_FIELDS | service_sections())):
        raise ProviderDenied('Invalid connector service configuration.')
    # docs/editions.md: a connector kind with a service of its own composes it; the core composes the MCP service.
    kind = kind_of(config)
    service = None if kind is None else kind.get('service')
    if service is None and config['provider'] != MCP_PROVIDER:
        raise ProviderDenied('Unsupported connector provider.')
    if writes is not None and service is None:
        # Only a connector kind's own service has route writes; the MCP service has its approvals.
        raise ProviderDenied('Connector writes require the service of their connector kind.')
    if config.get('approvals') is not None and config['provider'] != MCP_PROVIDER:
        raise ProviderDenied('MCP write approvals require the MCP service.')
    quota = config['quota']
    if not isinstance(quota, dict) or set(quota) - {'database', 'limits', 'headroom'} or \
            not {'database', 'limits'} <= set(quota):
        raise ProviderDenied('Invalid connector quota configuration.')
    # Validate every closed field before opening anything, so a refused
    # configuration leaves no database and no socket behind.
    audit_socket = _socket(config['audit'], 'audit')
    custody_socket = _socket(config['custody'], 'custody')
    call_log_path = config.get('call_log')
    if call_log_path is not None and (not isinstance(call_log_path, str) or not call_log_path):
        raise ProviderDenied('Invalid connector call log configuration.')
    export_uid = config.get('call_log_export_uid')
    if export_uid is not None and (call_log_path is None or type(export_uid) is not int
                                   or type(export_uid) is bool or export_uid < 0):
        raise ProviderDenied('Invalid connector call log export configuration.')
    _socket(config['socket'], 'service')
    revoke_authorize = authority_callbacks(config['authority'])
    allowed_uid = config['allowed_uid']
    if type(allowed_uid) is not int or type(allowed_uid) is bool or allowed_uid < 0:
        raise ProviderDenied('Invalid connector caller identity.')
    if config.get('policy') is not None:
        # The supervisor-bound managed connector policy service is retired.
        raise ProviderDenied('Invalid connector policy configuration.')
    if config['provider'] == MCP_PROVIDER:
        from .connector_manifest import section_routes
        runtimes = {}
        for route, route_transport in section_routes(config).items():
            if not isinstance(config.get('endpoints'), dict):
                raise ProviderDenied('Invalid route transport connector composition.')
            # docs/editions.md (amendment of 2026-11-26): the route transport that takes this section gives its runtime.
            runtimes[route] = route_transport.runtime(config[route_transport.section],
                                                      config['endpoints']['ca_choices'])
        return _build_mcp_service(config, initialize=initialize, recovery=recovery,
                                  custody_socket=custody_socket, quota=quota, call_log_path=call_log_path,
                                  export_uid=export_uid, allowed_uid=allowed_uid, runtimes=runtimes,
                                  bookkeeping_factory=bookkeeping_factory)
    # The kind's service gets the shared fields that this call checked above.
    return service(
        config, kind['routes']()['manifest'], initialize=initialize, **kind_options,
        recovery=recovery, writes=writes, route_runtimes={}, bookkeeping_factory=bookkeeping_factory,
        audit_socket=audit_socket, custody_socket=custody_socket, quota=quota, call_log_path=call_log_path,
        export_uid=export_uid, revoke_authorize=revoke_authorize, allowed_uid=allowed_uid)


def _require_web_search_selection(factory, config, *, initialize):
    """The exact current web-search bookkeeping capability and its durable selection."""
    from .connector_call_database import ConnectorCallConnectionFactory
    from .web_search_cap_selection import SearchSelection
    if type(factory) is not ConnectorCallConnectionFactory or factory.expected_uid != os.geteuid() or initialize:
        raise ProviderDenied('Exact current web-search bookkeeping capability required.')
    selection = getattr(factory, '_web_search_selection', None)
    if type(selection) is not SearchSelection:
        raise ProviderDenied('Durable current web-search selection is missing.')
    selection.require(factory, config)
    return selection


def _wrap_web_search_transports(transports):
    """Wrap direct search transports when an extension gives a transport wrapper; open mode returns unchanged."""
    from .edition import EditionRefused
    from .extensions import provided
    part = provided('managed_search_transports')
    if part is None:
        return transports
    wrapper = getattr(part, 'wrap_web_search_transports', None)
    if not callable(wrapper):
        raise EditionRefused('The search transport extension part is malformed.')
    return wrapper(transports)


def build_web_search_service(config, *, initialize=False, transport=None, recovery=None, writes=None,
                             bookkeeping_factory=None):
    """ADR 0080: the web search service from closed host configuration.

    `transport` may be a provider table of local doubles for a fixture; left
    out, Brave, Tavily, Exa, Perplexity and Parallel are built at their fixed origins. The optional
    `transport` options configure Brave only. `searxng` is the install's operator
    instance (`origin` and `pinned` addresses); without it SearXNG is not offered.
    """
    from .web_search_service import CompanyDailyCap, WebSearchService
    from .web_search_transport import (BraveTransport, DezkSearchTransport, ExaTransport, ParallelTransport,
                                       PerplexityTransport, SearXNGTransport, TavilyTransport)
    if (set(config) - WEB_SEARCH_FIELDS or not {'provider', 'socket', 'audit', 'custody', 'authority', 'quota',
                                                'allowed_uid', 'endpoints'} <= set(config)
            or recovery is not None or writes is not None or config.get('recovery') is not None):
        raise ProviderDenied('Invalid web search service configuration.')
    quota = config['quota']
    endpoints = config['endpoints']
    if (type(quota) is not dict or set(quota) != {'database'} or type(endpoints) is not dict
            or set(endpoints) != {'registry', 'registry_uid'} or type(endpoints['registry_uid']) is not int
            or type(endpoints['registry_uid']) is bool or endpoints['registry_uid'] < 0):
        raise ProviderDenied('Invalid web search service configuration.')
    # ADR 0198: the cap and call log are on PostgreSQL only; there is no SQLite fallback.
    if bookkeeping_factory is None:
        raise ProviderDenied(BOOKKEEPING_REFUSAL)
    selection = _require_web_search_selection(bookkeeping_factory, config, initialize=initialize)
    audit_socket = _socket(config['audit'], 'audit')
    custody_socket = _socket(config['custody'], 'custody')
    authority_socket = _socket(config['authority'], 'authority')
    _socket(config['socket'], 'service')
    allowed_uid, export_uid = config['allowed_uid'], config.get('call_log_export_uid')
    if type(allowed_uid) is not int or type(allowed_uid) is bool or allowed_uid < 0:
        raise ProviderDenied('Invalid connector caller identity.')
    call_log_path = config.get('call_log')
    if call_log_path is not None and (type(call_log_path) is not str or not call_log_path):
        raise ProviderDenied('Invalid connector call log configuration.')
    if transport is None:
        try:
            transport = {'brave': BraveTransport(config.get('transport')), 'tavily': TavilyTransport(None),
                         'exa': ExaTransport(None), 'perplexity': PerplexityTransport(None),
                         'parallel': ParallelTransport(None), 'dezk': DezkSearchTransport(config.get('dezk'))}
            if config.get('searxng') is not None:
                transport['searxng'] = SearXNGTransport(config['searxng'])
            transport = _wrap_web_search_transports(transport)
        except ValueError as exc:
            raise ProviderDenied('Invalid web search transport configuration.') from exc
    from .connector_endpoint_registry import registry_client
    client = registry_client(_socket(endpoints['registry'], 'endpoint registry'), endpoints['registry_uid'])

    def entry(tenant, subject):
        reader = getattr(client, 'web_search', None)
        if not callable(reader):
            raise ProviderDenied('Web search entry reader unavailable.')
        return reader(tenant, subject)

    def test_entry(request):
        reader = getattr(client, 'web_search_test', None)
        if not callable(reader):
            raise ProviderDenied('Web search key test authority is unavailable.')
        return reader(request)

    def authorize(owner, dispatch, capability):
        return rpc(authority_socket, {'action': 'dispatch', 'owner': dict(owner), 'dispatch': dispatch,
                                      'capability': capability}) is True

    with ExitStack() as resources:
        from .web_search_cap_store import PostgreSQLWebSearchCapRecords
        cap = CompanyDailyCap(PostgreSQLWebSearchCapRecords(bookkeeping_factory.open_backend(),
                                                            selection_guard=selection.check))
        resources.callback(cap.close)
        call_log = None
        if call_log_path is not None:
            call_log = ConnectorCallLog.from_records(bookkeeping_factory.open_backend())
            resources.callback(call_log.close)
        service = WebSearchService(audit=lambda request: rpc(audit_socket, request),
                            custody=lambda request: rpc(custody_socket, request),
                            authorize=authorize, entry=entry, cap=cap, transports=transport,
                            call_log=call_log, export_uid=export_uid, allowed_uid=allowed_uid,
                            test_uid=config.get('test_uid'), test_entry=test_entry)
        resources.pop_all()
        return service


def _route_sections():
    """The sections of the MCP kind's route transports (docs/editions.md)."""
    from .connector_manifest import route_transports
    return frozenset(name for transport in route_transports().values()
                     for name in (transport.section, getattr(transport, 'diagnostics_section', None)) if name is not None)


def _build_mcp_service(config, *, initialize, recovery, custody_socket, quota, call_log_path,
                       export_uid, allowed_uid, runtimes=None, bookkeeping_factory=None):
    """The remote MCP connectors' service: the call log reader, the MCP write approval
    cards, the alerts and the diagnostics of a route transport. Since ADR 0230 slice 5e-4 it runs no MCP
    call, so the launcher supplies no transport, no client of another kind and no recovery runtime.
    `runtimes` holds the runtime of each route transport whose section the entry holds, by route."""
    from .connector_endpoint_registry import MCPEndpoints, registry_client
    from .connector_manifest import diagnostic_routes, kind_sections, service_sections
    from .mcp_connector_service import MCPConnectorService
    runtimes = runtimes or {}
    for route, route_transport in diagnostic_routes(config).items():
        route_transport.diagnostics().diagnostic_config_checked(config[route_transport.diagnostics_section])
        if route not in runtimes:
            raise ProviderDenied('Diagnostic composition requires the route transport runtime.')
    endpoints_config = config.get('endpoints')
    if (type(endpoints_config) is not dict or set(endpoints_config) != ENDPOINTS_FIELDS
            or type(endpoints_config['registry_uid']) is not int or type(endpoints_config['registry_uid']) is bool
            or endpoints_config['registry_uid'] < 0 or type(endpoints_config['private_allowed']) is not bool):
        raise ProviderDenied('Invalid connector endpoint configuration.')
    # The sections of another connector kind's service (docs/editions.md): the MCP kind and its route transports take none.
    other = service_sections() - kind_sections(config) - _route_sections()
    if (config.get('transport') is not None or any(config.get(name) is not None for name in other)
            or recovery is not None):
        raise ProviderDenied('Invalid MCP connector service configuration.')
    client = registry_client(_socket(endpoints_config['registry'], 'endpoint registry'), endpoints_config['registry_uid'])
    endpoints = MCPEndpoints(client, ca_choices=endpoints_config['ca_choices'],
                             private_allowed=endpoints_config['private_allowed'],
                             memberships=client.memberships, catalog=client.catalog,
                             routes=tuple(runtimes))
    # docs/editions.md: the connector kind of the entry may add parts of its own to this service (its
    # ``service_parts``). The core kind adds none, so its service has only the actions of the core, and it refuses an
    # entry that holds company client secrets. An application guard, before any state opens.
    add_parts = service_parts(config)
    from .web_search_cap_selection import require_provider_selection
    require_provider_selection(config, bookkeeping_factory, initialize=initialize)
    with ExitStack() as resources:
        ledger, call_log = _bookkeeping(quota, call_log_path, bookkeeping_factory, resources)
        approvals, audit_sink = _mcp_approvals(config.get('approvals'), bookkeeping_factory=bookkeeping_factory)
        if approvals is not None:
            resources.callback(approvals.close)
        core = MCPConnectorService(endpoints=endpoints, quota=ledger, call_log=call_log, export_uid=export_uid,
                                   allowed_uid=allowed_uid, alerts_uid=config.get('alerts_uid'), approvals=approvals,
                                   audit_sink=audit_sink)
        if add_parts is not None:
            add_parts(core, endpoints, custody_socket)
        resources.pop_all()
        return core


def _mcp_approvals(value, *, bookkeeping_factory=None):
    """The amendment of ADR 0127: the private proposal store of MCP
    tool writes, and the audit sink that each write reserves. Absent, every MCP
    write is denied and reads are unchanged."""
    if value is None:
        return None, None
    # `node` and `dispatch`, together, name the run authority that the route proxy's MCP writes
    # bind when no route writes of a connector kind lend theirs (the open edition).
    if (type(value) is not dict or set(value) - {'security_audit', 'node', 'dispatch'} != {'root'}
            or len({'node', 'dispatch'} & set(value)) == 1
            or type(value['root']) is not str or not value['root']):
        raise ProviderDenied('Invalid MCP write approval configuration.')
    audit_sink = None
    if 'security_audit' in value:
        item = value['security_audit']
        if type(item) is not dict or set(item) != {'socket', 'uid'}:
            raise ProviderDenied('Invalid MCP write approval configuration.')
        from .security_record_sink import AuditSinkClient
        audit_sink = AuditSinkClient(item['socket'], item['uid'])
    # ADR 0198: the proposals live in the PostgreSQL bookkeeping database; no SQLite fallback.
    if bookkeeping_factory is None:
        raise ProviderDenied(BOOKKEEPING_REFUSAL)
    from .mcp_approval_postgresql import PostgreSQLMCPRecords
    from .mcp_write_approval import MCPWriteApprovals
    return MCPWriteApprovals.from_records(PostgreSQLMCPRecords(bookkeeping_factory.open_backend())), audit_sink


class ConnectorFactory(Protocol):
    """Trusted provider composition; it does not grant a caller authority."""

    def __call__(self, config: dict, *, initialize: bool, recovery: object,
                 writes: object = None, bookkeeping_factory: object = None) -> object: ...


def provider_table(providers):
    """Validate the shared privilege profile before opening any provider store."""
    if (type(providers) is not dict or not providers
            or set(providers) - set(service_providers())):
        raise ProviderDenied('Invalid connector provider table.')
    shared = None
    custodies = {}
    paths = set()
    from .connector_manifest import kind_sections, service_sections
    sections = service_sections()
    for provider, config in providers.items():
        fields = (WEB_SEARCH_FIELDS if provider == WEB_SEARCH_PROVIDER
                  else SERVICE_REQUIRED_FIELDS | SERVICE_OPTIONAL_FIELDS | sections)
        if (type(config) is not dict or config.get('provider') != provider
                or not SERVICE_REQUIRED_FIELDS <= set(config)
                or set(config) - fields):
            raise ProviderDenied('Invalid connector provider table.')
        profile = {key: config.get(key) for key in (
            'audit', 'authority', 'allowed_uid', 'call_log_export_uid')}
        if shared is not None and profile != shared:
            raise ProviderDenied('Connector provider privileges differ.')
        shared = profile
        # ADR 0080: web search keys live in their own custody instance (one key
        # class per instance); every other provider shares the delegated-token one.
        custodies.setdefault(provider == WEB_SEARCH_PROVIDER, set()).add(config.get('custody'))
        try:
            storage = [config['socket'], config['quota']['database']]
            if config.get('call_log') is not None:
                storage.append(config['call_log'])
            # docs/editions.md: a section of the entry's connector kind that names a private `root` folder adds it.
            for section in sorted(kind_sections(config)):
                if isinstance(config.get(section), dict) and 'root' in config[section]:
                    storage.append(config[section]['root'])
            for path in storage:
                if type(path) is not str or not path:
                    raise ValueError
                normalized = str(Path(path).resolve())
                if normalized in paths:
                    raise ValueError
                paths.add(normalized)
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise ProviderDenied('Connector provider state paths conflict.') from exc
    if len(custodies.get(False, ())) > 1 or custodies.get(False, set()) & custodies.get(True, set()):
        raise ProviderDenied('Connector provider privileges differ.')
    return deepcopy(providers)


def provider_ledgers(core):
    """The bookkeeping ledgers a provider thread purges hourly (ADR 0078):
    its call log and the recovery records of its kind, when it has them."""
    # ADR 0080: the web search provider's company daily cap drops earlier days.
    return [store for store in (getattr(core, 'call_log', None), getattr(core, 'recovery', None),
                                getattr(core, 'cap', None))
            if store is not None]


@contextmanager
def provider_core(config, *, initialize, build: ConnectorFactory = build_service,
                  records_factory=None, bookkeeping_factory=None):
    """Open and close each provider's state in its owning serving thread."""
    with ExitStack() as resources:
        if config.get('provider') != WEB_SEARCH_PROVIDER and (bookkeeping_factory is not None or config.get('quota') is not None):
            from .web_search_cap_selection import require_provider_selection
            require_provider_selection(config, bookkeeping_factory, initialize=initialize)
        runtime = None
        if config.get('recovery') is not None:
            # docs/editions.md: only a connector kind with a recovery runtime of its own (`service_recovery`) takes a
            # `recovery` section, with the records factory of the connector services; the open edition refuses one.
            runtime = kind_call(config, 'service_recovery')(config, records_factory)
            resources.callback(runtime.close)
        write_options = {}
        if bookkeeping_factory is not None:
            write_options['bookkeeping_factory'] = bookkeeping_factory
        if config.get('writes') is not None:
            # ADR 0198: the write approvals live in the PostgreSQL bookkeeping database.
            if bookkeeping_factory is None:
                raise ProviderDenied(BOOKKEEPING_REFUSAL)
            # docs/editions.md: only a connector kind with write approvals of its own (`service_writes`) takes a
            # `writes` section; the open edition refuses one.
            writes = kind_call(config, 'service_writes')(config, bookkeeping_factory)
            resources.callback(writes.close)
            write_options['writes'] = writes
        core = build(config, initialize=initialize, recovery=None if runtime is None else runtime.journal,
                     **write_options)
        from .connector_manifest import diagnostic_routes
        for route_transport in diagnostic_routes(config).values():
            # docs/editions.md: the route transport that takes the section serves its diagnostics beside the
            # service, and gives the call that stops them.
            resources.callback(route_transport.serve_diagnostics(config[route_transport.diagnostics_section], core))
        resources.callback(core.quota.close)
        if getattr(core, 'approvals', None) is not None:
            resources.callback(core.approvals.close)
        if core.call_log is not None:
            resources.callback(core.call_log.close)
        if runtime is not None:
            runtime.recover(core)
        yield core


def current_write_run(value):
    """`(run_current, close)` for the approval cards, or `(None, None)`.

    `value` is the node dispatch that the route writes of a connector kind bind (`writes.dispatch`), or in the
    open edition the one that the MCP approvals name (`approvals.dispatch`).
    A run is current only while the node dispatch holds it unretired for the same owner;
    any refused or failed read answers False. This is an application guard: the route
    proxy still checks the dispatch and its authority before it sends an approved call.
    """
    if value is None:
        return None, None
    from .node_bot_runtime import configured_dispatch_client
    dispatch = configured_dispatch_client(value)

    def run_current(owner, run):
        if type(run) is not str:
            return False
        try:
            return dispatch.check(run)['owner'] == owner
        except (ProviderDenied, OSError):
            return False
    return run_current, dispatch.close


def serve_connector_table(providers, group=None, *, stop=None,
                          build: ConnectorFactory = build_service, initialize=None, records_factory=None,
                          web_search_factory=None, provider_factories=None):
    """One process, one serial provider thread and endpoint per table entry."""
    providers = provider_table(providers)
    if web_search_factory is not None and WEB_SEARCH_PROVIDER not in providers:
        raise ProviderDenied('Selected web-search bookkeeping has no provider.')
    provider_factories = {} if provider_factories is None else provider_factories
    if type(provider_factories) is not dict or set(provider_factories) - set(providers):
        raise ProviderDenied('Selected connector bookkeeping has no provider.')
    if web_search_factory is not None and 'web-search' in provider_factories:
        raise ProviderDenied('Conflicting web-search bookkeeping capabilities.')
    stop = threading.Event() if stop is None else stop
    from .connector_host_mcp import HostCalls
    proxy_workers = _proxy_workers(providers)
    host_calls = HostCalls(max_concurrent=_mcp_call_slots(proxy_workers))  # ADR 0263: the MCP service hands a host call to the route proxy.
    # The MCP approval cards and a connector kind's write approval cards refuse a decision on a run
    # that ended. In the open edition the MCP approvals name the node dispatch; two dispatches conflict.
    dispatches = [value for value in [(config.get('writes') or {}).get('dispatch') for config in providers.values()]
                  + [(providers.get(MCP_PROVIDER, {}).get('approvals') or {}).get('dispatch')]
                  if value is not None]
    if len(dispatches) > 1:
        raise ProviderDenied('Conflicting connector write run authority.')
    run_current, close_dispatch = current_write_run(dispatches[0] if dispatches else None)

    def run(config):
        selected = provider_factories.get(config['provider'])
        if selected is None and config['provider'] == WEB_SEARCH_PROVIDER:
            selected = web_search_factory
        if selected is None:
            # ADR 0198: each provider and its route proxy need PostgreSQL bookkeeping; no SQLite fallback.
            raise ProviderDenied(BOOKKEEPING_REFUSAL)
        create = False if initialize is None else initialize
        connection = None
        if config.get('proxy') is not None:
            # ADR 0230: the route proxy serves beside its connector kind's provider, with its own handles.
            # docs/editions.md decision 2b: in the open edition it serves beside the MCP provider.
            from .connector_proxy_service import run_route_proxy, shared_connection
            connection = shared_connection(config)
            proxy_thread = threading.Thread(target=run_route_proxy, args=(config,), daemon=True,
                                            kwargs={'bookkeeping_factory': selected, 'stop': stop,
                                                    'host_calls': host_calls,
                                                    'mcp': providers.get('mcp'),
                                                    'mcp_bookkeeping': provider_factories.get('mcp'),
                                                    'shared': connection},
                                            name='route-proxy')
            proxy_thread.start()
        with provider_core(config, initialize=create, build=build, records_factory=records_factory,
                           bookkeeping_factory=selected) as core:
            if config['provider'] != WEB_SEARCH_PROVIDER:
                core.host_calls = host_calls
            if getattr(core, 'approvals', None) is not None:
                core.approvals.run_current = run_current
            kind = kind_of(config)
            if kind is not None and kind.get('attach') is not None:
                # docs/editions.md: a connector kind attaches its own service to the connection that it shares with
                # its route proxy and to the run check of its write approval cards.
                kind['attach'](core, config, connection, run_current)
            ledgers = provider_ledgers(core)
            threads = _server_threads(config, proxy_workers)
            server_cm = (serve(config['socket'], core, group, threads) if threads is not None
                         else serve(config['socket'], core, group))
            with refusal_log(config, core) as refusals, server_cm as server:
                server.refusal_log = refusals
                server.timeout = 0.1
                while not stop.is_set():
                    server.handle_request()
                    # ``handle_request`` runs no service actions; the ledgers
                    # purge at most hourly, so this is a timestamp check per pass.
                    maintain_all(ledgers, config['provider'])

    with ThreadPoolExecutor(max_workers=len(providers), thread_name_prefix='connector') as pool:
        futures = [pool.submit(run, config) for config in providers.values()]
        try:
            done, _ = wait(futures, return_when=FIRST_EXCEPTION)
            for future in done:
                future.result()
        finally:
            stop.set()
            if close_dispatch is not None:
                close_dispatch()


CALLER_FIELDS = ('allowed_uid', 'export_uid', 'alerts_uid', 'test_uid')


@contextmanager
def refusal_log(config, core):
    """The provider's private refusal log beside its socket (``mcp.sock``: ``mcp-refusals.log``),
    with one start line that names the service uid and the caller uids that it expects. A log that
    cannot be opened (a file of another owner, a link) is named in the journal; the service still starts."""
    socket_path, route = split_endpoint(config['socket'])
    socket_file = Path(socket_path)
    path = socket_file.with_name((route or socket_file.stem) + '-refusals.log')
    try:
        log = RefusalLog(path)
    except (OSError, ProviderDenied) as error:
        print(f"{time.strftime('%H:%M:%S')} {config['provider']} refusal log {path.name} unavailable: "
              f"{type(error).__name__}", file=sys.stderr, flush=True)
        yield None
        return
    try:
        log.write('started', provider=config['provider'], uid=os.geteuid(),
                  **{name: getattr(core, name, None) for name in CALLER_FIELDS
                     if type(getattr(core, name, None)) is int})
        yield log
    finally:
        log.close()


def connector_services_process(providers, uid, gid, *, initialize=None, log=None, records_database=None,
                               web_search_database=None, provider_databases=None):
    """Drop to the existing connector identity and consume only its capabilities."""
    providers = provider_table(providers)
    from .runtime_postgresql_profile import protect_service_profile
    with ExitStack() as resources:
        configurations = {} if provider_databases is None else provider_databases
        if (type(configurations) is not dict
                or provider_databases is not None and web_search_database is not None):
            raise ProviderDenied('Exact connector bookkeeping capabilities required.')
        owned = set()
        for value in (*configurations.values(), *((web_search_database,) if web_search_database is not None else ())):
            descriptor = protect_service_profile(value)
            if descriptor in owned:
                raise ProviderDenied('Distinct provider bookkeeping descriptors required.')
            owned.add(descriptor)
            resources.callback(os.close, descriptor)
        selections, search_selection = connector_selections(providers, uid, provider_databases, web_search_database,
                                                            initialize=initialize)
        if log is not None:
            descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            os.dup2(descriptor, 1)
            os.dup2(descriptor, 2)
            os.close(descriptor)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.umask(0o077)
        os.setgroups([gid])
        os.setgid(gid)
        os.setuid(uid)
        _serve_connector_services(resources, providers, uid, gid, selections, search_selection, initialize=initialize,
                                  records_database=records_database, web_search_database=web_search_database,
                                  provider_databases=provider_databases)


def connector_selections(providers, uid, provider_databases, web_search_database=None, *, initialize=None):
    """The root part of the start: check and pin each provider's bookkeeping selection."""
    from .web_search_cap_selection import prepare_search_selection, prepare_connector_selections
    if provider_databases is not None:
        return prepare_connector_selections(providers, uid, provider_databases, initialize=initialize), None
    prepare_connector_selections({key: value for key, value in providers.items() if key != WEB_SEARCH_PROVIDER},
                                 uid, None, initialize=initialize)
    return {}, prepare_search_selection(providers, uid, web_search_database, initialize=initialize)


def connector_services_instance(stop, providers, uid, gid, *, selections, records_database=None,
                                provider_databases=None):
    """The connector services as an instance of the broker domain process (ADR 0068 amendment
    2026-11-02), under the identity that the domain process already holds.

    The launcher checked and pinned the selections as root (``connector_selections``) and passes
    their records; ``stop`` is the instance's own stop. The domain process closes the descriptors."""
    from .web_search_cap_selection import selection_from_record
    if os.getuid() != uid or os.geteuid() != uid or os.getegid() != gid or type(selections) is not dict:
        raise ProviderDenied('Domain instance identity conflicts with its process.')
    providers = provider_table(providers)
    selected = {provider: selection_from_record(record) for provider, record in selections.items()}
    event = threading.Event()

    def watch():
        while not stop.requested and not event.is_set():
            time.sleep(.1)
        event.set()
    threading.Thread(target=watch, name='connector-services-stop', daemon=True).start()
    with ExitStack() as resources:
        _serve_connector_services(resources, providers, uid, gid, selected, None, initialize=None,
                                  records_database=records_database, web_search_database=None,
                                  provider_databases=provider_databases, stop=event)
    if not stop.requested:
        raise ProviderDenied('Connector services ended.')


def _serve_connector_services(resources, providers, uid, gid, selections, search_selection, *, initialize,
                              records_database, web_search_database, provider_databases, stop=None):
    from .runtime_postgresql_profile import protect_service_profile
    configurations = {} if provider_databases is None else provider_databases
    factory = None
    if records_database is not None:
        # docs/editions.md: the records database of the connector kinds that keep recovery records (a named part of
        # the providers registry). The open edition passes none, and it refuses one (`NotOffered`).
        from .extensions import require_provided
        factory = require_provided('kind_record_factory')(records_database, expected_uid=uid)
        resources.callback(factory.close)
    from .connector_call_database import ConnectorCallConnectionFactory, connector_member
    selected = {}
    for provider, configuration in configurations.items():
        descriptor = protect_service_profile(configuration)
        current = ConnectorCallConnectionFactory(descriptor, expected_uid=uid,member=connector_member(provider))
        resources.callback(current.close)
        if provider == WEB_SEARCH_PROVIDER:
            current._web_search_selection = selections[provider]
            current._web_search_profile_hash = configuration['profile_sha256']
        else:
            current._connector_selection = selections[provider]
            current._connector_profile_hash = configuration['profile_sha256']
        selected[provider] = current
    search_factory = None
    if web_search_database is not None:
        descriptor = protect_service_profile(web_search_database)
        search_factory = ConnectorCallConnectionFactory(descriptor, expected_uid=uid,member=connector_member(WEB_SEARCH_PROVIDER))
        resources.callback(search_factory.close)
        search_factory._web_search_selection = search_selection
        search_factory._web_search_profile_hash = web_search_database['profile_sha256']
    options = dict(web_search_factory=search_factory)
    if provider_databases is not None:
        options['provider_factories'] = selected
    if stop is not None:
        options['stop'] = stop
    serve_connector_table(providers, gid, initialize=initialize, records_factory=factory, **options)
