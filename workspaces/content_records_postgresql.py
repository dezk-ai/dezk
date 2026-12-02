"""Checked content transactions with their own fixed policy and binding."""
import hashlib

from .content_postgresql_schema import REFUSAL, SCHEMA_POLICY
from .runtime_postgresql_records import CheckedServiceRecords, ThreadTransactions


class PostgreSQLContentRecords(CheckedServiceRecords):
    schema_version = 2
    schema_policy = SCHEMA_POLICY
    configuration = 'content_service.configuration'
    refusal = REFUSAL
    transaction_refusal = 'Content operation requires its checked transaction.'
    single_reads = True  # ADR 0255 amendment of 2026-11-12: the content transaction adds no check of its own.

    def lock_mutation(self, tenant=None, conversation=None, durable=True):
        """ADR 0276: a writer of one tenant shares the store's advisory lock and waits only for that tenant's
        writers. A writer with no tenant takes the store lock exclusive and then the row FOR UPDATE, so it
        waits for every writer and they wait for it. The store lock queues: a new tenant writer waits behind
        a waiting writer with no tenant (ADR 0276 amendments of 2026-11-10). The tenant lock comes last.

        ADR 0276 amendment of 2026-11-12: a write of one conversation shares the tenant lock too and
        then takes the lock of its tenant and conversation, so it waits only for writers of that conversation
        and for the tenant's other writers, which keep the tenant lock exclusive.

        ADR 0276 amendment of 2026-11-13 (owner): with ``durable`` False the commit of this one
        transaction does not wait for the disk flush. The setting is local to the transaction; the
        connection keeps ``synchronous_commit`` on. Only a write of one conversation can ask for it."""
        if durable is not True and (durable is not False or conversation is None):
            raise ValueError('Only a write of one conversation can commit before the flush.')
        if conversation is not None:
            if tenant is None:
                raise ValueError('A conversation lock requires its tenant.')
            # One statement, in the fixed order store, tenant, conversation.
            relaxed = '' if durable else ", pg_catalog.set_config('synchronous_commit','off',true)"
            self._execute('SELECT locks.taken, pg_advisory_xact_lock(%s)' + relaxed + ' FROM '
                          '(SELECT store.taken, pg_advisory_xact_lock_shared(%s) AS tenant FROM '
                          '(SELECT pg_advisory_xact_lock_shared(%s) AS taken OFFSET 0) AS store OFFSET 0) AS locks',
                          (conversation_lock_key(tenant, conversation), tenant_lock_key(tenant), self.writer_key))
            return
        if tenant is None:
            self._execute('SELECT pg_advisory_xact_lock(%s)', (self.writer_key,))
            self._execute('SELECT singleton FROM content_service.configuration FOR UPDATE')
            return
        # A tenant write takes no row lock. Every writer with no tenant takes the store lock
        # exclusive before the row, so the shared store lock already orders the two.
        # One statement, in a fixed order: the fenced subquery takes the store lock before the outer
        # select takes the tenant lock.
        self._execute('SELECT store.taken, pg_advisory_xact_lock(%s) FROM '
                      '(SELECT pg_advisory_xact_lock_shared(%s) AS taken OFFSET 0) AS store',
                      (tenant_lock_key(tenant), self.writer_key))

    @property
    def writer_key(self):
        """The fixed 64-bit advisory lock key of all content writers of this store."""
        return int.from_bytes(hashlib.sha256(b'content-store-writers\0' + str(self.store).encode()).digest()[:8],
                              'big', signed=True)


def tenant_lock_key(tenant):
    """The fixed 64-bit advisory lock key of one tenant's content writes (ADR 0276)."""
    if type(tenant) is not str or not tenant:
        raise ValueError('A tenant is required.')
    return int.from_bytes(hashlib.sha256(b'content-tenant-write\0' + tenant.encode()).digest()[:8], 'big', signed=True)


def conversation_lock_key(tenant, conversation):
    """The fixed 64-bit advisory lock key of one conversation's content writes (ADR 0276 amendment of 2026-11-12)."""
    if type(tenant) is not str or not tenant or type(conversation) is not str or not conversation:
        raise ValueError('A tenant and a conversation are required.')
    return int.from_bytes(hashlib.sha256(b'content-conversation-write\0' + tenant.encode() + b'\0'
                                         + conversation.encode()).digest()[:8], 'big', signed=True)


class ConcurrentContentRecords(ThreadTransactions, PostgreSQLContentRecords):
    """Content records that several threads use at the same time, each in its own transaction."""
