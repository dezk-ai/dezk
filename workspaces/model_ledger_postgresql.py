"""Explicit PostgreSQL model-ledger operations; no live backend selection.

This backend retains namespaces and exact replay.
It does not initialize SQL, deliver facts or authorize provider calls.
docs/editions.md: the statements of the outbox of model calls are an extension's;
they run in the ``_operation`` of these records.
"""
from contextlib import contextmanager
from uuid import UUID
import re
import threading
import psycopg
from psycopg import IsolationLevel
from psycopg.pq import TransactionStatus
from .firecracker import ProviderDenied
from .runtime_postgresql_profile import end_service_connection
from .runtime_postgresql_schema import (
    transaction_settings, verify_service_schema_once,
)

REFUSAL = 'Model ledger unavailable or conflicting.'
from .runtime_catalog_queries import catalog_queries
SCHEMA_QUERIES = catalog_queries('model_ledger')

class Record:
    """Keep SQLite's positional and named immutable row lookup contract."""
    def __init__(self, columns, values): self.columns, self.values = tuple(columns), tuple(values)
    def __getitem__(self, key): return self.values[self.columns.index(key)] if isinstance(key, str) else self.values[key]
    def __iter__(self): return iter(self.values)
    def __len__(self): return len(self.values)
    def keys(self): return self.columns


def record_row(cursor):
    columns = tuple(c.name for c in (cursor.description or ()))
    return lambda values: Record(columns, values)


class _RewritingCursor:
    _SAFE_ATTRS = frozenset({'fetchone', 'fetchall', 'fetchmany', 'rowcount', 'description', 'close'})

    def __init__(self, cursor, prepare):
        self._cursor = cursor
        self._prepare = prepare

    def execute(self, statement, parameters=None, **kwargs):
        rewritten = self._prepare(statement)
        if parameters is None:
            return self._cursor.execute(rewritten, **kwargs)
        return self._cursor.execute(rewritten, parameters, **kwargs)

    def executemany(self, statement, params_seq, **kwargs):
        return self._cursor.executemany(self._prepare(statement), params_seq, **kwargs)

    def __iter__(self):
        return iter(self._cursor)

    def __getattr__(self, name):
        if name in self._SAFE_ATTRS:
            return getattr(self._cursor, name)
        raise AttributeError(name)


class PostgreSQLModelLedgerRecords:
    # Shared operations only; current adapters supply the generated schema policy.
    schema_version = 2
    schema_policy = None
    _schema = 'model_ledger'
    _table_prefix = ''

    def _table(self, name):
        return f'{self._table_prefix}{name}'

    def _verify_schema(self, db):
        verify_service_schema_once(db, self.role, self.schema_policy, (self.identity, self.epoch))

    def _prepare_query(self, statement):
        return statement
    def __init__(self, connect, *, database_identity, store, runtime_role, epoch=1, admission_store=None):
        if self.schema_policy is None:
            raise ProviderDenied(REFUSAL)
        try:
            if (not callable(connect) or type(runtime_role) is not str
                    or re.fullmatch('[a-z][a-z0-9_]{0,62}',runtime_role) is None
                    or type(epoch) is not int or not 0 < epoch < 2**63): raise ValueError
            for value in ((database_identity, store) if admission_store is None else (database_identity, store, admission_store)):
                if type(value) is not str or str(UUID(value)) != value: raise ValueError
        except (ValueError,TypeError,AttributeError): raise ProviderDenied(REFUSAL) from None
        self.connect, self.role = connect, runtime_role
        self.identity, self.store, self.epoch = UUID(database_identity), UUID(store), epoch
        self.admission_store = UUID(admission_store) if admission_store is not None else None
        self._db = None
        self._thread = threading.get_ident()
        self.closed = False
        # The admission anchor is checked once when the store opens.
        with self._session(readonly=True) as db: self._verify_admission(db)

    @property
    def in_transaction(self):
        self._check_thread()
        return self._db is not None
    def _check_thread(self):
        if threading.get_ident() != self._thread: raise ProviderDenied(REFUSAL)
    def close(self):
        if self._db is not None: raise ProviderDenied(REFUSAL)
        self.closed = True

    @contextmanager
    def _session(self, *, readonly):
        self._check_thread()
        if self.closed: raise ProviderDenied(REFUSAL)
        connection, reusable = None, False
        try:
            connection = self.connect()
            if not isinstance(connection,psycopg.Connection): raise ProviderDenied(REFUSAL)
            db = connection
            if not db.autocommit or db.info.transaction_status != TransactionStatus.IDLE: raise ProviderDenied(REFUSAL)
            # BEGIN carries the isolation level and read-only mode; one
            # statement applies the six transaction-local bounds.
            db.isolation_level = IsolationLevel.READ_COMMITTED
            db.read_only = True if readonly else None
            with db.transaction():
                db.execute(transaction_settings(self._schema))
                self._verify(db,readonly)
                yield db
            reusable = True
        except (psycopg.Error,OSError): raise ProviderDenied(REFUSAL) from None
        finally:
            # A round runs about 30 ledger transactions one after another.
            if isinstance(connection,psycopg.Connection): end_service_connection(self.connect,connection,reusable)

    @contextmanager
    def transaction(self):
        self._check_thread()
        if self._db is not None or self.admission_store == self.store: raise ProviderDenied(REFUSAL)
        with self._session(readonly=False) as db:
            self._db = db
            try: yield
            finally: self._db = None

    @contextmanager
    def _operation(self, *, write):
        self._check_thread()
        if self.closed or write and self._db is None: raise ProviderDenied(REFUSAL)
        if self._db is not None:
            with self._db.cursor(row_factory=record_row) as cursor:
                yield _RewritingCursor(cursor, self._prepare_query) if self._table_prefix else cursor
        else:
            with self._session(readonly=True) as db,db.cursor(row_factory=record_row) as cursor:
                yield _RewritingCursor(cursor, self._prepare_query) if self._table_prefix else cursor

    def check_profile(self, tenant, units, attempt_limit):
        with self._operation(write=False) as db:
            rows = db.execute('SELECT tenant,units,limit_value FROM budget WHERE store=%s',(self.store,)).fetchall()
            if len(rows)!=1 or tuple(rows[0])!=(tenant,units,attempt_limit): raise ProviderDenied(REFUSAL)

    def insert_tool_review(self, values):
        with self._operation(write=True) as db:
            position = db.execute('UPDATE configuration SET next_review_position=next_review_position+1 WHERE store=%s RETURNING next_review_position', (self.store,)).fetchone()[0]
            db.execute('INSERT INTO round_tool_reviews (store,subject,message,round_number,call_id,call_record_digest,proposal_digest,review_request_digest,checker_version,statement_version,decision,mode,result_digest,audit_projected,position) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)', (self.store, *values, position))

    def round_timings(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT round_number,timings FROM rounds WHERE store=%s AND subject=%s AND message=%s AND binding=%s ORDER BY round_number', (self.store, *values)).fetchall()

    def round_costs(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT round_number,binding,state,usage,reserved,timings FROM rounds WHERE store=%s AND subject=%s AND message=%s ORDER BY round_number', (self.store, *values)).fetchall()

    def turn_time_budget(self, values):
        with self._operation(write=False) as db:
            return db.execute("SELECT time_sample FROM rounds WHERE store=%s AND subject=%s AND message=%s AND time_sample IS NOT NULL AND time_sample != 'none' ORDER BY round_number LIMIT 1", (self.store, *values)).fetchone()

    def debit_budget(self, values):
        with self._operation(write=True) as db:
            db.execute('UPDATE budget SET available=available-%s,remaining=remaining-1 WHERE store=%s', (*values[:1], self.store, *values[1:]))

    def insert_call(self, values):
        with self._operation(write=True) as db:
            db.execute("INSERT INTO calls (store,subject,message,binding,request,profile,context_digest,reserved,state,audit_event,usage,charged) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'reserved',%s,NULL,NULL)", (self.store, *values))

    def finish_call(self, values):
        with self._operation(write=True) as db:
            db.execute('UPDATE calls SET state=%s,usage=%s,charged=%s WHERE store=%s AND subject=%s AND message=%s', (*values[:3], self.store, *values[3:]))

    def _store_declarations(self, db, declarations_digest, declarations_text):
        if declarations_digest is None and declarations_text is None:
            return
        if not isinstance(declarations_digest, str) or not isinstance(declarations_text, str):
            raise ProviderDenied('Durable model declarations unavailable.')
        cur = db.execute(
            'INSERT INTO round_declarations (store,declarations_digest,declarations) '
            'VALUES (%s,%s,%s) ON CONFLICT (store,declarations_digest) DO NOTHING',
            (self.store, declarations_digest, declarations_text),
        )
        if cur.rowcount == 0:
            row = db.execute(
                'SELECT declarations FROM round_declarations WHERE store=%s AND declarations_digest=%s',
                (self.store, declarations_digest),
            ).fetchone()
            if row is None or row[0] != declarations_text:
                raise ProviderDenied('Durable model declarations unavailable.')

    def insert_round(self, values):
        with self._operation(write=True) as db:
            self._store_declarations(db, values[14], values[13])
            position = db.execute('UPDATE configuration SET next_round_position=next_round_position+1 WHERE store=%s RETURNING next_round_position',(self.store,)).fetchone()[0]
            db.execute("INSERT INTO rounds (store, subject,message,round_number,binding,request,request_digest,profile, payload_digest,reserved,state,audit_event,usage,charged, base_cursor,transcript_start,transcript_end,declarations_digest, observed_calls,observed_call_count,input_receipts, observation_start,observation_end, observation_receipts,receipt_digests,performance_deployment,time_sample,position) VALUES (%s, %s,%s,%s,%s,%s,%s,%s,%s,%s,'reserved',%s,NULL,NULL,%s,%s,%s,%s,NULL,NULL,%s,NULL,NULL,NULL,NULL,%s,%s,%s)",(self.store,*values[:13],values[14],*values[15:],position))

    def insert_preloaded_turn(self, values):
        with self._operation(write=True) as db:
            db.execute("INSERT INTO round_turns (store,subject,message,binding,profile, expected_round,state,base_cursor,round_limit,correction_limit) VALUES (%s,%s,%s,%s,%s,2,'active',%s,%s,%s)", (self.store, *values))

    def insert_preload_round(self, values):
        with self._operation(write=True) as db:
            self._store_declarations(db, values[10], values[9])
            position = db.execute('UPDATE configuration SET next_round_position=next_round_position+1 WHERE store=%s RETURNING next_round_position',(self.store,)).fetchone()[0]
            db.execute("INSERT INTO rounds (store, subject,message,round_number,binding,request,request_digest,profile, payload_digest,reserved,state,audit_event,usage,charged, base_cursor,transcript_start,transcript_end,declarations_digest, observed_calls,observed_call_count,input_receipts, observation_start,observation_end,observation_receipts,receipt_digests,kind,position) VALUES (%s,%s,%s,1,%s,%s,%s,%s,%s,0,'tool_results_required',%s,NULL,0,%s,0,0,%s,%s,%s,'[]', 0,%s,%s,%s,%s,%s)",(self.store,*values[:9],values[10],*values[11:],position))

    def earlier_observed_calls(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT observed_calls FROM rounds WHERE store=%s AND subject=%s AND message=%s AND round_number<%s', (self.store, *values)).fetchall()

    def insert_browser_call(self, values):
        with self._operation(write=True) as db:
            db.execute('INSERT INTO browser_call_attempts (store,subject,message,call_id,binding,round_number,request,call_digest,outcome,reason) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)', (self.store, *values))

    def mark_review_projected(self, values):
        with self._operation(write=True) as db:
            db.execute('UPDATE round_tool_reviews SET audit_projected=1 WHERE store=%s AND subject=%s AND message=%s AND round_number=%s AND call_id=%s', (*values[:0], self.store, *values[0:]))

    def finish_round(self, values):
        with self._operation(write=True) as db:
            db.execute('UPDATE rounds SET state=%s,usage=%s,charged=%s,observed_calls=%s, observed_call_count=%s,observation_start=%s,observation_end=%s, observation_receipts=%s,receipt_digests=%s,terminal_diagnostic=%s WHERE store=%s AND subject=%s AND message=%s AND round_number=%s', (*values[:10], self.store, *values[10:]))

    def advance_turn(self, values):
        with self._operation(write=True) as db:
            db.execute('UPDATE round_turns SET expected_round=%s,state=%s WHERE store=%s AND subject=%s AND message=%s', (*values[:2], self.store, *values[2:]))

    def extend_observation_receipts(self, values):
        with self._operation(write=True) as db:
            db.execute('UPDATE rounds SET observation_end=%s,observation_receipts=%s,receipt_digests=%s WHERE store=%s AND subject=%s AND message=%s AND round_number=%s', (*values[:3], self.store, *values[3:]))

    def attempt_call(self, values):
        with self._operation(write=True) as db:
            return db.execute("UPDATE calls SET state='attempted' WHERE store=%s AND subject=%s AND message=%s AND binding=%s AND state='reserved'", (*values[:0], self.store, *values[0:])).rowcount

    def credit_budget(self, values):
        with self._operation(write=True) as db:
            db.execute('UPDATE budget SET available=available+%s WHERE store=%s', (*values[:1], self.store, *values[1:]))

    def turn(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT subject,message,binding,profile,expected_round,state,base_cursor,round_limit,wrapup_round,final_round,correction_limit,previous_bindings FROM round_turns WHERE store=%s AND subject=%s AND message=%s', (self.store, *values)).fetchone()

    def earlier_corrections(self, values):
        with self._operation(write=False) as db:
            return db.execute("SELECT round_number FROM rounds WHERE store=%s AND subject=%s AND message=%s AND state='continuation_required' AND round_number<%s ORDER BY round_number", (self.store, *values)).fetchall()

    def productive_round_between(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT 1 FROM rounds WHERE store=%s AND subject=%s AND message=%s AND round_number>%s AND round_number<%s AND observed_call_count>0', (self.store, *values)).fetchone()

    def insert_turn(self, values):
        with self._operation(write=True) as db:
            db.execute("INSERT INTO round_turns (store,subject,message,binding,profile, expected_round,state,base_cursor,round_limit,correction_limit) VALUES (%s,%s,%s,%s,%s,1,'active',%s,%s,%s)", (self.store, *values))

    def round(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT r.subject,r.message,r.round_number,r.binding,r.request,r.request_digest,r.profile,r.payload_digest,r.reserved,r.state,r.audit_event,r.usage,r.charged,r.base_cursor,r.transcript_start,r.transcript_end,d.declarations,r.declarations_digest,r.observed_calls,r.observed_call_count,r.input_receipts,r.observation_start,r.observation_end,r.observation_receipts,r.receipt_digests,r.performance_schema,r.performance_deployment,r.terminal_diagnostic,r.timings,r.time_sample,r.kind FROM rounds r LEFT JOIN round_declarations d ON d.store=r.store AND d.declarations_digest=r.declarations_digest WHERE r.store=%s AND r.subject=%s AND r.message=%s AND r.round_number=%s', (self.store, *values)).fetchone()

    def attempt_round(self, values):
        with self._operation(write=True) as db:
            return db.execute("UPDATE rounds SET state='attempted' WHERE store=%s AND subject=%s AND message=%s AND round_number=%s AND binding=%s AND request=%s AND request_digest=%s AND state='reserved'", (*values[:0], self.store, *values[0:])).rowcount

    def finish_browser_call(self, values):
        with self._operation(write=True) as db:
            return db.execute("UPDATE browser_call_attempts SET outcome=%s,reason=%s WHERE store=%s AND subject=%s AND message=%s AND call_id=%s AND binding=%s AND round_number=%s AND request=%s AND call_digest=%s AND outcome='unknown'", (*values[:2], self.store, *values[2:])).rowcount

    def tool_review(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT subject,message,round_number,call_id,call_record_digest,proposal_digest,review_request_digest,checker_version,statement_version,decision,mode,result_digest,audit_projected FROM round_tool_reviews WHERE store=%s AND subject=%s AND message=%s AND round_number=%s AND call_id=%s', (self.store, *values)).fetchone()

    def mark_unprojected_review(self, values):
        with self._operation(write=True) as db:
            return db.execute('UPDATE round_tool_reviews SET audit_projected=1 WHERE store=%s AND subject=%s AND message=%s AND round_number=%s AND call_id=%s AND audit_projected=0', (*values[:0], self.store, *values[0:])).rowcount

    def record_timing_once(self, values):
        with self._operation(write=True) as db:
            return db.execute('UPDATE rounds SET timings=%s WHERE store=%s AND subject=%s AND message=%s AND round_number=%s AND binding=%s AND request=%s AND timings IS NULL', (*values[:1], self.store, *values[1:])).rowcount

    def add_round_cost(self, values):
        with self._operation(write=True) as db:
            db.execute('UPDATE rounds SET timings=%s WHERE store=%s AND subject=%s AND message=%s AND round_number=%s', (*values[:1], self.store, *values[1:]))

    def last_correction(self, values):
        with self._operation(write=False) as db:
            return db.execute("SELECT max(round_number) FROM rounds WHERE store=%s AND subject=%s AND message=%s AND state='continuation_required' AND round_number<%s", (self.store, *values)).fetchone()

    def call(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT subject,message,binding,request,profile,context_digest,reserved,state,audit_event,usage,charged FROM calls WHERE store=%s AND subject=%s AND message=%s', (self.store, *values)).fetchone()

    def budget(self):
        with self._operation(write=False) as db:
            return db.execute('SELECT available,remaining FROM budget WHERE store=%s', (self.store,)).fetchone()

    def request_exists(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT 1 FROM rounds WHERE store=%s AND subject=%s AND message=%s AND request=%s', (self.store, *values)).fetchone()

    def pending_round(self, values):
        # ADR 0316: the turn's one round whose outcome is not recorded.
        with self._operation(write=False) as db:
            return db.execute("SELECT round_number,binding,state,transcript_end FROM rounds WHERE store=%s AND subject=%s AND message=%s AND state IN ('reserved','attempted')", (self.store, *values)).fetchall()

    def rebind_turn(self, values):
        # ADR 0316: the turn's next attempt; only the exact current binding moves.
        with self._operation(write=True) as db:
            return db.execute('UPDATE round_turns SET binding=%s,previous_bindings=%s WHERE store=%s AND subject=%s AND message=%s AND binding=%s', (*values[:2], self.store, *values[2:])).rowcount

    def pending_round_exists(self, values):
        with self._operation(write=False) as db:
            return db.execute("SELECT 1 FROM rounds WHERE store=%s AND subject=%s AND message=%s AND state IN ('reserved','attempted')", (self.store, *values)).fetchone()

    def round_audit_exists(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT 1 FROM rounds WHERE store=%s AND audit_event=%s', (self.store, *values)).fetchone()

    def preload_round(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT r.subject,r.message,r.round_number,r.binding,r.request,r.request_digest,r.profile,r.payload_digest,r.reserved,r.state,r.audit_event,r.usage,r.charged,r.base_cursor,r.transcript_start,r.transcript_end,d.declarations,r.declarations_digest,r.observed_calls,r.observed_call_count,r.input_receipts,r.observation_start,r.observation_end,r.observation_receipts,r.receipt_digests,r.performance_schema,r.performance_deployment,r.terminal_diagnostic,r.timings,r.time_sample,r.kind FROM rounds r LEFT JOIN round_declarations d ON d.store=r.store AND d.declarations_digest=r.declarations_digest WHERE r.store=%s AND r.subject=%s AND r.message=%s AND r.round_number=1', (self.store, *values)).fetchone()

    def round_request_state(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT binding,request,request_digest,state FROM rounds WHERE store=%s AND subject=%s AND message=%s AND round_number=%s', (self.store, *values)).fetchone()

    def browser_calls(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT call_id FROM browser_call_attempts WHERE store=%s AND subject=%s AND message=%s', (self.store, *values)).fetchall()

    def browser_call_exists(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT 1 FROM browser_call_attempts WHERE store=%s AND subject=%s AND message=%s AND call_id=%s', (self.store, *values)).fetchone()

    def pending_tool_reviews(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT subject,message,round_number,call_id,call_record_digest,proposal_digest,review_request_digest,checker_version,statement_version,decision,mode,result_digest,audit_projected FROM round_tool_reviews WHERE store=%s AND subject=%s AND message=%s AND round_number=%s AND audit_projected=0 ORDER BY position', (self.store, *values)).fetchall()

    def round_exists(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT 1 FROM rounds WHERE store=%s AND subject=%s AND message=%s AND round_number=%s', (self.store, *values)).fetchone()

    def correction_at(self, values):
        with self._operation(write=False) as db:
            return db.execute("SELECT 1 FROM rounds WHERE store=%s AND subject=%s AND message=%s AND state='continuation_required' AND round_number=%s", (self.store, *values)).fetchone()

    def round_provenance(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT binding,request_digest FROM rounds WHERE store=%s AND subject=%s AND message=%s AND round_number=%s', (self.store, *values)).fetchone()

    def previous_round_observation(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT r.observation_end,r.observed_calls,r.observed_call_count,r.state,d.declarations,r.declarations_digest FROM rounds r LEFT JOIN round_declarations d ON d.store=r.store AND d.declarations_digest=r.declarations_digest WHERE r.store=%s AND r.subject=%s AND r.message=%s AND r.round_number=%s', (self.store, *values)).fetchone()

    def browser_call_count(self, values):
        with self._operation(write=False) as db:
            return db.execute("SELECT count(*) FROM browser_call_attempts WHERE store=%s AND subject=%s AND message=%s AND outcome != 'denied'", (self.store, *values)).fetchone()

    def call_audit_exists(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT 1 FROM calls WHERE store=%s AND audit_event=%s', (self.store, *values)).fetchone()

    def round_provenances(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT round_number,binding,request_digest FROM rounds WHERE store=%s AND subject=%s AND message=%s', (self.store, *values)).fetchall()

    def bind_wrapup_round(self, values):
        with self._operation(write=True) as db:
            return db.execute('UPDATE round_turns SET wrapup_round=%s WHERE store=%s AND subject=%s AND message=%s AND wrapup_round IS NULL', (*values[:1], self.store, *values[1:])).rowcount

    def bind_final_round(self, values):
        with self._operation(write=True) as db:
            return db.execute('UPDATE round_turns SET final_round=%s WHERE store=%s AND subject=%s AND message=%s AND final_round IS NULL', (*values[:1], self.store, *values[1:])).rowcount

    def _verify_admission(self, db):
        if self.admission_store is None:
            return  # Isolated pre-provisioned backend; live factories always bind the anchor.
        cfg = self._table('configuration')
        row = db.execute('SELECT database_identity,schema_version,epoch,runtime_role,'
            'next_review_position,next_outbox_position,next_round_position '
            f'FROM {cfg} WHERE store=%s',(self.admission_store,)).fetchall()
        if row != [(self.identity,self.schema_version,self.epoch,self.role,0,0,0)]: raise ProviderDenied(REFUSAL)
        occupied = db.execute(f'SELECT EXISTS(SELECT 1 FROM {self._table("budget")} WHERE store=%s) '
            f'OR EXISTS(SELECT 1 FROM {self._table("calls")} WHERE store=%s) '
            f'OR EXISTS(SELECT 1 FROM {self._table("round_turns")} WHERE store=%s) '
            f'OR EXISTS(SELECT 1 FROM {self._table("round_declarations")} WHERE store=%s) '
            f'OR EXISTS(SELECT 1 FROM {self._table("rounds")} WHERE store=%s) '
            f'OR EXISTS(SELECT 1 FROM {self._table("performance_outbox")} WHERE store=%s) '
            f'OR EXISTS(SELECT 1 FROM {self._table("round_tool_reviews")} WHERE store=%s) '
            f'OR EXISTS(SELECT 1 FROM {self._table("browser_call_attempts")} WHERE store=%s)',(self.admission_store,)*8).fetchone()[0]
        for table in ('worker_configuration','policy_decisions','observation_generations','observation_batches','observation_gaps'):
            if db.execute(f'SELECT 1 FROM {self._table(table)} WHERE store=%s LIMIT 1',(self.admission_store,)).fetchone():occupied=True
        if occupied: raise ProviderDenied(REFUSAL)

    def _verify(self, db, readonly):
        # The catalog check runs on the first transaction of the process,
        # which the constructor opens; supported schema and grant changes stop
        # the services. The configuration row, its epoch and counters and the
        # anchor binding stay checked in each transaction, in one statement.
        self._verify_schema(db)
        cfg = self._table('configuration')
        anchor = ('' if self.admission_store is None else
            f', (SELECT (database_identity,schema_version,epoch,runtime_role)=(%s,%s,%s,%s) FROM {cfg} WHERE store=%s)')
        values = (() if self.admission_store is None else
            (self.identity,self.schema_version,self.epoch,self.role,self.admission_store))
        rows = db.execute('SELECT database_identity,schema_version,epoch,runtime_role,next_review_position,next_outbox_position,next_round_position, '
            f'(SELECT COALESCE(max(position),0) FROM {self._table("round_tool_reviews")} WHERE store=%s), '
            f'(SELECT COALESCE(max(position),0) FROM {self._table("performance_outbox")} WHERE store=%s), '
            f'(SELECT COALESCE(max(position),0) FROM {self._table("rounds")} WHERE store=%s)'+anchor+' '
            f'FROM {cfg} WHERE store=%s'+('' if readonly else ' FOR UPDATE'),(self.store,self.store,self.store,*values,self.store)).fetchall()
        if (len(rows)!=1 or rows[0][:4]!=(self.identity,self.schema_version,self.epoch,self.role)
                or any(type(n) is not int or not 0<=n<2**63 for n in rows[0][4:10])
                or rows[0][7]>rows[0][4] or rows[0][8]>rows[0][5] or rows[0][9]>rows[0][6]
                or self.admission_store is not None and rows[0][10] is not True): raise ProviderDenied(REFUSAL)

    def input_rounds(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT r.subject,r.message,r.round_number,r.binding,r.request,r.request_digest,r.profile,r.payload_digest,r.reserved,r.state,r.audit_event,r.usage,r.charged,r.base_cursor,r.transcript_start,r.transcript_end,d.declarations,r.declarations_digest,r.observed_calls,r.observed_call_count,r.input_receipts,r.observation_start,r.observation_end,r.observation_receipts,r.receipt_digests,r.performance_schema,r.performance_deployment,r.terminal_diagnostic,r.timings,r.time_sample,r.kind FROM rounds r LEFT JOIN round_declarations d ON d.store=r.store AND d.declarations_digest=r.declarations_digest WHERE r.store=%s AND r.subject=%s AND r.message=%s AND r.round_number<=%s ORDER BY r.round_number',(self.store,*values)).fetchall()

    def round_count(self):
        with self._operation(write=False) as db:
            return db.execute('SELECT count(*) FROM rounds WHERE store=%s',(self.store,)).fetchone()

    def latest_turn_outcome(self, values):
        with self._operation(write=False) as db:
            return db.execute('SELECT state,usage FROM rounds WHERE store=%s AND subject=%s AND message=%s ORDER BY position DESC LIMIT 1',(self.store,*values)).fetchone()

    def round_outcomes(self):
        with self._operation(write=False) as db:
            return db.execute('SELECT round_number,state FROM rounds WHERE store=%s ORDER BY round_number',(self.store,)).fetchall()
