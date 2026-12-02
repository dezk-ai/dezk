"""Fixed company/day cap operations for current generated record adapters."""


class WebSearchCapQueries:
    table = 'web_search_usage'
    marker = '?'

    def reserve(self, day, tenant, cap):
        mark = self.marker
        query = ('INSERT INTO ' + self.table + '(day,tenant,units) '
            'SELECT ' + mark + ',' + mark + ',1 WHERE 1<=' + mark +
            ' ON CONFLICT(day,tenant) DO UPDATE SET units=' + self.table + '.units+1 '
            'WHERE ' + self.table + '.units<' + mark + ' RETURNING units')
        with self.transaction():
            row = self._execute(query, (day, tenant, cap, cap)).fetchone()
        return row is not None

    def release(self, day, tenant):
        with self.transaction():
            self._execute('UPDATE ' + self.table + ' SET units=units-1 WHERE day=' + self.marker +
                ' AND tenant=' + self.marker + ' AND units>0', (day, tenant))

    def maintain(self, day):
        with self.transaction():
            self._execute('DELETE FROM ' + self.table + ' WHERE day<' + self.marker, (day,))

    def used(self, day, tenant):
        with self.transaction(readonly=True):
            row = self._execute('SELECT units FROM ' + self.table + ' WHERE day=' + self.marker +
                ' AND tenant=' + self.marker, (day, tenant)).fetchone()
        return 0 if row is None else int(row[0])


class PostgreSQLWebSearchCapRecords(WebSearchCapQueries):
    table = 'connector_calls.web_search_usage'
    marker = '%s'

    def __init__(self, checked_records, *, selection_guard=None):
        if type(self) is PostgreSQLWebSearchCapRecords:
            from .connector_call_postgresql import require_connector_member
            self.table=require_connector_member(checked_records,"connector-web-search")+".web_search_usage"
        self._records = checked_records
        self._selection_guard = selection_guard

    def transaction(self, *, readonly=False):
        if self._selection_guard is not None:
            self._selection_guard()
        return self._records.transaction(readonly=readonly)

    def _execute(self, query, values=()):
        return self._records._execute(query, values)

    def close(self):
        self._records.close()
