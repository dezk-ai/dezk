"""PostgreSQL implementation of the closed alert transaction operations."""
from .stream_wake import NOTIFY, owner_key


class PostgreSQLAlertRecords:
    def __init__(self, db):
        self.db = db

    def _changed(self, tenant, subject):
        # The member's open pages read their alerts again; the
        # notice is sent only if this transaction commits.
        self.db.execute(NOTIFY, ([owner_key({'tenant': tenant, 'subject': subject})],))

    def end_subscriptions(self, tenant, subject, *, device=None, session=None):
        if device is not None:
            return self.db.execute('DELETE FROM subscriptions WHERE tenant=%s AND subject=%s AND device=%s',
                                   (tenant, subject, device)).rowcount
        if session is not None:
            return self.db.execute('DELETE FROM subscriptions WHERE tenant=%s AND subject=%s AND session=%s',
                                   (tenant, subject, session)).rowcount
        return self.db.execute('DELETE FROM subscriptions WHERE tenant=%s AND subject=%s', (tenant, subject)).rowcount

    def register(self, values, limit):
        self.db.execute('''INSERT INTO subscriptions VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (tenant, subject, device) DO UPDATE SET endpoint=excluded.endpoint,
            p256dh=excluded.p256dh, auth=excluded.auth, session=excluded.session, expires=excluded.expires''', values)
        tenant, subject = values[:2]
        self.db.execute('''DELETE FROM subscriptions WHERE tenant=%s AND subject=%s AND device NOT IN (
            SELECT device FROM subscriptions WHERE tenant=%s AND subject=%s ORDER BY created DESC LIMIT %s)''',
            (tenant, subject, tenant, subject, limit))

    def resolve_events(self, tenant, subject, events, now, *, pending_only=False):
        for event in events:
            self.db.execute('''UPDATE events SET resolved_at=COALESCE(resolved_at,%s)
                WHERE id=%s AND tenant=%s AND subject=%s''', (now, event, tenant, subject))
            if pending_only:
                self.db.execute("DELETE FROM deliveries WHERE event=%s AND tenant=%s AND subject=%s AND state='pending'",
                                (event, tenant, subject))
            else:
                self.db.execute('DELETE FROM deliveries WHERE event=%s AND tenant=%s AND subject=%s',
                                (event, tenant, subject))
        if events:
            self._changed(tenant, subject)

    def grant_events(self, tenant, subject, grant):
        return [r[0] for r in self.db.execute('''SELECT id FROM events WHERE tenant=%s AND subject=%s
            AND kind='reconnect-required' AND grant_handle=%s AND resolved_at IS NULL''',
            (tenant, subject, grant)).fetchall()]

    def routine_events(self, source, tenant, subject, routine):
        return [r[0] for r in self.db.execute('''SELECT id FROM events WHERE source=%s AND tenant=%s AND subject=%s
            AND kind='routine-paused' AND routine=%s AND resolved_at IS NULL''',
            (source, tenant, subject, routine)).fetchall()]

    def open_approvals(self, source, limit):
        """The open write approval alerts of a source, {source row: event}, oldest first."""
        return dict(self.db.execute('''SELECT source_row,id FROM events WHERE source=%s AND kind='write-approval'
            AND resolved_at IS NULL ORDER BY position LIMIT %s''', (source, limit)).fetchall())

    def question_events(self, source, tenant, subject, turn):
        return [r[0] for r in self.db.execute('''SELECT id FROM events WHERE source=%s AND tenant=%s AND subject=%s
            AND kind='clarification-required' AND routine=%s AND resolved_at IS NULL''',
            (source, tenant, subject, turn)).fetchall()]

    def history(self, tenant, subject, before, since, limit):
        return self.db.execute('''SELECT position,id,kind,created,text,markdown,severity,read_at,conversation,
            source,source_row,grant_handle,routine FROM events WHERE tenant=%s AND subject=%s AND position<%s
            AND created>%s AND resolved_at IS NULL ORDER BY position DESC LIMIT %s''',
            (tenant, subject, before, since, limit)).fetchall()

    def unread(self, tenant, subject, since):
        return self.db.execute('''SELECT COUNT(*) FROM events WHERE tenant=%s AND subject=%s
            AND read_at IS NULL AND resolved_at IS NULL AND created>%s''', (tenant, subject, since)).fetchone()[0]

    def mark_read(self, tenant, subject, event, now, since):
        changed = bool(self.db.execute('''UPDATE events SET read_at=COALESCE(read_at,%s)
            WHERE id=%s AND tenant=%s AND subject=%s AND created>%s''', (now, event, tenant, subject, since)).rowcount)
        if changed:
            self._changed(tenant, subject)
        return changed

    def event(self, tenant, subject, event, since):
        return self.db.execute('''SELECT conversation,kind FROM events WHERE id=%s AND tenant=%s AND subject=%s
            AND created>%s''', (event, tenant, subject, since)).fetchone()

    def delete_event(self, tenant, subject, event):
        self.db.execute('DELETE FROM deliveries WHERE event=%s AND tenant=%s AND subject=%s', (event, tenant, subject))
        self.db.execute('DELETE FROM events WHERE id=%s AND tenant=%s AND subject=%s', (event, tenant, subject))
        self._changed(tenant, subject)

    def delete_all(self, tenant, subject):
        self.db.execute('DELETE FROM deliveries WHERE tenant=%s AND subject=%s', (tenant, subject))
        deleted = self.db.execute('DELETE FROM events WHERE tenant=%s AND subject=%s', (tenant, subject)).rowcount
        if deleted:
            self._changed(tenant, subject)
        return deleted

    def insert_event(self, values):
        # The store holds the singleton configuration lock for the write group.
        # A transactional counter preserves history order; sequences do not.
        position = self.db.execute('SELECT next_position FROM configuration').fetchone()[0] + 1
        inserted = bool(self.db.execute('''INSERT INTO events
            (id,source,source_row,tenant,subject,kind,conversation,created,text,markdown,severity,routine,grant_handle,position)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING''', (*values, position)).rowcount)
        if inserted:
            self.db.execute('UPDATE configuration SET next_position=%s', (position,))
            self._changed(values[3], values[4])
        return inserted

    def queue(self, event, tenant, subject, now):
        self.db.execute('''INSERT INTO deliveries SELECT %s,tenant,subject,device,0,%s,'pending'
            FROM subscriptions WHERE tenant=%s AND subject=%s AND expires>%s''', (event, now, tenant, subject, now))

    def cursor(self, source):
        row = self.db.execute('SELECT position FROM cursors WHERE source=%s', (source,)).fetchone()
        return None if row is None else row[0]

    def start_cursor(self, source, position):
        self.db.execute('INSERT INTO cursors VALUES (%s,%s)', (source, position))

    def advance_cursor(self, source, position):
        self.db.execute('UPDATE cursors SET position=%s WHERE source=%s', (position, source))

    def reconnect_exists(self, source, subject, kind, grant, since):
        if grant is not None:
            return bool(self.db.execute('''SELECT 1 FROM events WHERE source=%s AND subject=%s AND kind=%s
                AND grant_handle=%s AND (resolved_at IS NULL OR created>%s)''',
                (source, subject, kind, grant, since)).fetchone())
        return bool(self.db.execute('''SELECT 1 FROM events WHERE source=%s AND subject=%s AND kind=%s AND created>%s''',
                                    (source, subject, kind, since)).fetchone())

    def clarification_exists(self, tenant, subject, conversation, kind, text, since):
        return bool(self.db.execute('''SELECT 1 FROM events WHERE tenant=%s AND subject=%s AND conversation=%s
            AND kind=%s AND text=%s AND read_at IS NULL AND resolved_at IS NULL AND created>%s LIMIT 1''',
            (tenant, subject, conversation, kind, text, since)).fetchone())

    def due(self, now):
        return self.db.execute('''SELECT d.event,d.tenant,d.subject,d.device,d.attempts,e.kind,
            s.endpoint,s.p256dh,s.auth,e.created FROM deliveries d JOIN events e ON e.id=d.event
            LEFT JOIN subscriptions s ON s.tenant=d.tenant AND s.subject=d.subject AND s.device=d.device
            WHERE d.state='pending' AND d.next_at<=%s ORDER BY d.next_at LIMIT 100''', (now,)).fetchall()

    def finish(self, event, device, state):
        self.db.execute('UPDATE deliveries SET state=%s WHERE event=%s AND device=%s', (state, event, device))

    def retry(self, event, device, attempts, next_at):
        self.db.execute('UPDATE deliveries SET attempts=%s,next_at=%s WHERE event=%s AND device=%s',
                        (attempts, next_at, event, device))

    def purge(self, now, before):
        self.db.execute('DELETE FROM subscriptions WHERE expires<=%s', (now,))
        self.db.execute('DELETE FROM deliveries WHERE event IN (SELECT id FROM events WHERE created<=%s)', (before,))
        self.db.execute('DELETE FROM events WHERE created<=%s', (before,))
