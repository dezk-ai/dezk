"""Checked current node-process records; no lazy DDL or control-plane access."""
from .runtime_postgresql_schema import (
    UnifiedServiceSchemaSpec,
    generated_service_policy,
    unified_rls_policies,
    verify_unified_service_schema_once,
)
from . import node_process_schema_generated as _schema_manifest
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from functools import cache
import hashlib
import re
import threading
import time
from uuid import UUID

from .errors import ProviderDenied
from .node_process_store import NodeProcessQueries
from .runtime_postgresql_records import CheckedServiceRecords, ThreadTransactions
from .unified_node_schema_ddl import NODE_PROCESS_UNIFIED_FINGERPRINT

_NODE_PROCESS_TABLES = (
    'configuration',
    'authorities',
    'service_groups',
    'generation_seals',
    'activities',
    'runs',
)
_NODE_PROCESS_TABLE_PATTERN = re.compile(
    r"('(?:''|[^'])*')|(?<![a-zA-Z0-9_.])node_process\.("
    + '|'.join(sorted(_NODE_PROCESS_TABLES, key=len, reverse=True))
    + r')\b'
)
_NODE_PROCESS_ACTIVITIES_COLUMNS = (
    ('activity', 'uuid', True),
    ('owner', 'text', True),
    ('generation', 'bigint', True),
    ('run', 'uuid', True),
    ('action', 'text', True),
    ('state', 'text', True),
    ('receipt', 'text', False),
    ('repair', 'text', False),
    ('repair_state', 'text', False),
    ('group_role', 'text', True),
    ('store', 'uuid', True),
)


@cache
def _rewrite_node_process_sql(statement):
    """Rewrite legacy ``node_process.<table>`` SQL to store-scoped ``node.node_process_*``."""
    rewritten = _NODE_PROCESS_TABLE_PATTERN.sub(
        lambda match: match.group(1) if match.group(1) is not None else 'node.node_process_' + match.group(2),
        statement,
    )
    return re.sub(r'\bON\s+CONFLICT\s*\((?!\s*store\b)', 'ON CONFLICT(store,', rewritten)

REFUSAL = 'Node process storage unavailable or conflicting.'
# Replace only after a private PostgreSQL migration catalog receipt.
FINGERPRINT = _schema_manifest.CATALOG_FINGERPRINT
SCHEMA_POLICY = generated_service_policy('node_process', refusal=REFUSAL)
DISPATCH_VIEW = ('SELECT c.node,c.launch_binding,'
    '(SELECT array_agg(ARRAY[g.role,g.identity::text,g.service] ORDER BY g.role) '
    'FROM node_process.service_groups g WHERE g.store=c.store),'
    'd.drain,r.owner,r.generation,r.claim,r."grant",r.retired,'
    "EXISTS(SELECT 1 FROM node_process.generation_seals s WHERE s.group_role='dispatch' "
    'AND s.owner=r.owner AND s.generation=r.generation) '
    'FROM node_process.configuration c '
    "LEFT JOIN node_process.service_groups d ON d.store=c.store AND d.role='dispatch' "
    'LEFT JOIN node_process.runs r ON r.run=%s '
    'WHERE c.store=%s')


# ADR 0281 amendment of 2026-11-12: a dispatch check reads a kept view. Every writer of the rows
# a view reads runs in this process, so a committed write makes its views stale; the age bound only
# limits a writer outside it, which the dispatch file lock already refuses.
VIEW_SECONDS = 5.0
VIEWS_KEPT = 8192


class _Views:
    """Kept dispatch views and the counters that make them stale; safe from any thread."""

    def __init__(self):
        self.lock, self.epoch, self.runs, self.kept = threading.Lock(), 0, {}, OrderedDict()
        self.local = threading.local()
        # ADR 0281 amendment of 2026-11-12: run -> the grant of its latest renewal, which is kept in
        # memory only. A restart retires every run, so no run depends on a stored renewal.
        self.renewed = {}

    def mark(self, run):
        return self.epoch, self.runs.get(run, 0)

    def changed(self, runs, renewals=None, ended=(), restarted=False):
        """After a commit: ``runs`` are the only runs it wrote, or None for any other write. ``renewals``
        are the grants it renewed, ``ended`` the runs it retired."""
        with self.lock:
            if restarted:
                self.renewed.clear()
            for run in ended:
                self.renewed.pop(run, None)
            self.renewed.update(renewals or {})
            if runs is None:
                self.epoch += 1
                self.kept.clear()
                return
            for run in runs:
                self.runs[run] = self.runs.get(run, 0) + 1
                self.kept.pop(run, None)


class PostgreSQLNodeProcessRecords(NodeProcessQueries, CheckedServiceRecords):
    schema_version = 2
    schema_policy = SCHEMA_POLICY
    configuration = 'node_process.configuration'
    marker = '%s'
    prefix = 'node_process.'
    refusal = REFUSAL

    def __init__(self, connect, *, binding, **options):
        self.expected = deepcopy(binding)
        super().__init__(connect, **options)

    def _id(self, value):
        return UUID(value)

    def _require_binding(self, rows):
        expected = (UUID(self.expected['node']), self.expected['launch_binding'])
        groups = [dict(role=role, identity=str(identity), service=service)
                  for _, _, role, identity, service in rows if role is not None]
        if (not rows or any(tuple(row[:2]) != expected for row in rows) or groups != self.expected['groups']):
            raise ProviderDenied(REFUSAL)

    @property
    def writer_key(self):
        """The fixed 64-bit advisory lock key of this store's writers (ADR 0281 amendment of 2026-11-10)."""
        return int.from_bytes(hashlib.sha256(b'node-process-writers\0' + str(self.store).encode()).digest()[:8],
                              'big', signed=True)

    @contextmanager
    def transaction(self, *, readonly=False, shared=False):
        """A write transaction locks the configuration row FOR UPDATE, so that writers wait
        for each other. ADR 0281 amendment of 2026-11-10: a dispatch admit, renew or
        retire passes ``shared`` and locks it FOR SHARE; such writes do not wait for each
        other, and every other writer, which keeps FOR UPDATE, still waits for them."""
        if shared and readonly:
            raise ProviderDenied(REFUSAL)
        lock = '' if readonly else (' FOR SHARE OF c' if shared else ' FOR UPDATE OF c')
        views = self._views
        if not readonly:
            local = views.local
            local.touched, local.renewals, local.ended, local.restarted = set(), {}, set(), False
        with super().transaction(readonly=readonly):
            if not readonly:
                # A row lock has no queue, so a stream of FOR SHARE holders could keep a FOR UPDATE
                # writer waiting without bound. The store's advisory lock queues it first.
                self._execute('SELECT pg_advisory_xact_lock_shared(%s)' if shared else 'SELECT pg_advisory_xact_lock(%s)',
                              (self.writer_key,))
            if readonly and self._binding_current(views):
                # A read transaction whose binding was checked since the last exclusive write of this
                # process, and within VIEW_SECONDS, does not read it again. A write keeps the read: it is its lock.
                yield
                return
            mark = views.epoch
            self._require_binding(self._execute('SELECT c.node,c.launch_binding,g.role,g.identity,g.service '
                'FROM node_process.configuration c LEFT JOIN node_process.service_groups g ON g.store=c.store '
                'WHERE c.store=%s ORDER BY g.role' + lock, (self.store,)).fetchall())
            if readonly:
                self.__dict__['_binding_checked'] = (mark, time.monotonic())
            yield
        if not readonly:
            # Committed: a shared write (admit, renew, retire) changed only the runs it names; any other
            # write, such as a seal, drain or bind, can change every view.
            local = views.local
            views.changed(local.touched if shared else None, local.renewals, local.ended, local.restarted)

    def _binding_current(self, views):
        checked = self.__dict__.get('_binding_checked')
        return (checked is not None and checked[0] == views.epoch
                and time.monotonic() - checked[1] < VIEW_SECONDS)

    @property
    def _views(self):
        views = self.__dict__.get('_dispatch_views')
        if views is None:
            views = self.__dict__.setdefault('_dispatch_views', _Views())
        return views

    def _touched(self, run):
        touched = getattr(self._views.local, 'touched', None)
        if touched is not None:
            touched.add(str(UUID(str(run))))

    def insert_run(self, value):
        self._touched(value['run'])
        return super().insert_run(value)

    def renew_run(self, run, grant):
        """ADR 0281 amendment of 2026-11-12: a renewal is kept in memory when its transaction commits;
        it writes no row. True when the run is live."""
        run = str(UUID(str(run)))
        row = super().run(run)
        if row is None or row['retired']:
            return False
        self._touched(run)
        self._views.local.renewals[run] = grant
        return True

    def retire_run(self, run, *, spent=False, now=None):
        self._touched(run)
        self._views.local.ended.add(str(UUID(str(run))))
        return super().retire_run(run, spent=spent, now=now)

    def restart_dispatch(self, now=None):
        self._views.local.restarted = True
        return super().restart_dispatch(now)

    def _renewed(self, row):
        """A live run row with its latest renewal, which only memory holds."""
        if row is None or row.get('retired'):
            return row
        with self._views.lock:
            grant = self._views.renewed.get(str(row['run']))
        return row if grant is None else dict(row, grant=grant)

    def run(self, run):
        return self._renewed(super().run(run))

    def live_run_page(self, after=None):
        return [self._renewed(row) for row in super().live_run_page(after)]

    def view_mark(self, run):
        """Inside an admit's write transaction: the counters that keep_view compares."""
        views = self._views
        with views.lock:
            return views.mark(str(UUID(str(run))))

    def keep_view(self, run, view, seen):
        """Keep the view that an admit wrote, for the run's first check. ``seen`` is the mark that its
        transaction took. The view is kept only if the admit's own commit is the one change since then:
        a drain, seal or bind, or another write of the run, that committed since leaves nothing kept."""
        views, run = self._views, str(UUID(str(run)))
        with views.lock:
            mark = views.mark(run)
            if mark == (seen[0], seen[1] + 1):
                views.kept[run] = (mark, time.monotonic(), dict(view))
                views.kept.move_to_end(run)
                while len(views.kept) > VIEWS_KEPT:
                    views.kept.popitem(last=False)

    def dispatch_view(self, run):
        """The binding, drain, run and seal reads of one dispatch check, in one statement and one snapshot.
        ADR 0281 amendment of 2026-11-12: a view stays kept until a write that can change it commits."""
        views, run = self._views, str(UUID(run))
        with views.lock:
            mark, kept = views.mark(run), views.kept.get(run)
        now = time.monotonic()
        if kept is not None and kept[0] == mark and now - kept[1] < VIEW_SECONDS:
            return dict(kept[2])
        with super().transaction(readonly=True):
            row = self._execute(DISPATCH_VIEW, (UUID(run), self.store)).fetchone()
        if row is None:
            raise ProviderDenied(REFUSAL)
        node, launch, groups, drain, owner, generation, claim, grant, retired, sealed = row
        self._require_binding([(node, launch, *group) for group in groups or ()] or [(node, launch, None, None, None)])
        if claim is not None and not retired:
            with views.lock:
                grant = views.renewed.get(run, grant)
        view = dict(drain=self._uuid(drain), sealed=sealed, run=None if claim is None else
                    dict(owner=owner, generation=generation, claim=claim, grant=grant, retired=bool(retired)))
        with views.lock:
            # The mark was taken before the read, so a write that committed during it leaves nothing kept.
            if views.mark(run) == mark:
                views.kept[run] = (mark, now, view)
                views.kept.move_to_end(run)
                while len(views.kept) > VIEWS_KEPT:
                    views.kept.popitem(last=False)
        return dict(view)


class ConcurrentNodeProcessRecords(ThreadTransactions, PostgreSQLNodeProcessRecords):
    """ADR 0281: node dispatch records that several threads use at the same time, each in its own transaction."""


_UNIFIED_NODE_PROCESS_SPEC = UnifiedServiceSchemaSpec(
    target_schema='node',
    legacy_schema='node_process',
    columns={
        'node_process_configuration': _schema_manifest.COLUMNS['configuration'],
        'node_process_authorities': _schema_manifest.COLUMNS['authorities'],
        'node_process_service_groups': _schema_manifest.COLUMNS['service_groups'],
        'node_process_generation_seals': _schema_manifest.COLUMNS['generation_seals'] + (('store', 'uuid', True),),
        'node_process_activities': _NODE_PROCESS_ACTIVITIES_COLUMNS,
        'node_process_runs': _schema_manifest.COLUMNS['runs'] + (('store', 'uuid', True),),
    },
    table_privileges={
        f'node_process_{table}': rights for table, rights in SCHEMA_POLICY.table_privileges.items()
    } | {'node_process_activities': frozenset()},
    updates={
        f'node_process_{table}': cols for table, cols in SCHEMA_POLICY.updates.items()
    } | {'node_process_activities': frozenset()},
    policies=unified_rls_policies(
        'node_process_configuration',
        (
            'node_process_activities',
            'node_process_authorities',
            'node_process_generation_seals',
            'node_process_runs',
            'node_process_service_groups',
        ),
    ),
    checked_functions=(
        'node_process_store',
        'node_process_preserve_node',
        'node_process_preserve_run_tombstone',
    ),
    executable_functions=('node.node_process_store()',),
    triggers=tuple(
        sorted(
            (f'node_process_{table}', enabled, f'node_process_{func}', secdef)
            for table, enabled, func, secdef in _schema_manifest.TRIGGERS
        )
    ),
    catalog_fingerprint=NODE_PROCESS_UNIFIED_FINGERPRINT,
    refusal=REFUSAL,
)


class UnifiedNodeProcessRecords(PostgreSQLNodeProcessRecords):
    """Unified ``node.node_process_*`` adapter scoped by store RLS."""

    def _connection_schema(self):
        return 'node'

    def _verify_schema(self, connection):
        verify_unified_service_schema_once(
            connection,
            self.role,
            _UNIFIED_NODE_PROCESS_SPEC,
            (self.identity, self.store, self.epoch),
        )

    def _check_binding(self, connection):
        rows = connection.execute(
            'SELECT store,database_identity,schema_version,epoch,runtime_role '
            'FROM node.node_process_configuration WHERE store=%s',
            (self.store,),
        ).fetchall()
        if rows != [(self.store, self.identity, self.schema_version, self.epoch, self.role)]:
            raise ProviderDenied(self.refusal)

    def _prepare_query(self, query):
        return _rewrite_node_process_sql(query)


class ConcurrentUnifiedNodeProcessRecords(ThreadTransactions, UnifiedNodeProcessRecords):
    """Thread-safe concurrent transactions over unified ``node.node_process_*``."""
