"""docs/editions.md (amendment of 2026-11-26): the extension registries of the core.

A registry is a named list of entries that an installed extension adds to the core.
The core declares each registry here by its kind (:data:`KINDS`).
An extension registers the entries of a kind in the entry point group ``dezk.<kind>``, under the entry name
:data:`ENTRY`.
The value of that entry point is a tuple of entries.
An entry is a mapping of data and callables, and its import runs no other code.
Each entry has an identifier: the value of the key field of its kind (:data:`KEYS`).
Open code walks the entries of a registry, or looks up an identifier that it gets from a stored value or a request.
Open code does not name an entry.

Order.
The entries of a registry are in the order of their ``order`` value (0 when they have none) and then of their
identifier.
The registry reads its entries once per process, and the entries are read-only after that.

Failure semantics.
The open edition loads no extension, so each registry is empty.
A consumer that walks an empty registry does nothing more.
A lookup of an identifier that is not registered (:meth:`Registry.require`) raises :class:`NotOffered`, whose text
names no feature.
A consumer keeps its own open keys in an allowlist, so an empty registry never opens a branch that is not open.
A commercial edition whose ``dezk.<kind>`` entry point is missing refuses (``EditionRefused``), in every process
that reads the registry; it never uses an empty registry in place of the extension.
An extension can declare a manifest (the ``dezk.extensions`` entry point) that names the :data:`INTERFACE` that it
was built against and its kinds; the core does not read it.
A malformed entry or two entries with one identifier refuse too.
R18-27: the registry checks each entry against the shape of its kind (:data:`SHAPES`) when it reads the
entries, before any caller gets one: each required field is present, each field has the type of its shape (with the
types of the elements of a container that its shape names), and a field that neither the shape nor the
extension's own field list (:data:`FIELDS_PART`) names refuses.
The fields that only work as a unit refuse when one is missing (:func:`_unit_refusal`).
So a misspelled field, or a lost field that is required or that belongs to a unit, never reads as absent.
A lost optional field outside a unit reads as absent, and its consumer keeps the answer of its contract.

Hooks.
The core announces the events of :data:`EVENTS` through :func:`run`, :func:`veto`, :func:`around` and
:func:`contribute`, which walk the ``hooks`` registry.
With no hook, nothing runs, a veto allows, a wrap calls directly and a contribution adds nothing.
This is correct for the open edition, which has no policy of its own at these events; a commercial edition without
its registration refuses, so it never runs without its policy.
A guard (:data:`GUARDS`) is read through a required form (:func:`required_run`, :func:`required_veto`,
:func:`required_around`, :func:`required_contribution`): an open tree has no hook there, and a tree with extensions
refuses (``EditionRefused``) when a hook that its extension names for the guard is not registered.
The result of a ``contribute`` guard has a closed contract: each hook of the guard is one that the
extension names for it, a hook with promised keys (:data:`PROMISED`) gives exactly those keys, and a consumer that names
its own keys (``reserved``) refuses a contribution that gives one of them.
An answer of an extension that the core decides on has its exact shape (:func:`exact`).
A launch part whose open answer would be a wider one is read through :func:`required_launch_part` in the same way.

Providers.
The ``providers`` registry holds one value for each extension point of ``workspaces.edition.EXTENSION_POINTS`` that
an extension gives, and :func:`provider` reads it.
The open edition registers none, so :func:`provider` gives None and the caller keeps its open answer.
A commercial edition without the value of a point that it reads refuses.
The registry also holds the named parts of the core that one extension gives whole, and :func:`provided` loads
them in the same way: None in the open edition, a refusal in a commercial edition without the part.

Edition.
A lookup without an environment reads the registries of the tree's edition (``workspaces.edition.open_tree``), never
``DEZK_EDITION``: a tree that declares its extensions reads the commercial registries also when
``DEZK_EDITION=open`` is set by hand, and an open tree has no commercial registration.
A caller that names an edition (``{'DEZK_EDITION': ...}``) reads the registries of that edition.

Scopes.
Each kind names the processes that read it (:data:`KIND_SCOPES`, :data:`SCOPES`).
A process that declares its scope (``workspaces.plugins.enter_scope``) refuses a kind of another scope, so an entry
point never brings a module into a process that must not load it.
A process that declares no scope reads every kind.

Claim class.
The registries are packaging.
The plugin load check is an application guard, not an authorization or operating-system boundary.
"""
import collections.abc
import functools
import os
import uuid
from pathlib import PurePath
from types import MappingProxyType, UnionType
from typing import (AbstractSet, Callable, Generic, Literal, Mapping, NotRequired, Sequence, TypedDict, TypeVar, Union,
                    get_args, get_origin, get_type_hints)

from .edition import COMMERCIAL, EDITION_ENVIRONMENT, EditionRefused, selected_edition
from .errors import ProviderDenied
from . import plugins
from .plugins import SCOPES as SCOPES

# The version of the registry interface. An extension manifest names the version that it was built against.
# 2 (R18-27): ``audited`` of a chat action is required, and the registry checks each entry against its shape.
INTERFACE = 2

# The registry kinds, in a fixed order.
KINDS = ('edition', 'web', 'tools', 'connectors', 'chat_actions', 'launch', 'link_actions',
         'guest_overlays', 'hooks', 'providers')

# The processes that read each kind. A literal, so the release build reads it without an import
# (the release build script follows the entry points of each ``content`` kind).
KIND_SCOPES = {
    'edition': ('web', 'content', 'launcher'),
    'web': ('web',),
    'tools': ('host', 'content', 'web'),
    'connectors': ('host', 'content', 'web'),
    'chat_actions': ('web', 'content'),
    'launch': ('launcher',),
    'link_actions': ('host',),
    # The image build applies the overlays; a host reads the labels of their images (workspaces/image_features.py).
    'guest_overlays': ('build', 'host', 'content', 'web'),
    'hooks': ('web', 'content', 'launcher', 'host', 'build'),
    'providers': ('web', 'content', 'launcher', 'host', 'build'),
}

# The key field that holds the identifier of an entry of each kind.
KEYS = {
    'edition': 'id', 'web': 'id', 'tools': 'id', 'connectors': 'provider', 'chat_actions': 'name',
    'launch': 'name', 'link_actions': 'name', 'guest_overlays': 'component', 'hooks': 'id', 'providers': 'id',
}

# The entry name of a registration in each ``dezk.<kind>`` group and in the ``dezk.extensions`` group. Another entry
# of the same group is a plugin of an earlier form, which the registry does not read.
ENTRY = 'registrations'

NOT_OFFERED = 'This is not offered in this edition.'

T = TypeVar('T')


# The entry shapes of each kind. An entry may also carry ``order`` (an int, 0 when absent). A later slice can add a
# NotRequired field to a shape; a change of a required field changes INTERFACE.
class FeatureGroup(TypedDict):
    """``edition``: a named set of routes, page actions, cards, roles, capabilities and settings that one extension
    adds. The core shows or serves a member of a group only when the edition offers the group."""
    id: str
    routes: tuple[str, ...]
    page_actions: tuple[str, ...]
    cards: tuple[str, ...]
    roles: tuple[str, ...]
    capabilities: tuple[str, ...]
    settings: tuple[str, ...]
    setup_steps: NotRequired[tuple]
    labels: NotRequired[Mapping[str, str]]


class WebExtension(TypedDict):
    """``web``: URL patterns, template blocks, page actions, page context and named view modules. The core appends
    them after its own and serves nothing else. ``bootstrap`` takes the page context and answers frontend slot names
    with the entry identifiers that the page offers (``tenancy.bootstrap_view.offered_slots``). ``bootstrap_fields``
    takes a bootstrap part, the page context and the request, and answers the entries that the extension adds to that
    part (``tenancy.bootstrap_view.extended``). ``views`` maps a key
    to a module path that open web code reads by the key (``control_plane.web_extensions``). A template block slot
    maps to template names (``tenancy/templatetags/extensions.py``); an entry with a ``group`` adds its template
    blocks only where the edition offers that feature group. ``template_folders`` and ``static_folders`` name the
    folders of the extension's own templates and static files; a web release copies them beside the open ones
    (``control_plane.web_templates.publish_templates``), and a name that two folders hold refuses the release.
    ``service_worker`` names the static assets that the service worker route serves after ``tenancy/sw.js``, from
    the same web release (``tenancy.pwa_views.service_worker``)."""
    id: str
    urlpatterns: Callable[[], list]
    group: NotRequired[str]
    template_libraries: NotRequired[Mapping[str, str]]
    template_blocks: NotRequired[Mapping[str, tuple[str, ...]]]
    page_actions: NotRequired[Mapping[str, Callable]]
    page_context: NotRequired[Mapping[str, Callable]]
    bootstrap: NotRequired[Callable]
    bootstrap_fields: NotRequired[Callable]
    views: NotRequired[Mapping[str, str]]
    template_folders: NotRequired[tuple[str | PurePath, ...]]
    static_folders: NotRequired[tuple[str | PurePath, ...]]
    service_worker: NotRequired[tuple[str, ...]]


class ToolKind(TypedDict):
    """``tools``: tool declarations, their host executors, and the turn-frame fields and guest requests that they
    need."""
    id: str
    surface: Literal['agent', 'admin']
    declarations: Callable[[dict], Sequence[dict]]
    executors: Mapping[str, Callable]
    frame_fields: NotRequired[Callable]
    guest_requests: NotRequired[Mapping[str, Callable]]
    redact: NotRequired[Callable]
    advisors: NotRequired[Mapping[str, Callable]]
    profile_extension: NotRequired[Mapping]
    # The read kinds of ``list_records`` and ``inspect_record`` whose Admin results the host holds back from the guest
    # (workspaces/assistant_tools.py ``held``); the conversation and the guest see a placeholder. An admin kind must
    # give both sets. Together they classify each read kind that the entry adds.
    held_reads: NotRequired[frozenset[str]]
    released_reads: NotRequired[frozenset[str]]
    command_members: NotRequired[dict[str, object]]
    # The turn-frame fields that ``frame_fields`` can add, and the check of a turn event that names one of them.
    frame_names: NotRequired[frozenset[str]]
    frame_check: NotRequired[Callable[[dict], bool]]
    # The worker configuration that a kind adds to a turn on the model host, ``turn_configuration(host, binding,
    # channel, root, services, assistant, room_turn)`` (a mapping), and the settings that the worker of the turn
    # reads from its configuration and sets on its broker, ``worker_settings(broker, config)``.
    turn_configuration: NotRequired[Callable]
    worker_settings: NotRequired[Callable]
    # The browser tool service parts of the tools: relay features and their rules, relay reply checks, and the
    # run's tool client, which the console, the launcher and the service read by name
    # (``workspaces.browser_console.browser_part``).
    browser: NotRequired[Mapping[str, object]]
    # The browser tools of the kind, whose results hold no page content (workspaces/tool_provenance.py), and the image
    # labels of the guest parts of its tools: labels of the chain and the labels of one root
    # (workspaces/image_features.py).
    browser_tools: NotRequired[frozenset[str]]
    # The host tools of the kind that a delegated child never gets, because they address the member directly. A tuple
    # or frozenset of non-empty strings; workspaces/model_delegation.py filters them out of a child's host tools, apart
    # from the open list CHILD_BLOCKED_HOST_TOOLS of guest/hermes/protocol.py, and refuses any other value. A kind that
    # gives ``host_tools`` must give it, empty when a child may get each one (R18-27).
    child_blocked: NotRequired[tuple[str, ...] | frozenset[str]]
    # Note: the account topics that the kind adds to the wake topics of a chat stream (workspaces/stream_wake.py).
    wake_topics: NotRequired[tuple[str, ...]]
    # R3-W4: the run effects of the kind by broker action name, each ``(fields, effect)``: the closed request
    # fields of the action (a frozenset with ``action`` and ``run``) and ``effect(service, action, request, owner,
    # bot, run)``; and a host sentence of a turn, ``turn_note(service, owner)`` (workspaces/bot_effects.py). At most
    # one kind gives each (:func:`part`).
    run_effects: NotRequired[Mapping[str, tuple[frozenset[str], Callable]]]
    turn_note: NotRequired[Callable]
    # R4-W4: the further actions of the connector-endpoint registry, ``handler(registry, request)`` by action
    # name (workspaces/connector_endpoint_registry.py). The registry refuses an action that neither the core nor
    # this field serves. At most one kind gives the field (:func:`part`).
    registry_actions: NotRequired[Mapping[str, Callable]]
    image_labels: NotRequired[frozenset[str]]
    root_labels: NotRequired[Mapping[str, tuple[str, ...]]]
    # An admin kind: the tool of each proposal action, the parameter of its target, the feature group of each tool
    # and read kind, the page areas of its reads, and the list kinds of its further list parameters
    # (tenancy.admin_assistant).
    tool_tables: NotRequired[Mapping]
    # An admin kind: whether a prepared proposal may still be confirmed (tenancy.admin_proposal_checks).
    proposal_check: NotRequired[Callable]
    # The host tool table of a turn, ``host_tools(config, session=..., mode=...)``, or None when the
    # worker configuration names none of the kind's tools. The kind must also give ``child_blocked``.
    host_tools: NotRequired[Callable]
    # The guest-streamed file steps of the broker (``ModelBroker.guest_file_step``), by step name. Each
    # step gives ``tools`` (the tool names), ``refusal`` (the text for another tool), ``executor(name)`` (the
    # executor type of a tool) and, for a step with frames of its own on the turn channel, ``frames``.
    file_steps: NotRequired[Mapping[str, Mapping[str, object]]]
    # The private routes of the egress path and the turn channel of a gateway. Each one is a call that
    # loads its module; at most one kind gives each part (:func:`part`). An extension may read further parts of its
    # own kinds by name.
    egress_routes: NotRequired[Callable]
    gateway_channel: NotRequired[Callable]
    # Note: the uncut view of one tool step that a chat card shows, ``view(record)`` (the fields that it adds
    # to the action summary, or None) by tool name (workspaces/conversations.py). At most one kind gives the field
    # (:func:`part`).
    action_views: NotRequired[Mapping[str, Callable]]
    # Note: the node policy operations that the kind's tools need, beyond the operations of the core
    # (workspaces/node_world_runtime.py). Each node world publishes them in its ceiling.
    operations: NotRequired[frozenset[str]]
    # Note: the host RPC response profiles of the kind's tools and the most bytes of each reply, by profile
    # name (workspaces/service_rpc.py). A profile that neither the core nor a kind names refuses.
    rpc_profiles: NotRequired[Mapping[str, int]]


class ConnectorKind(TypedDict):
    """``connectors``: the routes, writes, proxy, credential, transports and grant revocation of one provider. The
    identifier is the stored provider value."""
    provider: str
    routes: Callable[[], Mapping]
    writes: Callable[[], Mapping]
    proxy_factory: Callable
    credential: Callable
    # Each value gives a route transport (workspaces.connector_manifest.route_transports).
    upstreams: NotRequired[Mapping[str, Callable]]
    # The parts that a kind adds to the service that the core composes for its table entry:
    # ``service_parts(entry)`` checks the entry before any state opens, and it gives the call that adds them,
    # ``add(service, endpoints, custody_socket)`` (workspaces/connector_host.py).
    service_parts: NotRequired[Callable]
    service: NotRequired[Callable]
    # The connector table configuration sections that only this kind takes
    # (workspaces.connector_manifest.service_sections); the core takes none.
    sections: NotRequired[tuple[str, ...]]
    host_calls: NotRequired[Callable]
    # The route proxy and service steps of a kind beyond the core MCP kind
    # (workspaces/connector_proxy_service.py, connector_host.py).
    proxy_check: NotRequired[Callable]
    proxy_connection: NotRequired[Callable]
    # The transport of the route proxy upstreams of a kind, from the ``transport`` section of its table entry. The
    # core reads its TLS ``context`` and its ``timeout``, and the kind's ``proxy_factory`` gets it.
    proxy_transport: NotRequired[Callable]
    # The further keywords of the kind's `proxy_factory`, from the socket of the connector authority (its further
    # questions of a route proxy).
    proxy_options: NotRequired[Callable]
    # The route proxy class of the kind's MCP route workers, a subclass of ``workspaces.connector_proxy.RouteProxy``
    # (workspaces/connector_proxy_service.py); without one the core class serves.
    route_proxy: NotRequired[Callable]
    route_writes: NotRequired[Callable]
    service_writes: NotRequired[Callable]
    # The recovery runtime of a kind's service, ``service_recovery(entry, records_factory)``: its ``journal``, its
    # ``recover(service)`` and its ``close()`` (workspaces/connector_host.py provider_core).
    service_recovery: NotRequired[Callable]
    attach: NotRequired[Callable]
    # The model tools and the turn answers of a kind (workspaces/connector_manifest.py; the content
    # service reads them too).
    tools: NotRequired[Callable[[], Mapping]]
    answers: NotRequired[Callable]
    # Note: the stored verification diagnostic codes and their allowed check names of the kind's answers
    # (workspaces/connector_completion.py, read by the content store).
    verification_codes: NotRequired[Callable[[], Mapping[str, frozenset]]]
    # Note: the closed outcomes of a failed read that the stored tool results of the kind's routes hold,
    # beyond the outcomes of the core (``workspaces.conversations.connector_health_outcomes``).
    health_outcomes: NotRequired[frozenset[str]]
    # Note: the fixed host detail of each such outcome of a failed read, by outcome
    # (``workspaces.conversations.connector_read_details``).
    read_details: NotRequired[Callable[[], Mapping[str, str]]]
    # Note: the further terms of a tool catalog query, by query term (workspaces/tool_catalog.py).
    catalog_aliases: NotRequired[Mapping[str, str]]


class ChatAction(TypedDict):
    """``chat_actions``: a chat edge action with its schema, admission capability, record and handler.
    ``schema`` holds the closed request shapes (sets of field names). The edge admits the login at ``capability``,
    then calls ``handler(coordinator, source, cookie, values)``. An open action of the same name keeps its own
    schema. ``audited`` names the audit record that ``workspaces.chat_service.audited_call`` reserves (a
    ``read`` record when ``read`` is true), with the target ``target(values)``. Each action gives ``audited``; None
    marks an action that reserves no record on purpose (R18-27), so a lost value refuses and never drops the
    record.
    An entry with no request shape is not an edge action: it names only a record, or with ``file_schema`` (the closed
    shapes of a ``/chat/files`` request) a file read, which calls ``handler(coordinator, source, cookie, values,
    attachments)`` and admits the login itself.
    ``content`` names the content service requests that the action forwards, ``{request action: (closed request
    shapes, handler)}``; the content service answers each one with ``handler(service, request)`` after its own login
    and key checks (``workspaces.conversation_service.extension_requests``). An open request of the same name keeps
    its own shapes."""
    name: str
    schema: tuple[AbstractSet[str], ...]
    capability: str
    read: bool
    handler: Callable
    audited: str | None
    target: NotRequired[Callable]
    file_schema: NotRequired[tuple[AbstractSet[str], ...]]
    content: NotRequired[Mapping[str, tuple[tuple[AbstractSet[str], ...], Callable]]]


class LaunchService(TypedDict):
    """``launch``: a process set that the launcher starts, with its arguments, environment, sockets, gateway
    attachments and periodic work. The launcher runs each phase (:data:`LAUNCH_PHASES`) in ``after`` order.
    ``harness`` gives the launcher and its qualification scripts named parts, one service for each name
    (:func:`launch_part`). ``markers`` names the state-root paths, launcher option attributes and environment names
    that only this service writes (:func:`check_launch_markers`). A service of named parts only has no ``start``."""
    name: str
    after: tuple[str, ...]
    start: NotRequired[Callable]
    options: NotRequired[Callable]
    check: NotRequired[Callable]
    compose: NotRequired[Callable]
    prepare: NotRequired[Callable]
    environment: NotRequired[Callable]
    connect: NotRequired[Callable]
    connected: NotRequired[Callable]
    attach: NotRequired[Callable]
    tick: NotRequired[Callable]
    finish: NotRequired[Callable]
    harness: NotRequired[Mapping[str, Callable]]
    markers: NotRequired[Mapping[str, tuple[str, ...]]]


class LinkAction(TypedDict):
    """``link_actions``: a host-link action with its closed request fields and its handler.
    ``klass`` is the channel of the action: a host-link direction (``workspaces.host_link_contract``), or
    ``guardian`` for a guardian request (``guardian_read``). ``handler(source)`` makes the callable of the
    receiving side from the source that the receiving host gives; the callable of a ``stream`` action is the back
    half of its stream. A host-link action names the ``roles`` that may call it. A guardian request may name the
    guardian provider ``source`` that it needs."""
    name: str
    scope: str
    klass: str
    fields: frozenset[str]
    stream: bool
    handler: Callable
    stream_handler: NotRequired[Callable]
    guardian_read: NotRequired[bool]
    roles: NotRequired[frozenset[str]]
    source: NotRequired[Callable]


class GuestOverlay(TypedDict):
    """``guest_overlays``: files or a patch for one guest component, and the image labels that follow from it.
    ``patch`` is a relative path in the source tree that the image build reads. The full image build and the
    derivation also read the other fields (scripts/package_guest_overlays.py): the source files that the overlay
    needs (``requires``, all or none), its Ubuntu ``packages``, its ``files`` ({source: root path}), its systemd
    ``units``, an ``install`` step that gets the image root, the ``manifest`` sections that record its files
    ({section: {key: root path}}), the guest kernel configuration symbols that it needs (``kernel_symbols``) and the
    browser of the image in place of Chromium (``browser``)."""
    component: str
    labels: tuple[str, ...]
    patch: NotRequired[str]
    files: NotRequired[Mapping[str, str]]
    requires: NotRequired[tuple[str, ...]]
    packages: NotRequired[tuple[str, ...]]
    units: NotRequired[tuple[str, ...]]
    install: NotRequired[Callable]
    manifest: NotRequired[Mapping[str, Mapping[str, str]]]
    kernel_symbols: NotRequired[tuple[str, ...]]
    browser: NotRequired[Mapping[str, object]]


# The events that the core announces to the ``hooks`` registry, and the four ways that a hook takes part in one.
EVENTS = ('member.adding', 'member.erasing', 'connector.removed', 'grant.revoked',
          'authority.write', 'round.admit', 'model.restrict', 'publication.building',
          'policy.reading', 'observe',
          # The reading of the company activity view, and the further fields of its content snapshot
          # which the hook of the reading takes off again.
          'activity.reading', 'activity.snapshot',
          # Note: the further fields of a run's bot answer (run.bot), and the fields that its reader admits.
          'run.bot', 'run.bot.fields',
          # The connections of a member, the connectors of a company and an invitation.
          'grant.revoking', 'grant.retiring', 'connector.settings', 'connector.card',
          'connections.snapshot', 'security.reading', 'security.history',
          'invitation.issuing',
          # The page shell entries (tenancy/member_hooks.py).
          'shell.fields',
          # The start of an authority writer, the connector routes, the policy features of a company
          # and its groups, the page actions, and the end and resume of a session.
          'authority.starting', 'connector.offer', 'connector.route', 'connector.verifying',
          'group.action', 'group.created', 'policy.features', 'policy.grants', 'policy.revoking',
          'policy.rule', 'session.ended', 'session.resume',
          # The record and edge wake of an app, the renewal steps of the publication cycle and the company
          # controls steps.
          'app.recording', 'app.wake', 'publication.renewing', 'controls.changed', 'controls.tick',
          # The end of a computer start on its host, and the step before a computer stop.
          'computer.started', 'computer.stopping',
          # Note: the boot admission, the starting record, a journal write and the end of a fence of a
          # computer of this host, and a bot turn that joins its running generation (workspaces.computer_host).
          'computer.booting', 'computer.starting', 'computer.recorded', 'computer.reset', 'computer.fenced', 'computer.joining',
          'computer.saving',  # Note: the records that an extension adds to a journal before its save
          'computer.loading',  # Note: the check of the fields that an extension keeps in a loaded journal
          'run.usage',  # R6-W: the further closed fields of one run's usage on the wire
          'alert.kinds',  # R6-W: the further alert kinds of the assistant path and their default severity
          'round.granting',  # Note: the further fields of an administrative round grant of a member
          'round.requesting',  # Note: the further fields of an administrative round request of a company
          # Note: the further block of a connector, and the further records and dependencies of a group.
          'connector.blocking', 'group.catalog', 'group.dependencies',
          'policy.turn',  # R9-S: the further entries of a turn's settings (workspaces.node_model_registry)
          # The further removed model keys and transports that saved settings still name (ADR 0200), read only
          # (tenancy.removed_models, workspaces.model_selection_registry).
          'model.removed',
          # Note: the further sources of a room profile (tenancy.rooms), and how a member connects to an MCP
          # server (tenancy.connector_endpoints).
          'room.sources', 'connector.connecting',
          # Note: the history row of an operator action (tenancy.operator_actions.operator_history).
          'operator.history')
HOOK_KINDS = ('notify', 'veto', 'around', 'contribute')


class Hook(TypedDict):
    """``hooks``: a handler of a core event (:data:`EVENTS`). The core announces the events; an extension may observe,
    refuse, wrap or extend them (:func:`run`, :func:`veto`, :func:`around`, :func:`contribute`). With no hook nothing
    runs, a veto allows, a wrap calls directly and a contribution adds nothing."""
    id: str
    event: str
    kind: Literal['notify', 'veto', 'around', 'contribute']
    handler: Callable
    order: NotRequired[int]


class Provider(TypedDict):
    """``providers``: the single value of one extension point of ``workspaces.edition.EXTENSION_POINTS``, or of a
    named part of the core that one extension gives whole; the identifier is the point or part name. The entry of
    a point names the members that the core calls on its value (``members``); the core reads the value through
    :func:`provider`. The value of a part may be a callable that loads it, so the registration imports no module of
    the part."""
    id: str
    value: object
    members: NotRequired[tuple[str, ...]]


SHAPES = {
    'edition': FeatureGroup, 'web': WebExtension, 'tools': ToolKind, 'connectors': ConnectorKind,
    'chat_actions': ChatAction, 'launch': LaunchService, 'link_actions': LinkAction,
    'guest_overlays': GuestOverlay, 'hooks': Hook, 'providers': Provider,
}


class NotOffered(ProviderDenied):
    """A lookup of an identifier that no extension registered. The text names no feature; the web edge answers 404
    and the chat edge answers not found."""

    def __init__(self, text=NOT_OFFERED):
        super().__init__(text)


class Registry(Generic[T]):
    """The entries of one kind, in their fixed order, read-only."""

    def __init__(self, kind, entries):
        self.kind = kind
        self._entries = _ordered(kind, entries)
        self._by_key = MappingProxyType({entry[KEYS[kind]]: entry for entry in self._entries})

    def entries(self) -> tuple:
        """Every entry, ordered by ``(order, identifier)``."""
        return self._entries

    def get(self, key: str):
        """The entry with identifier ``key``, or None."""
        return self._by_key.get(key)

    def require(self, key: str):
        """The entry with identifier ``key``; :class:`NotOffered` when none is registered."""
        entry = self._by_key.get(key)
        if entry is None:
            raise NotOffered()
        return entry

    def keys(self) -> frozenset:
        """The identifiers of the entries."""
        return frozenset(self._by_key)


def _ordered(kind, entries):
    key, ordered = KEYS[kind], []
    for entry in entries:
        if (not isinstance(entry, Mapping) or type(entry.get(key)) is not str or not entry[key]
                or type(entry.get('order', 0)) is not int):
            raise EditionRefused(f'An entry of the {kind} registry is malformed.')
        ordered.append(MappingProxyType(dict(entry)))
    ordered.sort(key=lambda entry: (entry.get('order', 0), entry[key]))
    names = [entry[key] for entry in ordered]
    if len(set(names)) != len(names):
        raise EditionRefused(f'Two entries of the {kind} registry have one identifier.')
    return tuple(ordered)


# R18-27: the ``providers`` part that names the further fields that an extension's own code reads from the
# entries of each kind, ``{kind: frozenset of field names}``. The core reads none of these fields; a field that neither
# the shape of its kind nor this part names refuses, so a misspelled field never reads as absent.
FIELDS_PART = 'registry_fields'
# The kinds whose entries may add fields to a core entry of the same identifier (the connector kinds of
# ``workspaces.connector_manifest``). The consumer that joins them checks the required fields of each joined entry
# (:func:`check_required`).
JOINED_KINDS = frozenset({'connectors'})


@functools.cache
def _hints(kind):
    return get_type_hints(SHAPES[kind])


def _typed(annotation, value):
    """Whether ``value`` has the type of ``annotation``: its class, a mapping, a callable, a literal value or a type of
    a union. Note: the elements of a container whose annotation names their types have those types too:
    each element of ``tuple[T, ...]``, ``frozenset[T]`` and ``AbstractSet[T]``, each element of a fixed
    ``tuple[A, B]`` (and its length), and each key and value of ``Mapping[K, V]`` and ``dict[K, V]``. A mapping that is
    not a dict or a read-only dict view loads its items when a caller first reads them, so only its basic type is
    checked here: the registry read then imports no module that the registration defers, and the consumer of that
    mapping checks its items."""
    origin = get_origin(annotation)
    if annotation is object:
        return True
    if origin is Literal:
        return value in get_args(annotation)
    if origin in (Union, UnionType):
        return any(_typed(member, value) for member in get_args(annotation))
    base = origin or annotation
    if base is collections.abc.Callable:
        return callable(value)
    # The exact class on purpose: a subclass (a StrEnum value, a bool for an int) refuses, which fails closed.
    if base in (str, int, bool):
        return type(value) is base
    if not isinstance(value, base):
        return False
    arguments = get_args(annotation)
    if not arguments:
        return True
    if base is tuple:
        if len(arguments) == 2 and arguments[1] is Ellipsis:
            return all(_typed(arguments[0], item) for item in value)
        return len(value) == len(arguments) and all(map(_typed, arguments, value))
    if base in (frozenset, collections.abc.Set):
        return all(_typed(arguments[0], item) for item in value)
    if base in (dict, collections.abc.Mapping):
        return (type(value) not in (dict, MappingProxyType)
                or all(_typed(arguments[0], key) and _typed(arguments[1], item) for key, item in value.items()))
    raise TypeError(f'The shape annotation {annotation!r} has parameters that the registry does not check.')


def _names(value):
    """Whether ``value`` is a tuple or frozenset of non-empty strings."""
    return type(value) in (tuple, frozenset) and all(type(name) is str and name for name in value)


def _admin_reads_refused(entry):
    held = entry.get('held_reads')
    released = entry.get('released_reads')
    if type(held) is not frozenset or type(released) is not frozenset or held & released:
        return True
    members = entry.get('command_members', {}).get('READ_KINDS', ())
    if type(members) is not tuple or any(type(row) is not tuple or len(row) != 3 for row in members):
        return True
    if any(type(value) is not str or not value for _, _, value in members):
        return True
    return held | released != frozenset(value for _, _, value in members)


def _unit_refusal(kind, entry):
    """Whether the fields of ``entry`` that work only as a unit are incomplete (R18-27). A tool kind that
    releases guest requests redacts them (``guest_requests`` and ``redact``); an admin tool kind classifies its read
    kinds (``held_reads`` and ``released_reads``); a tool kind with host tools names those that a delegated child never gets
    (``host_tools`` and ``child_blocked``); a tool kind with a browser part names its browser tools (``browser`` and
    ``browser_tools``, a frozenset that is empty when it adds none), and a browser part that adds relay features
    filters them for each run (``features`` and a callable ``run_features``); the audit record of a
    chat action is a name or None (``audited``); a hook names a core event."""
    if kind == 'tools':
        browser = entry.get('browser', {})
        return (('guest_requests' in entry and not callable(entry.get('redact')))
                or (entry['surface'] == 'admin' and _admin_reads_refused(entry))
                or ('host_tools' in entry and not _names(entry.get('child_blocked')))
                or ('browser' in entry and not (type(entry.get('browser_tools')) is frozenset
                                                and _names(entry['browser_tools'])))
                or ('features' in browser and not callable(browser.get('run_features'))))
    if kind == 'chat_actions':
        return entry['audited'] == ''
    if kind == 'hooks':
        return entry['event'] not in EVENTS
    return False


def _own_fields(kind, edition):
    # The fields of ``kind`` that the extension names as its own (:data:`FIELDS_PART`); a providers entry has none.
    if kind == 'providers':
        return frozenset()
    entry = _registry('providers', edition).get(FIELDS_PART)
    fields = entry['value']() if entry is not None and callable(entry['value']) else None
    named = fields.get(kind, frozenset()) if isinstance(fields, Mapping) else None
    if type(named) is not frozenset or not _names(named):
        raise EditionRefused(f'This edition names no fields of its own of the {kind} registry.')
    return named


def _checked(kind, entries, edition):
    """``entries`` of ``kind``, each checked against the shape of its kind (:data:`SHAPES`): each required field is
    present (a kind of :data:`JOINED_KINDS` checks it after the join), no field is unknown (apart from ``order`` and
    the extension's own fields, :data:`FIELDS_PART`), each field has its basic type (:func:`_typed`), and the fields
    of a unit are complete (:func:`_unit_refusal`). Anything else refuses (``EditionRefused``) before a caller gets
    an entry. An application guard, not a security boundary."""
    hints, required, own = _hints(kind), SHAPES[kind].__required_keys__, None
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise EditionRefused(f'An entry of the {kind} registry is malformed.')
        unknown = entry.keys() - hints.keys() - {'order'}
        if unknown and own is None:
            own = _own_fields(kind, edition)
        if ((kind not in JOINED_KINDS and not required <= entry.keys()) or unknown - (own or frozenset())
                or any(not _typed(hints[field], entry[field]) for field in entry.keys() & hints.keys())
                or _unit_refusal(kind, entry)):
            key = entry.get(KEYS[kind])
            raise EditionRefused(f'The {kind} entry{f" {key}" if type(key) is str else ""} is malformed.')
    return entries


def check_required(kind, entries):
    """``entries`` of ``kind``; an entry that lacks a required field of its shape refuses (``EditionRefused``). For
    the consumer of a kind of :data:`JOINED_KINDS`, after it joins the entries with its core entries."""
    for entry in entries:
        if not SHAPES[kind].__required_keys__ <= entry.keys():
            raise EditionRefused(f'An entry of the {kind} registry lacks a required field.')
    return entries


def resolve_edition(environment):
    # The tree's edition when the caller names none; the edition that ``environment`` selects otherwise.
    if environment is None:
        from .edition import own_edition
        return own_edition()
    return selected_edition(environment)


_edition = resolve_edition


@functools.cache
def _registry(kind, edition):
    found = plugins.require(kind, {EDITION_ENVIRONMENT: edition}, name=ENTRY)
    if any(type(value) is not tuple for value in found):
        raise EditionRefused(f'The dezk.{kind} registration must be a tuple of entries.')
    return Registry(kind, _checked(kind, [entry for value in found for entry in value], edition))


def registry(kind, environment=None) -> Registry:
    """The registry of ``kind`` for the tree's edition, or for the edition that ``environment`` names, read once
    per process.
    An unknown kind is a programming error (``ValueError``); a kind outside this process's scope refuses."""
    if kind not in KIND_SCOPES:
        raise ValueError(f'Unknown registry kind {kind!r}.')
    scope = plugins.process_scope()
    if scope is not None and scope not in KIND_SCOPES[kind]:
        raise EditionRefused(f'A {scope} process does not read the {kind} registry.')
    return _registry(kind, _edition(environment))


def part(kind, field, environment=None):
    """The value of ``field`` of the one entry of ``kind`` that gives it, or None when no entry gives it (as in the
    open edition). Two entries that give it refuse (``EditionRefused``), because the core uses one value."""
    found = [entry[field] for entry in registry(kind, environment).entries() if field in entry]
    if len(found) > 1:
        raise EditionRefused(f'Two entries of the {kind} registry give {field}.')
    return found[0] if found else None


@functools.cache
def _handlers(hooks, event, kind):
    for entry in hooks.entries():
        if entry.get('event') not in EVENTS or entry.get('kind') not in HOOK_KINDS or not callable(entry.get('handler')):
            raise EditionRefused(f'The hook {entry["id"]} is malformed.')
    return tuple(entry['handler'] for entry in hooks.entries() if entry['event'] == event and entry['kind'] == kind)


def _hooks(event, kind):
    if event not in EVENTS:
        raise ValueError(f'Unknown hook event {event!r}.')
    return _handlers(registry('hooks'), event, kind)


def run(event, **arguments):
    """Call each ``notify`` hook of ``event`` in registry order, with ``arguments``. With no hook, nothing runs."""
    for handler in _hooks(event, 'notify'):
        handler(**arguments)


def veto(event, **arguments):
    """The refusal of the first ``veto`` hook of ``event`` that refuses, or None when each one allows.
    A hook returns None to allow; any other value is its refusal, which the caller acts on. With no hook, None.
    A refusal is a non-empty str; any other value refuses (``EditionRefused``, R18-27), so a caller that tests
    the refusal for truth never allows it."""
    return _refusal(_hooks(event, 'veto'), event, arguments)


def _refusal(handlers, event, arguments):
    for handler in handlers:
        refusal = handler(**arguments)
        if refusal is not None:
            if type(refusal) is not str or not refusal:
                raise EditionRefused(f'A veto hook of {event} gives a refusal of another shape.')
            return refusal
    return None


# Note: the exact shapes of an answer of an extension that the core decides on (:func:`exact`).
ANSWERS = {
    # True or False, never a truthy or falsy value of another type.
    'bool': lambda value: type(value) is bool,
    # A str, which may be empty.
    'text': lambda value: type(value) is str,
    # None (no refusal) or a non-empty str (the refusal), as a veto (:func:`veto`).
    'refusal': lambda value: value is None or (type(value) is str and bool(value)),
    # A set or frozenset of ``uuid.UUID``, which may be empty.
    'uuids': lambda value: (type(value) in (set, frozenset)
                            and all(type(member) is uuid.UUID for member in value)),
}


def exact(value, shape, what):
    """``value``, the answer of an extension's part or hook that the core decides on, when it has exactly ``shape``
    (:data:`ANSWERS`). Any other value refuses (``EditionRefused``) with ``what`` in the text, so a None, a falsy value
    or a value of a near type never reads as the open answer or as a wider one. An unknown shape is a programming error
    (``KeyError``). An application guard, not a security boundary."""
    if not ANSWERS[shape](value):
        raise EditionRefused(f'This edition gives {what} of another shape.')
    return value


def around(event, call):
    """``call`` wrapped by each ``around`` hook of ``event``; the first hook in registry order is the outermost.
    A hook gets the next call and the arguments: ``handler(call, *args, **kwargs)``. With no hook, ``call``."""
    for handler in reversed(_hooks(event, 'around')):
        call = functools.partial(handler, call)
    return call


# Audit 17 (P2H-1): the guards, ``(event, kind)``, that a tree with extensions must not lose. The core reads
# each one through a required form (:func:`required_run`, :func:`required_veto`, :func:`required_around`,
# :func:`required_contribution`). An extension names the hooks of each guard that it must have (the ``guard_hooks``
# part of the ``providers`` registry: ``{(event, kind): (hook id, ...)}``), so a lost entry of an event that has two
# guard hooks refuses too, and :func:`check_guards` refuses a start without them.
GUARDS = frozenset({
    ('authority.starting', 'notify'), ('authority.write', 'around'),
    ('computer.booting', 'contribute'), ('computer.fenced', 'contribute'), ('computer.joining', 'around'),
    ('computer.loading', 'contribute'), ('computer.recorded', 'contribute'), ('computer.reset', 'contribute'),
    ('computer.saving', 'contribute'), ('computer.starting', 'contribute'), ('connector.blocking', 'around'),
    ('connector.connecting', 'around'), ('connector.removed', 'notify'), ('controls.changed', 'notify'),
    ('controls.tick', 'notify'), ('grant.retiring', 'around'), ('grant.revoked', 'notify'),
    ('grant.revoking', 'around'), ('group.action', 'around'), ('group.catalog', 'contribute'),
    ('group.dependencies', 'contribute'), ('invitation.issuing', 'veto'), ('member.adding', 'veto'),
    ('member.erasing', 'contribute'), ('model.restrict', 'veto'), ('operator.history', 'around'),
    ('policy.features', 'contribute'), ('policy.grants', 'contribute'), ('policy.reading', 'contribute'),
    ('policy.revoking', 'contribute'), ('policy.rule', 'around'), ('policy.turn', 'contribute'),
    ('publication.building', 'notify'),
    ('publication.renewing', 'notify'), ('round.admit', 'contribute'), ('round.granting', 'contribute'),
    ('round.requesting', 'contribute'), ('session.ended', 'notify'),
})
GUARD_PART = 'guard_hooks'
# R18-27 (Codex review item 4a): the key of the ``guard_hooks`` part that gives the keys that a ``contribute``
# guard hook promises, ``{hook id: frozenset of keys}``. Such a hook that gives no mapping with exactly its keys refuses
# (``EditionRefused``), so a lost policy never reads as an empty contribution and a hook never adds a key that it does
# not promise. The part must give this key (an empty mapping when no hook promises keys), and each
# hook id in it is a hook that the part names for a ``contribute`` guard. A hook without a promise may give None.
PROMISED = 'promised'


@functools.cache
def _guard_ids(hooks, providers, event, kind):
    entry = providers.get(GUARD_PART)
    declared = entry['value']() if entry is not None and callable(entry['value']) else None
    if not isinstance(declared, Mapping):
        raise EditionRefused('This edition names no guard hooks.')
    ids = declared.get((event, kind))
    if type(ids) is not tuple or not ids or any(type(name) is not str for name in ids):
        raise EditionRefused(f'This edition names no {event} guard hook.')
    for name in ids:
        found = hooks.get(name)
        if found is None or found['event'] != event or found['kind'] != kind:
            raise EditionRefused(f'This edition registers no {event} hook {name}.')
    # Note: a hook of the guard that the part does not name refuses, so the hooks of a guard are a
    # closed list.
    for found in hooks.entries():
        if found['event'] == event and found['kind'] == kind and found['id'] not in ids:
            raise EditionRefused(f'This edition registers a {event} hook that its guard does not name: {found["id"]}.')
    promised = declared.get(PROMISED)
    listed = frozenset(name for pair, names in declared.items()
                       if type(pair) is tuple and pair in GUARDS and pair[1] == 'contribute' and type(names) is tuple
                       for name in names)
    if (not isinstance(promised, Mapping)
            or any(type(keys) is not frozenset or not keys or not _names(keys) for keys in promised.values())
            or not promised.keys() <= listed):
        raise EditionRefused('This edition names the promised keys of its guard hooks in another shape.')
    return tuple((name, promised[name]) for name in ids if name in promised)


def _promising(name, handler, keys):
    """``handler`` of the guard hook ``name``, which refuses (``EditionRefused``) when it gives no mapping with exactly
    ``keys``."""
    def call(**arguments):
        part = handler(**arguments)
        if not isinstance(part, Mapping) or part.keys() != keys:
            raise EditionRefused(f'The guard hook {name} gives other values than the keys that it promises.')
        return part
    return call


@functools.cache
def _promised_handlers(hooks, event, kind, promises):
    # The handlers of :func:`_handlers`, in the same order, each hook of ``promises`` wrapped by :func:`_promising`.
    keys = dict(promises)
    return tuple(_promising(entry['id'], entry['handler'], keys[entry['id']]) if entry['id'] in keys
                 else entry['handler']
                 for entry in hooks.entries() if entry['event'] == event and entry['kind'] == kind)


def _tree_hooks(event, kind):
    """Note: the ``kind`` hooks of ``event`` for a guard that a tree with extensions must not lose. An open
    tree (``workspaces.edition.open_tree``) has none. A tree that declares its extensions reads the commercial hooks
    whatever DEZK_EDITION says, and refuses (``EditionRefused``) when the guard hooks that its extension
    names (:data:`GUARD_PART`) are not all registered, or when it names none: it never takes the open answer.
    A hook of the guard that the extension does not name refuses too, and a hook with promised keys
    (:data:`PROMISED`) refuses when it does not give exactly them.
    An event and kind that is not a guard of :data:`GUARDS` is a programming error (``ValueError``)."""
    from .edition import open_tree
    if event not in EVENTS:
        raise ValueError(f'Unknown hook event {event!r}.')
    if (event, kind) not in GUARDS:
        raise ValueError(f'{event} {kind} is not a guard.')
    if open_tree():
        return ()
    environment = {EDITION_ENVIRONMENT: COMMERCIAL}
    hooks = registry('hooks', environment)
    promises = _guard_ids(hooks, registry('providers', environment), event, kind)
    handlers = _handlers(hooks, event, kind)
    if not handlers:
        raise EditionRefused(f'This edition registers no {event} hook.')
    return _promised_handlers(hooks, event, kind, promises) if promises else handlers


def check_guard(event, kind):
    """Refuse (``EditionRefused``) as :func:`_tree_hooks` does, before the first effect of a caller whose guard runs
    after its effects (a ``notify`` after a commit); nothing in an open tree."""
    _tree_hooks(event, kind)


def check_guards():
    """Refuse (``EditionRefused``) a process of a tree with extensions that lacks a guard hook of :data:`GUARDS`,
    so that it does not start; nothing in an open tree. An application guard, not a security boundary."""
    for event, kind in sorted(GUARDS):
        _tree_hooks(event, kind)


def required_run(event, **arguments):
    """:func:`run` for a guard: nothing runs in an open tree; a tree with extensions calls its hooks
    (:func:`_tree_hooks`), so a missing hook refuses instead of giving the open answer."""
    for handler in _tree_hooks(event, 'notify'):
        handler(**arguments)


def required_veto(event, **arguments):
    """:func:`veto` for a guard: an open tree allows (None); a tree with extensions asks its hooks
    (:func:`_tree_hooks`), so a missing hook refuses instead of allowing. A refusal of another shape than a
    non-empty str refuses (``EditionRefused``), as in :func:`veto`."""
    return _refusal(_tree_hooks(event, 'veto'), event, arguments)


def required_contribution(event, *, reserved=frozenset(), **arguments):
    """:func:`contribute` for a guard: an open tree gets an empty dict; a tree with extensions takes its hooks
    (:func:`_tree_hooks`), so a missing hook refuses instead of giving the open answer.
    ``reserved`` names the keys of the consumer's own value that a contribution must not replace or remove
: a contribution that gives one of them, or that is not a mapping, refuses (``EditionRefused``)."""
    merged = _merged(_tree_hooks(event, 'contribute'), event, arguments)
    if reserved and (not isinstance(merged, dict) or merged.keys() & reserved):
        raise EditionRefused(f'A hook of {event} contributes a value that the core keeps.')
    return merged


def required_reasons(event, **arguments):
    """Read each guard hook's reasons before combining them. A hook can abstain with None."""
    reasons = []
    for handler in _tree_hooks(event, 'contribute'):
        answer = handler(**arguments)
        if answer is None:
            continue
        if type(answer) not in (list, tuple) or any(type(reason) is not str or not reason for reason in answer):
            raise EditionRefused(f'A {event} hook gives a value of another shape.')
        reasons.extend(answer)
    return reasons


def required_around(event, call):
    """:func:`around` for a guard: an open tree calls ``call``; a tree with extensions takes its hooks
    (:func:`_tree_hooks`), so a missing hook refuses instead of giving the open answer."""
    for handler in reversed(_tree_hooks(event, 'around')):
        call = functools.partial(handler, call)
    return call


def contribute(event, **arguments):
    """The contributions of each ``contribute`` hook of ``event``, with ``arguments``, merged in registry order.
    A hook returns None, a mapping or a list. Mappings merge into one dict, and two hooks that give one key refuse
    (``EditionRefused``); lists join into one tuple. With no hook, or none that gives a value, an empty dict."""
    return _merged(_hooks(event, 'contribute'), event, arguments)


def _merged(handlers, event, arguments):
    merged = None
    for handler in handlers:
        part = handler(**arguments)
        if part is None:
            continue
        if isinstance(part, Mapping) and (merged is None or isinstance(merged, dict)):
            merged = {} if merged is None else merged
            if merged.keys() & part.keys():
                raise EditionRefused(f'Two hooks of {event} contribute one value.')
            merged.update(part)
        elif isinstance(part, (list, tuple)) and (merged is None or isinstance(merged, tuple)):
            merged = (() if merged is None else merged) + tuple(part)
        else:
            raise EditionRefused(f'A hook of {event} contributes a value of another shape.')
    return {} if merged is None else merged


# The launch registry (docs/editions.md amendment of 2026-11-26, R7).
# The launcher reads it at each phase, in this order of the start: options (``options(parser, group)``, the options
# of the service in the group ``launch`` of every launcher mode or ``start`` of a qualifier start), check
# (``check(args, demo_mode=..., effective_mode=...)``, ValueError refuses the parse; it gives None, or the options that
# the command line set and that a service launch does not take), compose (``compose(requested, environ, profile=...,
# mode=...)``, a mapping of the features that the service adds to the selection of the launch; ``requested`` holds
# the launcher attributes and the features of the services before it, ``environ`` is None for a selection that
# exists, and ValueError refuses the selection), prepare
# (``prepare(experiment, publisher_uid)``), environment (``environment(experiment, public_origin,
# launcher_environment, web_uid)``, a mapping for the web process), connect and connected (:class:`ConnectHandoff`,
# before and after the connector chain starts), start (``start(experiment, **context)``, a mapping of launcher
# handoffs or None), attach (``attach(experiment, gateway, **context)``), tick (``tick(experiment, report)``, once for
# each turn of the serve loop) and finish (``finish(experiment, report, cleanup_errors)``).
LAUNCH_PHASES = ('options', 'check', 'compose', 'prepare', 'environment', 'connect', 'connected', 'start', 'attach',
                 'tick', 'finish')
CONNECT_INPUTS = frozenset({'readiness'})


class ConnectHandoff(TypedDict):
    """The result of a ``connect`` phase. The chat launcher calls
    ``connect(experiment, backend=, store=, node=, admission_path=, registrar_uid=, audit=)`` once for each service,
    in ``after`` order, after the audit sink starts and before the connector chain starts. ``node`` is None without
    node sessions. A service returns None, or this mapping: ``environment`` (settings for the web process, added in
    service order), ``host_inputs`` (host inputs of the connector chain, only names of :data:`CONNECT_INPUTS`, and
    no name from two services) and ``close`` (a callable without arguments).
    The launcher calls each ``close`` in reverse order when the chat edge stops, before it waits for the edge
    thread. After the chain starts and its web settings are complete, and before the web process starts, the
    launcher calls ``connected(experiment, model, service=, publisher_uid=, django_groups=, environment=,
    report=)`` for each service. It may add settings to ``environment`` and run the management commands of the web
    identity with it. An exception from either phase stops the start; nothing catches it. The open edition has no
    service, so a start without services gives the chain no host input of these names and the web process no
    setting from them."""
    environment: NotRequired[Mapping[str, str]]
    host_inputs: NotRequired[Mapping[str, object]]
    close: NotRequired[Callable]


def connect_services(experiment, **inputs):
    """Call the ``connect`` phase (:class:`ConnectHandoff`): returns the web settings, the chain host inputs and
    the closes in call order. A result of another shape, an unknown key, a host input outside
    :data:`CONNECT_INPUTS`, or one host input from two services refuses (``EditionRefused``)."""
    environment, host_inputs, closes = {}, {}, []
    for connect in launch_phase('connect'):
        handoff = connect(experiment, **inputs)
        if handoff is None:
            continue
        if not isinstance(handoff, Mapping) or not set(handoff) <= {'environment', 'host_inputs', 'close'}:
            raise EditionRefused('A connect phase gives a result of another shape.')
        given = dict(handoff.get('host_inputs', {}))
        if not set(given) <= CONNECT_INPUTS or host_inputs.keys() & given.keys():
            raise EditionRefused('A connect phase gives an unknown or a repeated host input.')
        if 'close' in handoff and not callable(handoff['close']):
            raise EditionRefused('A connect phase gives a close that is not callable.')
        environment.update(handoff.get('environment', {}))
        host_inputs.update(given)
        if 'close' in handoff:
            closes.append(handoff['close'])
    return environment, host_inputs, tuple(closes)
MARKER_KINDS = ('state', 'arguments', 'environment', 'entries')


@functools.cache
def _launch_order(edition):
    services = _registry('launch', edition).entries()
    names = {service['name'] for service in services}
    placed, ordered = set(), []
    for service in services:
        after = service.get('after', ())
        if type(after) is not tuple or any(name not in names or name == service['name'] for name in after):
            raise EditionRefused('A launch service names a service after it that is not registered.')
    while len(ordered) < len(services):
        ready = [service for service in services
                 if service['name'] not in placed and placed.issuperset(service.get('after', ()))]
        if not ready:
            raise EditionRefused('The launch services name each other in a cycle.')
        ordered.append(ready[0])
        placed.add(ready[0]['name'])
    parts = {}
    for service in ordered:
        for name, part in service.get('harness', {}).items():
            if name in parts or not callable(part):
                raise EditionRefused('Two launch services give one part, or a part is not callable.')
            parts[name] = part
    claimed = {kind: frozenset(marker for service in ordered for marker in service.get('markers', {}).get(kind, ()))
               for kind in MARKER_KINDS}
    return tuple(ordered), MappingProxyType(parts), MappingProxyType(claimed)


def _launch(environment=None):
    # The scope check of :func:`registry`, then the order of the services of the tree's edition (:func:`_edition`).
    registry('launch', environment)
    return _launch_order(_edition(environment))


def launch_services(environment=None) -> tuple:
    """The launch services in ``after`` order: each one after the services that it names, and otherwise in registry
    order. An ``after`` name that is not registered, a cycle, or two services that give one part refuse
    (``EditionRefused``). The open edition has none."""
    return _launch(environment)[0]


def launch_phase(phase, environment=None) -> tuple:
    """The callables of ``phase`` of the launch services, in ``after`` order; empty in the open edition."""
    if phase not in LAUNCH_PHASES:
        raise ValueError(f'Unknown launch phase {phase!r}.')
    return tuple(service[phase] for service in launch_services(environment) if phase in service)


def launch_part(name, environment=None):
    """The named part ``name`` that a launch service gives (``harness``), or None when no service gives it."""
    return _launch(environment)[1].get(name)


def require_launch_part(name, environment=None):
    """The named part ``name``; :class:`NotOffered` when no launch service gives it."""
    part = launch_part(name, environment)
    if part is None:
        raise NotOffered()
    return part


# Audit 17 (P2H-1): the launch parts that a tree with extensions must give, because such a tree has replaced
# the open answer for each one, and it must not fall back to the open answer when its part is missing. The core
# reads each one through :func:`required_launch_part`, and :func:`check_launch_parts` refuses a start without one.
# Note: a part is here when it changes what a start of such a tree runs, records or checks, and its
# absence would take the open answer without a refusal. A part that is not here is optional by contract: without
# it the start offers less and refuses a request for the rest, or the part serves only a fixture, a qualification,
# a test or a report value.
REQUIRED_LAUNCH_PARTS = frozenset({
    'backend_recovery', 'baseline_members', 'ceiling', 'computers', 'connector_chain', 'conversation_keys',
    'coordinator_readers',
    'database_maintenance', 'delivery_log', 'domain_entries', 'experiment_class', 'fixture_steps',
    'further_consumers', 'further_domains', 'launch_watch', 'launch_world', 'member_preparation',
    'metric_environment', 'model_secret_store', 'node_runtime_options', 'options_launch', 'provider_key_check',
    'publisher_records', 'publisher_settings', 'record_sink', 'retained_identities', 'retired_store_custody',
    'serving_options', 'start_steps', 'stop_order', 'storage_members', 'turn_checks', 'turn_records', 'web_settings',
    'worker_record_target'})


def required_launch_part(name):
    """The named launch part ``name`` (:data:`REQUIRED_LAUNCH_PARTS`): None in an open tree
    (``workspaces.edition.open_tree``), whose caller keeps its open answer; a tree with extensions that gives no such
    part refuses (``EditionRefused``), whatever DEZK_EDITION says. It never takes the open answer.
    A name that is not listed is a programming error (``ValueError``)."""
    from .edition import open_tree
    if name not in REQUIRED_LAUNCH_PARTS:
        raise ValueError(f'{name!r} is not a required launch part.')
    if open_tree():
        return None
    part = launch_part(name, {EDITION_ENVIRONMENT: COMMERCIAL})
    if part is None:
        raise EditionRefused(f'This edition gives no {name} launch part.')
    return part


def launch_class(name, base=object, *, methods=()):
    """Note: the class that the required launch part ``name`` gives (:func:`required_launch_part`), or
    None in an open tree, whose caller keeps its open class. An extension must supply a subclass distinct from
    ``base`` with every callable in ``methods``. A malformed class refuses (``EditionRefused``)."""
    part = required_launch_part(name)
    if part is None:
        return None
    try:
        value = part()
    except TypeError as exc:
        raise EditionRefused(f'The {name} launch part is malformed.') from exc
    if (not isinstance(value, type) or value is base or not issubclass(value, base)
            or any(not callable(getattr(value, method, None)) for method in methods)):
        raise EditionRefused(f'The {name} launch part is malformed.')
    return value


def check_launch_parts():
    """Refuse (``EditionRefused``) a launch of a tree with extensions that lacks a part of
    :data:`REQUIRED_LAUNCH_PARTS`, or a guard hook (:func:`check_guards`), so that it does not start; nothing in an
    open tree. An application guard, not a security boundary."""
    for name in sorted(REQUIRED_LAUNCH_PARTS):
        required_launch_part(name)
    check_guards()


def launch_call(name, *args, **options):
    """Call the named part ``name`` with ``args`` and ``options``; :class:`NotOffered` when no launch service gives
    it. ``functools.partial(launch_call, name)`` is a spawn target that reads the part only when the child runs."""
    return require_launch_part(name)(*args, **options)


def check_launch_markers(state=None, arguments=None, environment=None):
    """Refuse (:class:`NotOffered`) a start whose state root ``state``, parsed launcher ``arguments`` or launcher
    ``environment`` holds a launch service marker (:data:`LAUNCH_MARKERS`) that no registered service claims.
    An ``entries`` marker is a folder of the state root that refuses only when it holds an entry (or is not a folder).
    A service that is not offered then never finds its state ignored: the open edition, which has no service,
    refuses a state root that such a service wrote. A registered service checks its own markers in its phases."""
    from pathlib import Path

    def holds_entry(path):
        if not os.path.lexists(path):
            return False
        if path.is_symlink() or not path.is_dir():
            return True
        return next(path.iterdir(), None) is not None
    claimed = _launch()[2]
    environment = os.environ if environment is None else environment
    found = {
        'state': state is not None and any(os.path.lexists(Path(state) / marker)
                                           for marker in LAUNCH_MARKERS['state'] if marker not in claimed['state']),
        'arguments': any(getattr(arguments, marker, None) is not None
                         for marker in LAUNCH_MARKERS['arguments'] if marker not in claimed['arguments']),
        'environment': any(marker in environment
                           for marker in LAUNCH_MARKERS['environment'] if marker not in claimed['environment']),
        'entries': state is not None and any(holds_entry(Path(state) / marker)
                                             for marker in LAUNCH_MARKERS['entries'] if marker not in claimed['entries']),
    }
    if any(found.values()):
        raise NotOffered()


# The launch service markers: stored names that only a launch service writes, so that a start can find the state,
# options and environment of a service that its edition does not offer. They are stored names (docs/editions.md
# amendment of 2026-11-26: stored names do not change), not features of the open edition.
LAUNCH_MARKERS = {
    # ND-TB-1 (owner, 2026-12-01): the database maintenance marker that the operator of an install from before the
    # open edition publishes (``pins/demo-database-migration.pending``, ADR 0198).
    'state': ('computer-backups', 'pins/demo-database-migration.pending',
              *(name for stem in ('effect-activity-content', 'effect-activity-custody', 'generation-operator-database',
                                  'node-activity-database')
                for name in ('pins/' + stem + '.json', stem + '.postgresql-required.json'))),
    'arguments': ('computer_backup_profile', 'backup_execution_database_profile', 'managed_wake_profile',
                  'managed_wake_current_selector', 'managed_wake_capacity_profile', 'private_managed_restart',
                  'private_managed_restart_pin'),
    'environment': ('COMPUTER_BACKUP_HOLD_LOCK', 'CONNECTOR_MEMBER_VPN_REVIEW_FILE'),
    # Note: an earlier open release made this folder; only the connector effect recovery of a
    # launch service writes entries in it. For one release the open start leaves the folder and the former journal
    # pins (``pins/connector-effect-journal-database.json``, ``connector-effect-journal.postgresql-required.json``)
    # in place, unread, so that a rollback finds them.
    'entries': ('connector/effect-recovery',),
}


def provider(point, environment=None):
    """The value that an extension registers for the extension point ``point`` (``workspaces.edition``), or None
    when the tree's edition is open: the open edition registers no value, and the caller keeps its open answer.
    A commercial edition that registers no value for the point, whose entry names no members, or whose value lacks
    a member that its entry names, refuses (``EditionRefused``); it never takes the open answer. A former point id
    (``workspaces.edition.FORMER_POINT_IDS``) reads its new point. An unknown point is a programming error
    (``ValueError``)."""
    from .edition import EXTENSION_POINTS, FORMER_POINT_IDS
    point = FORMER_POINT_IDS.get(point, point)
    if point not in EXTENSION_POINTS:
        raise ValueError(f'Unknown extension point {point!r}.')
    edition = _edition(environment)
    entry = registry('providers', {EDITION_ENVIRONMENT: edition}).get(point)
    if entry is None:
        if edition == COMMERCIAL:
            raise EditionRefused(f'The commercial edition registers no {point} provider.')
        return None
    value, members = entry['value'], entry.get('members')
    if (type(members) is not tuple or not members or any(type(member) is not str for member in members)
            or any(not callable(getattr(value, member, None)) for member in members)):
        raise EditionRefused(f'The {point} provider lacks a member of its extension point.')
    return value


def provided(name, environment=None):
    """The named part ``name`` of the core that one extension gives whole: the ``providers`` entry ``name``, which is
    not a point of ``workspaces.edition.EXTENSION_POINTS``, and whose value is a call that loads the part. The open
    edition registers none, so this gives None and the caller keeps its open answer or refuses
    (:class:`NotOffered`). A commercial edition that registers no such entry, or whose entry loads None, refuses
    (``EditionRefused``); it never takes the open answer. A point name is a programming error (``ValueError``): read
    it with :func:`provider`.
    A caller reads this name from this module when it runs, so a test that patches it applies to each part."""
    from .edition import EXTENSION_POINTS, FORMER_POINT_IDS
    if name in EXTENSION_POINTS or name in FORMER_POINT_IDS:
        raise ValueError(f'{name!r} is an extension point.')
    edition = _edition(environment)
    entry = registry('providers', {EDITION_ENVIRONMENT: edition}).get(name)
    if entry is None:
        if edition == COMMERCIAL:
            raise EditionRefused(f'The commercial edition registers no {name} part.')
        return None
    if not callable(entry['value']):
        raise EditionRefused(f'The {name} part is malformed.')
    value = entry['value']()
    if value is None:
        # Audit 18 (N18-Sf-1): a part that loads None never reads as the open tree, which gives None.
        raise EditionRefused(f'The {name} part is malformed.')
    return value


def require_provided(name):
    """The named part ``name`` (:func:`provided`) for a caller that has no open answer: the open edition refuses
    (:class:`NotOffered`)."""
    value = provided(name)
    if value is None:
        raise NotOffered()
    return value
