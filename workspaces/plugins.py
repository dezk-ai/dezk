"""docs/editions.md decision 2: the plugins of the commercial edition, found through Python entry points.

The commercial package declares entry points in groups named ``dezk.<point>`` (for example ``dezk.settings``);
open code asks for a point by name and never names the commercial package (``scripts/check_open_imports.py``).
The open edition loads no plugin, even where the commercial package is installed beside it, as in the single
repository of plan phase 3. Entry points load in name order, once per process.
Two declarations of one group and name, installed or in the checkout's ``pyproject.toml``, must give one target;
different targets refuse (``EditionRefused``), so stale metadata or a second distribution cannot hide a declaration.
A lookup without an environment loads the plugins of the tree's edition (``workspaces.edition.own_edition``), never
of ``DEZK_EDITION``: a tree that declares a commercial plugin loads it also when ``DEZK_EDITION=open`` is set
by hand, and an open tree loads none. A caller that names an edition (``{'DEZK_EDITION': ...}``) gets its plugins.

A commercial edition whose required plugin is missing refuses to start (:func:`require`), so a lost entry point
cannot quietly remove a commercial control. This is the composition of the editions, an application guard, not
a security boundary.

A process can declare its scope once (:func:`enter_scope`), one of :data:`SCOPES`: the web process, the content
service, the launcher, a host service or a build. The registries of ``workspaces.extensions`` name the scopes that
read each kind, and a process of another scope refuses the kind. A process that declares no scope reads every kind.
"""
import functools
import os
import threading
from importlib.metadata import EntryPoint, distributions
from pathlib import Path

from .edition import COMMERCIAL, EDITION_ENVIRONMENT, EditionRefused, project_groups, selected_edition

PREFIX = 'dezk.'
# The process scopes of the extension registries (workspaces/extensions.py KIND_SCOPES).
SCOPES = frozenset({'web', 'content', 'launcher', 'host', 'build'})
_scope = None
_scope_lock = threading.Lock()


PROJECT = Path(__file__).resolve().parents[1] / 'pyproject.toml'


def _declared(group):
    """The entry points of ``group`` that the checkout's own ``pyproject.toml`` declares. A source checkout whose
    environment was installed before an entry point was added (a worktree, a CI cache) still finds it; an
    installed release reads the same table from its metadata. A runtime copy carries the file too
    (``desktop_runtime.prepare_runtime``), because its content environment installs no application wheel.
    A tree without the file declares none. The file is read as ``workspaces.edition`` reads it (``project_groups``),
    so a malformed file refuses (``EditionRefused``) and never reads as no entry point."""
    if not os.path.lexists(PROJECT):
        return {}
    return dict(project_groups(PROJECT).get(group, {}))


def _declarations(group):
    """Each declaration of ``group``: of every installed distribution, then of the checkout. ``entry_points()``
    keeps one distribution of each name, so two installed copies of one distribution are read here one by one."""
    for distribution in distributions():
        yield from distribution.entry_points.select(group=group)
    for entry, value in _declared(group).items():
        yield EntryPoint(entry, value, group)


def _target(entry):
    """The module and attribute that ``entry`` names; spaces around the colon do not change the target."""
    found = EntryPoint.pattern.match(entry.value.strip())
    if found is None:
        raise EditionRefused(f'The {entry.group} declaration {entry.name!r} names no module ({entry.value!r}).')
    return found.group('module'), found.group('attr')


@functools.cache
def _loaded(point, edition, name=None):
    if edition != COMMERCIAL:
        return ()
    group = PREFIX + point
    declared = {}
    for entry in _declarations(group):
        # Two declarations of one name with different targets refuse; one name never quietly selects one of them.
        if _target(declared.setdefault(entry.name, entry)) != _target(entry):
            raise EditionRefused(f'Two {group} declarations named {entry.name!r} give different targets '
                                 f'({declared[entry.name].value!r} and {entry.value!r}); install the project again.')
    return tuple(declared[entry].load() for entry in sorted(declared) if name is None or entry == name)


def _environment(environment):
    # The tree's edition when the caller names none.
    if environment is None:
        from . import edition
        return {EDITION_ENVIRONMENT: edition.own_edition()}
    return environment


def plugins(point, environment=None, *, name=None):
    """The loaded objects of the entry points of ``point`` for the tree's edition, or for the edition that
    ``environment`` names, in name order; with ``name``, only the entry point of that name."""
    selected = selected_edition(_environment(environment))
    return _loaded(point, selected) if name is None else _loaded(point, selected, name)


def require(point, environment=None, *, name=None):
    """The plugins of ``point``; a commercial edition without one refuses."""
    environment = _environment(environment)
    found = plugins(point, environment, name=name)
    if not found and selected_edition(environment) == COMMERCIAL:
        raise EditionRefused(f'The commercial edition needs a {PREFIX}{point} plugin; '
                             'install the project again so that its entry points are registered.')
    return found


def enter_scope(scope):
    """Declare this process's scope, once. Another scope later, or a scope not in :data:`SCOPES`, refuses."""
    global _scope
    if scope not in SCOPES:
        raise EditionRefused(f'Unknown process scope {scope!r}.')
    with _scope_lock:
        if _scope not in (None, scope):
            raise EditionRefused(f'This process is a {_scope} process; it cannot also be a {scope} process.')
        _scope = scope


def process_scope():
    """The scope that this process declared, or None."""
    return _scope
