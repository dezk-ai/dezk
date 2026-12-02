"""The closed connection entry of a turn, and the worker assembly that binds it.

Default off. These are application guards; no
connector service, custody service, or provider is contacted here.
"""
from unittest import TestCase
from uuid import uuid4

from testing.edition_test_support import as_open_edition
from .firecracker import ProviderDenied
from .worker_assembly import merge_host_tools


READ_OPERATIONS = ('gmail.search', 'gmail.read', 'gmail.attachment', 'drive.search',
                   'drive.read', 'calendar.list', 'calendar.read')


class WorkerAssemblyConnectorTests(TestCase):
    class Mode:
        protocol_version = 2

    class Session:
        def __init__(self):
            self.sources = []

        def record_source(self, grant, sequence, record):
            self.sources.append((sequence, record))

    def setUp(self):
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.run = str(uuid4())
        self.session = self.Session()
        self.config = {
            'binding': {'owner': self.owner, 'generation': 3, 'run': self.run},
            'host_connector_tools': {
                'enabled': True, 'provider': 'google', 'socket': '/run/connector.sock',
                'owner': self.owner, 'generation': 3, 'run': self.run,
                # The reads a connection's ADR 0035 scopes cover. A connection
                # that also granted Chat names those operations too (ADR 0093).
                'operations': list(READ_OPERATIONS),
                'grant_handle': str(uuid4()), 'grant_version': 1}}

    def mcp_entry(self):
        """A remote MCP server's entry beside the Google one (ADR 0077 step two)."""
        from .mcp_tools import tool_record
        google = self.config['host_connector_tools']
        tool = tool_record({'name': 'search', 'description': 'Search the docs.',
                            'inputSchema': {'type': 'object', 'properties': {'query': {'type': 'string'}}}})
        return {'enabled': True, 'provider': 'mcp', 'label': 'docs', 'socket': '/run/mcp.sock',
                'owner': google['owner'], 'generation': google['generation'], 'run': google['run'],
                'grant_handle': None, 'grant_version': None, 'tools': [tool], 'effects': {'search': 'read'}}

    def test_each_google_connection_of_a_turn_is_closed_on_its_own(self):
        """Google and a remote MCP server side by side, and a Google entry of another run."""
        docs, google = self.mcp_entry(), self.config['host_connector_tools']
        both = {**self.config, 'host_connector_tools': [google, docs]}
        with as_open_edition():
            # docs/editions.md: the open edition has no Google connector; a turn that names one refuses.
            from .connector_manifest import assemble_host_calls
            from .extensions import NOT_OFFERED
            for config in (both, {**self.config, 'host_proxy_sources': {'socket': '/run/connector.sock'},
                                  'host_connector_tools': [docs]}):
                with self.subTest(config=sorted(config)), self.assertRaisesRegex(ProviderDenied, NOT_OFFERED):
                    assemble_host_calls(config, self.Mode())
            self.assertIsNone(assemble_host_calls({**self.config, 'host_connector_tools': [docs]}, self.Mode()))

    def test_merging_tables_refuses_a_name_two_lanes_both_declare(self):
        browser = {'browser.read': {'declaration': {}, 'execute': lambda *a: None}}
        connector = {'connector.drive.read': {'declaration': {}, 'execute': lambda *a: None}}
        merged = merge_host_tools(browser, connector)
        self.assertEqual(sorted(merged), ['browser.read', 'connector.drive.read'])
        self.assertIsNone(merge_host_tools(None, None))
        self.assertEqual(sorted(merge_host_tools(browser, None)), ['browser.read'])
        with self.assertRaisesRegex(ProviderDenied, 'declared by two lanes'):
            merge_host_tools(browser, dict(browser))
