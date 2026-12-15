"""The connector kinds of the edition, and the connector read and write tables.

docs/editions.md (amendment of 2026-11-26): a connector kind adds a provider's routes, writes, proxy, credential,
transports and grant revocation (``workspaces.extensions.ConnectorKind``). Its identifier is the provider value of
the connector table entry, which stored records keep unchanged.
The core registers the ``mcp`` kind here (:data:`MCP`), through the same entry shape as an extension: an MCP server
with no credential or with a member's pasted key, on the host route only.
An extension entry may add parts to the service that the core composes for a table entry (:func:`service_parts`);
the core kind adds none.
:func:`connector_kinds` gives the core kinds and the ``dezk.connectors`` registry together, in the registry order.
An extension entry whose identifier is a core kind adds its fields to that kind, or replaces them.
Its ``upstreams`` join those of the core kind: an extension may add the transport of another registration route.
:func:`route_transports` gives the transports of the MCP kind by registration route; a registration on a route that
no transport takes is refused.
The open edition has only the core kinds.
A consumer looks up the provider of a table entry (``connector_kinds().get``), so a provider that no kind registers
is refused; it never opens a branch of an unregistered provider.
The connector host, its route proxy, the web process and the content service read the kinds (scopes ``host``,
``web`` and ``content``).
:func:`connector_tools`, :func:`turn_answers`, :func:`host_calls` and :func:`read_operations` walk the
kinds for the model tools, the answers of a turn, the host calls of a turn's broker and the logged read operations.
The open edition's core kind has none of them, so it offers no such tool, answer or host call.

:func:`manifests` gives the read manifest of each kind that has a connector service of its own.
:func:`connector_extension` gives the further calls of an extension to callers that do not read the connector
kinds. They come from a named part of the providers registry (``workspaces.extensions.provided``); the open
edition gets none. :func:`assemble_host_calls` and :func:`add_turn_host_tools` keep the shapes of their callers over
the connector kinds; a caller of :func:`turn_answers` keeps its open answer when no kind has answers.
A tree with extensions that lacks the part refuses (``EditionRefused``); it never takes the empty tables.
Each call is a process-local lookup that makes no database query.
These are application guards, not a security boundary.
"""
import functools
from types import MappingProxyType


MCP_PROVIDER = 'mcp'
EMPTY = MappingProxyType({})


def _mcp_routes():
    """The MCP kind has no read manifest: its service follows the endpoint registry per call."""
    from .connector_routes import ROUTE_TABLE
    return MappingProxyType({'manifest': None, 'table': ROUTE_TABLE})


def _mcp_proxy(config, *, remote_mcp, **resources):
    """The proxy of an MCP route proxy worker: only ``/mcp/<label>`` (docs/editions.md decision 2b)."""
    return remote_mcp


def _mcp_credential(layout):
    """The MCP credential of a route proxy worker: a pasted key only. The core refuses a layout that holds company
    client secrets, because no part of the core reads them."""
    _no_client_secrets(layout)
    from .connector_proxy import MCPCredential
    return MCPCredential()


def _host_route():
    """The core route transport of the MCP kind: the host route (``direct_host``)."""
    from .connector_proxy_mcp import HostRoute
    return HostRoute


def _no_client_secrets(layout):
    if isinstance(layout, dict) and layout.get('client_secrets') is not None:
        from .extensions import NotOffered
        raise NotOffered()


# The core connector kind: remote MCP servers with no credential or a pasted key.
MCP = MappingProxyType({
    'provider': MCP_PROVIDER,
    'routes': _mcp_routes,
    'writes': lambda: EMPTY,
    'proxy_factory': _mcp_proxy,
    'credential': _mcp_credential,
    'upstreams': MappingProxyType({'direct_host': _host_route}),
})
CORE_KINDS = (MCP,)


def connector_kinds():
    """The connector kinds of this process's edition: the core kinds with the ``dezk.connectors`` entries."""
    from .extensions import registry
    return _kinds(registry('connectors'))


@functools.cache
def _kinds(extension):
    from .extensions import Registry, check_required
    added = {entry['provider']: entry for entry in extension.entries()}
    core = [_joined(entry, added.pop(entry['provider'], {})) for entry in CORE_KINDS]
    # R18-27: an extension entry may add fields to a core kind; each kind after the join has every required field.
    return Registry('connectors', check_required('connectors', [*core, *added.values()]))


def _joined(entry, extra):
    """A core kind with the fields of an extension entry. The ``upstreams`` of both join; a route of the core kind
    stays its own."""
    joined = {**entry, **extra}
    if 'upstreams' in extra:
        joined['upstreams'] = MappingProxyType({**extra['upstreams'], **entry.get('upstreams', {})})
    return joined


def require_kind(provider):
    """The connector kind of ``provider``; NotOffered when no kind registers it."""
    return connector_kinds().require(provider)


def route_transports():
    """The route transports of the MCP kind, by registration route value (its ``upstreams``).

    A route transport has ``section`` (the connector table configuration section that holds its runtime, or None),
    ``runtime(section, ca_choices)`` when it has a section, ``admits(runtime, from_host)`` and
    ``upstream(routes, runtime, registration, operations, *, tenant, label)``, which gives the route proxy upstream
    and the target. A route transport of an extension also has ``registered(registration)`` (the checked registered identity of a
    registration on its route), ``unavailable_source`` and ``unavailable`` (the resolution source and the refusal text
    of a registration that no host transport serves) and ``diagnostics_section`` (the section of its connector
    diagnostics, or None). It may give more calls of its route.
    The open edition has the host route only."""
    return {route: make() for route, make in require_kind(MCP_PROVIDER).get('upstreams', EMPTY).items()}


def route_names():
    """The registration route values of the MCP kind's route transports: the host route, and each route that an
    extension adds. No route transport is made."""
    return tuple(require_kind(MCP_PROVIDER).get('upstreams', EMPTY))


def route_transport(route):
    """The route transport of the registration route ``route``; NotOffered when no kind registers one."""
    transport = route_transports().get(route)
    if transport is None:
        from .extensions import NotOffered
        raise NotOffered()
    return transport


def service_sections():
    """The connector table configuration sections that the extensions add (docs/editions.md): the ``sections`` of the
    connector kinds, and the ``section`` and ``diagnostics_section`` of the MCP kind's route transports. The core adds
    none, so the open edition refuses an entry that holds one."""
    names = {name for kind in connector_kinds().entries() for name in kind.get('sections', ())}
    for transport in route_transports().values():
        names.update(name for name in (transport.section, getattr(transport, 'diagnostics_section', None))
                     if name is not None)
    return frozenset(names)


def kind_sections(config):
    """The sections that the connector kind of the entry ``config`` takes; none for a provider with no kind."""
    kind = kind_of(config)
    return frozenset(() if kind is None else kind.get('sections', ()))


def section_routes(config):
    """By registration route, the route transport of each section of the MCP kind that the entry ``config`` holds."""
    return {route: transport for route, transport in route_transports().items()
            if transport.section is not None and config.get(transport.section) is not None}


def diagnostic_routes(config):
    """By registration route, the route transport of each diagnostics section that the entry ``config`` holds."""
    return {route: transport for route, transport in route_transports().items()
            if getattr(transport, 'diagnostics_section', None) is not None
            and config.get(transport.diagnostics_section) is not None}


def kind_of(config):
    """The connector kind of the connector table entry ``config``, or None when no kind registers its provider."""
    provider = config.get('provider') if isinstance(config, dict) else None
    return connector_kinds().get(provider) if type(provider) is str else None


def kind_call(config, field):
    """The ``field`` call of the connector kind of ``config``; NotOffered when no kind registers one."""
    kind = kind_of(config)
    if kind is None or kind.get(field) is None:
        from .extensions import NotOffered
        raise NotOffered()
    return kind[field]


def service_parts(config):
    """The call that adds the parts of the connector kind of ``config`` to the service that the core composes for
    this table entry, ``add(service, endpoints, custody_socket)``, or None when the kind adds none.

    The kind checks the entry here, before any state opens (its ``service_parts``). The core kind adds no part, so
    the core refuses an entry that holds company client secrets (``NotOffered``): no part of the core reads them.
    This is an application guard."""
    kind = kind_of(config)
    parts = None if kind is None else kind.get('service_parts')
    if parts is None:
        _no_client_secrets(config)
        return None
    return parts(config)


def manifests():
    """The read manifests of the kinds that have a connector service of their own, by provider."""
    return {kind['provider']: kind['routes']()['manifest'] for kind in connector_kinds().entries()
            if kind.get('service') is not None}


def _with(field):
    return tuple(kind[field] for kind in connector_kinds().entries() if kind.get(field) is not None)


def connector_tools():
    """The model tools of the connector kinds by tool key; empty when no kind has one. Built once per process."""
    return _tools(connector_kinds())


def provider_tool_names():
    """The names of the read and change tools of :func:`connector_tools`; empty when no kind has one."""
    return frozenset(name for tool in connector_tools().values() for name in (tool.NAME, tool.CHANGE_NAME))


def source_tool():
    """The registered connector tool that declares ``SOURCE_FAMILIES`` (each action to the source it reads), or None."""
    return next((tool for tool in connector_tools().values() if getattr(tool, 'SOURCE_FAMILIES', None) is not None),
                None)


@functools.cache
def _tools(kinds):
    tools = {}
    for kind in kinds.entries():
        if kind.get('tools') is not None:
            tools.update(kind['tools']())
    return MappingProxyType(tools)


def turn_answers():
    """The answers of a turn of the first kind that has them, or None when no kind has them."""
    found = _with('answers')
    return found[0]() if found else None


def host_calls():
    """The host calls of a turn's broker of each kind that has them, in the registry order."""
    return tuple(calls() for calls in _with('host_calls'))


def read_operations():
    """The logged read operations of the kinds that have a connector service of their own. Built once per
    process."""
    return _read_operations(connector_kinds())


@functools.cache
def _read_operations(kinds):
    return frozenset(operation for kind in kinds.entries() if kind.get('service') is not None
                     for operation in kind['routes']()['manifest']['operations'])


def _extension_part():
    """The further calls of an extension, or None in the open edition, which has none."""
    from .extensions import provided
    return provided('connector_extension')


def connector_extension():
    """The further calls of an extension (a named part of the providers registry), for a caller that has no open answer.
    The open edition refuses (``NotOffered``)."""
    from .extensions import require_provided
    return require_provided('connector_extension')


def assemble_host_calls(config, mode):
    """The call that sets the host calls of a turn's broker (the ``host_calls`` of a connector kind, ADR 0266),
    after it checked the turn's connections, or None. The open edition has none: its broker keeps no such call, and
    it refuses (``NotOffered``) a turn that names a proxy source reader or a connector tool entry of another provider
    than MCP."""
    calls = host_calls()
    if calls:
        return next((call for call in (kind.assembly(config, mode) for kind in calls) if call is not None), None)
    offered = config.get('host_connector_tools') or []
    if config.get('host_proxy_sources') is not None or any(
            isinstance(entry, dict) and entry.get('enabled') is True and entry.get('provider') != MCP_PROVIDER
            for entry in (offered if isinstance(offered, list) else [offered])):
        from .extensions import NotOffered
        raise NotOffered()
    return None


def add_turn_host_tools(broker, context, connected):
    """Add the host tools of one turn from the ``host_calls`` of each connector kind to ``broker`` (ADR 0266), with
    the turn's ``context`` and the owner's ``connected`` state. The open edition's broker has none."""
    for calls in host_calls():
        calls.turn_tools(broker, context, connected)
