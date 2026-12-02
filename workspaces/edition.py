"""The edition contract of docs/editions.md: the extension points and their open defaults.

The open edition (``open``) and an edition with extensions (``commercial``) share one core.
The core declares each extension point of docs/editions.md decision 3 as a ``Protocol``.
The open edition gives a default, for example ``NullAudit``; an extension gives a plugin.
A launch service names the module of each plugin (its ``extension_point_modules`` part), so this module names no
module of an extension.
An extension's launch checks its own plugins; it never uses an open default in place of one (decision 3).

The Protocols are a first contract until an internal issue gives the extension points an interface version.
This module is Django-free and side-effect free: it imports no plugin and starts nothing.
Only :func:`feature_groups` reads a plugin, through ``workspaces.extensions``, when it is called.
"""

from collections import OrderedDict
import functools
import hashlib
from importlib.metadata import entry_points
import json
import os
from pathlib import Path
import threading
import tomllib
from typing import Protocol, runtime_checkable
from uuid import uuid4


EDITION_ENVIRONMENT = 'DEZK_EDITION'
OPEN = 'open'
COMMERCIAL = 'commercial'
EDITIONS = (OPEN, COMMERCIAL)


class EditionRefused(ValueError):
    """The edition selection or its plugins cannot start; nothing starts."""


@runtime_checkable
class AuditSink(Protocol):
    """Reserve, annotate, finish and ping, in the current dictionary call shape.

    A reservation returns its event identifier; any other request returns ``True`` when it is recorded.
    The open edition's ``NullAudit`` records nothing: it answers a record request with :data:`UNRECORDED`,
    never with ``True``. A caller checks an answer with :func:`audit_accepted`, which takes UNRECORDED only in an open tree.
    """

    def __call__(self, request: dict) -> object: ...


@runtime_checkable
class ContentCipher(Protocol):
    """Seal and open stored conversation content for one context (tenant, subject, record)."""

    def seal(self, context: dict, data: bytes) -> bytes: ...

    def open(self, context: dict, sealed: bytes) -> bytes: ...


@runtime_checkable
class SecretStore(Protocol):
    """Model provider keys and connector tokens; a value stays on the host and never goes to a guest."""

    def resolve(self, scope: dict) -> bytes: ...


@runtime_checkable
class KeyRetirement(Protocol):
    """Whether a key is retired (decision 4); the open edition does not use it."""

    def retired(self, key: dict) -> bool: ...


@runtime_checkable
class DeliveryRecorder(Protocol):
    """Record a transcript delivery before the transcript write."""

    def record(self, delivery: dict) -> object: ...


@runtime_checkable
class RetentionPolicy(Protocol):
    """Remove conversation rows and files whose retention has ended.

    The registered value of the point (``workspaces.extensions.provider``) gives the other calls of its extension;
    its registration names them (``members``), as the module comment below says."""

    def expire(self, now: float) -> int: ...


@runtime_checkable
class HostSet(Protocol):
    """The hosts that can take a computer.

    The registered value of the point (``workspaces.extensions.provider``) gives the other calls of its extension;
    its registration names them (``members``), as the module comment below says."""

    def hosts(self) -> tuple: ...


@runtime_checkable
class ServiceSet(Protocol):
    """The long-running services that a launch starts, by name."""

    def services(self) -> tuple: ...


@runtime_checkable
class FeatureSet(Protocol):
    """The Django apps, routes, panels and tools that a plugin adds, as identifiers of :func:`feature_groups`."""

    def features(self) -> tuple: ...


@runtime_checkable
class ComputerDensity(Protocol):
    """Decision 2e: how many computers one host holds. The open default charges declared memory,
    reads a level from the declared charges, never rests a computer and keeps the root of each boot configuration
    (``workspaces.computer_density.DeclaredDensity``); an extension can give another.
    A level that cannot be read keeps the last level; a rest bound of None rests nothing; ``configure_root`` can
    change the root of one boot configuration, and gives None."""

    def charge_mib(self, state) -> int: ...

    def level(self) -> int: ...

    def rest(self, level: int, background: bool): ...

    def configure_root(self, state, config): ...


EXTENSION_POINTS = {
    'audit': AuditSink, 'content_cipher': ContentCipher, 'secret_store': SecretStore,
    'key_retirement': KeyRetirement, 'delivery_recorder': DeliveryRecorder,
    'retention': RetentionPolicy, 'hosts': HostSet, 'services': ServiceSet,
    'features': FeatureSet, 'density': ComputerDensity,
}

# Like FORMER_PROVIDER_IDS of the providers registrations: the former ids of the renamed extension points,
# for one release, so that a reader of a former id still finds the value of its new id
# (``workspaces.extensions.provider``). A later release removes them.
FORMER_POINT_IDS = {'capacity': 'hosts'}

# docs/editions.md decisions 1, 2b and 2c, amendment of 2026-11-26: the feature groups are the entries of
# the ``edition`` registry (workspaces/extensions.py). An extension adds each group; the core names none.
def feature_groups(edition):
    """The identifiers of the feature groups that the extensions of ``edition`` register, in registry order. The
    open edition registers none; a commercial edition without its ``dezk.edition`` registration refuses, and so does
    one whose registration gives no group, so the web settings of a commercial tree never take the open answer (no
    group). An application guard, not a security boundary."""
    if edition not in EDITIONS:
        raise EditionRefused(f'{EDITION_ENVIRONMENT} must be open or commercial.')
    from .extensions import KEYS, registry
    groups = tuple(entry[KEYS['edition']] for entry in registry('edition', {EDITION_ENVIRONMENT: edition}).entries())
    if edition == COMMERCIAL and not groups:
        raise EditionRefused('This edition registers no feature group.')
    return groups


# docs/editions.md amendment of 2026-11-26: an extension registers one value for a point in the ``providers``
# registry (``workspaces.extensions.provider``). The Protocol of ``audit``, ``secret_store`` and ``density`` is the
# type of the object that one consumer uses; the registered value of such a point is the provider that makes those
# objects and gives the other calls of the point. The registration names the members that the core calls on its
# value (``members``), and a value that lacks one of them refuses (``EditionRefused``). The core holds no member list.


class OpenFeatures:
    """The open ``FeatureSet``: no feature group (docs/editions.md decision 3)."""

    def features(self):
        return ()


class CommercialFeatures:
    """The commercial ``FeatureSet``: every feature group that its extension registers."""

    def features(self):
        return feature_groups(COMMERCIAL)


def feature_set(edition):
    """The ``FeatureSet`` of an edition; any other value refuses."""
    if edition == OPEN:
        return OpenFeatures()
    if edition == COMMERCIAL:
        return CommercialFeatures()
    raise EditionRefused(f'{EDITION_ENVIRONMENT} must be open or commercial.')


def enabled_features(edition):
    """The feature groups that an edition offers, checked against the groups that its extensions register."""
    features = feature_set(edition).features()
    if type(features) is not tuple or any(name not in feature_groups(edition) for name in features):
        raise EditionRefused('A FeatureSet names an unknown feature group.')
    return frozenset(features)


# The answer of NullAudit to a record request: the request is accepted and nothing is recorded.
# It is a plain JSON value, so it crosses a host service socket unchanged. A recording audit service never sends it.
UNRECORDED = {'recorded': False}

# The record requests that the open services send to their AuditSink (docs/editions.md decision 5). Each is
# a wire action name; the sink keeps no record of them.
RECORD_ACTIONS = frozenset({
    'annotate', 'finish', 'admin-finish', 'append', 'record-tool-review',
    'hostname-window-activate', 'hostname-window-renew', 'hostname-window-total', 'hostname-window-terminal-window',
    'hostname-window-succession'})
NOT_OFFERED = 'This audit request is not offered in this edition.'
# The v2 model rounds whose reservation event NullAudit remembers, so an exact replay gets the same event.
# The least recently reserved round leaves first. An entry is a (run, round) key, a 32-byte digest and an event.
NULL_ROUND_MEMORY = 4096


def open_tree():
    """Whether this code tree is the open edition by its own declaration (:func:`declared_edition`), never by the
    environment: a tree without the open marker is commercial, and a malformed declaration refuses."""
    return declared_edition() == OPEN


def open_only(refusal):
    """Refuse (:class:`EditionRefused` with ``refusal``) outside an open tree (:func:`open_tree`): for a caller whose
    open answer only an open tree may take, so that a tree with extensions never takes it. An
    application guard, not a security boundary."""
    if not open_tree():
        raise EditionRefused(refusal)


def own_edition():
    """The edition of this code tree (:func:`open_tree`), never of ``DEZK_EDITION``: a part lookup without
    an environment (``workspaces.extensions``) reads the registries of this edition."""
    return OPEN if open_tree() else COMMERCIAL


def launch_edition_of(args):
    """The launch edition that a launcher's parsed ``args`` hold (``args.edition``, which the launcher parse sets), or
    the edition of this code tree (:func:`own_edition`) when ``args`` is None or holds none."""
    return getattr(args, 'edition', None) or own_edition()


def audit_accepted(answer):
    """Whether an ``AuditSink`` answer to a record request lets the effect continue: ``True`` (recorded), or
    :data:`UNRECORDED` only in an open tree (:func:`open_tree`), whose NullAudit records nothing. A commercial
    tree refuses UNRECORDED like any other answer, so a commercial process wired to NullAudit fails closed.
    This is an application guard, not an audit control."""
    return answer is True or answer == UNRECORDED and open_tree()


class NullAudit:
    """The open ``AuditSink``: it keeps no record and makes no audit claim (docs/editions.md decision 5).

    It answers a closed set of actions. A reservation (``reserve`` or ``*-reserve``) gets the caller's own event
    when the request names one, or else a new unique event identifier, because the model ledger refuses a
    repeated ``audit_event``; the identifier names no record. A record request of :data:`RECORD_ACTIONS` gets
    :data:`UNRECORDED`, never ``True``. A ``ping`` gets ``True``: the sink answers, and a ping records nothing.
    Every other action refuses with :data:`NOT_OFFERED`: a read of the audit (``inspect``, ``checkpoint``,
    ``retired``, ``export``, ...) has no record to read, and an unknown action is not in the set.
    A reservation in a tree that is not open (:func:`open_tree`) refuses (``EditionRefused``): a tree with extensions
    reserves in its own audit, never here.
    A reservation under a published budget limit refuses: the open edition has no usage tracking or budget limits
    (docs/editions.md decision 2c), so it has no usage record to check the cap against, and a cap fails closed.

    A v2 model round (``model.respond``, schema 2) that names its ``run`` and ``round`` gets the same event
    again for an exact replay of the same metadata, as a recording model audit returns its stored reservation,
    so the broker accepts a guest's resent round. Other metadata for the same run and round refuses. The sink
    holds only a digest of the metadata and the event, in process memory, for the
    :data:`NULL_ROUND_MEMORY` most recent rounds; it writes no record. A replay of an evicted round gets a new
    event, and the broker refuses it as before. This is an application guard, not an audit record or a boundary.
    """

    def __init__(self):
        self._rounds = OrderedDict()
        self._lock = threading.Lock()

    def _round_event(self, metadata):
        """The event of a v2 round reservation: the remembered event of an exact replay, or a new one."""
        from .firecracker import ProviderDenied
        key = metadata['run'], metadata['round']
        try:
            encoded = json.dumps(metadata, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        except (TypeError, ValueError):
            raise ProviderDenied('Model audit metadata denied.') from None
        digest = hashlib.sha256(encoded).digest()
        with self._lock:
            known = self._rounds.get(key)
            if known is not None:
                if known[0] != digest:
                    raise ProviderDenied('Conflicting model audit round.')
                self._rounds.move_to_end(key)
                return known[1]
            event = str(uuid4())
            self._rounds[key] = (digest, event)
            if len(self._rounds) > NULL_ROUND_MEMORY:
                self._rounds.popitem(last=False)
            return event

    def __call__(self, request):
        if type(request) is not dict or type(request.get('action')) is not str:
            raise EditionRefused('Invalid audit request.')
        action = request['action']
        if action == 'reserve' or action.endswith('-reserve'):
            # Audit 17 (P2H-6): only an open tree reserves in NullAudit. A tree with extensions that reaches it
            # (a missing audit part) refuses before the effect, so no effect runs without reserved audit capacity.
            if not open_tree():
                raise EditionRefused('This edition reserves no audit in NullAudit.')
            if capped(request.get('budget')):
                from .firecracker import ProviderDenied
                raise ProviderDenied('A published budget limit needs the commercial edition.')
            if type(request.get('event')) is str:
                return request['event']
            metadata = request.get('metadata')
            if (action == 'reserve' and type(metadata) is dict and metadata.get('operation') == 'model.respond'
                    and metadata.get('schema') == 2 and type(metadata.get('run')) is str
                    and type(metadata.get('round')) is int):
                return self._round_event(metadata)
            return str(uuid4())
        if action in RECORD_ACTIONS:
            return dict(UNRECORDED)
        if action == 'ping':
            return True
        from .firecracker import ProviderDenied
        raise ProviderDenied(NOT_OFFERED)


class NullPublication:
    """The open stand-in for the operator record publication of a database preparation.

    The preparation and its source selections check that a record is reserved and then finished.
    This object keeps that sequence in memory for the life of the process, so those ordering checks
    still hold, and it writes nothing: the open edition makes no audit claim for a preparation.
    """

    def __init__(self):
        self._events = {}

    def reserve(self, record):
        # Audit 18 (N18-SL-2): only an open tree keeps a preparation record in memory. A tree with extensions
        # that reaches this object (a lost part) refuses at the record reserve, as NullAudit does.
        open_only('This edition keeps no preparation record in NullPublication.')
        request = record['request']
        if request in self._events:
            raise EditionRefused('Repeated preparation record.')
        self._events[request] = ('reserved',)
        return request

    def outcome(self, record, request, outcome):
        if request != record['request'] or request not in self._events:
            raise EditionRefused('Unknown preparation record.')
        self._events[request] = (*self._events[request], outcome)

    def events(self, record):
        return self._events.get(record['request'], ())


class NullAuditCore:
    """``NullAudit`` behind a host service socket, for a consumer that names only a socket path."""

    def __init__(self):
        self.sink = NullAudit()

    def handle(self, request, uid):
        return self.sink(request)


def _null_audit_process(path, uid, gid):
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    from .service_rpc import serve
    server = serve(path, NullAuditCore())
    os.chmod(path, 0o666)
    server.serve_forever()


def serve_null_audit(path, *, uid=None, gid=None):
    """Serve ``NullAudit`` at ``path`` and return the server thread's server, or the process.

    With ``uid`` the root launcher serves it in a child process under that service user, because a
    consumer checks the peer uid of its audit service. Any local service may connect: the sink writes
    nothing and answers only the closed action set of ``NullAudit``.
    Only an open tree serves it (audit 17 P2H-6); a tree with extensions refuses (``EditionRefused``).
    """
    if not open_tree():
        raise EditionRefused('This edition serves no NullAudit.')
    if uid is not None:
        import multiprocessing
        process = multiprocessing.get_context('spawn').Process(
            target=_null_audit_process, args=(str(path), uid, uid if gid is None else gid), name='null-audit', daemon=True)
        process.start()
        import time
        deadline = time.monotonic() + 10
        while not os.path.exists(path):
            if time.monotonic() > deadline or not process.is_alive():
                raise EditionRefused('The null audit socket did not start.')
            time.sleep(0.05)
        return process
    import threading
    from .service_rpc import serve
    server = serve(path, NullAuditCore())
    os.chmod(path, 0o666)
    threading.Thread(target=server.serve_forever, name='null-audit', daemon=True).start()
    return server


def capped(budget):
    """Whether a reservation's spend budget names a cap; a budget of another shape counts as capped."""
    if budget is None:
        return False
    caps = budget.get('caps') if type(budget) is dict else None
    if type(caps) is not dict or 'organization_monthly' not in budget:
        return True
    return budget['organization_monthly'] is not None or any(value is not None for value in caps.values())


def audit_sink(socket, *, expected_uid=None, edition=COMMERCIAL, response_limit=None):
    """The ``AuditSink`` of one consumer: ``NullAudit`` in the open edition, or else the audit
    service at ``socket``. The open edition never calls an audit socket. ``response_limit`` raises the
    answer bound of a read (an export)."""
    if edition == OPEN:
        return NullAudit()
    if edition != COMMERCIAL or not isinstance(socket, (str, os.PathLike)) or not str(socket):
        raise EditionRefused('An audit socket is required in the commercial edition.')
    limit = {} if response_limit is None else {'response_limit': response_limit}

    def sink(request):
        from .service_rpc import rpc
        return rpc(socket, request, expected_uid=expected_uid, **limit)
    return sink


PROJECT = Path(__file__).resolve().parents[1] / 'pyproject.toml'
# The open declaration that the dezk export writes (scripts/dezk_export.py GENERATED) and that this repository never
# holds. It lives in this package, so every runtime copy of the tree carries it, also a copy made before
# desktop_runtime.prepare_runtime copied pyproject.toml too.
OPEN_MARKER = Path(__file__).resolve().parent / 'open_edition.json'
OPEN_MARKER_TEXT = '{"edition": "open"}\n'
# The path of the marker in a tree (:func:`repository_edition`).
MARKER_IN_TREE = OPEN_MARKER.relative_to(PROJECT.parent)


# The prefix of the entry point groups of the commercial edition's plugins (``workspaces.plugins.PREFIX``), and the
# group that declares the commercial edition.
PLUGIN_PREFIX = 'dezk.'
SETTINGS_GROUP = 'dezk.settings'
UNDECLARED = ('This tree declares plugins of the commercial edition but no dezk.settings plugin. '
              'The pyproject.toml of the tree must declare the dezk.settings entry point; '
              'an install of the project again does not add it.')
MALFORMED = ('The pyproject.toml of this tree cannot be read as a declaration of its edition. Its project table and '
             'its entry-points table must be tables, each dezk.* group in it must be a table with at least one entry, '
             'and each dezk.* entry point must have a name and a target.')
# What the pyproject.toml of a tree declares (:func:`project_declaration`): the dezk.settings entry point, another
# dezk.* group without it, or no dezk.* group. A malformed file refuses.
DECLARES_SETTINGS = 'settings'
DECLARES_OTHER = 'other'
DECLARES_NONE = 'none'


@functools.cache
def declared_edition():
    """docs/editions.md: the edition of this tree when the environment names none. A tree that declares a plugin of the
    commercial edition (a ``dezk.settings`` entry point, installed or in its own ``pyproject.toml``) runs the commercial
    edition, and a missing plugin still refuses (``workspaces.plugins.require``). An installed ``dezk.settings``
    decides first, so an open package beside an installed commercial plugin (docs/editions.md decision 6) is commercial, also
    with the open marker. Else the files of the tree decide (:func:`tree_edition`): only a tree that holds the open
    marker of the export, and whose ``pyproject.toml`` (if it has one) declares no ``dezk.*`` group, runs the open
    edition. The dezk tree is such a tree, so its processes run the open edition, also a child process that a
    launcher starts with a clean environment.
    A tree that declares another ``dezk.*`` group (installed or in its ``pyproject.toml``) but no ``dezk.settings`` is
    a damaged commercial tree, not an open one: it refuses (:class:`EditionRefused`), so it never runs the open
    edition. So does a ``pyproject.toml`` that is malformed. A tree without the open marker is commercial, so a
    commercial ``pyproject.toml`` that lost its ``dezk.*`` groups or its project table never reads as open.
    An application guard, not a security boundary."""
    installed = frozenset(entry.group for entry in entry_points() if entry.group.startswith(PLUGIN_PREFIX))
    if SETTINGS_GROUP in installed:
        return COMMERCIAL
    edition = tree_edition()
    if edition == OPEN and installed:
        raise EditionRefused(UNDECLARED)
    return edition


def tree_edition():
    """The edition that this tree's files declare (:func:`files_edition`): its ``pyproject.toml`` and the open
    marker of the export in its ``workspaces`` package."""
    return files_edition(PROJECT, OPEN_MARKER)


def repository_edition(root):
    """The edition that the files of the tree at ``root`` declare (:func:`files_edition`)."""
    return files_edition(Path(root) / 'pyproject.toml', Path(root) / MARKER_IN_TREE)


def files_edition(project, marker):
    """The edition that the ``pyproject.toml`` at ``project`` and the open marker at ``marker`` declare: commercial
    when the project declares a ``dezk.settings`` entry point; a refusal (:class:`EditionRefused`) when it declares
    another ``dezk.*`` group without it, or when it is malformed; else the marker decides (:func:`marker_edition`), as
    in a runtime copy without ``pyproject.toml``. A tree that declares no plugin is open only with the exact open
    marker; without it, it is commercial."""
    if os.path.lexists(project):
        declared = project_declaration(project)
        if declared == DECLARES_SETTINGS:
            return COMMERCIAL
        if declared == DECLARES_OTHER:
            raise EditionRefused(UNDECLARED)
    return marker_edition(marker)


def marker_edition(path):
    """Open when ``path`` holds exactly the bytes of the open marker of the export; commercial when it is missing,
    unreadable or holds anything else."""
    try:
        return OPEN if Path(path).read_bytes() == OPEN_MARKER_TEXT.encode() else COMMERCIAL
    except OSError:
        return COMMERCIAL


def project_declaration(path):
    """What the ``pyproject.toml`` at ``path`` declares: :data:`DECLARES_SETTINGS`, :data:`DECLARES_OTHER` or
    :data:`DECLARES_NONE` (:func:`project_groups`)."""
    groups = project_groups(path)
    if SETTINGS_GROUP in groups:
        return DECLARES_SETTINGS
    return DECLARES_OTHER if groups else DECLARES_NONE


def project_groups(path):
    """The ``dezk.*`` entry point groups that the ``pyproject.toml`` at ``path`` declares, ``{group: {name:
    target}}``. A file that cannot be read or parsed as TOML, a ``project`` or ``entry-points`` value that is not a
    table, and a ``dezk.*`` group that is not a table with at least one entry, each with a non-empty name and a
    non-empty text target, refuse (:class:`EditionRefused`): a malformed declaration never reads as no declaration."""
    try:
        with open(path, 'rb') as file:
            document = tomllib.load(file)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        raise EditionRefused(MALFORMED) from None
    project = document.get('project', {})
    entry_groups = project.get('entry-points', {}) if type(project) is dict else None
    if type(entry_groups) is not dict:
        raise EditionRefused(MALFORMED)
    groups = {}
    for group, entries in entry_groups.items():
        if not group.startswith(PLUGIN_PREFIX):
            continue
        if (type(entries) is not dict or not entries
                or any(not name or type(target) is not str or not target for name, target in entries.items())):
            raise EditionRefused(MALFORMED)
        groups[group] = dict(entries)
    return groups


def selected_edition(environment):
    """The edition that the trusted launcher environment selects; the tree's declared edition when it names
    none."""
    value = environment.get(EDITION_ENVIRONMENT) or declared_edition()
    if value not in EDITIONS:
        raise EditionRefused(f'{EDITION_ENVIRONMENT} must be open or commercial.')
    return value
