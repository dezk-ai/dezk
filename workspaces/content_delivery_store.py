"""Closed delivery queries over checked current or explicit fixture records."""

from .content_operation_records import ContentRow, ContentRows
from .firecracker import ProviderDenied

REFUSAL = 'Content delivery records unavailable or conflicting.'


class DeliveryQueries:
    marker = '%s'
    prefix = ''
    capacity_column = 'capacity'

    def _query(self, text, values=(), *, write=False):
        if not self._active:
            if write:
                raise ProviderDenied(REFUSAL)
            with self.transaction(readonly=True):
                return self._query(text, values)
        cursor = self._execute(text.replace('?', self.marker), values)
        try:
            names = [getattr(column, 'name', column[0]) for column in cursor.description] if cursor.description else []
            rows = [ContentRow(names, row) for row in cursor.fetchall()] if names else []
            return ContentRows(rows, cursor.rowcount)
        finally:
            cursor.close()

    def _table(self, name):
        return self.prefix + name


class DeliveryPolicyQueries(DeliveryQueries):
    capacity_column = 'delivery_capacity'

    def delivery_initialize(self):
        # Model migrations already own the current schema; no runtime DDL.
        self.policy_capacity()

    def policy_capacity(self):
        row = self._query('SELECT delivery_capacity FROM '+self._table('configuration')).fetchone()
        if row is None:
            raise ProviderDenied(REFUSAL)
        return row[0]

    # ADR 0275: the reservation of the deliveries of each turn generation (Q45 guard rows).
    def turn_row(self, request):
        return self._query('SELECT tenant,event,budget,expires_at,closed FROM '+self._table('delivery_turns')+
                           ' WHERE request=?', (request,)).fetchone()

    def turn_insert(self, request, tenant, event, budget, expires_at, recorded_at):
        self._query('INSERT INTO '+self._table('delivery_turns')+'(request,tenant,event,budget,expires_at,recorded_at) '
                    'VALUES(?,?,?,?,?,?) ON CONFLICT (request) DO NOTHING',
                    (request,tenant,event,budget,expires_at,recorded_at), write=True)

    def turn_extend(self, request, expires_at):
        # A long turn's later grants move its deadline, so maintenance does not close it while it writes.
        self._query('UPDATE '+self._table('delivery_turns')+' SET expires_at=? WHERE request=? AND closed IS NULL '
                    'AND expires_at<?', (expires_at,request,expires_at), write=True)

    def turn_close(self, request, closed):
        self._query('UPDATE '+self._table('delivery_turns')+' SET closed=? WHERE request=? AND closed IS NULL',
                    (closed,request), write=True)

    def turn_purge(self, cutoff):
        # A closed turn's entries go with it.
        self._query('DELETE FROM '+self._table('delivery_turn_entries')+' WHERE turn IN (SELECT request FROM '+
                    self._table('delivery_turns')+' WHERE closed<?)', (cutoff,), write=True)
        return self._query('DELETE FROM '+self._table('delivery_turns')+' WHERE closed<?', (cutoff,), write=True).rowcount

    def turns_expired(self, now, limit):
        return self._query('SELECT request,tenant,event FROM '+self._table('delivery_turns')+
                           ' WHERE closed IS NULL AND expires_at<? ORDER BY expires_at LIMIT ?', (now,limit)).fetchall()
