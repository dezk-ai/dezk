"""The broker over the guest's own MCP client (ADR 0230 slice 5e-4): the route proxy writes the
provider call log, and the finish names the connectors the run called.

ADR 0250 amendment of 2026-11-20: an answer that reports a connector result with no call is
no longer corrected or failed; the turn's steps show that no call was made."""
from unittest import skipUnless
from uuid import uuid4

from .mcp_tools import declaration, tool_records
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture, BatchTransport, completed, text_event
from testing.postgresql_test_support import POSTGRESQL
from testing.provider_schema_test_support import SeparateConnectorRecords

# The label of a GitLab MCP server in one qualification, and the tools it offered.
VPN_LABEL = 'gitlab-openvpn-test'

LINK_LOSS = ('Get project example/project through the GitLab connector.',
             'The GitLab connection failed: connection reset by peer while reaching gitlab.internal:443.')
RECOVERY = ('The VPN is back. Try that again.',
            f'I read example/project from {VPN_LABEL}: it has 42 open issues and 3 merge requests.')


@skipUnless(POSTGRESQL, "Requires verified-TLS PostgreSQL.")
class CallLogOracleTests(SeparateConnectorRecords, ModelBrokerV2Fixture):
    """The broker over the guest's own MCP client of a member MCP server: the route proxy
    writes the provider call log, and the MCP connector service answers the run's calls
    (ADR 0230 slice 5e-4)."""

    def setUp(self):
        super().setUp()
        self.log = self.connector_call_log()

    def mcp_broker(self, transport):
        from guest.hermes.protocol import proxy_mcp_stub, proxy_mcp_tool_name
        schema = {'type': 'object', 'properties': {'project_id': {'type': 'string'}}, 'required': ['project_id']}
        record, = tool_records([{'name': 'get_project', 'description': 'Get one project.', 'inputSchema': schema}])
        self.proxy_name = proxy_mcp_tool_name(VPN_LABEL, 'get_project')
        self.stub = proxy_mcp_stub(self.proxy_name)
        broker = self.broker(transport)
        broker.native_mcp_labels = (VPN_LABEL,)
        broker.native_mcp_tools = {self.proxy_name: {'declaration': declaration(VPN_LABEL, record, proxy=True),
                                                     'host_name': f'connector.{VPN_LABEL}.get_project'}}
        return broker

    def proxy_logged(self, outcome='read'):
        """The row the route proxy records for one `tools/call` of the guest's client."""
        self.log.record(owner=self.owner, dispatch=self.grant['run'], provider='mcp',
                        operation=f'mcp {VPN_LABEL} get_project', arguments={'method': 'POST'}, outcome=outcome,
                        audit_event=str(uuid4()))

    def logged(self):
        return [row for row in self.log.calls(self.owner['tenant'], subject=self.owner['subject'])
                if row['dispatch'] == self.grant['run']]

    async def test_a_claimed_connection_error_with_no_logged_call_completes_uncorrected(self):
        self.prefix['messages'] = [{'role': 'user', 'content': LINK_LOSS[0]}]
        transport = BatchTransport([completed(text_event(LINK_LOSS[1]))])
        broker = self.mcp_broker(transport)
        self.assertEqual((await broker.respond_v2('trusted', self.request(tools=[self.stub])))['outcome'], 'completed')
        self.assertEqual(self.logged(), [])
        self.assertEqual(broker.follow_through_corrections, [])
        self.assertEqual(self.content_outcomes, ['completed'])

    async def test_a_turn_that_logs_its_call_first_is_not_corrected(self):
        self.prefix['messages'] = [{'role': 'user', 'content': RECOVERY[0]}]
        # The guest's own MCP client read the project through the route proxy in this run.
        self.proxy_logged()
        transport = BatchTransport([completed(text_event(RECOVERY[1]))])
        broker = self.mcp_broker(transport)
        self.assertEqual((await broker.respond_v2('trusted', self.request(tools=[self.stub])))['outcome'], 'completed')
        self.assertEqual(len(self.logged()), 1)
        self.assertEqual(broker.follow_through_corrections, [])
        self.assertEqual(self.content_flags, [{}])
        # The declared proxy tool is the operation's own declaration, not the guest's stub.
        self.assertEqual([tool['function']['name'] for tool in transport.calls[0][0]['context']['tools']], [self.proxy_name])
