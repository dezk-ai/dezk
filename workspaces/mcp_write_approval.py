"""The inline approval of one MCP tool write, under ADR 0127's amendment for an internal issue.

An administrator marks an MCP tool as a write on the Connectors page. Each
call of such a tool is recorded here as one proposal with its exact
arguments, waits for the member's own decision on a card in the chat turn,
and runs at most once after an approval. A declined or expired proposal
never runs.

Owner, 2026-11-13: the member can remember an approval for one
tool of one connector and agent. The rule binds the agent version, the
company epoch, the member's effective policy, the grant, the connector
origin and the tool's fingerprint, but not the arguments. A matching rule
approves a new proposal as it is inserted. A company with remembered
approvals off offers no choice, and no rule matches there.

This store is an application guard inside the route proxy, which is the
broker boundary for the call (ADR 0230 slice 5b; the host MCP tools retired
in slice 5e-4). A proposal identifier or nonce grants nothing: a decision is
accepted only from the owner the web adapter authenticated through the MCP
connector service, and the proxy re-checks the current registry answer and
dispatch authority before it sends an approved call. The platform does not
verify what the remote server does with an approved call.
"""
from copy import deepcopy
import json
import math
import time
from uuid import UUID, uuid4

from .errors import ProviderDenied
from .mcp_approval_records import MCPProposal

# How long a proposal waits for the member (ADR 0086),
# inside the 300 seconds the guest waits for a frame.
APPROVAL_SECONDS = 240
# The states a proposal passes through. `waiting` becomes `approved`,
# `denied` or `expired`; `approved` becomes `attempted` exactly once, then
# `completed`; `refused` ends a proposal whose authority lapsed before it ran,
# also one that its turn withdrew while it waited.
STATES = ('waiting', 'approved', 'denied', 'expired', 'refused', 'attempted', 'completed')
VALUE_FIELDS = {'owner', 'run', 'request', 'operation', 'label', 'tool', 'arguments', 'grant',
                'connector_revision', 'origin'}
INVOCATION_FIELDS = {'conversation', 'message', 'bot_version'}
# What a remembered rule binds beside the proposal, from the trusted run context.
RULE_FIELDS = {'tenant_epoch', 'policy', 'fingerprint', 'remember'}
# The scope fields an earlier rule may differ in and still be replaced by a new one.
RULE_REVISION_FIELDS = frozenset({'tenant_epoch', 'policy', 'fingerprint'})
LIST_LIMIT = 10
ALERT_PAGE = 200


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)


def _uuid(value, what):
    try:
        if type(value) is not str or str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ProviderDenied(f'Invalid MCP write {what}.') from None
    return value


def _is_uuid(value):
    """An internal change follow-up: the company epoch is a UUID string, as `managed_policy_contract._uuid` checks it."""
    try:
        return type(value) is str and str(UUID(value)) == value
    except ValueError:
        return False


def owner_checked(value):
    if type(value) is not dict or set(value) != {'tenant', 'subject', 'workspace'}:
        raise ProviderDenied('Invalid MCP write owner.')
    return {key: _uuid(value[key], 'owner') for key in ('tenant', 'subject', 'workspace')}


def invocation_checked(value):
    """The conversation, message and bot version that place a card in its
    turn. The worker supplies them from its own dispatch grant; they place a
    card and authorize nothing."""
    if value is None:
        return None
    if (type(value) is not dict or set(value) - {'rule', 'names', 'unattended'} != INVOCATION_FIELDS
            or value.get('unattended', True) is not True):
        raise ProviderDenied('Invalid MCP write invocation.')
    checked = {key: _uuid(value[key], key) for key in sorted(INVOCATION_FIELDS)}
    if 'unattended' in value:
        checked['unattended'] = True
    if 'names' in value:
        checked['names'] = names_checked(value['names'])
    if 'rule' in value:
        rule = value['rule']
        if (type(rule) is not dict or set(rule) != RULE_FIELDS or not _is_uuid(rule['tenant_epoch'])
                or type(rule['policy']) is not str or not 0 < len(rule['policy']) <= 128
                or not (rule['fingerprint'] is None or type(rule['fingerprint']) is str and 0 < len(rule['fingerprint']) <= 128)
                or type(rule['remember']) is not bool):
            raise ProviderDenied('Invalid MCP write invocation.')
        checked['rule'] = dict(rule)
    return checked


def names_checked(value):
    """The name lookups of a card, by argument: a name, or the state ``missing``. The route proxy
    looks them up before it inserts the proposal; the guest and the model never supply them."""
    from .mcp_names import NAME_LIMIT, RULES_PER_TOOL, WORD
    if type(value) is not dict or not 0 < len(value) <= RULES_PER_TOOL:
        raise ProviderDenied('Invalid MCP write names.')
    for argument, item in value.items():
        if (type(argument) is not str or not WORD.fullmatch(argument) or type(item) is not dict
                or type(item.get('tool')) is not str or not WORD.fullmatch(item['tool'])
                or not (set(item) == {'tool', 'state'} and item['state'] == 'missing'
                        or set(item) == {'tool', 'name'} and type(item['name']) is str
                        and 0 < len(item['name']) <= NAME_LIMIT)):
            raise ProviderDenied('Invalid MCP write names.')
    return deepcopy(value)


def rule_scope(value, invocation):
    """What a remembered approval of this proposal binds, or None when it cannot
    be remembered. It binds no argument (owner decision, 2026-11-13)."""
    rule = (invocation or {}).get('rule')
    if not rule or rule['remember'] is not True or rule['fingerprint'] is None:
        return None
    return {'kind': 'mcp', 'bot_version': invocation['bot_version'], 'tenant_epoch': rule['tenant_epoch'],
            'policy': rule['policy'], 'grant': value['grant'], 'connector': value['label'], 'origin': value['origin'],
            'tool': value['tool'], 'fingerprint': rule['fingerprint']}


def audit_input(value):
    """The audit sink input of the MCP write proposal ``value``: its outcome fields, which are the owner's company
    and member, the operation and the request. The tree decides, not the environment. The sink of an open
    tree (NullAudit) takes the fields and records nothing. A tree with extensions composes its record from them with
    its named part, and refuses when the part is missing."""
    fields = {'tenant': value['owner']['tenant'], 'subject': value['owner']['subject'],
              'operation': value['operation'], 'request': value['request'].replace('-', '')}
    from .edition import COMMERCIAL, EditionRefused, open_tree
    from .extensions import provided
    if open_tree():
        return fields
    records = provided('tool_write_records', {'DEZK_EDITION': COMMERCIAL})
    # A part without a callable composer refuses too, as the web tool record part does.
    if not callable(getattr(records, 'mcp_write_record', None)):
        raise EditionRefused('The tool write record part is malformed.')
    return records.mcp_write_record(fields)


def _ended(decision, now):
    """A decision whose remembered rule has ended; it never becomes active again."""
    value = json.loads(decision)
    return _json({**value, 'remember': {**value['remember'], 'active': False, 'removed_at': now}})


class MCPWriteApprovals:
    """Durable MCP proposals behind the closed provider record contract."""

    # `run_current(owner, run)` says whether the proposal's run is still current.
    # The connector table sets it from the node dispatch (`connector_host.current_write_run`).
    run_current = None

    def __init__(self, *_args, **_options):
        # The store opens only from its PostgreSQL records (ADR 0198); it never falls back to SQLite.
        raise ProviderDenied('MCP write approval records required.')

    @classmethod
    def from_records(cls, records, *, wall=time.time, owned_factory=None):
        if not callable(wall):
            raise ProviderDenied('MCP write approval clock unavailable.')
        value = cls.__new__(cls)
        value.records, value.wall = records, wall
        value._owned_factory = owned_factory
        return value

    def close(self):
        try:self.records.close()
        finally:
            factory,self._owned_factory = self._owned_factory,None
            if factory is not None:factory.close()

    @staticmethod
    def value_checked(value):
        if type(value) is not dict or set(value) != VALUE_FIELDS:
            raise ProviderDenied('Invalid MCP write proposal.')
        owner_checked(value['owner'])
        _uuid(value['run'], 'run')
        _uuid(value['request'], 'request')
        if (type(value['operation']) is not str or value['operation'] != f"{value['label']}.{value['tool']}"
                or type(value['arguments']) is not dict
                or type(value['connector_revision']) is not int or value['connector_revision'] < 1
                or type(value['origin']) is not str):
            raise ProviderDenied('Invalid MCP write proposal.')
        return deepcopy(value)

    def find(self, owner, run, request):
        with self.records.transaction(readonly=True):
            return self.records.find(_json(owner),run,request)

    def propose(self, value, invocation):
        """The proposal of this exact call, created waiting when it is new.
        A request identifier reused with another owner, run or call is refused."""
        value = self.value_checked(value)
        invocation = invocation_checked(invocation)
        now = self.wall()
        if type(now) not in (int, float) or not math.isfinite(now):
            raise ProviderDenied('MCP write approval clock unavailable.')
        with self.records.transaction():
            row = self.records.row(value['request'])
            if row is None:
                scope = rule_scope(value, invocation)
                if scope is not None:
                    self.records.lock_rules()
                self.records.insert(MCPProposal(value['request'],str(uuid4()),
                    _json(value['owner']),value['run'],_json(value),None if invocation is None else _json(invocation),
                    now,now+APPROVAL_SECONDS,str(uuid4())))
                self.records.wake(value['owner'])
                # A remembered approval approves the new proposal as it is inserted.
                rule = self.records.matching_rule(_json(value['owner']), _json(scope)) if scope is not None else None
                if rule is not None:
                    decision = {'subject': value['owner']['subject'], 'at': now, 'disclosure_consent': True,
                                'standing_rule': rule['id']}
                    if not self.records.approve_new(value['request'], _json(decision)):
                        raise ProviderDenied('MCP write request conflicts.')
                row = self.records.row(value['request'])
            stored = json.loads(row['value'])
            if any(stored[key] != value[key] for key in ('owner', 'run', 'request', 'operation', 'arguments', 'grant')):
                raise ProviderDenied('MCP write request conflicts.')
            return row

    def transition(self, request, expected, state, *, outcome=None):
        """Move one proposal from `expected` to `state`; False when another
        caller moved it first. A terminal outcome is stored with it."""
        if state not in STATES:
            raise ProviderDenied('Invalid MCP write state.')
        with self.records.transaction():
            changed = self.records.transition(request,expected,state,None if outcome is None else _json(outcome))
            if changed:
                self.records.wake(json.loads(self.records.row(request)['owner']))
            return changed

    def withdraw(self, owner, run, request):
        """End the wait of a proposal whose turn ended: no card asks for it, nobody can approve it and no alert says
        that it expired. False when it does not wait: the member decided first, it expired, or it is not of this
        owner and run."""
        owner = owner_checked(owner)
        with self.records.transaction():
            changed = self.records.withdraw(_json(owner), _uuid(run, 'run'), _uuid(request, 'request'), self.wall())
            if changed:
                self.records.wake(owner)
            return changed

    def row(self, request):
        with self.records.transaction(readonly=True):
            return self.records.row(request)

    def row_by_nonce(self, nonce):
        with self.records.transaction(readonly=True):
            return self.records.nonce_row(nonce)

    @staticmethod
    def display(row, now):
        """What a card shows: the connector, the tool, the exact arguments and
        the state, never a credential or a result."""
        value = json.loads(row['value'])
        invocation = json.loads(row['invocation']) if row['invocation'] else {}
        state = row['state']
        if state == 'waiting' and now >= row['expires_at']:
            state = 'expired'
        outcome = json.loads(row['outcome']) if row['outcome'] else None
        decision = json.loads(row['decision']) if row['decision'] else {}
        return {'kind': 'mcp', 'nonce': row['nonce'], 'revision': row['revision'], 'state': state,
                'run': row['run'], 'conversation': invocation.get('conversation'),
                'message': invocation.get('message'), 'bot_version': invocation.get('bot_version'),
                # The member may remember it unless the company asks for every approval.
                'can_remember': rule_scope(value, invocation) is not None, 'expires_at': row['expires_at'],
                'payload': {'operation': value['operation'], 'connector': value['label'], 'tool': value['tool'],
                            'arguments': value['arguments']},
                'destination': {'connector': value['label'], 'origin': value['origin'],
                                'revision': value['connector_revision']},
                'effect_outcome': None if outcome is None else {'outcome': outcome['outcome']},
                # A page aid from the remote server, beside the exact arguments; never sent.
                'names': invocation.get('names', {}),
                'marked_read': decision.get('marked_read') is True,
                'unattended': invocation.get('unattended') is True}

    def listing(self, owner):
        owner = owner_checked(owner)
        now = self.wall()
        with self.records.transaction(readonly=True):
            rows = self.records.listing(_json(owner),LIST_LIMIT,now)
            rules = self.records.rule_rows(_json(owner))
        return {'proposals': [self.display(row, now) for row in rows], 'rules': [self.rule_display(row) for row in rules]}

    def alert_rows(self, tenant, after, open_rows):
        """The write approval alerts of one company for the notifier: its requests past a cursor that wait for their
        member, and those of ``open_rows`` that no longer wait. A row names the member, the conversation and, while it
        waits, the end of the wait, never
        the connector, the tool or an argument. A request past the cursor that ended is left out, except an
        unattended one that expired: its member is still told. None starts at the newest row."""
        now = self.wall()
        with self.records.transaction(readonly=True):
            if after is None:
                return {'latest': self.records.latest_id(tenant), 'rows': []}
            ended = self.records.alert_ended(tenant, open_rows, now) if open_rows else []
            scanned = self.records.alert_scan(tenant, after, ALERT_PAGE)

        def shown(row):
            invocation = json.loads(row['invocation']) if row['invocation'] else {}
            outcome = ('waiting' if row['state'] == 'waiting' and now < row['expires_at'] else
                       'expired' if row['state'] in ('waiting', 'expired') and row['decision'] is None else 'decided')
            return {'id': row['id'], 'subject': json.loads(row['owner'])['subject'], 'outcome': outcome,
                    'conversation': invocation.get('conversation'),
                    **({'expires_at': row['expires_at']} if outcome == 'waiting' else {}),
                    **({'unattended': True} if invocation.get('unattended') is True else {})}
        fresh = [row for row in map(shown, scanned) if row['id'] not in open_rows and (
            row['outcome'] == 'waiting' or row['outcome'] == 'expired' and 'unattended' in row)]
        return {'latest': scanned[-1]['id'] if scanned else after, 'rows': [*map(shown, ended), *fresh]}

    @staticmethod
    def rule_display(row):
        """A remembered approval as the saved list shows it: the tool, its connector and agent."""
        scope = json.loads(row['decision'])['remember']['rule']
        invocation = json.loads(row['invocation']) if row['invocation'] else {}
        return {'id': row['id'], 'kind': 'mcp', 'connector': scope['connector'], 'tool': scope['tool'],
                'origin': scope['origin'], 'bot_version': scope['bot_version'],
                'conversation': invocation.get('conversation')}

    def decide(self, owner, nonce, revision, approved, remember=False, marked_read=False):
        """The owner's explicit decision on a waiting, unexpired proposal. A
        nonce of another owner, tenant or state appears not to exist. Issue
        `remember` keeps the approval for later calls of the same tool.
        `marked_read` records an approval given by marking the tool Read
        from this card, so the card says why it runs without a further decision.
        A decision on a proposal whose run ended is refused."""
        owner = owner_checked(owner)
        nonce = _uuid(nonce, 'approval')
        if (type(revision) is not int or type(approved) is not bool or type(remember) is not bool
                or type(marked_read) is not bool or marked_read and (not approved or remember)):
            raise ProviderDenied('Invalid MCP write decision.')
        now = self.wall()
        if self.run_current is not None:
            # A turn that ended cannot send its proposal, so a late decision is refused.
            # The read is outside the decision's transaction, so it holds no lock during the dispatch read.
            with self.records.transaction(readonly=True):
                row = self.records.nonce_row(nonce,_json(owner))
            if row is not None and self.run_current(owner, row['run']) is not True:
                raise ProviderDenied('MCP write approval changed or decided.')
        with self.records.transaction():
            if remember:
                self.records.lock_rules()
            row = self.records.nonce_row(nonce,_json(owner))
            if row is None:
                raise ProviderDenied('MCP write approval unavailable.')
            if row['state'] != 'waiting' or row['revision'] != revision or now >= row['expires_at']:
                raise ProviderDenied('MCP write approval changed or decided.')
            scope = None
            if remember:
                invocation = json.loads(row['invocation']) if row['invocation'] else None
                if (invocation or {}).get('rule', {}).get('remember') is False:
                    raise ProviderDenied('Your company asks for an approval of every write, so this approval '
                                         'cannot be remembered.')
                scope = rule_scope(json.loads(row['value']), invocation)
                if not approved or scope is None:
                    raise ProviderDenied('Remembered approval requires an approval and current agent context.')
            if scope is not None:
                # A new rule for the same agent, connector and tool replaces an earlier one.
                identity = {key: item for key, item in scope.items() if key not in RULE_REVISION_FIELDS}
                for active in self.records.rule_rows(_json(owner)):
                    previous = json.loads(active['decision'])['remember']['rule']
                    if {key: item for key, item in previous.items() if key not in RULE_REVISION_FIELDS} == identity:
                        self.records.end_rule(active['id'], _json(owner), active['decision'], _ended(active['decision'], now))
            decision = {'subject': owner['subject'], 'at': now, 'disclosure_consent': approved,
                        **({'remember': {'active': True, 'rule': scope}} if scope is not None else {}),
                        **({'marked_read': True} if marked_read else {})}
            if not self.records.decide(nonce,_json(owner),revision,'approved' if approved else 'denied',_json(decision)):
                raise ProviderDenied('MCP write approval changed or decided.')
            self.records.wake(owner)
            row = self.records.nonce_row(nonce)
        return self.display(row, now)

    def forget(self, owner, rule):
        """End one of the owner's remembered approvals; the next call asks again.
        Another owner's rule appears not to exist."""
        owner = owner_checked(owner)
        rule = _uuid(rule, 'approval rule')
        now = self.wall()
        with self.records.transaction():
            self.records.lock_rules()
            active = next((row for row in self.records.rule_rows(_json(owner)) if row['id'] == rule), None)
            if active is None or not self.records.end_rule(rule, _json(owner), active['decision'],
                                                           _ended(active['decision'], now)):
                raise ProviderDenied('Remembered approval unavailable.')
            self.records.wake(owner)
        return {'removed': True}
