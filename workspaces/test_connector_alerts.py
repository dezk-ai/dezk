"""Connector alert reads for the notifier (ADR 0097)."""
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from uuid import uuid4

from .firecracker import ProviderDenied
from testing.postgresql_test_support import POSTGRESQL


@skipUnless(POSTGRESQL, 'Requires verified-TLS PostgreSQL.')
class ConnectorAlertTests(TestCase):
    """docs/editions.md: the connector alerts of the open MCP service. The suite of an extension adds the records
    of its own services to this fixture."""

    def test_the_mcp_service_answers_only_reconnects_to_the_notifier(self):
        from .mcp_connector_service import MCPConnectorService
        calls = []
        service = object.__new__(MCPConnectorService)
        service.alerts_uid, service.allowed_uid, service.export_uid = 7, 8, 9
        service.call_log = SimpleNamespace(alert_rows=lambda tenant, after, provider: calls.append(provider) or {'latest': 0, 'rows': []})
        tenant = str(uuid4())
        service.handle({'action': 'alerts.since', 'tenant': tenant, 'source': 'reconnects', 'after': None}, 7)
        self.assertEqual(calls, ['mcp'])
        for request, uid in (({'action': 'alerts.since', 'tenant': tenant, 'source': 'reconnects', 'after': None}, 8),
                             ({'action': 'alerts.since', 'tenant': tenant, 'source': 'approvals', 'after': None}, 7)):
            with self.subTest(request=request, uid=uid), self.assertRaises(ProviderDenied):
                service.handle(request, uid)
