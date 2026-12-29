"""MCP proposals reuse the provider's checked schema and transaction guard."""
from .mcp_approval_store import MCPQueries


class PostgreSQLMCPRecords(MCPQueries):
    table = 'connector_calls.provider_operations'
    configuration = 'connector_calls.configuration'
    marker = '%s'

    def __init__(self, checked_records):
        from .connector_call_postgresql import require_connector_member
        schema=require_connector_member(checked_records,"connector-mcp")
        self.table=schema+".provider_operations"
        self.configuration=schema+".configuration"
        self._records = checked_records

    def transaction(self, *, readonly=False):
        return self._records.transaction(readonly=readonly)

    def lock_rules(self):
        # A rule match and a removal take this lock.
        self._records._execute('SELECT next_id FROM '+self.configuration+' FOR UPDATE')

    def wake(self, owner):
        # Delivered at commit; an open page then reads its approvals once.
        from .alert_changes import CHANGES
        from .stream_wake import account_key
        self._records.notify([account_key(owner['tenant'], owner['subject'], 'approvals')])
        CHANGES.mark(owner['tenant'])  # The alert notifier reads only marked tenants.

    def _execute(self, query, values=()):
        return self._records._execute(query,values)

    def close(self):
        self._records.close()
