"""Independent PostgreSQL review accounting with an immutable per-run account.

This backend does not initialize accounts or select a live reviewer backend.
"""
from contextlib import contextmanager
from enum import Enum
import re
import threading
from uuid import UUID
import psycopg
from psycopg import IsolationLevel
from psycopg.pq import TransactionStatus
from .errors import ProviderDenied
from .model_ledger_shapes import AuditRows
from .reviewer_store_contract import ReviewOperation as Op
from .runtime_postgresql_profile import end_service_connection
from .runtime_postgresql_schema import transaction_settings, verify_service_schema_once

REFUSAL='Reviewer storage unavailable or conflicting.'


class PostgreSQLReviewerRecords:
    # A store of one schema version names its version and schema policy (service_schema_current.CurrentReviewerRecords);
    # this base keeps no store of its own (the open edition reads only version 2).
    schema_version = schema_policy = None
    _schema = 'reviewer_execution'
    _config_table = 'configuration'
    _account_table = 'account'
    _reviews_table = 'reviews'
    def __init__(self,connect,*,database_identity,service_store,store,runtime_role,identity,
                 budget,capacity,performance_enabled,epoch=1):
        if (self.schema_policy is None or not callable(connect) or type(runtime_role) is not str or not re.fullmatch('[a-z][a-z0-9_]{0,62}',runtime_role)
                or type(identity) is not str or not re.fullmatch('[0-9a-f]{64}',identity)
                or type(budget) is not int or not 0<=budget<2**63 or type(capacity) is not int or not 0<=capacity<2**63
                or type(performance_enabled) is not bool or type(epoch) is not int or not 0<epoch<2**63):
            raise ProviderDenied(REFUSAL)
        try:
            self.database_identity,self.service_store,self.store=map(UUID,(database_identity,service_store,store))
            if tuple(map(str,(self.database_identity,self.service_store,self.store)))!=(database_identity,service_store,store):raise ValueError
        except (ValueError,TypeError,AttributeError):raise ProviderDenied(REFUSAL) from None
        self.connect,self.role,self.identity=connect,runtime_role,identity
        self.budget,self.capacity,self.performance_enabled,self.epoch=budget,capacity,performance_enabled,epoch
        self._db,self._thread,self.closed=None,threading.get_ident(),False
        self.operations=(Op,)
        with self.transaction(readonly=True):pass

    def _thread_check(self):
        if self.closed or threading.get_ident()!=self._thread:raise ProviderDenied(REFUSAL)

    def check_profile(self,identity,*,performance_enabled):
        if (identity,performance_enabled)!=(self.identity,self.performance_enabled):raise ProviderDenied(REFUSAL)
        with self.transaction(readonly=True):pass

    def admit(self,operations):
        """Admit an extension's closed statements (an Enum whose statements bind the store last), only for an
        account whose reviews have an observer."""
        if not self.performance_enabled or not (isinstance(operations,type) and issubclass(operations,Enum)):
            raise ProviderDenied(REFUSAL)
        self.operations=(*self.operations,operations)

    def _verify_schema(self,db):
        verify_service_schema_once(db,self.role,self.schema_policy,(self.database_identity,self.service_store,self.epoch))

    def _prepare_query(self,statement):
        return statement

    @contextmanager
    def transaction(self,*,readonly=False):
        self._thread_check()
        if self._db is not None:raise ProviderDenied(REFUSAL)
        connection,reusable=None,False
        try:
            connection=self.connect()
            if not isinstance(connection,psycopg.Connection):raise ProviderDenied(REFUSAL)
            db=connection
            if not db.autocommit or db.info.transaction_status!=TransactionStatus.IDLE:raise ProviderDenied(REFUSAL)
            # BEGIN carries the isolation level and read-only mode; one
            # statement applies the six transaction-local bounds.
            db.isolation_level=IsolationLevel.REPEATABLE_READ if readonly else IsolationLevel.READ_COMMITTED
            db.read_only=True if readonly else None
            with db.transaction():
                db.execute(transaction_settings(self._schema))
                # The catalog check runs on the first transaction of the
                # process, which the constructor opens; supported schema and
                # grant changes stop the services. The service binding and the
                # run account stay checked in each transaction, in one statement.
                self._verify_schema(db)
                rows=db.execute(
                    f'SELECT c.database_identity,c.service_store,c.epoch,c.schema_version,c.runtime_role,'
                    f'a.identity,a.initial_budget,a.capacity,a.performance_enabled FROM {self._config_table} c, '
                    f'{self._account_table} a WHERE c.service_store=%s AND a.store=%s'
                    +('' if readonly else ' FOR UPDATE OF a'),
                    (self.service_store,self.store)).fetchall()
                if rows!=[(self.database_identity,self.service_store,self.epoch,self.schema_version,self.role,
                           self.identity,self.budget,self.capacity,self.performance_enabled)]:raise ProviderDenied(REFUSAL)
                self._db=db
                try:yield
                finally:self._db=None
            reusable=True
        except (psycopg.Error,OSError):raise ProviderDenied(REFUSAL) from None
        finally:
            if isinstance(connection,psycopg.Connection):
                end_service_connection(self.connect,connection,reusable)

    def execute(self,operation,parameters=()):
        self._thread_check()
        if self._db is None or not isinstance(operation,self.operations):raise ProviderDenied(REFUSAL)
        try:
            with self._db.cursor() as cursor:
                cursor.execute(self._prepare_query(operation.value),(*parameters,self.store))
                return AuditRows(cursor.fetchall() if cursor.description else [],cursor.rowcount)
        except (psycopg.Error,OSError):raise ProviderDenied(REFUSAL) from None

    def close(self):
        if self._db is not None:raise ProviderDenied(REFUSAL)
        self.closed=True
