"""Checked transactions shared by fixed service-owned record adapters.

Each leaf supplies a fixed schema policy and protected connection factory.
This base grants no tenant authority and selects no live database.
"""
from contextlib import contextmanager
import logging
import re
import threading
from uuid import UUID
import weakref

import psycopg
from psycopg import IsolationLevel
from psycopg.pq import TransactionStatus

from .firecracker import ProviderDenied
from .runtime_postgresql_profile import BoundedServiceConnectionFactory, end_service_connection
from .runtime_postgresql_schema import ServiceSchemaPolicy, apply_connection_settings, verify_service_schema_once
from .stream_wake import CHANNEL, NOTIFY


class CheckedServiceRecords:
    schema_version = None
    schema_policy = None
    configuration = None
    refusal = 'Service storage unavailable or conflicting.'
    transaction_refusal = 'Service operation requires its checked transaction.'
    # The refusal type of a database or connection failure; a leaf may name a
    # ProviderDenied subclass that its metrics count as a storage error.
    failure_type = ProviderDenied
    # ADR 0255 amendment of 2026-11-12 (decision E): a leaf whose transaction adds no check of its own
    # sets this to permit read_one. A leaf with its own transaction checks keeps every read in them.
    single_reads = False

    def __init__(self, connect, *, database_identity, store, runtime_role, epoch=1):
        try:
            if (not isinstance(self.schema_policy, ServiceSchemaPolicy)
                    or not re.fullmatch('[a-z][a-z0-9_]{0,62}', self.schema_policy.schema)
                    or self.configuration != self.schema_policy.schema + '.configuration'
                    or type(self.schema_version) is not int or self.schema_version < 1):
                raise ValueError
            self.identity, self.store = UUID(database_identity), UUID(store)
            if (str(self.identity) != database_identity or str(self.store) != store
                    or not callable(connect) or type(epoch) is not int or not 1 <= epoch < 2**63
                    or type(runtime_role) is not str or not re.fullmatch('[a-z][a-z0-9_]{0,62}', runtime_role)):
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ProviderDenied(self.refusal) from None
        self.connect, self.role, self.epoch = connect, runtime_role, epoch
        self._connection = None
        self._bound = weakref.WeakSet()
        self._closed = False
        self._lock = threading.RLock()
        with self.transaction(readonly=True):
            pass

    def close(self):
        with self._lock:
            self._closed = True

    def notify(self, keys):
        """Send stream wake keys. Inside this thread's write
        transaction they are delivered at its commit; otherwise they take a
        transaction of their own."""
        with self._lock:
            if self._connection is None:
                with self.transaction():
                    return self.notify(keys)
            self._execute(NOTIFY, (sorted(keys),))

    def listener(self):
        """A dedicated autocommit connection that listens for stream wakes
, after the binding check a transaction makes. It is
        outside the connection budget: ADR 0198 counts one listener per edge
        process in the runtime connection total."""
        connection = self.connect.listener()
        try:
            actual = connection.execute('SELECT database_identity,store,epoch,schema_version,runtime_role '
                                        'FROM ' + self.configuration).fetchall()
            if actual != [(self.identity, self.store, self.epoch, self.schema_version, self.role)]:
                raise ProviderDenied(self.refusal)
            connection.execute('LISTEN ' + CHANNEL)
            return connection
        except psycopg.Error:
            connection.close()
            raise ProviderDenied(self.refusal) from None
        except BaseException:
            connection.close()
            raise

    @contextmanager
    def joined(self, outer):
        """Run this adapter's statements in the open transaction of ``outer``
        (ADR 0198). Both adapters use one factory and one binding, and the
        caller is the thread that holds the outer transaction. No second
        connection or transaction opens."""
        with self._lock:
            if (self._closed or self._connection is not None or outer is self
                    or not isinstance(outer, CheckedServiceRecords) or outer.connect != self.connect
                    or outer.schema_policy is not self.schema_policy or outer._connection is None
                    or (outer.identity, outer.store, outer.epoch, outer.role)
                    != (self.identity, self.store, self.epoch, self.role)):
                raise ProviderDenied(self.refusal)
            self._connection = outer._connection
            try:
                yield
            except psycopg.Error as error:
                state = getattr(error, 'sqlstate', None)
                if type(state) is not str or not re.fullmatch('[A-Z0-9]{5}', state):
                    state = 'none'
                logging.getLogger(__name__).warning(
                    'Service transaction refused: service=%s phase=joined error=%s sqlstate=%s',
                    self.schema_policy.schema, type(error).__name__, state)
                raise self.failure_type(self.refusal) from None
            finally:
                self._connection = None

    def _execute(self, query, values=()):
        if self._connection is None:
            raise ProviderDenied(self.transaction_refusal)
        return self._connection.execute(query, values)

    def read_one(self, query, values=()):
        """The column names and all rows of one ``SELECT``, with no transaction around it.

        ADR 0255 amendment of 2026-11-12 (decision E): one statement has one snapshot with or
        without a transaction, so a single read sends no ``BEGIN`` and no ``COMMIT``. It does not have
        the read-only mode of a read transaction; this call accepts only a ``SELECT`` text, which is an
        application guard. A connection that has not passed this adapter's schema and binding checks
        makes the read in a read transaction, which runs them."""
        if (not self.single_reads or type(query) is not str or not query.lstrip().startswith('SELECT')
                or ';' in query):
            raise ProviderDenied(self.refusal)
        with self._opened(readonly=True, single=True):
            cursor = self._execute(query, values)
            try:
                return [column.name for column in cursor.description or ()], cursor.fetchall()
            finally:
                cursor.close()

    @contextmanager
    def transaction(self, *, readonly=False):
        with self._opened(readonly=readonly):
            yield

    @contextmanager
    def _opened(self, *, readonly, single=False):
        with self._lock:
            if self._closed or self._connection is not None:
                raise ProviderDenied(self.refusal)
            connection = None
            reusable = False
            counted = False
            phase = 'connect'
            try:
                if isinstance(self.connect, BoundedServiceConnectionFactory):
                    connection = self.connect.transaction_connection()
                    counted = True
                else:
                    connection = self.connect()
                if (not isinstance(connection, psycopg.Connection) or not connection.autocommit
                        or connection.info.transaction_status != TransactionStatus.IDLE):
                    raise ProviderDenied(self.refusal)
                # ADR 0255 amendment of 2026-11-10: the settings once for each connection.
                phase = 'settings'
                apply_connection_settings(connection, self.schema_policy.schema)
                if single and connection in self._bound:
                    # Decision E: this connection passed the schema and binding checks in a transaction
                    # of this adapter; the one statement of read_one runs on it with no BEGIN.
                    self._connection = connection
                    phase = 'operation'
                    yield
                    reusable = True
                    return
                # BEGIN carries the isolation level and read-only mode.
                phase = 'begin'
                connection.isolation_level = (IsolationLevel.REPEATABLE_READ if readonly
                                              else IsolationLevel.READ_COMMITTED)
                connection.read_only = True if readonly else None
                with connection.transaction():
                    phase = 'schema'
                    verify_service_schema_once(connection, self.role, self.schema_policy,
                                               (self.identity, self.store, self.epoch))
                    # The binding row is checked once per connection.
                    if connection not in self._bound:
                        phase = 'binding'
                        actual = connection.execute('SELECT database_identity,store,epoch,schema_version,runtime_role '
                                                    'FROM ' + self.configuration).fetchall()
                        if actual != [(self.identity, self.store, self.epoch, self.schema_version, self.role)]:
                            raise ProviderDenied(self.refusal)
                        self._bound.add(connection)
                    self._connection = connection
                    phase = 'operation'
                    yield
                    phase = 'commit'
                reusable = True
            except (psycopg.Error, OSError) as error:
                state = getattr(error, 'sqlstate', None)
                if type(state) is not str or not re.fullmatch('[A-Z0-9]{5}', state):
                    state = 'none'
                # Fixed metadata only: never log exception text, SQL, parameters or a DSN.
                logging.getLogger(__name__).warning(
                    'Service transaction refused: service=%s phase=%s error=%s sqlstate=%s',
                    self.schema_policy.schema, phase, type(error).__name__, state)
                raise self.failure_type(self.refusal) from None
            finally:
                self._connection = None
                try:
                    if isinstance(connection, psycopg.Connection):
                        end_service_connection(self.connect, connection, reusable)
                finally:
                    if counted:
                        self.connect.transaction_ended()


class ThreadTransactions:
    """ADR 0276 and ADR 0281: records whose threads each run their own transaction on their own connection.
    Put it before CheckedServiceRecords in the bases; the connect callable must give a new connection each time."""

    @property
    def _local(self):
        local = self.__dict__.get('_thread_local')
        if local is None:
            local = self.__dict__.setdefault('_thread_local', threading.local())
        return local

    @property
    def _connection(self):
        return getattr(self._local, 'connection', None)

    @_connection.setter
    def _connection(self, value):
        self._local.connection = value

    @property
    def _lock(self):
        lock = getattr(self._local, 'lock', None)
        if lock is None:
            lock = self._local.lock = threading.RLock()
        return lock

    @_lock.setter
    def _lock(self, value):
        pass  # Each thread makes its own on first use.
