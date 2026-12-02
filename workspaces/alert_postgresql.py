"""Isolated PostgreSQL alert store; no profile selection or live integration."""
from contextlib import contextmanager
import re
from uuid import UUID

import psycopg
from psycopg import IsolationLevel
from psycopg.pq import TransactionStatus

from .alert_storage_postgresql import PostgreSQLAlertRecords
from .firecracker import ProviderDenied
from .runtime_postgresql_profile import end_service_connection
from .runtime_postgresql_schema import transaction_settings

REFUSAL = 'Alert database unavailable or invalid.'
class PostgreSQLAlertStore:
    # A store of one schema version names its version and checks its schema (``_verify``):
    # ``service_schema_current.CurrentAlertStore``. This base keeps no store of its own (the
    # open edition reads only version 2).
    schema_version = None

    def __init__(self, connect, *, database_identity, store, runtime_role, epoch=1):
        try:
            if (self.schema_version is None or not callable(connect) or type(runtime_role) is not str
                    or re.fullmatch('[a-z][a-z0-9_]{0,62}', runtime_role) is None
                    or type(epoch) is not int or not 0 < epoch < 2**63):
                raise ValueError
            for value in (database_identity, store):
                if type(value) is not str or str(UUID(value)) != value:
                    raise ValueError
        except (TypeError, ValueError, AttributeError):
            raise ProviderDenied(REFUSAL) from None
        self.connect, self.role = connect, runtime_role
        self.identity, self.store, self.epoch = UUID(database_identity), UUID(store), epoch
        self.closed = False
        with self.operations(readonly=True):
            pass

    def close(self):
        self.closed = True

    @contextmanager
    def operations(self, *, readonly=False):
        if self.closed:
            raise ProviderDenied(REFUSAL)
        connection, reusable = None, False
        try:
            connection = self.connect()
            if not isinstance(connection, psycopg.Connection):
                raise ProviderDenied(REFUSAL)
            db = connection
            if not db.autocommit or db.info.transaction_status != TransactionStatus.IDLE:
                raise ProviderDenied(REFUSAL)
            # BEGIN carries the isolation level and read-only mode.
            db.isolation_level = IsolationLevel.READ_COMMITTED
            db.read_only = True if readonly else None
            with db.transaction():
                db.execute(transaction_settings('alert_notifier'))
                self._verify(db, readonly)
                yield PostgreSQLAlertRecords(db)
            reusable = True
        except (psycopg.Error, OSError):
            raise ProviderDenied(REFUSAL) from None
        finally:
            if isinstance(connection, psycopg.Connection):
                end_service_connection(self.connect, connection, reusable)
