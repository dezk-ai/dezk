"""PostgreSQL durable host slot flag; the existing OS lock stays with its caller.

No gate creation, automatic reset, source migration or live selection is provided.
"""
from contextlib import contextmanager
import os
import re
import stat
import threading
from uuid import UUID
import psycopg
from psycopg import IsolationLevel
from psycopg.pq import TransactionStatus
from . import host_model_gate_schema_generated as _schema_manifest
from .firecracker import ProviderDenied
from .runtime_postgresql_profile import end_service_connection
from .runtime_postgresql_schema import (
    UnifiedServiceSchemaSpec,
    transaction_settings,
    unified_rls_policies,
    verify_service_schema_once,
)
from .unified_node_schema_ddl import HOST_MODEL_GATE_UNIFIED_FINGERPRINT
from .boot_identity import same_file

REFUSAL='Host model gate unavailable or conflicting.'

_UNIFIED_HOST_GATE_SPEC = UnifiedServiceSchemaSpec(
    target_schema='node',
    legacy_schema='host_model_gate',
    columns={'host_model_gate': _schema_manifest.COLUMNS['gate']},
    table_privileges={'host_model_gate': _schema_manifest.TABLE_PRIVILEGES['gate']},
    updates={'host_model_gate': _schema_manifest.UPDATES['gate']},
    policies=unified_rls_policies('host_model_gate', ()),
    checked_functions=('preserve_host_model_gate_binding',),
    executable_functions=(),
    triggers=(('host_model_gate', 'O', 'preserve_host_model_gate_binding', False),),
    catalog_fingerprint=HOST_MODEL_GATE_UNIFIED_FINGERPRINT,
    refusal=REFUSAL,
)

# A fresh store's busy value. No attempt is recorded in it, so it is not a crash quarantine; the
# first holder of the exclusive gate lock clears it (local_model.HostModelGate.acquire). Only a bootstrap writes it.
FRESH = 2


class PostgreSQLHostGateRecords:
    # A store of one schema version names its version and schema policy (service_schema_current.CurrentHostGateRecords);
    # this base keeps no store of its own (the open edition reads only version 2).
    schema_version = schema_policy = None
    _schema = 'host_model_gate'
    _table = 'gate'
    def __init__(self,connect,*,database_identity,store,runtime_role,service_uid,lock_device,lock_inode,epoch=1):
        if (self.schema_policy is None or not callable(connect) or type(runtime_role) is not str or not re.fullmatch('[a-z][a-z0-9_]{0,62}',runtime_role)
                or type(service_uid) is not int or not 0<service_uid<2**32-1
                or type(lock_device) is not int or not 0<=lock_device<2**63
                or type(lock_inode) is not int or not 0<lock_inode<2**63
                or type(epoch) is not int or not 0<epoch<2**63):raise ProviderDenied(REFUSAL)
        try:
            self.identity,self.store=UUID(database_identity),UUID(store)
            if (str(self.identity),str(self.store))!=(database_identity,store):raise ValueError
        except (ValueError,TypeError,AttributeError):raise ProviderDenied(REFUSAL) from None
        self.connect,self.role,self.uid,self.epoch=connect,runtime_role,service_uid,epoch
        self.lock_device,self.lock_inode=lock_device,lock_inode
        self._thread,self.closed=threading.get_ident(),False
        with self._session(readonly=True):pass

    def _thread_check(self):
        if self.closed or threading.get_ident()!=self._thread or os.geteuid() not in (0,self.uid):raise ProviderDenied(REFUSAL)

    def check_lock(self,descriptor):
        self._thread_check()
        try:
            info=os.fstat(descriptor)
            if (type(descriptor) is not int or descriptor<3 or not stat.S_ISREG(info.st_mode)
                    or info.st_uid!=self.uid or info.st_mode&0o077 or info.st_nlink!=1
                    or not same_file(info,self.lock_inode)):
                raise ValueError
        except (OSError,ValueError,TypeError):raise ProviderDenied(REFUSAL) from None

    def _verify_schema(self, db):
        verify_service_schema_once(db, self.role, self.schema_policy, (self.identity, self.store, self.epoch))

    @contextmanager
    def _session(self,*,readonly):
        self._thread_check()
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
                # grant changes stop the services. The gate row stays checked.
                self._verify_schema(db)
                rows=db.execute('SELECT database_identity,store,epoch,schema_version,runtime_role,service_uid,lock_device,lock_inode,busy FROM '+self._table+('' if readonly else ' FOR UPDATE')).fetchall()
                header=(self.identity,self.store,self.epoch,self.schema_version,self.role,self.uid,self.lock_device,self.lock_inode)
                if len(rows)!=1 or rows[0][:-1]!=header or type(rows[0][-1]) is not int or rows[0][-1] not in (0,1,FRESH):raise ProviderDenied(REFUSAL)
                yield db,rows[0][-1]
            reusable=True
        except (psycopg.Error,OSError):raise ProviderDenied(REFUSAL) from None
        finally:
            if isinstance(connection,psycopg.Connection):
                end_service_connection(self.connect,connection,reusable)

    def read_busy(self):
        with self._session(readonly=True) as (_,busy):return busy

    def write_busy(self,value):
        if type(value) is not int or value not in (0,1):raise ProviderDenied(REFUSAL)
        with self._session(readonly=False) as (db,_):db.execute('UPDATE '+self._table+' SET busy=%s',(value,))

    def close(self):self.closed=True
