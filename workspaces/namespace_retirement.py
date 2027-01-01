"""Owner-scoped lifecycle for current model and reviewer PostgreSQL records.

The owning runtime role performs each short transaction. The caller's authority holds the hold sources and the
record of each page, outside these queries.
These checks are application guards, not operating-system boundaries.
"""
from contextlib import contextmanager
import json
import math
from uuid import UUID, uuid5

from .admission_owner import owner_checked
from .errors import ProviderDenied
from .namespace_retirement_contract import (
    CleanupResult, NamespaceScope, NamespaceState, NamespaceStatus, RetirementBlocker as Block,
)
from .retention import RETENTION_SECONDS
from .reviewer_transport import _binding, _encode

REFUSAL = 'Namespace lifecycle unavailable or conflicting.'
MODEL_TABLES = ('performance_outbox', 'round_tool_reviews', 'browser_call_attempts',
                'rounds', 'round_declarations', 'round_turns', 'calls', 'policy_decisions',
                'observation_batches', 'observation_gaps', 'observation_generations')


def encoded(value):
    return _encode(value).decode()


def timestamp(db):
    value = db.execute('SELECT extract(epoch FROM clock_timestamp())::double precision').fetchone()[0]
    if type(value) is not float or not math.isfinite(value) or value <= 0:
        raise ProviderDenied(REFUSAL)
    return value


class NamespaceLifecycle:
    """A checked service record handle plus its immutable admitted owner scope."""
    def __init__(self, records, *, owner, run, reviewer_binding=None):
        owner_checked(owner)
        if type(run) is not str or str(UUID(run)) != run:
            raise ProviderDenied(REFUSAL)
        if records.schema_version != 2 or reviewer_binding is None and records.admission_store is None:
            raise ProviderDenied(REFUSAL)
        self.records = records
        self.reviewer_binding = _binding(reviewer_binding) if reviewer_binding is not None else None
        service = 'reviewer-execution' if self.reviewer_binding is not None else 'model-ledger'
        if self.reviewer_binding is not None and (
                self.reviewer_binding['owner'] != owner or self.reviewer_binding['run'] != run):
            raise ProviderDenied(REFUSAL)
        self.scope = NamespaceScope(service, str(records.database_identity if self.reviewer_binding else records.identity),
            str(records.service_store if self.reviewer_binding else records.admission_store), records.epoch,
            str(records.store), owner['tenant'], owner['subject'], owner['workspace'], run,
            records.identity if self.reviewer_binding else None)
        self._table_prefix = '' if self.reviewer_binding else getattr(records, '_table_prefix', '')
        self.table = getattr(records, '_account_table', 'account') if self.reviewer_binding else f'{self._table_prefix}configuration'
        self.tables = (getattr(records, '_reviews_table', 'reviews'),) if self.reviewer_binding else tuple(f'{self._table_prefix}{t}' for t in MODEL_TABLES)
        with self._transaction() as db:
            self._binding(db)

    @contextmanager
    def _transaction(self):
        records = self.records
        if getattr(records, '_namespace_maintenance', False) or records._db is not None:
            raise ProviderDenied(REFUSAL)
        records._namespace_maintenance = True
        try:
            if self.reviewer_binding:
                with records.transaction():
                    yield records._db
            else:
                with records._session(readonly=False) as db:
                    yield db
        finally:
            records._namespace_maintenance = False

    def _binding(self, db):
        scope = self.scope
        if self.reviewer_binding:
            row = db.execute(f'SELECT lifecycle_binding FROM {self.table} WHERE store=%s', (scope.namespace,)).fetchone()
            from .reviewer_database import reviewer_namespace
            if (row is None or row[0] != encoded(self.reviewer_binding)
                    or scope.namespace != reviewer_namespace(scope.service_store, scope.reviewer_identity)):
                raise ProviderDenied(REFUSAL)
        else:
            row = db.execute(f'SELECT tenant,subject,workspace,run FROM {self._table_prefix}worker_configuration WHERE store=%s',
                             (scope.namespace,)).fetchone()
            if row != (scope.tenant, scope.subject, scope.workspace, scope.run):
                raise ProviderDenied(REFUSAL)
            from .model_ledger_namespace import namespace_for_run
            if scope.namespace != namespace_for_run(scope.service_store,
                    dict(tenant=scope.tenant, subject=scope.subject, workspace=scope.workspace), scope.run):
                raise ProviderDenied(REFUSAL)

    def _metadata(self, db):
        self._binding(db)
        row = db.execute(f'SELECT closed_at,retired_at,cleanup_page,cleanup_result,cleanup_acknowledged '
                         f'FROM {self.table} WHERE store=%s FOR UPDATE', (self.scope.namespace,)).fetchone()
        if row is None:
            raise ProviderDenied(REFUSAL)
        if not self.reviewer_binding:
            # The model owns the configuration lock. Worker writes retain
            # their separate worker lock and never wait for the counter lock.
            worker = db.execute(f'SELECT store FROM {self._table_prefix}worker_configuration WHERE store=%s FOR UPDATE',
                                (self.scope.namespace,)).fetchone()
            if worker is None:
                raise ProviderDenied(REFUSAL)
        closed, retired, page, result, acknowledged = row
        if page == 0:
            if result is not None or acknowledged is not True or retired is not None:
                raise ProviderDenied(REFUSAL)
        else:
            try:
                result = json.loads(result)
            except (TypeError, ValueError):
                raise ProviderDenied(REFUSAL) from None
            if (type(result) is not dict or result.get('page') != page or closed is None
                    or type(result.get('limit')) is not int or not 1 <= result['limit'] <= 128):
                raise ProviderDenied(REFUSAL)
            if result.get('state') == 'prepared':
                if set(result) != {'page', 'limit', 'state'} or acknowledged or retired is not None:
                    raise ProviderDenied(REFUSAL)
            elif result.get('state') == 'committed':
                if (set(result) != {'page', 'limit', 'state', 'removed', 'retired'}
                        or type(result['removed']) is not int or not 0 <= result['removed'] <= result['limit']
                        or type(result['retired']) is not bool
                        or retired is not None and (not acknowledged or not result['retired'])):
                    raise ProviderDenied(REFUSAL)
            else:
                raise ProviderDenied(REFUSAL)
        return row

    def _blockers(self, db):
        store = self.scope.namespace
        projected=False
        missing_provenance=False
        if self.reviewer_binding:
            from .reviewer_execution_provenance import checked_execution_provenance
            row=db.execute(f'SELECT execution_provenance FROM {self.table} WHERE store=%s',(store,)).fetchone()
            if row is None:raise ProviderDenied(REFUSAL)
            provenance=checked_execution_provenance(row[0],self.records.identity)
            missing_provenance=provenance is None
            projected=provenance is not None and provenance['kind'] not in ('scripted-no-provider','unprojected-provider')
        checks = ((Block.PENDING, self.tables[0], "terminal<>1 OR state NOT IN ('completed','denied','failed','unknown')"),
                  (Block.UNRESOLVED, self.tables[0], "state='unknown'")) if self.reviewer_binding else (
            (Block.PENDING, 'calls', "state NOT IN ('completed','failed','canceled','denied','unknown')"),
            (Block.PENDING, 'rounds', "state NOT IN ('completed','failed','canceled','denied','unknown','tool_results_required','continuation_required','round_limit')"),
            (Block.PENDING, 'round_turns', "state='active'"),
            (Block.PENDING, 'policy_decisions', "state<>'finished'"),
            (Block.PENDING, 'performance_outbox', 'TRUE'),
            (Block.UNRESOLVED, 'calls', "state='unknown'"),
            (Block.UNRESOLVED, 'rounds', "state='unknown'"),
            (Block.UNRESOLVED, 'browser_call_attempts', "outcome NOT IN ('completed','denied')"),
            (Block.UNRESOLVED, 'observation_generations', 'fenced<>1'),
            (Block.UNRESOLVED, 'observation_gaps', "state NOT IN ('accepted','closed')"),
            (Block.UNRESOLVED, 'policy_decisions', "outcome IS NULL OR outcome::jsonb->>'state'='unknown'"),
            (Block.AUDIT, 'calls', 'audit_acknowledgement IS NULL'),
            (Block.AUDIT, 'rounds', "audit_acknowledgement IS NULL AND kind IS DISTINCT FROM 'context_preload'"),
            (Block.AUDIT, 'round_tool_reviews', 'audit_projected<>1'))
        found = [Block.AUDIT] if missing_provenance else []
        for reason, table, predicate in checks:
            table_name = table if self.reviewer_binding else f'{self._table_prefix}{table}'
            if reason not in found and db.execute(f'SELECT 1 FROM {table_name} WHERE store=%s AND ({predicate}) LIMIT 1',
                                                  (store,)).fetchone():
                found.append(reason)
        # A projected review provenance exists only where a registered projection accepted it: that projection says
        # whether a review is still unacknowledged (workspaces.token_usage.projected_reviews_pending).
        if projected and Block.AUDIT not in found:
            from .token_usage import projected_reviews_pending
            if projected_reviews_pending(db, store):
                found.append(Block.AUDIT)
        return found

    def _status(self, db, row, *, include_cleanup=True):
        closed, retired, *_ = row
        state = NamespaceState.RETIRED if retired is not None else NamespaceState.CLOSED if closed is not None else NamespaceState.OPEN
        blockers = [] if retired is not None else self._blockers(db)
        if closed is None:
            blockers.insert(0, Block.LIVE)
        elif retired is None and closed > timestamp(db) - RETENTION_SECONDS:
            blockers.append(Block.RETENTION)
        if include_cleanup and not row[4]:
            blockers.append(Block.AUDIT)
        return NamespaceStatus(state, closed, tuple(blockers), row[2], bool(row[4]))

    def status(self):
        with self._transaction() as db:
            return self._status(db, self._metadata(db))

    def close_namespace(self):
        with self._transaction() as db:
            row = self._metadata(db)
            if row[0] is None:
                if self._blockers(db):
                    raise ProviderDenied(REFUSAL)
                db.execute(f'UPDATE {self.table} SET closed_at=%s WHERE store=%s',
                           (timestamp(db), self.scope.namespace))
                row = self._metadata(db)
            return self._status(db, row)

    def receipt(self, page):
        """Exact retained result after an unknown commit; never repeats deletion."""
        if type(page) is not int or not 1 <= page < 2**63:
            raise ProviderDenied(REFUSAL)
        with self._transaction() as db:
            row = self._metadata(db)
            if row[2] != page or row[3] is None:
                raise ProviderDenied(REFUSAL)
            return json.loads(row[3])

    def cleanup(self, authority, *, page, limit):
        if (type(page) is not int or not 1 <= page < 2**63
                or type(limit) is not int or not 1 <= limit <= 128):
            raise ProviderDenied(REFUSAL)
        request = str(uuid5(UUID(self.scope.namespace), f'namespace-retirement:{self.scope.epoch}:{page}:{limit}'))
        # The authority owns the hold sources, the maintenance fence and the record of each page.
        with authority.maintenance(self.scope):
            with self._transaction() as db:
                row = self._metadata(db)
                if row[2] == page:
                    result = json.loads(row[3])
                    if result['limit'] != limit:
                        raise ProviderDenied(REFUSAL)
                else:
                    if row[2] != page - 1 or not row[4] or self._status(db, row).blockers:
                        raise ProviderDenied(REFUSAL)
                    if row[1] is not None:
                        return CleanupResult(0, True)
                    # The existing namespace row is the durable intent journal.
                    # No record of the page and no deletion precedes this commit.
                    result = dict(page=page, limit=limit, state='prepared')
                    db.execute(f'UPDATE {self.table} SET cleanup_page=%s,cleanup_result=%s,cleanup_acknowledged=FALSE '
                               'WHERE store=%s', (page, encoded(result), self.scope.namespace))
            if result['state'] == 'prepared':
                authority.reserve(self.scope, request, page, limit)
                with self._transaction() as db:
                    row = self._metadata(db)
                    if row[2] != page or row[3] != encoded(result) or row[4] or self._status(db, row, include_cleanup=False).blockers:
                        raise ProviderDenied(REFUSAL)
                    removed = 0
                    for table in self.tables:
                        if removed == limit:
                            break
                        removed += db.execute(f'DELETE FROM {table} WHERE ctid IN '
                            f'(SELECT ctid FROM {table} WHERE store=%s LIMIT %s)',
                            (self.scope.namespace, limit - removed)).rowcount
                    remaining = any(db.execute(f'SELECT 1 FROM {table} WHERE store=%s LIMIT 1',
                                                (self.scope.namespace,)).fetchone() for table in self.tables)
                    result = dict(page=page, limit=limit, state='committed', removed=removed, retired=not remaining)
                    db.execute(f'UPDATE {self.table} SET cleanup_result=%s WHERE store=%s',
                               (encoded(result), self.scope.namespace))
            authority.finish(self.scope, request, page, limit, result)
            with self._transaction() as db:
                row = self._metadata(db)
                if row[2] != page or row[3] != encoded(result):
                    raise ProviderDenied(REFUSAL)
                db.execute(f'UPDATE {self.table} SET cleanup_acknowledged=TRUE,'
                           'retired_at=CASE WHEN %s THEN COALESCE(retired_at,%s) ELSE retired_at END WHERE store=%s',
                           (result['retired'], timestamp(db), self.scope.namespace))
            return CleanupResult(result['removed'], result['retired'])


def check_model_open(records, db, *, write):
    if write and not getattr(records, '_namespace_maintenance', False):
        # The owning ledger or worker lock is already held. This fresh READ
        # COMMITTED read follows that lock. Maintenance takes both existing
        # locks in ledger-then-worker order before it can close the namespace.
        table_prefix = getattr(records, '_table_prefix', '')
        row = db.execute(f'SELECT closed_at FROM {table_prefix}configuration WHERE store=%s', (records.store,)).fetchone()
        if row is None or row[0] is not None:
            raise ProviderDenied(REFUSAL)


def acknowledge_model(records, *, subject, message, binding, request, frame):
    """Called only after the audit sink answered the exact finish frame of this call; the ledger keeps that frame."""
    if records.schema_version != 2:
        return
    if (type(frame) is not dict or not {'action', 'event', 'outcome'} <= frame.keys()
            or frame.keys() - {'action', 'event', 'outcome', 'usage', 'cache', 'observed_call_count'}
            or frame['action'] != 'finish' or type(request) is not dict):
        raise ProviderDenied(REFUSAL)
    event, outcome = frame['event'], frame['outcome']
    round_request = request.get('schema') == 2
    table_prefix = getattr(records, '_table_prefix', '')
    table = f'{table_prefix}{"rounds" if round_request else "calls"}'
    parameters = [records.store, subject, message, binding, event]
    predicate = 'store=%s AND subject=%s AND message=%s AND binding=%s AND audit_event=%s'
    if round_request:
        predicate += ' AND request=%s AND request_digest=%s AND round_number=%s'
        from .model_broker import ModelLedger
        number, request_id, digest = ModelLedger.round_request(request)
        parameters += [request_id, digest, number]
    else:
        if set(request) != {'operation', 'schema', 'request'} or request['schema'] != 1 or request['operation'] != 'model.respond':
            raise ProviderDenied(REFUSAL)
        predicate += ' AND request=%s'
        parameters.append(request['request'])
    with records.transaction():
        db = records._db
        count = ',observed_call_count' if round_request else ',NULL'
        row = db.execute(f'SELECT state,usage,audit_acknowledgement{count} FROM {table} WHERE {predicate}', parameters).fetchone()
        expected = outcome
        if (row is None or row[0] != expected
                or (json.loads(row[1]) if row[1] is not None else None) != frame.get('usage')
                or row[2] is not None and row[2] != encoded(frame)
                or 'observed_call_count' in frame and row[3] != frame['observed_call_count']):
            raise ProviderDenied(REFUSAL)
        db.execute(f'UPDATE {table} SET audit_acknowledgement=%s WHERE {predicate}', [encoded(frame), *parameters])
