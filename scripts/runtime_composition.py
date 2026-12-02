"""The closed runtime composition of the dev world (ADR 0211).

``chat_demo.py start`` with the full profile, node authority and a separate
state root selects ``dev``. The persistent dev world and the qualifications
that start it through ``qualify_crash_matrix.Demo`` on throwaway state roots
both select it, so the profile name never identifies the persistent root.
Its product features, egress, storage selection and deployment fields (roots,
lifetime, listener, public origin, host sizing and successor wait) come from
this one validated value, not from separate launcher branches.
The trusted root launcher supplies every input from its command line and its
root-owned environment files; a client or a model answer supplies none.

This module is side-effect free: it reads no file and starts no process.
Its checks are Application guards. They select a configuration; they are not
an authorization, broker or operating-system boundary.
"""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from runtime_storage import StorageSelection, selection_class, storage_fields
import ipaddress
import os
from pathlib import Path
import re
from types import MappingProxyType
from urllib.parse import urlsplit

# These modules are Django-free; reusing them keeps one definition of each rule.
from workspaces.edition import EditionRefused
from workspaces.hostname_resolver_endpoint import PublicDNSResolverError, checked_resolver_endpoint
from workspaces.room_admission import bound_checked as room_admission_bound_checked
from workspaces.skill_runtime_profile import PROFILE as SKILL_RUNTIME_PROFILE


DEV = 'dev'

# The product features the full profile turns on; each keeps its --no- flag for
# the disposable harnesses that select this composition on throwaway state roots
# (the crash matrix) until an internal issue. The persistent dev restart refuses the off forms of
# alerts, guest tools and browser tools. docs/editions.md: a launch service adds the features of its
# own options to the profile (:func:`composed`).
FULL_PROFILE_FEATURES = ('alerts', 'guest_tools', 'node_authority', 'browser_tools',
                         'admin_assistant')
FULL_PROFILE_EGRESS = ('allow-all', (('1.1.1.1', 53),))
HOSTNAME_EGRESS_MODES = ('none', 'allow-all', 'defaults-plus-team', 'team-only')
DEFAULT_SKILL_RUNTIME_PROFILE = 'desktop-v1'
# The trusted guest sizing names of workspaces.desktop_provider.RESOURCE_PROFILES;
# a test keeps the two equal without importing the provider here.
DESKTOP_RESOURCE_PROFILES = ('compact', 'browser', 'small')
# The launcher attributes of the dev deployment fields (ADR 0211 slice 2).
DEPLOYMENT_FIELDS = ('root', 'state_root', 'artifacts', 'desktop_artifacts', 'interactive_seconds', 'port',
                     'listen_address', 'public_origin', 'desktop_resource_profile', 'host_memory_reserve_gib',
                     'room_admission_bound', 'successor_wait')
# One lowercase DNS label of a public origin host.
DNS_LABEL = re.compile(r'[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?')
# Last labels that select WHATWG IPv4 parsing, within the lowercase DNS form.
NUMERIC_LABEL = re.compile(r'[0-9]+|0x[0-9a-f]*')
# The longest lifetime and the longest successor wait, in seconds.
DAY_SECONDS = 86400


class CompositionRefused(ValueError):
    """The requested selection is not the supported composition; nothing starts."""


@dataclass(frozen=True)
class Features:
    """Product features of one composition. Every field is an explicit bool,
    except the verified skill runtime profile, which is a name or None.
    ``members`` holds the features that the launch services of the edition add (:func:`composed`), as
    ``(name, value)`` pairs in name order; a member reads as an attribute of this value."""
    alerts: bool
    guest_tools: bool
    browser_tools: bool
    node_authority: bool
    admin_assistant: bool
    # Off until an internal issue is ready (owner, 2026-10-24); one explicit switch.
    assistant_bots: bool
    # ADR 0080: host-relayed web search; it follows the connector
    # chain when it is not named.
    web_search: bool
    skill_runtime_profile: str | None
    members: tuple = ()

    def __getattr__(self, name):
        # Python calls this only for a name that is not a field.
        for member, value in self.__dict__.get('members', ()):
            if member == name:
                return value
        raise AttributeError(name)

    def values(self):
        """Each feature by its launcher attribute name: the fields, then the members."""
        return {**{item.name: getattr(self, item.name) for item in fields(self) if item.name != 'members'},
                **dict(self.members)}


# The fields of :class:`Features`; a launch service adds no feature of one of these names.
OPEN_FEATURES = frozenset(item.name for item in fields(Features))


@dataclass(frozen=True)
class Egress:
    """The host-selected ADR 0026 hostname egress mode and public resolvers."""
    mode: str | None
    resolvers: tuple


@dataclass(frozen=True)
class Deployment:
    """Where and how long the dev world runs (ADR 0211 slice 2). The trusted
    root launcher command line supplies each value; the launcher's own
    defaults fill a value that the command line leaves out."""
    root: Path
    state_root: Path
    artifacts: Path
    desktop_artifacts: Path
    # The world's lifetime in seconds (--duration).
    interactive_seconds: int
    port: int
    listen_address: str
    public_origin: str
    desktop_resource_profile: str
    host_memory_reserve_gib: int | None
    room_admission_bound: int | None
    successor_wait: int


@dataclass(frozen=True)
class RuntimeComposition:
    """One closed, validated runtime selection. Construct it only through a
    named selector such as :func:`dev_composition`."""
    profile: str
    features: Features
    egress: Egress
    web_renewable: bool
    durable_backup: bool
    deployment: Deployment
    storage: StorageSelection

    def __post_init__(self):
        check(self)

    def launcher_values(self):
        """The launcher attributes this composition owns, by name."""
        values = self.features.values()
        values['hostname_egress_mode'] = self.egress.mode
        values['hostname_egress_resolver'] = [list(item) for item in self.egress.resolvers]
        values['web_renewable'] = self.web_renewable
        # docs/editions.md: the start of a persistent world selects its protected storage (ADR 0211 ``durable_backup``);
        # an extension's stop backup takes the same selection.
        values['protected_storage'] = self.durable_backup
        values['profile'] = 'full'
        values.update({name: getattr(self.deployment, name) for name in DEPLOYMENT_FIELDS})
        values.update({item.name: getattr(self.storage, item.name) for item in fields(self.storage)})
        return values


def _refuse(message):
    raise CompositionRefused(message)


def _whole(value, low, high):
    return type(value) is int and low <= value <= high


ORIGIN_MESSAGE = ('Public origin must be https://host[:port] exactly as a browser sends it '
                  '(lowercase host, no :443, no path).')


def public_origin_allowed_host(origin):
    """The Django allowed host of a public origin, or '' for no origin.

    The origin is empty, or exactly https://host[:port] in the form a browser
    sends as its Origin, with no path, query, fragment or user part. The host
    is a lowercase LDH DNS name whose last label is not a number (the WHATWG
    URL parser reads such a host as IPv4), a canonical IPv4 address, or a
    canonical IPv6 address with no zone and no IPv4-mapped form. The port is
    left out when it is 443. An IPv6 allowed host keeps its brackets.
    The chat runtime calls this function for dev, fixture and service starts.
    Their launchers and edge share one rule (ADR 0211 sections 2 and 21)."""
    if type(origin) is not str:
        raise ValueError(ORIGIN_MESSAGE)
    if not origin:
        return ''
    try:
        parts = urlsplit(origin)
        host, port = parts.hostname, parts.port  # a malformed port raises ValueError
        if not host:
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None:
            if str(address) != host or (address.version == 6 and (
                    address.scope_id is not None or address.ipv4_mapped is not None)):
                raise ValueError
            allowed = f'[{host}]' if address.version == 6 else host
        else:
            labels = host.split('.')
            if (len(host) > 253 or not all(DNS_LABEL.fullmatch(label) for label in labels)
                    or NUMERIC_LABEL.fullmatch(labels[-1])):
                raise ValueError
            allowed = host
        if port is not None and not 1 <= port <= 65535:
            raise ValueError
        if origin != 'https://' + allowed + ('' if port in (None, 443) else f':{port}'):
            raise ValueError
    except ValueError:
        raise ValueError(ORIGIN_MESSAGE) from None
    return allowed


def check_deployment(deployment):
    """Refuse a malformed dev deployment selection (ADR 0211 section 2)."""
    if type(deployment) is not Deployment:
        _refuse('The start composition needs its deployment selection.')
    for name in ('root', 'state_root', 'artifacts', 'desktop_artifacts'):
        if not isinstance(getattr(deployment, name), Path):
            _refuse('The start roots are host paths.')
    # Lexical, after the working directory is applied: the module reads no file.
    run_root, state_root = (Path(os.path.abspath(item)) for item in (deployment.root, deployment.state_root))
    if run_root.is_relative_to(state_root) or state_root.is_relative_to(run_root):
        _refuse('The state root and the run root must be separate directories.')
    if deployment.interactive_seconds == 0:
        _refuse('A start runs for 60 to 86400 seconds (--duration).')
    if not _whole(deployment.interactive_seconds, 60, DAY_SECONDS):
        _refuse('A start runs for 60 to 86400 seconds (--duration).')
    if not _whole(deployment.port, 0, 65535):
        _refuse('Port must be between 0 and 65535.')
    if deployment.port == 0 and deployment.public_origin:
        # A tunnel or proxy in front of the public origin needs a fixed port.
        _refuse('A public origin requires a fixed --port.')
    try:
        if type(deployment.listen_address) is not str:
            raise ValueError
        ipaddress.ip_address(deployment.listen_address)
    except ValueError:
        _refuse('The listen address must be a numeric IP address.')
    try:
        public_origin_allowed_host(deployment.public_origin)
    except ValueError as exc:
        _refuse(str(exc))
    if deployment.desktop_resource_profile not in DESKTOP_RESOURCE_PROFILES:
        _refuse('Unknown desktop resource profile.')
    if deployment.host_memory_reserve_gib is not None and not _whole(deployment.host_memory_reserve_gib, 1, 65536):
        _refuse('Invalid host memory reserve.')
    if deployment.room_admission_bound is not None:
        # The launcher checks this bound for every mode first, so this copy
        # refuses only a directly constructed value.
        try:
            room_admission_bound_checked(deployment.room_admission_bound)
        except ValueError as exc:
            _refuse('--room-admission-bound: ' + str(exc))
    if not _whole(deployment.successor_wait, 0, DAY_SECONDS):
        _refuse('The successor wait must be from 0 to 86400 seconds.')


def check(composition):
    """Refuse a mixed, missing or conflicting selection. Slice 1 (ADR 0211 section 2)
    adds the rule that dev needs node authority. Each launch service checks the features
    that it adds (:func:`composed`).
    Slice 3 adds the closed storage input.
    Slice 2 adds the deployment rules of :func:`check_deployment` and the
    owner's rule that assistant bots need the administrative assistant.
    The other rules are existing launcher rules; this function is their one
    owner for dev."""
    if composition.profile != DEV:
        _refuse('Unknown runtime composition.')
    features, egress = composition.features, composition.egress
    members = features.members
    if (type(members) is not tuple or any(type(item) is not tuple or len(item) != 2 or type(item[0]) is not str
                                          for item in members)
            or [item[0] for item in members] != sorted({item[0] for item in members} - OPEN_FEATURES)):
        _refuse('Runtime features are explicit selections.')
    for name, value in features.values().items():
        if name == 'skill_runtime_profile':
            if value is not None and (type(value) is not str or not SKILL_RUNTIME_PROFILE.fullmatch(value)):
                _refuse('Skill runtime profile requires a named verified profile, web, model, and the local catalog registry.')
        elif type(value) is not bool:
            _refuse('Runtime features are explicit selections.')
    if (egress.mode is not None and egress.mode not in HOSTNAME_EGRESS_MODES) or type(egress.resolvers) is not tuple:
        _refuse('Unknown hostname egress selection.')
    for item in egress.resolvers:
        try:
            if type(item) is not tuple or type(item[0]) is not str or checked_resolver_endpoint(item) != item:
                raise PublicDNSResolverError('not canonical')
        except (PublicDNSResolverError, IndexError):
            _refuse('Unknown hostname egress selection.')
    if not features.node_authority:
        # The old non-node mode is retired; a directly built value is refused.
        _refuse('The start composition requires node authority; the old non-node mode is retired.')
    # Node authority is on from here, so the rules below omit it.
    # docs/editions.md: each launch service checks the features that it adds. The members of the value are exactly
    # the features that the services of this edition compose, so the open edition refuses a value with a member.
    if composed(features.values(), None, profile=composition.profile, mode='start') != members:
        _refuse('Runtime features are explicit selections.')
    if features.browser_tools and not features.guest_tools:
        _refuse('Browser tools require --guest-tools and --node-authority outside a launch ceiling.')
    # The selector always sets a mode under node authority, so the next two
    # rules refuse only a directly constructed value; they are not launcher
    # path coverage.
    if egress.resolvers and egress.mode is None:
        _refuse('Public hostname DNS requires --hostname-egress-mode.')
    if egress.mode is None:
        _refuse('Node authority requires --hostname-egress-mode and one tenant.')
    if features.assistant_bots and not features.admin_assistant:
        # ADR 0211 owner decision 6 (the answer to open decision 7), 2026-10-24.
        _refuse('Assistant bots require --admin-assistant.')
    if type(composition.web_renewable) is not bool or type(composition.durable_backup) is not bool:
        _refuse('Runtime features are explicit selections.')
    if composition.durable_backup != composition.web_renewable:
        _refuse('The backup selection of the start follows the renewable desktop.')
    check_deployment(composition.deployment)
    if type(composition.storage) is not selection_class():
        _refuse('The start composition needs its storage selection.')


def dev_selected(demo_mode, profile, *, ceiling, principal_topology, node_authority, state_root):
    """True when a start command selects the dev composition: the full
    profile with node authority and a separate state root, outside
    the ceiling of a launch service. A start without a state root is a
    disposable fixture selection and keeps the launcher's own profile rules."""
    return (demo_mode == 'start' and profile in (None, 'full') and not ceiling
            and principal_topology != 'three-principal' and node_authority is not False
            and state_root is not None)


def composed(requested, environ, *, profile, mode):
    """The features that the launch services of this edition add to a selection (docs/editions.md), as ``(name, value)``
    pairs in name order. The open edition has no launch service, so it adds none.

    The launcher calls each service's ``compose`` in ``after`` order. ``requested`` maps a launcher attribute to the
    operator's value, or to None when the command line did not give it; a service also reads the features of the
    services before it. ``environ`` is the trusted launcher environment, or None when the selection exists and the
    service only checks its rules. ``profile`` is the closed composition that is selected or checked (``dev``), or None
    when the launcher resolves its own options; ``mode`` is the launcher mode. A refusal of a service is a
    :class:`CompositionRefused`. A service that names a field of :class:`Features`, or a feature of another service,
    is refused."""
    from workspaces.extensions import launch_phase
    view, members = dict(requested), {}
    try:
        for compose in launch_phase('compose'):
            added = compose(MappingProxyType(view), environ, profile=profile, mode=mode)
            if not added:
                continue
            if (not isinstance(added, Mapping) or any(type(name) is not str for name in added)
                    or added.keys() & (members.keys() | OPEN_FEATURES)):
                _refuse('A launch service composes a feature that it does not own.')
            members.update(added)
            view.update(added)
    except CompositionRefused:
        raise
    except (ValueError, EditionRefused) as exc:
        _refuse(str(exc))
    return tuple(sorted(members.items()))


def selects(name, args):
    """True when the launch service part ``name`` says that the parsed options ``args`` select its fixture.
    Without the part, no start selects it; a tree with extensions without a required part
    (``workspaces.extensions.REQUIRED_LAUNCH_PARTS``), or whose required part answers other than True or False,
    refuses."""
    from workspaces.edition import EditionRefused
    from workspaces.extensions import REQUIRED_LAUNCH_PARTS, launch_part, required_launch_part
    if name not in REQUIRED_LAUNCH_PARTS:
        part = launch_part(name)
        return part is not None and bool(part(args))
    part = required_launch_part(name)
    if part is None:
        return False
    answer = part(args)
    if type(answer) is not bool:
        raise EditionRefused(f'The {name} launch part is malformed.')
    return answer


def dev_composition(requested, environ):
    """The dev composition for the operator's explicit choices.

    ``requested`` maps each feature name to True, False or None (not given),
    plus ``hostname_egress_mode``, ``hostname_egress_resolver`` (a list of
    ``[address, port]`` pairs), ``skill_runtime_profile``, ``web_renewable``
    and ``web_search``,
    and every name in :data:`DEPLOYMENT_FIELDS` and of `runtime_storage.storage_fields()`.
    A missing deployment or storage name is
    refused; the launcher always supplies each one.
    ``requested`` also holds the options of the launch services, which each service reads for its own
    features (:func:`composed`).
    ``environ`` is the trusted launcher environment; only a launch service reads it, for the presence of its
    own configuration.
    A refused selection raises :class:`CompositionRefused` before any setup.
    """
    chosen = {name: requested.get(name) for name in FULL_PROFILE_FEATURES}
    defaulted = {name for name, value in chosen.items() if value is None}
    chosen = {name: True if value is None else value for name, value in chosen.items()}
    members = composed(requested, environ, profile=DEV, mode='start')
    if 'browser_tools' in defaulted and chosen['guest_tools'] is False:
        # Browser tools need guest tools, so they follow them when not named.
        # A named pair stays refused.
        chosen['browser_tools'] = False
    missing_deployment = [name for name in DEPLOYMENT_FIELDS if name not in requested]
    if missing_deployment:
        _refuse('The start composition needs its deployment selection: ' + ', '.join(missing_deployment) + '.')
    mode = requested.get('hostname_egress_mode')
    # Values pass through unchanged except None, so check() refuses a malformed one.
    resolvers = requested.get('hostname_egress_resolver')
    if resolvers is None:
        resolvers = ()
    if not isinstance(resolvers, (list, tuple)):
        _refuse('Unknown hostname egress selection.')
    resolvers = tuple(tuple(item) if isinstance(item, (list, tuple)) else item for item in resolvers)
    if chosen['node_authority'] and mode is None:
        mode = FULL_PROFILE_EGRESS[0]
        if not resolvers:
            resolvers = FULL_PROFILE_EGRESS[1]
    skill = requested.get('skill_runtime_profile')
    if skill is None:
        # The verified Skills Hub's authoring lookup and publication need the
        # same named runtime profile; without it every Add to bot action fails.
        skill = DEFAULT_SKILL_RUNTIME_PROFILE
    renewable = requested.get('web_renewable')
    if renewable is None:
        renewable = True
    bots = requested.get('assistant_bots')
    if bots is None:
        # ADR 0243 section 8: dev runs the assistants as bots, on the way to the host loop.
        bots = chosen['admin_assistant']
    search = requested.get('web_search')
    if search is None:
        # ADR 0080: the dev web chain offers search with no provider connector.
        search = True
    missing_storage = [name for name in storage_fields() if name not in requested]
    if missing_storage:
        _refuse('The start composition needs its storage selection: ' + ', '.join(missing_storage) + '.')
    try:
        storage = selection_class()(**{name: requested[name] for name in storage_fields()})
    except ValueError as exc:
        _refuse(str(exc))
    return RuntimeComposition(
        profile=DEV, storage=storage,
        features=Features(
            alerts=chosen['alerts'], guest_tools=chosen['guest_tools'],
            browser_tools=chosen['browser_tools'], node_authority=chosen['node_authority'],
            admin_assistant=chosen['admin_assistant'],
            assistant_bots=bots, web_search=search, skill_runtime_profile=skill, members=members),
        egress=Egress(mode=mode, resolvers=resolvers),
        web_renewable=renewable,
        durable_backup=renewable,
        deployment=Deployment(**{name: requested[name] for name in DEPLOYMENT_FIELDS}))
