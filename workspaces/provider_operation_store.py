"""Shared closed operation queries of the provider operation records."""


class ProviderOperationQueries:
    def wake(self, owner):
        """Tell the owner's open pages that their approvals changed."""

    @staticmethod
    def _rows(cursor):
        names = [column[0] for column in cursor.description]
        return [dict(zip(names,row,strict=True)) for row in cursor.fetchall()]

    def _one(self, query, values=()):
        rows = self._rows(self._execute(query,values))
        return rows[0] if rows else None

    def decide(self, nonce, owner, revision, state, decision):
        return self._execute('UPDATE '+self.table+' SET state='+self.marker+',decision='+self.marker+
            ' WHERE nonce='+self.marker+' AND owner='+self.marker+' AND revision='+self.marker+
            " AND state='waiting'"+self.condition,(state,decision,nonce,owner,revision)).rowcount==1
