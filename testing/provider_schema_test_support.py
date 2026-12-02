"""Provider-specific facade over the shared private service schema fixture."""
import os
import time
from workspaces.connector_call_postgresql import PostgreSQLCallRecords
from .service_schema_test_support import ServiceDatabaseFixture


class ProviderDatabaseFixture(ServiceDatabaseFixture):
    fixture_service = 'connector-call-log'
    fixture_schema = 'connector_calls'
    fixture_member = 'connector-mcp'

    def bootstrap_provider(self):
        self.bootstrap_service()

    def new_provider_records(self):
        return PostgreSQLCallRecords(self.connect,database_identity=self.identity,store=self.store,runtime_role=self.role,member=self.fixture_member)


class ConnectorRecordsFixture(ProviderDatabaseFixture):
    """PostgreSQL connector quota, call log and MCP write approvals for service tests (ADR 0198).

    Each test class gets one private database; the first record that a test opens restores the bootstrap rows.
    """

    def bootstrap_provider(self):
        super().bootstrap_provider()
        self._connector_bootstrapped = True

    def connector_records(self):
        if not getattr(self, '_connector_bootstrapped', False):
            self.bootstrap_provider()
        return self.new_provider_records()

    def connector_quota(self, limits, *, headroom=0.2, clock=time.time):
        from workspaces.connector_quota_postgresql import PostgreSQLQuotaRecords
        from workspaces.connector_service import QuotaLedger
        ledger = QuotaLedger.from_records(PostgreSQLQuotaRecords(self.connector_records()), limits,
                                          headroom=headroom, clock=clock)
        self.addCleanup(ledger.close)
        return ledger

    def connector_call_log(self, *, clock=time.time):
        from workspaces.connector_call_log import ConnectorCallLog
        log = ConnectorCallLog.from_records(self.connector_records(), clock=clock)
        self.addCleanup(log.close)
        return log

    def connector_bookkeeping(self):
        """A non-root stand-in for a provider's bookkeeping capability over this test's database.

        The production capability needs a root-published selection; its checks are patched for this test only.
        """
        from unittest.mock import patch
        fixture = self

        class Bookkeeping:
            expected_uid = os.geteuid()

            def open_backend(self):
                return fixture.connector_records()

            def close(self):
                pass
        for target in ('workspaces.web_search_cap_selection.require_provider_selection',
                       'workspaces.connector_host._require_web_search_selection'):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)
        return Bookkeeping()

    def mcp_approvals(self, *, wall=time.time):
        from workspaces.mcp_approval_postgresql import PostgreSQLMCPRecords
        from workspaces.mcp_write_approval import MCPWriteApprovals
        approvals = MCPWriteApprovals.from_records(PostgreSQLMCPRecords(self.connector_records()), wall=wall)
        self.addCleanup(approvals.close)
        return approvals


class WebSearchCapFixture(ConnectorRecordsFixture):
    """The web search provider's PostgreSQL daily cap and call log (ADR 0198)."""
    fixture_instance = fixture_member = 'connector-web-search'
    fixture_schema = 'connector_calls_web_search'

    def web_search_cap(self, *, clock=time.time):
        from workspaces.web_search_cap_store import PostgreSQLWebSearchCapRecords
        from workspaces.web_search_service import CompanyDailyCap
        cap = CompanyDailyCap(PostgreSQLWebSearchCapRecords(self.connector_records()), clock=clock)
        self.addCleanup(cap.close)
        return cap


class SeparateConnectorRecords:
    """Connector records in their own holder, for a test class whose other fixture uses the same names.

    The model ledger fixture also keeps `operator`, `database` and `role`; this keeps the two apart.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from unittest import TestCase
        holder = type('ConnectorRecordsHolder', (ConnectorRecordsFixture, TestCase), {'runTest': lambda self: None})
        holder.setUpClass()
        cls.addClassCleanup(holder.doClassCleanups)
        cls.connector_holder_class = holder

    def connector_holder(self):
        holder = getattr(self, '_connector_holder', None)
        if holder is None:
            holder = self._connector_holder = self.connector_holder_class()
            self.addCleanup(holder.doCleanups)
        return holder

    def connector_quota(self, limits, **options):
        return self.connector_holder().connector_quota(limits, **options)

    def connector_call_log(self, **options):
        return self.connector_holder().connector_call_log(**options)
