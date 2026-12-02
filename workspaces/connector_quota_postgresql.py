"""Closed quota operations on the provider's checked bookkeeping connection.

Quota and call history share the existing provider owner, schema and role.
Their transactions remain separate on opposite sides of the provider effect.
"""
from .connector_quota_store import QuotaQueries


class PostgreSQLQuotaRecords(QuotaQueries):
    table = 'connector_calls.usage'
    marker = '%s'

    def __init__(self, checked_records):
        from .connector_call_postgresql import require_connector_member
        self.table=require_connector_member(checked_records,checked_records.connector_member)+'.usage'
        self._records = checked_records

    def transaction(self, *, readonly=False):
        return self._records.transaction(readonly=readonly)

    def _execute(self, query, values=()):
        return self._records._execute(query, values)

    def close(self):
        self._records.close()
