"""Closed quota operations; the PostgreSQL records hold them (ADR 0198)."""


class QuotaQueries:
    table = 'usage'
    marker = '?'

    def reserve(self, day, tenant, provider, subject, cost, usable):
        mark = self.marker
        values = (day, tenant, provider, subject, cost, cost, usable, usable-cost)
        # The row conflict lock serializes reservations only for this owner/day.
        query = ('INSERT INTO ' + self.table + '(day,tenant,provider,subject,units) '
            'SELECT ' + ','.join([mark]*5) + ' WHERE ' + mark + '<=' + mark +
            ' ON CONFLICT(day,tenant,provider,subject) DO UPDATE SET units=' + self.table + '.units+excluded.units '
            'WHERE ' + self.table + '.units<=' + mark + ' RETURNING units')
        with self.transaction():
            row = self._execute(query, values).fetchone()
        return None if row is None else int(row[0])

    def used(self, day, tenant, provider, subject):
        query = 'SELECT units FROM ' + self.table + ' WHERE ' + ' AND '.join(
            key + '=' + self.marker for key in ('day','tenant','provider','subject'))
        with self.transaction(readonly=True):
            row = self._execute(query, (day,tenant,provider,subject)).fetchone()
        return 0 if row is None else int(row[0])
