"""Closed queries for one connector call-log family; the PostgreSQL records hold them (ADR 0198)."""
from dataclasses import astuple, fields

from .connector_call_records import CallObservation
from .errors import ProviderDenied

CALL_FIELDS = tuple(field.name for field in fields(CallObservation))


def next_provider_id(records):
    row = records._execute('UPDATE ' + records.configuration + ' SET next_id=next_id+1 '
                        'WHERE singleton=true RETURNING next_id').fetchone()
    if row is None:
        raise ProviderDenied('Connector call log binding is missing.')
    return int(row[0])


class CallQueries:
    """Fixed call-log operations; no public operation accepts SQL."""
    table = 'calls'
    marker = '?'

    def append(self, observation):
        value = next_provider_id(self)
        marks = ','.join([self.marker] * (len(CALL_FIELDS) + 1))
        self._execute('INSERT INTO ' + self.table + '(id,' + ','.join(CALL_FIELDS) + ') VALUES(' + marks + ')',
                      (value, *astuple(observation)))
        return value

    def purge(self, cutoff, limit):
        return self._execute('DELETE FROM ' + self.table + ' WHERE id IN (SELECT id FROM ' + self.table +
            ' WHERE recorded_at<' + self.marker + ' ORDER BY recorded_at,id LIMIT ' + self.marker + ')',
            (cutoff,limit)).rowcount

    def list_calls(self, tenant, *, subject, subjects, after, before, limit):
        query = 'SELECT * FROM ' + self.table + ' WHERE tenant=' + self.marker + ' AND id'
        parameters = [tenant, after if before is None else before or 2**63 - 1]
        query += ('>' if before is None else '<') + self.marker
        if subject is not None:
            query += ' AND subject=' + self.marker
            parameters.append(subject)
        if subjects is not None:
            query += ' AND subject IN (' + ','.join([self.marker] * len(subjects)) + ')'
            parameters.extend(subjects)
        query += (' ORDER BY id LIMIT ' if before is None else ' ORDER BY id DESC LIMIT ') + self.marker
        cursor = self._execute(query, (*parameters, limit))
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    def latest_id(self):
        return int(self._execute('SELECT COALESCE(MAX(id),0) FROM ' + self.table).fetchone()[0])

    def alert_scan(self, after, limit):
        return self._execute('SELECT id,tenant,subject,outcome,grant_handle FROM ' + self.table +
            ' WHERE id>' + self.marker + ' ORDER BY id LIMIT ' + self.marker, (after, limit)).fetchall()

    def grant_outcomes(self, tenant, keys, through=None):
        keys = tuple(dict.fromkeys(keys))
        if not keys:
            return {}
        pair = '(' + self.marker + ',' + self.marker + ')'
        query = ('WITH requested(subject,grant_handle) AS (VALUES ' + ','.join([pair]*len(keys)) + ') '
            'SELECT requested.subject,requested.grant_handle,(SELECT outcome FROM ' + self.table +
            ' WHERE tenant=' + self.marker + ' AND subject=requested.subject '
            'AND grant_handle=requested.grant_handle '
            "AND outcome IN ('read','empty','credential-expired')")
        values = [value for key in keys for value in key] + [tenant]
        if through is not None:
            query += ' AND id<=' + self.marker
            values.append(through)
        rows = self._execute(query + ' ORDER BY id DESC LIMIT 1) FROM requested', values).fetchall()
        return {(subject,grant):outcome for subject,grant,outcome in rows if outcome is not None}
