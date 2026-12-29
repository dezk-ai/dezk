"""MCP tool writes need an inline approval (the amendment of ADR 0127).

A tool the administrator marks as a write is proposed by the route proxy
(ADR 0230 slice 5b) as one proposal with the exact arguments. The member
lists and decides it through the MCP connector service, as the web
adapter's identity. A declined proposal is recorded in the call log, and its
outcome goes to the audit sink; an expired one cannot be approved late. Another owner's
nonce appears not to exist. Since slice 5e-4 the service itself runs no MCP
call. These are application guards; the server's own behaviour is not
verified.
"""
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

from unittest.mock import patch

from . import node_bot_runtime
from .alert_changes import CHANGES
from .connector_endpoint_registry import MCPEndpoints
from .connector_host import current_write_run
from .firecracker import ProviderDenied
from .mcp_connector_service import MCPConnectorService
from .mcp_write_approval import APPROVAL_SECONDS, audit_input
from testing.mcp_registry_test_support import FakeRegistry, mcp_answer


class Clock:
    def __init__(self):
        self.now = 1_789_000_000.0

    def __call__(self):
        return self.now


class Audit:
    def __init__(self):
        self.records, self.refuse = [], False

    def reserve(self, record):
        if self.refuse:
            raise ProviderDenied('Audit reservation unavailable.')
        request = uuid4().hex
        self.records.append((record, 'reserved'))
        return request

    def outcome(self, record, request, outcome):
        self.records.append((record, outcome))
        return True


class MCPWriteApprovalContract:
    """The MCP write approval behavior; `test_mcp_approval_schema` runs it on PostgreSQL (ADR 0198)."""

    def setUp(self):
        super().setUp()
        self.quota = self.connector_quota({'mcp': 100}, headroom=0.2)
        self.log = self.connector_call_log()
        self.clock = Clock()
        self.approvals = self.open_approvals()
        self.addCleanup(self.approvals.close)
        self.owner = {k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')}
        self.dispatch = str(uuid4())
        self.registry = FakeRegistry()
        self.registry.answers[(self.owner['tenant'], 'docs')] = mcp_answer(
            self.owner['tenant'], self.fake.base, allow_private=True, operations=('search', 'read_page'),
            effects={'search': 'read', 'read_page': 'write'})
        self.endpoints = MCPEndpoints(self.registry, ca_choices={'system': self.ca}, private_allowed=True)
        self.audit = Audit()
        self.service = self.build()

    def build(self, **overrides):
        options = dict(endpoints=self.endpoints, quota=self.quota, call_log=self.log,
                       export_uid=200, allowed_uid=100, approvals=self.approvals, audit_sink=self.audit)
        options.update(overrides)
        return MCPConnectorService(**options)

    @property
    def request_id(self):
        if not hasattr(self, '_request'):
            self._request = str(uuid4())
            self.invocation = {key: str(uuid4()) for key in ('conversation', 'message', 'bot_version')}
        return self._request

    def propose(self, request=None, *, unattended=None, **overrides):
        """The proposal the route proxy records for one write tool call (`MCPRouteWrites`)."""
        value = {'owner': self.owner, 'run': self.dispatch, 'request': request or self.request_id,
                 'operation': 'docs.read_page', 'label': 'docs', 'tool': 'read_page', 'arguments': {'id': 'p1'},
                 'grant': None, 'connector_revision': 1, 'origin': self.fake.base, **overrides}
        return self.approvals.propose(value, {**self.invocation,
                                              **({} if unattended is None else {'unattended': unattended})})

    def tool_calls(self):
        return [message for _, _, message in self.state.requests
                if isinstance(message, dict) and message.get('method') == 'tools/call']

    def listing(self, owner=None):
        return self.service.handle({'action': 'mcp.write.list', 'owner': owner or self.owner}, 200)

    def decide(self, approved, *, owner=None, nonce=None, revision=1):
        nonce = nonce or self.listing()['proposals'][0]['nonce']
        return self.service.handle({'action': 'mcp.write.decide', 'owner': owner or self.owner, 'nonce': nonce,
                                    'revision': revision, 'approved': approved}, 200)

    def test_a_write_waits_for_approval_and_never_reaches_the_server_before_it(self):
        self.assertEqual(self.propose()['state'], 'waiting')
        self.assertEqual(self.propose()['state'], 'waiting')
        self.assertEqual(self.tool_calls(), [])
        card = self.listing()['proposals'][0]
        self.assertEqual((card['kind'], card['state'], card['can_remember'], card['run'], card['conversation'], card['unattended']),
                         ('mcp', 'waiting', False, self.dispatch, self.invocation['conversation'], False))
        self.assertEqual(card['payload'], {'operation': 'docs.read_page', 'connector': 'docs', 'tool': 'read_page',
                                           'arguments': {'id': 'p1'}})
        self.assertEqual(card['destination'], {'connector': 'docs', 'origin': self.fake.base, 'revision': 1})
        self.assertEqual(card['expires_at'], self.clock.now + APPROVAL_SECONDS)
        # Another call may not reuse the request id with other arguments.
        with self.assertRaisesRegex(ProviderDenied, 'conflicts'):
            self.propose(arguments={'id': 'p2'})
        # ADR 0230 slice 5e-4: the service runs no MCP call or write itself.
        for action in ('call', 'write'):
            with self.subTest(action=action), self.assertRaisesRegex(ProviderDenied, 'Invalid connector request'):
                self.service.handle({'action': action, 'owner': self.owner, 'dispatch': self.dispatch,
                                     'operation': 'docs.read_page', 'arguments': {'id': 'p1'}, 'grant': None}, 100)
        self.assertEqual(self.tool_calls(), [])
        # The worker's call says when no member watches the turn; the proxy workers get that mark, or none.
        ran = []
        self.service.host_calls = SimpleNamespace(run=lambda *_call, **options: ran.append(options) or ('ok', False, (None, 'r')))
        call = {'action': 'mcp.call', 'owner': self.owner, 'dispatch': self.dispatch, 'label': 'docs',
                'tool': 'read_page', 'arguments': {}}
        self.service.handle(call, 100)
        self.service.handle({**call, 'unattended': True}, 100)
        self.assertEqual(ran, [{'unattended': False}, {'unattended': True}])
        with self.assertRaisesRegex(ProviderDenied, 'Invalid connector host call'):
            self.service.handle({**call, 'unattended': False}, 100)
        # More than LIST_LIMIT proposals: the oldest unexpired waiting one stays listed beside recent decided ones.
        oldest = self.propose(request=str(uuid4()))
        newer = [self.propose(request=str(uuid4())) for _ in range(11)]
        for row in newer:
            self.approvals.withdraw(self.owner, self.dispatch, row['request'])
        listed = self.listing()['proposals']
        self.assertIn(oldest['nonce'], [item['nonce'] for item in listed])
        self.assertEqual(len([item for item in listed if item['state'] != 'waiting']), 10)

    def test_an_approved_write_is_decided_once(self):
        self.propose()
        decided = self.decide(True)
        self.assertEqual((decided['state'], decided['marked_read']), ('approved', False))
        self.assertEqual(self.approvals.row(self.request_id)['state'], 'approved')
        self.assertEqual((self.tool_calls(), self.log.calls(self.owner['tenant']), self.audit.records), ([], [], []))
        # A decided proposal cannot be decided again.
        with self.assertRaisesRegex(ProviderDenied, 'changed or decided'):
            self.decide(False)
        # Marking the tool Read from its card approves the card's request, and the card says so.
        self.propose(request=str(uuid4()))
        card = {'action': 'mcp.write.decide', 'owner': self.owner, 'approved': True, 'marked_read': True,
                'nonce': self.listing()['proposals'][0]['nonce'], 'revision': 1}
        with self.assertRaisesRegex(ProviderDenied, 'Invalid MCP write decision'):
            self.service.handle({**card, 'approved': False}, 200)
        self.assertEqual(self.service.handle(card, 200)['marked_read'], True)
        # Without the run's rule context the approval cannot be remembered.
        with self.assertRaisesRegex(ProviderDenied, 'current agent context'):
            self.propose(request=str(uuid4()))
            self.service.handle({'action': 'mcp.write.decide', 'owner': self.owner, 'remember': True, 'approved': True,
                                 'nonce': self.listing()['proposals'][0]['nonce'], 'revision': 1}, 200)
        # With it, a remembered approval covers the tool with any arguments for this agent.
        rule = {'tenant_epoch': str(uuid4()), 'policy': 'p' * 64, 'fingerprint': 'f' * 64, 'remember': True}
        remembered = lambda arguments, **changes: self.approvals.propose(
            {'owner': self.owner, 'run': self.dispatch, 'request': str(uuid4()), 'operation': 'docs.read_page',
             'label': 'docs', 'tool': 'read_page', 'arguments': arguments, 'grant': None, 'connector_revision': 1,
             'origin': self.fake.base}, {**self.invocation, 'rule': {**rule, **changes}})
        first = remembered({'id': 'p1'})
        card = next(item for item in self.listing()['proposals'] if item['nonce'] == first['nonce'])
        self.assertEqual((card['state'], card['can_remember']), ('waiting', True))
        self.service.handle({'action': 'mcp.write.decide', 'owner': self.owner, 'nonce': first['nonce'], 'revision': 1,
                             'approved': True, 'remember': True}, 200)
        saved, = self.listing()['rules']
        self.assertEqual(saved, {'id': first['nonce'], 'kind': 'mcp', 'connector': 'docs', 'tool': 'read_page',
                                 'origin': self.fake.base, 'bot_version': self.invocation['bot_version'],
                                 'conversation': self.invocation['conversation']})
        other = remembered({'id': 'p9', 'delete': True})
        self.assertEqual((other['state'], json.loads(other['decision'])['standing_rule']), ('approved', first['nonce']))
        # A changed tool schema or policy asks again; a company that asks for each approval offers no choice.
        self.assertEqual(remembered({'id': 'p2'}, fingerprint='g' * 64)['state'], 'waiting')
        self.assertEqual(remembered({'id': 'p3'}, policy='q' * 64)['state'], 'waiting')
        regulated = remembered({'id': 'p4'}, remember=False)
        self.assertEqual(regulated['state'], 'waiting')
        self.assertFalse(next(item for item in self.listing()['proposals'] if item['nonce'] == regulated['nonce'])['can_remember'])
        with self.assertRaisesRegex(ProviderDenied, 'approval of every write'):
            self.service.handle({'action': 'mcp.write.decide', 'owner': self.owner, 'nonce': regulated['nonce'],
                                 'revision': 1, 'approved': True, 'remember': True}, 200)
        # Another owner cannot remove the rule; the owner's removal is permanent and the next call asks again.
        forget = lambda owner: self.service.handle({'action': 'mcp.write.forget', 'owner': owner, 'rule': first['nonce']}, 200)
        with self.assertRaisesRegex(ProviderDenied, 'Remembered approval unavailable'):
            forget({**self.owner, 'subject': str(uuid4())})
        self.assertEqual(forget(self.owner), {'removed': True})
        self.assertEqual((self.listing()['rules'], remembered({'id': 'p5'})['state']), ([], 'waiting'))
        with self.assertRaisesRegex(ProviderDenied, 'Remembered approval unavailable'):
            forget(self.owner)

    def test_a_declined_write_never_runs_and_is_recorded(self):
        self.propose()
        self.assertEqual(self.decide(False)['state'], 'denied')
        self.assertEqual(self.tool_calls(), [])
        row, = self.log.calls(self.owner['tenant'])
        self.assertEqual((row['outcome'], row['failure']), ('denied', 'approval-denied'))
        # A ran call's row shape; the arguments are kept only as a digest, never as their text.
        self.assertEqual((row['provider'], row['operation'], row['arguments']), ('mcp', 'mcp docs read_page', {
            'method': 'POST', 'target': self.fake.base, 'status': None, 'body_sha256': None,
            'arguments_sha256': hashlib.sha256(b'{"id":"p1"}').hexdigest()}))
        self.assertNotIn('p1', json.dumps(row))
        # Note: the service passes the outcome fields of the write; the tree's part composes any record.
        record = audit_input({'owner': self.owner, 'operation': 'docs.read_page', 'request': self.request_id})
        self.assertEqual(self.audit.records, [(record, 'reserved'), (record, 'refused')])
        # A tree with extensions that lacks the record part: a stored denial still answers, and an approved write
        # is refused as an unavailable audit before any reservation, attempt or upstream request.
        from . import extensions
        from .connector_proxy_mcp import MCPRouteWrites
        from .edition import EditionRefused
        found = extensions.provided

        def provided(name, environment=None):
            # A part that a tree with extensions reads by its tree (an explicit edition) is missing.
            if environment is not None:
                raise EditionRefused('The part is not registered.')
            return found(name, environment)
        with patch('workspaces.edition.open_tree', return_value=False), patch.object(extensions, 'provided', provided):
            self.propose(request=str(uuid4()))
            self.assertEqual(self.decide(False)['state'], 'denied')
            approved = self.propose(request=str(uuid4()))
            self.decide(True, nonce=approved['nonce'])
            self.assertFalse(MCPRouteWrites(self.approvals, audit_sink=self.audit).begin(
                self.approvals.row(approved['request'])))
        refused = self.approvals.row(approved['request'])
        self.assertEqual((refused['state'], json.loads(refused['outcome'])['code']), ('refused', 'audit-unavailable'))
        self.assertEqual((self.audit.records, self.tool_calls()), ([(record, 'reserved'), (record, 'refused')], []))
        # Concurrent begin() calls transition approved -> attempted first so only one reserves audit;
        # when audit reservation fails after transition, the row moves to refused/audit-unavailable cleanly.
        race_row = self.propose(request=str(uuid4()))
        self.decide(True, nonce=race_row['nonce'])
        winner_writes = MCPRouteWrites(self.approvals, audit_sink=self.audit)
        self.assertTrue(winner_writes.begin(self.approvals.row(race_row['request'])))
        self.assertFalse(winner_writes.begin(self.approvals.row(race_row['request'])))
        race_record = audit_input({'owner': self.owner, 'operation': 'docs.read_page', 'request': race_row['request']})
        self.assertEqual(self.audit.records.count((race_record, 'reserved')), 1)
        failing_row = self.propose(request=str(uuid4()))
        self.decide(True, nonce=failing_row['nonce'])
        failing_sink = SimpleNamespace(reserve=lambda *_a, **_k: (_ for _ in ()).throw(ProviderDenied('audit full')))
        self.assertFalse(MCPRouteWrites(self.approvals, audit_sink=failing_sink).begin(
            self.approvals.row(failing_row['request'])))
        failed = self.approvals.row(failing_row['request'])
        self.assertEqual((failed['state'], json.loads(failed['outcome'])['code']), ('refused', 'audit-unavailable'))
        broken_row = self.propose(request=str(uuid4()))
        self.decide(True, nonce=broken_row['nonce'])
        broken_sink = SimpleNamespace(reserve=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('db lost')))
        with self.assertRaisesRegex(RuntimeError, 'db lost'):
            MCPRouteWrites(self.approvals, audit_sink=broken_sink).begin(self.approvals.row(broken_row['request']))
        broken = self.approvals.row(broken_row['request'])
        self.assertEqual((broken['state'], json.loads(broken['outcome'])['code']), ('refused', 'audit-unavailable'))

    def test_an_expired_write_or_one_of_an_ended_turn_never_runs_and_cannot_be_approved_late(self):
        tenant, before = self.owner['tenant'], self.approvals.alert_rows(self.owner['tenant'], None, [])
        self.assertNotIn(tenant, CHANGES.since(None)['tenants'])
        nonce = self.propose()['nonce']
        self.assertIn(tenant, CHANGES.since(None)['tenants'])
        # The alert notifier learns of each waiting request once, with no connector, tool or argument.
        first = self.approvals.row(self.request_id)['id']
        waiting = lambda row, **fields: {'id': row, 'subject': self.owner['subject'], 'outcome': 'waiting',
                                         'conversation': self.invocation['conversation'],
                                         'expires_at': self.clock.now + APPROVAL_SECONDS, **fields}
        self.assertEqual(before['rows'], [])
        self.assertEqual(self.approvals.alert_rows(tenant, before['latest'], []), {'latest': first, 'rows': [waiting(first)]})
        self.assertEqual(self.approvals.alert_rows(tenant, first, [first]), {'latest': first, 'rows': []})
        self.assertEqual(self.approvals.alert_rows(str(uuid4()), 0, [first]), {'latest': 0, 'rows': []})
        with self.assertRaisesRegex(ProviderDenied, 'Invalid MCP write invocation'):
            self.propose(request=str(uuid4()), unattended=False)
        unwatched = self.propose(request=str(uuid4()), unattended=True)['id']
        self.assertTrue(next(item for item in self.listing()['proposals'] if item['unattended']))
        self.assertEqual(self.approvals.alert_rows(tenant, first, [first]),
                         {'latest': unwatched, 'rows': [waiting(unwatched, unattended=True)]})
        # Once the node dispatch retires the turn's run, a late decision is refused.
        retired = set()

        class Dispatch:
            def check(_, run):
                if run in retired:
                    raise ProviderDenied('Node run missing or retired.')
                return {'owner': dict(self.owner), 'run': run}

            def close(_):
                pass
        with patch.object(node_bot_runtime, 'configured_dispatch_client', return_value=Dispatch()):
            self.approvals.run_current, _ = current_write_run({'socket': '/run/node-dispatch.sock'})
        running = self.propose(request=str(uuid4()), run=str(uuid4()))
        self.assertFalse(self.approvals.run_current({**self.owner, 'subject': str(uuid4())}, running['run']))
        retired.add(self.dispatch)
        for approved in (True, False):
            with self.subTest(approved=approved), self.assertRaisesRegex(ProviderDenied, 'changed or decided'):
                self.decide(approved, nonce=nonce)
        self.assertEqual((self.approvals.row(self.request_id)['state'], self.tool_calls(), self.audit.records),
                         ('waiting', [], []))
        self.assertEqual(self.decide(True, nonce=running['nonce'])['state'], 'approved')
        # A decided request ends its alert, and a request that was decided first raises none.
        self.assertEqual(self.approvals.alert_rows(tenant, unwatched, [first, running['id']]), {
            'latest': running['id'], 'rows': [{'id': running['id'], 'subject': self.owner['subject'], 'outcome': 'decided',
                                               'conversation': self.invocation['conversation']}]})
        self.approvals.run_current = None
        # The end of the turn that waits withdraws its request: the card and the alert end, and nobody can approve it.
        # Only the worker can ask, and only for the exact call of its own owner and dispatch.
        from .connector_proxy_mcp import write_request
        call = {'action': 'mcp.withdraw', 'owner': self.owner, 'dispatch': self.dispatch, 'label': 'docs',
                'tool': 'read_page', 'arguments': {'id': 'p1'}}
        stopped = self.propose(request=write_request(self.dispatch, 'docs', 'read_page', {'id': 'p1'}), unattended=True)
        for other in ({'owner': {**self.owner, 'subject': str(uuid4())}}, {'dispatch': str(uuid4())}, {'tool': 'search'},
                      {'arguments': {'id': 'p2'}}):
            self.assertEqual(self.service.handle({**call, **other}, 100), {'withdrawn': False})
        for bad, uid in ((call, 200), ({**call, 'request': stopped['request']}, 100), ({**call, 'arguments': None}, 100)):
            with self.assertRaises(ProviderDenied):
                self.service.handle(bad, uid)
        self.assertEqual(self.approvals.row(stopped['request'])['state'], 'waiting')
        self.assertEqual([self.service.handle(call, 100) for _ in range(2)], [{'withdrawn': True}, {'withdrawn': False}])
        self.assertEqual([(row['id'], row['outcome']) for row in self.approvals.alert_rows(
            tenant, stopped['id'], [stopped['id']])['rows']], [(stopped['id'], 'decided')])
        with self.assertRaisesRegex(ProviderDenied, 'changed or decided'):
            self.decide(True, nonce=stopped['nonce'])
        self.assertEqual((self.propose(request=stopped['request'])['state'],
                          self.approvals.transition(stopped['request'], 'approved', 'attempted')), ('refused', False))
        # A decided request stays decided.
        self.assertFalse(self.approvals.withdraw(self.owner, running['run'], running['request']))
        self.assertEqual(self.approvals.row(running['request'])['state'], 'approved')
        self.clock.now += APPROVAL_SECONDS
        # So does one that expired: its member is still told.
        self.assertFalse(self.approvals.withdraw(self.owner, self.dispatch, self.approvals.row_by_nonce(
            next(card['nonce'] for card in self.listing()['proposals'] if card['state'] == 'expired'))['request']))
        ended = lambda after, rows: [(row['id'], row['outcome'], row.get('unattended'))
                                     for row in self.approvals.alert_rows(tenant, after, rows)['rows']]
        self.assertEqual(ended(running['id'], [first, unwatched]), [(first, 'expired', None), (unwatched, 'expired', True)])
        # A reader that was down learns of an unattended request that expired, and of no other ended one.
        self.assertEqual(ended(0, []), [(unwatched, 'expired', True)])
        self.assertEqual(next(card['state'] for card in self.listing()['proposals'] if card['nonce'] == nonce), 'expired')
        with self.assertRaisesRegex(ProviderDenied, 'changed or decided'):
            self.decide(True, nonce=nonce)
        self.assertEqual(self.tool_calls(), [])

    def test_another_owners_nonce_appears_not_to_exist(self):
        self.propose()
        nonce = self.listing()['proposals'][0]['nonce']
        stranger = {k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')}
        colleague = {**self.owner, 'subject': str(uuid4())}
        for owner in (stranger, colleague):
            with self.subTest(owner=owner):
                self.assertEqual(self.listing(owner), {'proposals': [], 'rules': []})
                with self.assertRaisesRegex(ProviderDenied, 'approval unavailable'):
                    self.decide(True, owner=owner, nonce=nonce)
        with self.assertRaisesRegex(ProviderDenied, 'approval unavailable'):
            self.decide(True, nonce=str(uuid4()))
        # Only the web adapter's identity lists and decides.
        with self.assertRaisesRegex(ProviderDenied, 'caller denied'):
            self.service.handle({'action': 'mcp.write.decide', 'owner': self.owner, 'nonce': nonce,
                                 'revision': 1, 'approved': True}, 100)
        self.assertEqual(self.listing()['proposals'][0]['state'], 'waiting')
        self.assertEqual(self.tool_calls(), [])

    def test_without_a_proposal_store_no_card_is_listed(self):
        service = self.build(approvals=None)
        with self.assertRaisesRegex(ProviderDenied, 'not configured'):
            service.handle({'action': 'mcp.write.list', 'owner': self.owner}, 200)
