"""Closed MCP proposal queries; the PostgreSQL records hold them (ADR 0198).

A remembered approval is the approving proposal row itself. Its decision
holds `"remember": {"active": true, "rule": <scope>}`; a removal rewrites the decision to
`"active": false` and never back. These conditional updates are application guards; no
database trigger enforces them.
"""
from dataclasses import astuple, fields
from .mcp_approval_records import MCPProposal
from .connector_call_store import next_provider_id
from .provider_operation_store import ProviderOperationQueries

FIELDS = tuple(field.name for field in fields(MCPProposal))


class MCPQueries(ProviderOperationQueries):
    table = 'provider_operations'
    configuration = 'configuration'
    marker = '?'
    order = 'id'
    columns = ('id,request,nonce,revision,owner,run,value,context AS invocation,'
               'recorded_at,expires_at,state,decision,audit_event,outcome')
    condition = " AND kind='mcp'"

    def row(self, request):
        return self._one('SELECT '+self.columns+' FROM '+self.table+' WHERE request='+self.marker+self.condition,(request,))

    def find(self, owner, run, request):
        return self._one('SELECT '+self.columns+' FROM '+self.table+' WHERE owner='+self.marker+
            ' AND run='+self.marker+' AND request='+self.marker+self.condition,(owner,run,request))

    def nonce_row(self, nonce, owner=None):
        query = 'SELECT '+self.columns+' FROM '+self.table+' WHERE nonce='+self.marker+self.condition
        values = (nonce,)
        if owner is not None:
            query += ' AND owner='+self.marker
            values += (owner,)
        return self._one(query,values)

    def listing(self, owner, limit, now=None):
        if now is None:
            return self._rows(self._execute('SELECT '+self.columns+' FROM '+self.table+' WHERE owner='+self.marker+
                self.condition+' ORDER BY '+self.order+' DESC LIMIT '+self.marker,(owner,limit)))
        waiting = self._rows(self._execute('SELECT '+self.columns+' FROM '+self.table+' WHERE owner='+self.marker+
            self.condition+" AND state='waiting' AND expires_at>"+self.marker+' ORDER BY '+self.order+' DESC',(owner,now)))
        recent = self._rows(self._execute('SELECT '+self.columns+' FROM '+self.table+' WHERE owner='+self.marker+
            self.condition+" AND (state<>'waiting' OR expires_at<="+self.marker+') ORDER BY '+self.order+' DESC LIMIT '+self.marker,
            (owner,now,limit)))
        return sorted([*waiting, *recent], key=lambda row: row['id'], reverse=True)

    # The company of a row, as the index ``provider_operation_activity`` spells it.
    tenant = "((owner)::jsonb->>'tenant')"
    # What the alert of a row needs: never its value, which holds the tool and its arguments.
    alert_columns = 'id,owner,context AS invocation,state,decision,expires_at'

    def latest_id(self, tenant):
        return int(self._execute('SELECT COALESCE(MAX(id),0) FROM '+self.table+' WHERE '+self.tenant+'='+self.marker+
            self.condition,(tenant,)).fetchone()[0])

    def alert_scan(self, tenant, after, limit):
        """The rows of a company past a cursor, oldest first."""
        return self._rows(self._execute('SELECT '+self.alert_columns+' FROM '+self.table+' WHERE '+self.tenant+'='+self.marker+
            ' AND id>'+self.marker+self.condition+' ORDER BY id LIMIT '+self.marker,(tenant,after,limit)))

    def alert_ended(self, tenant, rows, now):
        """Those of ``rows`` that no longer wait for the member."""
        return self._rows(self._execute('SELECT '+self.alert_columns+' FROM '+self.table+' WHERE '+self.tenant+'='+self.marker+
            ' AND id=ANY('+self.marker+")"+self.condition+" AND (state<>'waiting' OR expires_at<="+self.marker+
            ') ORDER BY id',(tenant,rows,now)))

    @staticmethod
    def _values(proposal):
        return (*('context' if name=='invocation' else name for name in FIELDS),'kind'),(*astuple(proposal),'mcp')

    def insert(self, proposal):
        names, values = self._values(proposal)
        if self.configuration is not None:
            names, values = ('id',*names),(next_provider_id(self),*values)
        self._execute('INSERT INTO '+self.table+'('+','.join(names)+',revision,state) VALUES ('+
            ','.join([self.marker]*len(names))+",1,'waiting') ON CONFLICT(request) DO NOTHING",values)

    def transition(self, request, expected, state, outcome):
        return self._execute('UPDATE '+self.table+' SET state='+self.marker+',outcome=COALESCE('+self.marker+
            ',outcome) WHERE request='+self.marker+' AND state='+self.marker+self.condition,(state,outcome,request,expected)).rowcount==1

    def withdraw(self, owner, run, request, now):
        return self._execute('UPDATE '+self.table+" SET state='refused' WHERE request="+self.marker+' AND owner='+self.marker+
            ' AND run='+self.marker+" AND state='waiting' AND expires_at>"+self.marker+self.condition,
            (request,owner,run,now)).rowcount==1

    def approve_new(self, request, decision):
        return self._execute('UPDATE '+self.table+" SET state='approved',decision="+self.marker+' WHERE request='+
            self.marker+" AND state='waiting'"+self.condition,(decision,request)).rowcount==1

    # The remembered rule of a decision, as PostgreSQL JSON.
    rule_active = "(decision::jsonb->'remember'->>'active')='true'"

    def matching_rule(self, owner, scope):
        return self._one('SELECT nonce AS id FROM '+self.table+' WHERE owner='+self.marker+' AND '+self.rule_active+
            " AND decision::jsonb->'remember'->'rule'="+self.marker+'::jsonb'+self.condition+
            ' ORDER BY '+self.order+' DESC LIMIT 1',(owner,scope))

    def rule_rows(self, owner):
        """The owner's active remembered rows, newest first."""
        return self._rows(self._execute('SELECT nonce AS id,decision,context AS invocation FROM '+self.table+
            ' WHERE owner='+self.marker+' AND decision IS NOT NULL AND '+self.rule_active+self.condition+
            ' ORDER BY '+self.order+' DESC',(owner,)))

    def end_rule(self, nonce, owner, expected, decision):
        """Replace exactly the `expected` decision of one row; False when another caller changed it."""
        return self._execute('UPDATE '+self.table+' SET decision='+self.marker+' WHERE nonce='+self.marker+
            ' AND owner='+self.marker+' AND decision='+self.marker+self.condition,(decision,nonce,owner,expected)).rowcount==1
