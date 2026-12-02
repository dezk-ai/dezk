"""Closed content delivery policy records in the ``content_service`` schema; no operator model or runtime DDL.

docs/editions.md: this module holds no content audit records.
"""
from contextlib import contextmanager
import threading

from .content_delivery_store import DeliveryPolicyQueries,REFUSAL
from .firecracker import ProviderDenied
from .runtime_postgresql_records import ThreadTransactions
from .retention import TURN_LEDGER_PURGE_INTERVAL_SECONDS, TURN_LEDGER_RETENTION_SECONDS


class PostgreSQLDeliveryPolicyRecords(DeliveryPolicyQueries):
    prefix='content_service.'
    # ADR 0078 amendment of 2026-11-11: a closed turn reservation is kept one hour, and the turns
    # purge every five minutes. These records hold no policy decision.
    retention_seconds = TURN_LEDGER_RETENTION_SECONDS
    purge_interval = TURN_LEDGER_PURGE_INTERVAL_SECONDS

    def __init__(self, checked_records, *, capacity, owned_factory=None):
        self.core,self.expected_capacity,self.factory=checked_records,capacity,owned_factory
        # ADR 0276: with concurrent core records each thread has its own transaction state and tenant.
        self.concurrent=isinstance(checked_records,ThreadTransactions)
        self._local=threading.local()
        self._capacity_checked=False
        if capacity is None:
            with self.transaction(readonly=True):
                pass
        elif type(capacity) is not int or capacity<1:
            raise ProviderDenied(REFUSAL)

    @property
    def _active(self):return getattr(self._local,'active',False)

    @_active.setter
    def _active(self,value):self._local.active=value

    @contextmanager
    def tenant_scope(self, tenant):
        """The tenant whose writers this thread's policy transactions wait for (ADR 0276)."""
        previous=getattr(self._local,'tenant',None)
        self._local.tenant=tenant
        try:yield
        finally:self._local.tenant=previous

    @contextmanager
    def transaction(self, *, readonly=False):
        if self._active:raise ProviderDenied(REFUSAL)
        with self.core.transaction(readonly=readonly):
            if not readonly:self.core.lock_mutation(getattr(self._local,'tenant',None))
            self._active=True
            try:
                # The preserve_binding trigger refuses any change to the configuration row,
                # so its capacity is read once, in the first transaction of these records.
                if not self._capacity_checked:
                    actual_capacity=self.policy_capacity()
                    if self.expected_capacity is None:
                        if type(actual_capacity) is not int or actual_capacity<1:raise ProviderDenied(REFUSAL)
                        self.expected_capacity=actual_capacity
                    elif actual_capacity!=self.expected_capacity:raise ProviderDenied(REFUSAL)
                    self._capacity_checked=True
                yield
            finally:self._active=False

    def _execute(self,text,values):return self.core._execute(text,values)

    def close(self):
        try:self.core.close()
        finally:
            if self.factory is not None:self.factory.close()
