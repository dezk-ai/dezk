"""ADR 0095 stage one against real public MCP servers, through the platform's
own registration, registry, audience and connector service. It needs the
internet, so it runs only with MCP_LIVE_SERVERS=1 and never in CI.

For each server an administrator registers it for one team, discovers its
tools, and enables every offerable one. A team member is offered the tools
and a member outside the team is not. The route proxy's MCP admission
(ADR 0230) admits the member's read and refuses the other member, and one
real read runs through the registered transport. No credential is sent:
every server here needs none.
"""
import json
import os
from unittest import skipUnless
from uuid import uuid4

from django.test import override_settings

from workspaces.connector_endpoint_registry import (MCPEndpoints, django_connector_catalog,
                                                    django_current_connector_endpoint, django_team_memberships)
from workspaces.connector_proxy_mcp import MCPRoutes
from workspaces.connector_routes import RouteRefused
from workspaces.mcp_tools import declaration
from workspaces.mcp_transport import MCPTransport
from testing.provider_schema_test_support import ConnectorRecordsFixture
from .connector_endpoints import discover_connector, register_connector, set_connector_operations
from .test_connector_catalog import ConnectorCatalogFixture

SYSTEM_CA = '/etc/ssl/certs/ca-certificates.crt'
# label, origin, path, the revision it proved on 2026-09-23, one read and its arguments
SERVERS = (
    ('mslearn', 'https://learn.microsoft.com', '/api/mcp', '2025-06-18',
     'microsoft_docs_search', {'query': 'Azure Functions Python timer trigger'}),
    ('cfdocs', 'https://docs.mcp.cloudflare.com', '/mcp', '2025-11-25',
     'search_cloudflare_documentation', {'query': 'Workers KV limits'}),
    ('context7', 'https://mcp.context7.com', '/mcp', '2025-11-25',
     'resolve-library-id', {'libraryName': 'django', 'query': 'model migrations'}),
    ('deepwiki', 'https://mcp.deepwiki.com', '/mcp', '2025-11-25',
     'read_wiki_structure', {'repoName': 'modelcontextprotocol/python-sdk'}),
)


@skipUnless(os.environ.get('MCP_LIVE_SERVERS') == '1', 'needs the internet; set MCP_LIVE_SERVERS=1')
@override_settings(CONNECTOR_CA_CHOICES={'system': SYSTEM_CA}, MCP_TOKEN_CUSTODY_SOCKET='/private/custody.sock')
class LiveMCPServerTests(ConnectorRecordsFixture, ConnectorCatalogFixture):
    def setUp(self):
        super().setUp()
        self.endpoints = MCPEndpoints(django_current_connector_endpoint(), ca_choices={'system': SYSTEM_CA},
                                      memberships=django_team_memberships(), catalog=django_connector_catalog())
        self.routes = MCPRoutes(self.endpoints)

    def test_each_public_server_registers_is_offered_to_its_team_and_answers_a_read(self):
        tenant = str(self.company.pk)
        inside, outside = str(self.inside.pk), str(self.outside.pk)
        for label, origin, path, revision, tool, arguments in SERVERS:
            with self.subTest(server=label):
                record = register_connector(self.admin, label=label, kind='mcp', origin=origin, path=path,
                                            credential_mode='none', audience=[str(self.engineering.pk)])
                record, summary = discover_connector(self.admin, record)
                self.assertEqual(record.protocol_revision, revision)
                offerable = [t['name'] for t in record.tools if t['offerable']]
                self.assertIn(tool, offerable)
                record = set_connector_operations(self.admin, record, offerable)
                self.assertEqual(record.protocol_revision, revision)
                # The team member's bot is offered every enabled tool; nobody else is.
                self.assertEqual(self.endpoints.offered(tenant, inside, label), offerable)
                self.assertIsNone(self.endpoints.offered(tenant, outside, label))
                self.assertNotIn(label, self.endpoints.catalog_offered(tenant, outside))
                tools = {t['name']: t for t in self.endpoints.catalog_offered(tenant, inside)[label]['tools']}
                self.assertEqual(declaration(label, tools[tool])['function']['name'], f'connector.{label}.{tool}')
                # The route proxy admits the member's read and refuses a member outside the team.
                owner = {'tenant': tenant, 'subject': inside, 'workspace': str(uuid4())}
                body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                   'params': {'name': tool, 'arguments': arguments}}).encode()
                admitted = self.routes.admit(owner, label, body)
                self.assertEqual((admitted.operation, admitted.write), (tool, None))
                with self.assertRaises(RouteRefused):
                    self.routes.admit({**owner, 'subject': outside}, label, body)
                # One real read through the registered transport.
                registration = self.endpoints.registration(tenant, label)
                transport = MCPTransport(self.endpoints.resolution(registration)['transport'])
                transport.initialize()
                result = transport._request('tools/call', {'name': tool, 'arguments': arguments}, None)
                self.assertFalse(result.get('isError'), result)
                self.assertTrue(result.get('content'))
                print(f'\n{label}: revision {record.protocol_revision}, {len(offerable)} of {len(record.tools)} '
                      f'tools enabled, {tool} read {len(json.dumps(result))} characters')
