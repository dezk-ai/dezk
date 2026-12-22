"""Closed controller records with separate admission and dispatch transactions."""
from contextlib import contextmanager
from functools import cache
import json
import re

from .controller_records import AdmissionOperation as Op, ControllerBinding
from . import controller_execution_schema_generated as _schema_manifest
from .controller_execution_schema import SCHEMA_POLICY, REFUSAL, FINGERPRINT
from .content_operation_records import ContentRow, ContentRows
from .errors import ProviderDenied
from .runtime_postgresql_records import CheckedServiceRecords
from .runtime_postgresql_schema import (
    UnifiedServiceSchemaSpec,
    detect_unified_service_schema,
    unified_rls_policies,
    verify_unified_service_schema_once,
)

_CONTROLLER_TABLES = tuple(sorted(_schema_manifest.COLUMNS))
_CONTROLLER_CHILD_TABLES = tuple(table for table in _CONTROLLER_TABLES if table != 'configuration')
_CONTROLLER_TABLE_PATTERN = re.compile(
    r"('(?:''|[^'])*')|\bcontroller_execution\.(" + '|'.join(_CONTROLLER_TABLES) + r')\b'
)
_CONTROLLER_UPSERT_TARGET_PATTERN = re.compile(
    r"('(?:''|[^'])*')|(?<![A-Za-z0-9_.])(link_hosts|link_placements|link_egress_records)\."
)

_UNIFIED_CONTROLLER_EXECUTION_SPEC = UnifiedServiceSchemaSpec(
    target_schema='node',
    legacy_schema='controller_execution',
    columns={
        f'controller_execution_{table}': _schema_manifest.COLUMNS[table]
        for table in _CONTROLLER_TABLES
    },
    table_privileges={
        f'controller_execution_{table}': SCHEMA_POLICY.table_privileges[table]
        for table in _CONTROLLER_TABLES
    },
    updates={
        f'controller_execution_{table}': SCHEMA_POLICY.updates[table]
        for table in _CONTROLLER_TABLES
    },
    policies=unified_rls_policies(
        'controller_execution_configuration',
        tuple(f'controller_execution_{table}' for table in _CONTROLLER_CHILD_TABLES),
    ),
    checked_functions=(
        'controller_execution_preserve_coexisting_bots',
        'controller_execution_preserve_configuration',
        'controller_execution_preserve_fleet_admission',
        'controller_execution_preserve_jobs',
        'controller_execution_preserve_link_hosts',
        'controller_execution_preserve_link_placements',
        'controller_execution_preserve_link_replays',
        'controller_execution_preserve_parallel_bots',
        'controller_execution_preserve_policy_decisions',
        'controller_execution_preserve_repair_audit_events',
        'controller_execution_preserve_repair_claims',
        'controller_execution_preserve_repair_releases',
        'controller_execution_preserve_turns',
        'controller_execution_preserve_workspaces',
        'controller_execution_require_finished_policy',
        'controller_execution_require_repair_capacity',
        'controller_execution_require_turn_position',
    ),
    executable_functions=(),
    triggers=tuple(
        sorted(
            (f'controller_execution_{table}', enabled, f'controller_execution_{proc}', secdef)
            for table, enabled, proc, secdef in _schema_manifest.TRIGGERS
        )
    ),
    catalog_fingerprint='154432946a4800d5bec61ad43a6470a0481b294ce62624aeac41222591fb1342',
    refusal=REFUSAL,
)


@cache
def _rewrite_controller_execution_sql(statement):
    """Rewrite legacy ``controller_execution.<table>`` SQL to store-scoped ``node.controller_execution_*``."""
    rewritten = _CONTROLLER_TABLE_PATTERN.sub(
        lambda match: match.group(1) if match.group(1) is not None else 'node.controller_execution_' + match.group(2),
        statement,
    )
    return _CONTROLLER_UPSERT_TARGET_PATTERN.sub(
        lambda match: match.group(1) if match.group(1) is not None else 'controller_execution_' + match.group(2) + '.',
        rewritten,
    )


def _controller_execution_is_unified(connect):
    return detect_unified_service_schema(
        connect,
        target_schema='node',
        target_table='controller_execution_configuration',
        legacy_schema='controller_execution',
        legacy_table='configuration',
        refusal=REFUSAL,
    )


class PostgreSQLControllerBackend(CheckedServiceRecords):
    schema_version = 2
    schema_policy = SCHEMA_POLICY
    configuration = 'controller_execution.configuration'
    schema_fingerprint = FINGERPRINT
    refusal = REFUSAL

    def controller_binding(self, fleet_identity):
        with self.transaction(readonly=True):
            rows = self._execute('SELECT identity, next_turn_position FROM controller_execution.fleet_admission WHERE store=%s', (self.store,)).fetchall()
            capacity = self._execute('SELECT policy_capacity FROM controller_execution.configuration WHERE store=%s', (self.store,)).fetchone()[0]
            if (len(rows) != 1 or str(rows[0][0]) != fleet_identity
                    or type(rows[0][1]) is not int or not 0 <= rows[0][1] < 2**63
                    or type(capacity) is not int or capacity < 65536):  # The ceiling only rises
                raise ProviderDenied(REFUSAL)
        return ControllerBinding('controller-admission', str(self.identity), str(self.store),
            self.epoch, self.role, self.schema_fingerprint, fleet_identity, capacity)


class UnifiedControllerBackend(PostgreSQLControllerBackend):
    """Unified ``node.controller_execution_*`` adapter scoped by store RLS."""

    schema_fingerprint = _UNIFIED_CONTROLLER_EXECUTION_SPEC.catalog_fingerprint

    def _connection_schema(self):
        return 'node'

    def _verify_schema(self, connection):
        verify_unified_service_schema_once(
            connection,
            self.role,
            _UNIFIED_CONTROLLER_EXECUTION_SPEC,
            (self.identity, self.store, self.epoch),
        )

    def _check_binding(self, connection):
        actual = connection.execute(
            'SELECT database_identity,store,epoch,schema_version,runtime_role '
            'FROM node.controller_execution_configuration WHERE store=%s',
            (self.store,),
        ).fetchall()
        if actual != [(self.identity, self.store, self.epoch, self.schema_version, self.role)]:
            raise ProviderDenied(self.refusal)

    def _prepare_query(self, query):
        return _rewrite_controller_execution_sql(query)


def detached(cursor):
    try:
        names = [column.name for column in cursor.description] if cursor.description else []
        rows = [ContentRow(names, row) for row in cursor.fetchall()] if names else []
        return ContentRows(rows, cursor.rowcount)
    finally:
        cursor.close()


class ControllerAdmissionRecords:
    def __init__(self, backend, *, fleet_identity):
        self.backend = backend
        self.binding = backend.controller_binding(fleet_identity)
        self.active, self.readonly = False, False

    # The writes that change the fleet row itself. They lock it FOR UPDATE from the start, so two of
    # them do not both hold FOR SHARE and then wait for each other's update.
    EXCLUSIVE_OPERATIONS = frozenset({Op.ENQUEUE_INSERT})

    @contextmanager
    def transaction(self, *, readonly=False, exclusive=False):
        """A write locks the fleet row FOR SHARE, so writes of different workspaces do not wait for each
        other (as ADR 0281 did for node dispatch). An ``exclusive`` write locks it FOR UPDATE: the
        enqueue, which advances ``next_turn_position``, and each statement that an extension marks exclusive,
        which also waits here for every write in flight. Per-workspace checks stay under the workspace lock
        file."""
        if self.active or (readonly and exclusive):
            raise ProviderDenied(REFUSAL)
        lock = '' if readonly else (' FOR UPDATE' if exclusive else ' FOR SHARE')
        with self.backend.transaction(readonly=readonly):
            row = self.backend._execute('SELECT identity FROM controller_execution.fleet_admission WHERE store=%s'
                + lock, (self.backend.store,)).fetchone()
            if row is None or str(row[0]) != self.binding.fleet_identity:
                raise ProviderDenied(REFUSAL)
            self.active, self.readonly, self.exclusive = True, readonly, exclusive
            try:
                yield
            finally:
                self.active = False

    def listener(self):
        """The chat edge's runtime change listener."""
        return self.backend.listener()

    def notify(self, key):
        """Wake streams that follow ``key`` when this write transaction commits."""
        if not self.active or self.readonly:
            raise ProviderDenied(REFUSAL)
        self.backend.notify((key,))

    def announce(self, keys):
        """ADR 0225: send ``keys`` in a transaction of their own, which takes no admission lock."""
        if self.active:
            raise ProviderDenied(REFUSAL)
        self.backend.notify(keys)

    def operation(self, operation, values=()):
        if isinstance(operation, Op):
            exclusive = operation in self.EXCLUSIVE_OPERATIONS
        else:
            # docs/editions.md: the closed statements that an extension adds to this queue, with the set of them
            # that needs an exclusive transaction. The open edition registers none, so it refuses each other value.
            from .extensions import provided
            statements = provided('admission_statements')
            if statements is None or not isinstance(operation, statements.Operation):
                raise ProviderDenied(REFUSAL)
            exclusive = operation in statements.EXCLUSIVE
        query = operation.value
        read = query.startswith(('SELECT', 'WITH'))
        if not self.active:
            with self.transaction(readonly=read, exclusive=exclusive):
                return self.operation(operation, values)
        if self.readonly and not read:
            raise ProviderDenied(REFUSAL)
        if exclusive and not getattr(self, 'exclusive', False):
            raise ProviderDenied(REFUSAL)
        if operation == Op.ENQUEUE_INSERT:
            if len(values) != 3:
                raise ProviderDenied(REFUSAL)
            try:
                conversation = json.loads(values[2]).get('conversation')
            except (ValueError, AttributeError, TypeError):
                conversation = None
            if not isinstance(conversation, str):
                conversation = None
            # ADR 0316: a job's turn names its job; the column is set here only.
            try:
                job = json.loads(values[2]).get('job')
            except (ValueError, AttributeError, TypeError):
                job = None
            if not isinstance(job, str):
                job = None
            position = self.backend._execute('UPDATE controller_execution.fleet_admission SET next_turn_position=next_turn_position+1 WHERE store=%s AND next_turn_position<9223372036854775807 RETURNING next_turn_position', (self.backend.store,)).fetchone()
            if position is None:
                raise ProviderDenied(REFUSAL)
            return detached(self.backend._execute(query, (self.backend.store, *values, position[0], conversation, job)))
        if operation == Op.ENQUEUE_INSERT_2:
            # The primary insertion already binds the conversation in the same row.
            row = self.backend._execute(query, (self.backend.store, values[0])).fetchone()
            if row != tuple(values[1:]):
                raise ProviderDenied(REFUSAL)
            return ContentRows([], 0)
        parameters = {'store': self.backend.store}
        parameters.update({f'p{index}': value for index, value in enumerate(values)})
        if '__wanted__' in query:
            fixed = len(set(re.findall(r'%\(p(\d+)\)s', query)))
            count = len(values) - fixed
            if not 1 <= count <= 65536:
                raise ProviderDenied(REFUSAL)
            query = query.replace('__wanted__', ','.join(f'%(p{index})s' for index in range(fixed, len(values))))
        return detached(self.backend._execute(query, parameters))

    def close(self):
        self.backend.close()


class ControllerPolicyRecords:
    """The existing policy interface, bound to the controller configuration lock."""
    def __init__(self, backend, *, fleet_identity):
        self.backend = backend
        self.binding = backend.controller_binding(fleet_identity)
        self.active, self.readonly = False, False

    @contextmanager
    def transaction(self, *, readonly=False):
        if self.active:
            raise ProviderDenied(REFUSAL)
        with self.backend.transaction(readonly=readonly):
            row = self.backend._execute('SELECT policy_capacity FROM controller_execution.configuration WHERE store=%s'
                + ('' if readonly else ' FOR UPDATE'), (self.backend.store,)).fetchone()
            if row != (self.binding.policy_capacity,):
                raise ProviderDenied(REFUSAL)
            self.active, self.readonly = True, readonly
            try:
                yield
            finally:
                self.active = False

    def _query(self, query, values=(), *, write=False):
        if not self.active:
            if write:
                raise ProviderDenied(REFUSAL)
            with self.transaction(readonly=True):
                return self._query(query, values)
        if write and self.readonly:
            raise ProviderDenied(REFUSAL)
        return detached(self.backend._execute(query, values))

    def policy_capacity(self):
        return self._query('SELECT policy_capacity FROM controller_execution.configuration WHERE store=%s', (self.backend.store,)).fetchone()[0]

    def policy_count(self):
        return self._query('SELECT count(*) FROM controller_execution.policy_decisions WHERE store=%s', (self.backend.store,)).fetchone()[0]

    def policy_row(self, request):
        return self._query('SELECT request,policy_input,policy_input_digest,decision,result_digest,state,outcome,recorded_at FROM controller_execution.policy_decisions WHERE store=%s AND request=%s', (self.backend.store,request)).fetchone()

    def policy_insert(self, values):
        return self._query("INSERT INTO controller_execution.policy_decisions (store,request,policy_input,policy_input_digest,recorded_at,state) VALUES (%s,%s,%s,%s,%s,'reserved')", (self.backend.store,*values), write=True)

    def policy_decide(self, values):
        return self._query("UPDATE controller_execution.policy_decisions SET decision=%s,result_digest=%s,state='decided' WHERE request=%s AND store=%s", (*values,self.backend.store), write=True).rowcount

    def policy_outcome(self, values):
        return self._query('UPDATE controller_execution.policy_decisions SET outcome=%s WHERE request=%s AND store=%s', (*values,self.backend.store), write=True).rowcount

    def policy_finish(self, values):
        return self._query("UPDATE controller_execution.policy_decisions SET state='finished',outcome=%s WHERE request=%s AND store=%s", (*values,self.backend.store), write=True).rowcount

    def policy_purge(self, cutoff):
        return self._query("DELETE FROM controller_execution.policy_decisions WHERE recorded_at<%s AND state='finished' AND store=%s", (cutoff,self.backend.store), write=True).rowcount

    ledger_name = 'controller_execution.policy_decisions'

    @property
    def ledger_key(self):
        # Review of an internal merge request: the stores of each dispatch tick share one ceiling cadence for this store.
        return (self.ledger_name, str(self.backend.store))

    def policy_purge_oldest(self, limit, cutoff):
        """ADR 0078 amendment "purge at the ceiling": the oldest finished decisions of this store
        before ``cutoff``. Rows that another purge holds are skipped, not waited for."""
        return self._query("DELETE FROM controller_execution.policy_decisions WHERE store=%s AND request IN "
                           "(SELECT request FROM controller_execution.policy_decisions WHERE store=%s AND state='finished' "
                           "AND recorded_at<%s ORDER BY recorded_at LIMIT %s FOR UPDATE SKIP LOCKED)",
                           (self.backend.store,self.backend.store,cutoff,limit), write=True).rowcount

    def close(self):
        self.backend.close()


class ControllerRepairAuditRecords:
    """Exact repair receipts in their own configuration-locked transaction."""
    def __init__(self, backend, *, fleet_identity):
        self.backend = backend
        self.binding = backend.controller_binding(fleet_identity)
        self.active, self.readonly = False, False
        with self.transaction(readonly=True):
            pass

    @contextmanager
    def transaction(self, *, readonly=False):
        if self.active:
            raise ProviderDenied(REFUSAL)
        with self.backend.transaction(readonly=readonly):
            row = self.backend._execute(
                'SELECT repair_capacity FROM controller_execution.configuration WHERE store=%s'
                + ('' if readonly else ' FOR UPDATE'), (self.backend.store,)).fetchone()
            if row != (1024,):
                raise ProviderDenied(REFUSAL)
            self.active, self.readonly = True, readonly
            try:
                yield
            finally:
                self.active = False

    def _query(self, query, values=(), *, write=False):
        if not self.active:
            if write:
                raise ProviderDenied(REFUSAL)
            with self.transaction(readonly=True):
                return self._query(query, values)
        if write and self.readonly:
            raise ProviderDenied(REFUSAL)
        return detached(self.backend._execute(query, values))

    def capacity(self):
        return self._query('SELECT repair_capacity FROM controller_execution.configuration WHERE store=%s',
                           (self.backend.store,)).fetchone()[0]

    def count(self):
        return self._query('SELECT count(*) FROM controller_execution.repair_audit_events WHERE store=%s',
                           (self.backend.store,)).fetchone()[0]

    def event(self, event):
        row = self._query('SELECT event,request,binding,binding_digest,status,reason FROM controller_execution.repair_audit_events WHERE store=%s AND event=%s',
                          (self.backend.store, event)).fetchone()
        return None if row is None else dict(row)

    def request(self, request):
        row = self._query('SELECT event,request,binding,binding_digest,status,reason FROM controller_execution.repair_audit_events WHERE store=%s AND request=%s',
                          (self.backend.store, request)).fetchone()
        return None if row is None else dict(row)

    def insert(self, row):
        self._query('INSERT INTO controller_execution.repair_audit_events (store,event,request,binding,binding_digest,status,reason) VALUES (%s,%s,%s,%s,%s,%s,%s)',
                    (self.backend.store, *(row[key] for key in ('event', 'request', 'binding', 'binding_digest', 'status', 'reason'))), write=True)

    def outcome(self, event, request, status, reason):
        result = self._query('UPDATE controller_execution.repair_audit_events SET status=%s,reason=%s WHERE store=%s AND event=%s AND request=%s',
                            (status, reason, self.backend.store, event, request), write=True)
        if result.rowcount != 1:
            raise ProviderDenied(REFUSAL)

    def close(self):
        self.backend.close()
