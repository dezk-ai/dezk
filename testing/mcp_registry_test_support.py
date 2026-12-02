"""Test support: a fake MCP connector registry and answer."""
from workspaces.mcp_tools import tool_records
from testing.mcp_server_test_support import ODD, READ_PAGE, REVISION, SEARCH


def mcp_answer(tenant, origin, *, label='docs', revision=1, tools=None, operations=('search',), effects=None,
               audience='everyone', credential_mode='none', enabled=True, path='/mcp', addresses=(), allow_private=False,
               protocol_revision=REVISION):
    tools = tool_records([SEARCH, READ_PAGE, ODD]) if tools is None else tools
    return {'tenant': tenant, 'provider': label, 'label': label, 'kind': 'mcp', 'revision': revision, 'origin': origin,
            'path': path, 'ca': 'system', 'addresses': list(addresses), 'allow_private': allow_private,
            'operations': list(operations), 'effects': {op: 'read' for op in operations} if effects is None else effects,
            'tools': tools, 'protocol_revision': protocol_revision, 'audience': audience,
            'credential_mode': credential_mode, 'enabled': enabled}


class FakeRegistry:
    """`current(tenant, label)` with `.memberships` and `.catalog`, as the client offers."""

    def __init__(self):
        self.answers = {}   # (tenant, label) -> answer
        self.teams = {}     # (tenant, subject) -> [team ids]

    def __call__(self, tenant, label):
        return self.answers.get((tenant, label))

    def memberships(self, tenant, subject):
        return self.teams.get((tenant, subject), [])

    def catalog(self, tenant):
        return [answer for (t, _), answer in self.answers.items() if t == tenant]
