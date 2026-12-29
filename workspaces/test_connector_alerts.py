"""Connector alert reads for the notifier (ADR 0097)."""
from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from .firecracker import ProviderDenied


class ConnectorAlertTests(TestCase):
    """docs/editions.md: the connector alerts of the open MCP service. The suite of an extension adds the records
    of its own services to this fixture."""

    def test_the_mcp_service_answers_only_its_own_alert_sources_to_the_notifier(self):
        from .mcp_connector_service import MCPConnectorService
        calls = []
        service = object.__new__(MCPConnectorService)
        service.alerts_uid, service.allowed_uid, service.export_uid = 7, 8, 9
        service.call_log = SimpleNamespace(alert_rows=lambda tenant, after, provider: calls.append(provider) or {'latest': 0, 'rows': []})
        tenant = str(uuid4())
        service.handle({'action': 'alerts.since', 'tenant': tenant, 'source': 'reconnects', 'after': None}, 7)
        self.assertEqual(calls, ['mcp'])
        # Only the write approvals take the rows whose alerts are open.
        writes = {'action': 'alerts.since', 'tenant': tenant, 'source': 'write-approvals', 'after': 4, 'open': [2, 3]}
        service.approvals = SimpleNamespace(alert_rows=lambda *asked: calls.append(asked) or {'latest': 4, 'rows': []})
        self.assertEqual(service.handle(writes, 7), {'latest': 4, 'rows': []})
        self.assertEqual(calls[1:], [(tenant, 4, [2, 3])])
        unset = object.__new__(MCPConnectorService)
        unset.alerts_uid, unset.call_log, unset.approvals = 7, service.call_log, None
        with self.assertRaises(ProviderDenied):
            unset.handle(writes, 7)
        for request, uid in (({'action': 'alerts.since', 'tenant': tenant, 'source': 'reconnects', 'after': None}, 8),
                             ({'action': 'alerts.since', 'tenant': tenant, 'source': 'approvals', 'after': None}, 7),
                             ({**writes, 'source': 'reconnects'}, 7), (writes, 8), (writes, 9),
                             ({key: writes[key] for key in writes if key != 'open'}, 7),
                             *(({**writes, 'open': rows}, 7) for rows in (None, ['2'], [True], [-1], list(range(201))))):
            with self.subTest(request=request, uid=uid), self.assertRaises(ProviderDenied):
                service.handle(request, uid)
