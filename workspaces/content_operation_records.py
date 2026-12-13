"""Shared mechanics for fixed current content record operation maps."""
import threading
from contextlib import contextmanager
from enum import Enum
from types import SimpleNamespace

import psycopg

from .content_postgresql_schema import REFUSAL
from .errors import ProviderDenied
from .runtime_postgresql_records import ThreadTransactions


class ContentRow:
    """Detached values with the named and positional access of SQLite rows."""
    def __init__(self, names, values):
        self._names, self._values = tuple(names), tuple(values)
        self._mapping = dict(zip(names, values, strict=True))

    def __getitem__(self, key):
        return self._values[key] if isinstance(key, (int, slice)) else self._mapping[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def keys(self):
        return self._names


class ContentRows:
    def __init__(self, rows, rowcount):
        self.rows, self.rowcount = rows, rowcount

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


def extension_operations(member, own=()):
    """docs/editions.md: the closed operation types that the ``added_operations`` providers part adds to the
    records of ``member`` (``'conversation'``, ``'bot'``, ``'room'`` or ``'schedule'``), or none. The open edition has no
    such part, so its records take only their own closed operations. A caller asks this only for an operation that
    is not one of its own, so the hot path reads no registry.
    The member must be a tuple of ``Enum`` subclasses whose operation names are not names of the records' ``own``
    types: otherwise the part refuses when it loads (``EditionRefused``), and no statement runs."""
    from .edition import EditionRefused
    from .extensions import provided
    part = provided('added_operations')
    if part is None:
        return ()
    added = getattr(part, member, None)
    if type(added) is not tuple or not all(isinstance(kind, type) and issubclass(kind, Enum) for kind in added):
        raise EditionRefused(f'The {member} member of the added_operations part is not a tuple of operation types.')
    taken = {name for kind in (own if isinstance(own, tuple) else (own,)) for name in kind.__members__}
    names = [name for kind in added for name in kind.__members__]
    if len(set(names)) != len(names) or taken & set(names):
        raise EditionRefused(f'An operation of the {member} member of the added_operations part has a taken name.')
    return added


def admitted(records, operation):
    """Whether ``operation`` is a closed operation of ``records``: one of its own types, or one that the
    extension adds for its ``operation_part``. An application guard on the statement set."""
    return isinstance(operation, records.operation_type) or (
        records.operation_part is not None
        and isinstance(operation, extension_operations(records.operation_part, records.operation_type)))


class PostgreSQLContentOperationRecords:
    operation_type = None
    # The member of the ``added_operations`` part whose operation types these records also take, or None.
    operation_part = None
    conflict = None
    conflict_message = None

    def __init__(self, checked_records, *, owned_factory=None):
        self._records, self._owned_factory = checked_records, owned_factory
        # ADR 0276: over records with a transaction for each thread, each thread has its own operation.
        # Over shared records another thread is refused while an operation is active.
        self.concurrent = isinstance(checked_records, ThreadTransactions)
        self._local = threading.local() if self.concurrent else SimpleNamespace()

    @property
    def _active(self):
        return getattr(self._local, 'active', False)

    @_active.setter
    def _active(self, value):
        self._local.active = value

    @property
    def _readonly(self):
        return getattr(self._local, 'readonly', False)

    @_readonly.setter
    def _readonly(self, value):
        self._local.readonly = value

    @contextmanager
    def operation(self, *, readonly=False, tenant=None, conversation=None, durable=True):
        """``tenant`` names the one tenant whose rows a write of records that serve all tenants changes.
        ``conversation`` names the one conversation a write changes, with nothing counted across others.
        ``durable`` False is only for a write of one conversation: its commit does not wait for the disk
        flush (ADR 0276 amendment of 2026-11-13)."""
        bound = getattr(self, '_tenant', None)
        if (self._active or (tenant is not None and (readonly or bound is not None))
                or (conversation is not None and (readonly or (bound if tenant is None else tenant) is None))
                or (durable is not True and (durable is not False or conversation is None))):
            raise ProviderDenied(REFUSAL)
        with self._records.transaction(readonly=readonly):
            if not readonly:
                # ADR 0276: a write of one tenant waits only for that tenant's writers, and a write of
                # one conversation only for that conversation's writers (amendment of 2026-11-12).
                self._records.lock_mutation(bound if tenant is None else tenant, conversation,
                                            **({} if durable else {'durable': False}))
            self._active, self._readonly = True, readonly
            try:
                yield
            finally:
                self._active = False

    @contextmanager
    def transaction(self):
        if not self._active or self._readonly:
            raise ProviderDenied(REFUSAL)
        yield

    def execute(self, operation, parameters=()):
        if not self._active or not admitted(self, operation):
            raise ProviderDenied(REFUSAL)
        query = operation.value
        if self._readonly and not query.lstrip().startswith('SELECT'):
            raise ProviderDenied(REFUSAL)
        try:
            cursor = self._records._execute(query, parameters)
            try:
                names = [column.name for column in cursor.description] if cursor.description else []
                rows = [ContentRow(names, row) for row in cursor.fetchall()] if names else []
                return ContentRows(rows, cursor.rowcount)
            finally:
                cursor.close()
        except psycopg.IntegrityError as exc:
            raise self.conflict(self.conflict_message) from exc

    def read(self, operation, parameters=()):
        """One fixed ``SELECT`` outside an operation, with no transaction
        (ADR 0255 amendment of 2026-11-12, decision E). Inside an operation it is that operation's statement."""
        if self._active:
            return self.execute(operation, parameters)
        if not admitted(self, operation):
            raise ProviderDenied(REFUSAL)
        query = operation.value
        if not query.lstrip().startswith('SELECT'):
            raise ProviderDenied(REFUSAL)
        names, rows = self._records.read_one(query, parameters)
        return ContentRows([ContentRow(names, row) for row in rows], len(rows))

    def close(self):
        if self._active:
            raise ProviderDenied(REFUSAL)
        try:
            self._records.close()
        finally:
            factory, self._owned_factory = self._owned_factory, None
            if factory is not None:
                factory.close()
