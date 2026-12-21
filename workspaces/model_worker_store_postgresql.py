"""Explicit PostgreSQL operations for the model worker's own state.

This module shares the worker role and namespace, not an audit/reviewer identity.
"""
from contextlib import contextmanager
import json

from psycopg.pq import TransactionStatus
from .conversations import identifier
from .admission_owner import owner_checked
from .errors import ProviderDenied
from .model_ledger_postgresql import PostgreSQLModelLedgerRecords,REFUSAL


class PostgreSQLWorkerRecords(PostgreSQLModelLedgerRecords):
    def __init__(self,connect,*,owner,run,capacity,**kwargs):
        owner_checked(owner);identifier(run)
        if type(capacity) is not int or not 0<capacity<2**63:raise ProviderDenied(REFUSAL)
        self.owner=dict(owner);self.run=run;self.capacity=capacity
        super().__init__(connect,**kwargs)

    def serves_run(self,run):
        """ADR 0316: ``run`` is this namespace's run, or a later attempt of its turn, which writes here under its own run."""
        from .dispatch_queue import run_attempt
        return run==self.run or type(run) is str and run_attempt(self.run,run)>1

    def _verify(self,db,readonly):
        # These stores have their own write scope. Do not take the request
        # ledger's counter lock while a policy or observation operation runs.
        super()._verify(db,True)
        rows=db.execute('SELECT tenant,subject,workspace,run,policy_capacity,next_gap_id, '
            f'(SELECT COALESCE(max(id),0) FROM {self._table("observation_gaps")} WHERE store=%s) '
            f'FROM {self._table("worker_configuration")} WHERE store=%s'+('' if readonly else ' FOR UPDATE'),(self.store,self.store)).fetchall()
        expected=(self.owner['tenant'],self.owner['subject'],self.owner['workspace'],self.run,self.capacity)
        if (len(rows)!=1 or rows[0][:5]!=expected or type(rows[0][5]) is not int
                or not 0<=rows[0][6]<=rows[0][5]<2**63):raise ProviderDenied(REFUSAL)


class PostgreSQLPolicyRecords(PostgreSQLWorkerRecords):
    def __init__(self, *args, **kwargs):
        self._borrowed_ledger = None
        super().__init__(*args, **kwargs)

    @contextmanager
    def read_with_ledger(self, ledger_records):
        from .model_ledger_database import ModelLedgerConnectionFactory
        self._check_thread()
        try:
            if (not issubclass(type(ledger_records), PostgreSQLModelLedgerRecords)
                    or issubclass(type(ledger_records), PostgreSQLWorkerRecords)
                    or type(self.connect) is not ModelLedgerConnectionFactory
                    or ledger_records.connect is not self.connect
                    or self.closed or ledger_records.closed or self._db is not None
                    or self._borrowed_ledger is not None):
                raise ProviderDenied(REFUSAL)
            ledger_records._check_thread()
            fields = ('identity', 'store', 'admission_store', 'epoch', 'role', 'schema_version', '_schema', '_thread')
            if any(getattr(self, name) != getattr(ledger_records, name) for name in fields):
                raise ProviderDenied(REFUSAL)
            profile = self.connect.profile
            expected = (str(self.identity), str(self.admission_store), self.epoch, self.role, self.schema_version)
            if (expected != (profile.database_identity, profile.store, profile.epoch,
                             profile.user, profile.schema_version)
                    or self.store == self.admission_store):
                raise ProviderDenied(REFUSAL)
            db = ledger_records._db
            if (db is None or db.closed or not db.autocommit
                    or db.info.transaction_status != TransactionStatus.INTRANS):
                raise ProviderDenied(REFUSAL)
        except (AttributeError, TypeError, ValueError):
            raise ProviderDenied(REFUSAL) from None
        self._borrowed_ledger, self._db = ledger_records, db
        try:
            # Dynamic dispatch retains current-schema namespace retirement and
            # this reader's owner, run, capacity and complete schema checks.
            self._verify(db, True)
            yield
        finally:
            self._db = self._borrowed_ledger = None

    @contextmanager
    def _operation(self, *, write):
        owner = self._borrowed_ledger
        if owner is not None:
            self._check_thread()
            if (write or owner.closed or owner._db is not self._db or self._db.closed
                    or self._db.info.transaction_status != TransactionStatus.INTRANS):
                raise ProviderDenied(REFUSAL)
        with super()._operation(write=write) as cursor:
            yield cursor

    def policy_capacity(self):
        with self._operation(write=False) as db:
            return db.execute('SELECT policy_capacity FROM worker_configuration WHERE store=%s',(self.store,)).fetchone()[0]
    def policy_count(self):
        with self._operation(write=False) as db:
            return db.execute('SELECT count(*) FROM policy_decisions WHERE store=%s',(self.store,)).fetchone()[0]
    def policy_row(self,request):
        with self._operation(write=False) as db:
            return db.execute('SELECT * FROM policy_decisions WHERE store=%s AND request=%s',(self.store,request)).fetchone()
    def policy_insert(self,values):
        try:parsed=json.loads(values[1])
        except (ValueError,TypeError):raise ProviderDenied(REFUSAL) from None
        if parsed.get('owner')!=self.owner or not self.serves_run(parsed.get('run')):raise ProviderDenied(REFUSAL)
        with self._operation(write=True) as db:
            db.execute("INSERT INTO policy_decisions(store,request,policy_input,policy_input_digest,decision,result_digest,state,outcome,recorded_at) VALUES(%s,%s,%s,%s,NULL,NULL,'reserved',NULL,%s)",(self.store,*values))
    def policy_decide(self,values):
        with self._operation(write=True) as db:
            return db.execute("UPDATE policy_decisions SET decision=%s,result_digest=%s,state='decided' WHERE store=%s AND request=%s",(*values[:2],self.store,values[2])).rowcount
    def policy_outcome(self,values):
        with self._operation(write=True) as db:
            return db.execute('UPDATE policy_decisions SET outcome=%s WHERE store=%s AND request=%s',(values[0],self.store,values[1])).rowcount
    def policy_finish(self,values):
        with self._operation(write=True) as db:
            return db.execute("UPDATE policy_decisions SET state='finished',outcome=%s WHERE store=%s AND request=%s",(values[0],self.store,values[1])).rowcount
    def policy_purge(self,cutoff):
        with self._operation(write=True) as db:
            return db.execute("DELETE FROM policy_decisions WHERE store=%s AND recorded_at<%s AND state='finished'",(self.store,cutoff)).rowcount


class PostgreSQLObservationRecords(PostgreSQLWorkerRecords):
    def generation(self,g):
        with self._operation(write=False) as db:
            return db.execute('SELECT * FROM observation_generations WHERE store=%s AND generation=%s',(self.store,g)).fetchone()
    def insert_generation(self,values):
        if not self.serves_run(values[1]):raise ProviderDenied(REFUSAL)
        with self._operation(write=True) as db:
            db.execute('INSERT INTO observation_generations(store,generation,run,booted_at,readiness_budget,fenced,sensor_expected) VALUES(%s,%s,%s,%s,%s,0,%s)',(self.store,*values))
    def fence_generation(self,g):
        with self._operation(write=True) as db:
            db.execute('UPDATE observation_generations SET fenced=1 WHERE store=%s AND generation=%s',(self.store,g))
    def last_sequence(self,g):
        with self._operation(write=False) as db:
            return db.execute('SELECT max(sequence) FROM observation_batches WHERE store=%s AND generation=%s',(self.store,g)).fetchone()[0]
    def first_sequence(self,g):
        with self._operation(write=False) as db:
            return db.execute('SELECT min(sequence) FROM observation_batches WHERE store=%s AND generation=%s',(self.store,g)).fetchone()[0]
    def batch(self,values):
        with self._operation(write=False) as db:
            return db.execute('SELECT * FROM observation_batches WHERE store=%s AND generation=%s AND sequence=%s',(self.store,*values)).fetchone()
    def insert_batch(self,values):
        with self._operation(write=True) as db:
            db.execute('INSERT INTO observation_batches(store,generation,sequence,round_number,sensor_started_at,observations,received_at,late) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',(self.store,*values))
    def round_count(self,values):
        with self._operation(write=False) as db:
            return db.execute('SELECT count(*) FROM observation_batches WHERE store=%s AND generation=%s AND round_number=%s AND late=0',(self.store,*values)).fetchone()[0]
    def open_gap(self,values):
        with self._operation(write=False) as db:
            return db.execute("SELECT id FROM observation_gaps WHERE store=%s AND generation=%s AND kind=%s AND detail=%s AND state='open'",(self.store,*values)).fetchone()
    def insert_gap(self,values):
        with self._operation(write=True) as db:
            position=db.execute('UPDATE worker_configuration SET next_gap_id=next_gap_id+1 WHERE store=%s RETURNING next_gap_id',(self.store,)).fetchone()[0]
            db.execute('INSERT INTO observation_gaps(store,id,generation,kind,detail,state,recorded_at) VALUES(%s,%s,%s,%s,%s,%s,%s)',(self.store,position,*values))
            return position
    def close_silence(self,values):
        with self._operation(write=True) as db:
            db.execute("UPDATE observation_gaps SET state='closed',resolved_at=%s WHERE store=%s AND generation=%s AND kind='silent' AND state='open' AND detail=%s",(values[0],self.store,*values[1:]))
    def gaps(self,g,state):
        with self._operation(write=False) as db:
            if state is None:return db.execute('SELECT * FROM observation_gaps WHERE store=%s AND generation=%s ORDER BY id',(self.store,g)).fetchall()
            return db.execute('SELECT * FROM observation_gaps WHERE store=%s AND generation=%s AND state=%s ORDER BY id',(self.store,g,state)).fetchall()
    def gap(self,values):
        with self._operation(write=False) as db:
            return db.execute('SELECT state FROM observation_gaps WHERE store=%s AND id=%s AND generation=%s',(self.store,*values)).fetchone()
    def accept_gap(self,values):
        with self._operation(write=True) as db:
            db.execute("UPDATE observation_gaps SET state='accepted',reviewer=%s,resolved_at=%s WHERE store=%s AND id=%s",(*values[:2],self.store,values[2]))
    def batches(self,g):
        with self._operation(write=False) as db:
            return db.execute('SELECT * FROM observation_batches WHERE store=%s AND generation=%s ORDER BY sequence',(self.store,g)).fetchall()
