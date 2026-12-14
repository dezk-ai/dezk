"""Process-local node records for synthetic fixtures and qualification programs.

This is not a runtime backend.
The runtime keeps node authority, dispatch runs and generation seals in PostgreSQL.
Tests and qualification programs that need only such a store use these records.
These records end with their process; they are not durable evidence.
They keep the closed call shape of ``NodeProcessQueries`` and its refusals, not its SQL.
"""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
import json
import threading
from types import SimpleNamespace
from uuid import UUID, uuid4

from workspaces.errors import ProviderDenied


def fixture_groups():
    """The node groups of a fixture by role: those of ``workspaces.node_process_database.node_services``."""
    from workspaces.node_process_database import node_services
    return tuple(sorted(node_services().items()))


class _Rows:
    def __init__(self, binding, groups=None, **fields):
        groups = fixture_groups() if groups is None else groups
        self.lock = threading.RLock()
        if binding is not None:
            from workspaces.service_rpc import canonical
            fields.update(node=binding.node, launch_binding=canonical(asdict(binding)))
        self.binding = dict(fields, groups=[dict(role=role, identity=str(uuid4()), service=service)
                                            for role, service in groups])
        self.authorities, self.runs, self.seals = {}, {}, {}
        # Further tables that an extension keeps on these rows, by name; a transaction restores them too.
        self.added = {}
        self.groups = {group['role']: dict(group, incarnation=None, drain=None) for group in self.binding['groups']}

    def tables(self):
        return self.authorities, self.groups, self.runs, self.seals, *self.added.values()


class FixtureNodeRecords:
    """Keep the rows of one node store in this process only.

    ``open_backend`` gives a new view of the same rows, as another connection to one store sees them.
    A records object also serves as the records factory of a ``NodeAuthorityRegistry``.
    """

    def __init__(self, binding, *, rows=None):
        self.rows = _Rows(binding) if rows is None else rows
        self.closed = False
        # ADR 0281: each thread has its own transaction, as on PostgreSQL.
        self._thread = threading.local()

    @property
    def _active(self):
        return getattr(self._thread, 'active', False)

    @_active.setter
    def _active(self, value):
        self._thread.active = value

    def open_backend(self, *, concurrent=False):
        return FixtureNodeRecords(None, rows=self.rows)

    def close(self):
        self.closed = True

    def binding(self):
        return deepcopy(self.rows.binding)

    def profile(self, root):
        """The profile fields that ``NodeWorldRuntime`` checks before it opens a backend."""
        from pathlib import Path
        from workspaces.node_authority import NodeAuthorityBinding
        return SimpleNamespace(process_lock=SimpleNamespace(path=str(Path(root).absolute()/'node.lock')),
                               groups=(SimpleNamespace(role='dispatch'),),
                               launch_binding=NodeAuthorityBinding(**json.loads(self.rows.binding['launch_binding'])))

    @contextmanager
    def transaction(self, *, readonly=False, shared=False):
        # ``shared`` is the PostgreSQL row lock mode of a dispatch write; one lock orders these rows.
        if self.closed or self._active:
            raise ProviderDenied('Node process storage unavailable or conflicting.')
        with self.rows.lock:
            saved, added = [dict(table) for table in self.rows.tables()], set(self.rows.added)
            self._active = True
            try:
                yield
            except BaseException:
                for table, rows in zip(self.rows.tables(), saved, strict=False):
                    table.clear()
                    table.update(rows)
                for name in set(self.rows.added) - added:
                    del self.rows.added[name]
                raise
            finally:
                self._active = False

    def _check(self):
        if self.closed or not self._active:
            raise ProviderDenied('Node process storage unavailable or conflicting.')

    @staticmethod
    def _id(value):
        return str(UUID(str(value)))

    def enroll_authority(self, binding):
        from workspaces.node_authority import NodeAuthorityBinding
        from workspaces.service_rpc import canonical
        self._check()
        checked = NodeAuthorityBinding(**binding)
        if checked.node != self.rows.binding['node']:
            raise ProviderDenied('Original node authority assignment required.')
        encoded = canonical(binding)
        tenant = self._id(checked.tenant)
        self.rows.authorities.setdefault(tenant, dict(tenant=tenant, binding=encoded, required_revision=0, candidate=None))
        if self.rows.authorities[tenant]['binding'] != encoded:
            raise ProviderDenied('Original company node binding required.')

    def authority(self, tenant):
        self._check()
        row = self.rows.authorities.get(self._id(tenant))
        if row is None:
            raise ProviderDenied('Current node owner is unavailable.')
        return dict(row)

    def remember(self, tenant, required_revision, candidate):
        current = self.authority(tenant)
        if type(required_revision) is not int or not current['required_revision'] <= required_revision < 2**63:
            raise ProviderDenied('Monotonic node revision required.')
        self.rows.authorities[current['tenant']] = dict(current, required_revision=required_revision,
                                                        candidate=None if candidate is None else bytes(candidate))

    def group(self, role):
        self._check()
        row = self.rows.groups.get(role)
        if row is None:
            raise ProviderDenied('Original node service group required.')
        return dict(row)

    def startup(self):
        # Saved grants do not restore live host channels.
        self.restart_dispatch()

    def run(self, run):
        self._check()
        row = self.rows.runs.get(self._id(run))
        return None if row is None else dict(row)

    def dispatch_view(self, run):
        with self.transaction(readonly=True):
            drain, row = self.group('dispatch')['drain'], self.run(run)
            sealed = row is not None and self.seal('dispatch', row['owner'], row['generation']) is not None
        return dict(drain=drain, sealed=sealed, run=row)

    def owner_runs(self, owner, generation):
        self._check()
        for run in sorted(self.rows.runs):
            row = self.rows.runs[run]
            if row['owner'] == owner and not (row['retired'] and row['generation'] == generation):
                yield run, row['generation'], row['retired']

    def insert_run(self, value):
        self._check()
        run = self._id(value['run'])
        if run in self.rows.runs:
            raise ProviderDenied('Node process storage unavailable or conflicting.')
        self.rows.runs[run] = dict(value, run=run, retired=bool(value['retired']))

    def renew_run(self, run, grant):
        row = self.run(run)
        if row is None or row['retired']:
            return False
        self.rows.runs[row['run']] = dict(row, grant=grant)
        return True

    def purge_runs(self, cutoff, now, limit=512):
        self._check()
        return 0  # The fixture keeps no retired time and deletes no run.

    def retire_run(self, run, *, spent=False, now=None):
        self._check()
        run = self._id(run)
        row = self.rows.runs.get(run)
        if spent and row is not None:
            self.rows.runs[run] = dict(run=run, owner=None, generation=None, claim='{}', grant='{}', retired=True)
        elif row is None:
            self.rows.runs[run] = dict(run=run, owner=None, generation=None, claim='{}', grant='{}', retired=True)
        else:
            self.rows.runs[run] = dict(row, retired=True)

    def live_run_page(self, after=None):
        self._check()
        runs = [run for run in sorted(self.rows.runs) if not self.rows.runs[run]['retired']
                and (after is None or run > self._id(after))]
        return [dict(self.rows.runs[run]) for run in runs[:128]]

    def restart_dispatch(self, now=None):
        self._check()
        for run, row in list(self.rows.runs.items()):
            self.rows.runs[run] = dict(row, retired=True)

    def seal(self, role, owner, generation):
        self._check()
        row = self.rows.seals.get((role, owner, generation))
        return None if row is None else dict(row)


class FixtureNodeFactory:
    """The ``NodeConnectionFactory`` surface that ``NodeWorldRuntime`` uses, over process-local records."""

    def __init__(self, records, root):
        self.records, self.profile = records, records.profile(root)

    def open_backend(self, *, concurrent=False):
        return self.records.open_backend(concurrent=concurrent)

    def close(self):
        pass
