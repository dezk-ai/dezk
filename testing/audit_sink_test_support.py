"""Open test doubles for the audit and key collaborators of open code (docs/editions.md decision 3 and 4).

Not collected by the test runner. A test of open code that calls an ``AuditSink`` uses ``MemoryAudit``: it keeps
the reserve, annotate and finish requests in process memory, so the test can read the exact outcome that the code
records. It is a fake of the sink protocol, not an audit service that keeps records.
A test of open code that needs a model provider key, a search key or another secret store class uses
``open_key_store``: the open secret store of decision 4a over a private directory of the test.
Neither double is a security boundary or an audit record.
"""
import json
import tempfile
from uuid import UUID, uuid4

from workspaces.firecracker import ProviderDenied

RECORDED = frozenset({'reserve', 'annotate', 'finish'})


class AuditEvents:
    """The events of a ``MemoryAudit``. Give the same object to a new ``MemoryAudit`` to keep them across a restart."""

    def __init__(self):
        self.identity = str(uuid4())
        self.rows = {}
        self.closed = 0

    def event(self, event):
        row = self.rows.get(event)
        return None if row is None else (row['metadata'], row['outcome'])

    def event_page(self, after, limit):
        return [dict(row) for row in list(self.rows.values())[after:after + limit]]

    def outcomes(self):
        return [row['outcome'] for row in self.rows.values()]


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


class MemoryAudit:
    """An ``AuditSink`` for tests: ``ping``, ``reserve``, ``annotate``, ``finish``, ``inspect`` and, for uid 0,
    ``events``. A repeated reservation of the same event and metadata gets the event again, and other metadata
    refuses. A reservation refuses when the store holds ``capacity`` events. A finish needs a pending event or the
    same outcome. Any other action refuses. ``OUTCOMES`` are the finish outcomes of open producers; an extension's
    test support adds the outcomes of its own producers."""
    OUTCOMES = frozenset({'denied', 'unknown', 'created', 'unwrapped', 'retired', 'read'})

    def __init__(self, allowed_uid, capacity=4096, *, records=None):
        self.allowed_uid, self.capacity = allowed_uid, capacity
        self.records = AuditEvents() if records is None else records

    def __call__(self, request):
        return self.handle(request, self.allowed_uid)

    def close(self):
        self.records.closed += 1

    def handle(self, req, uid):
        if uid not in (0, self.allowed_uid) or type(req) is not dict:
            raise ProviderDenied('Audit caller denied.')
        action, rows = req.get('action'), self.records.rows
        if action == 'ping':
            return {'identity': self.records.identity, 'sequence': len(rows)}
        if action == 'reserve':
            event = req.get('event')
            if event is not None:
                if type(event) is not str or str(UUID(event)) != event or set(req) != {'action', 'event', 'metadata'}:
                    raise ProviderDenied('Invalid audit reservation.')
                if event in rows:
                    if rows[event]['metadata'] != canonical(req['metadata']):
                        raise ProviderDenied('Conflicting audit reservation.')
                    return event
            if len(rows) >= self.capacity:
                raise ProviderDenied('Audit capacity unavailable.')
            event = event or str(uuid4())
            rows[event] = {'event': event, 'metadata': canonical(req['metadata']), 'outcome': 'reserved'}
            return event
        row = rows.get(req.get('event')) if type(req.get('event')) is str else None
        if action == 'annotate':
            if row is None or row['outcome'] != 'reserved':
                raise ProviderDenied('Reservation is not pending.')
            metadata = json.loads(row['metadata'])
            metadata.update(req['metadata'])
            row['metadata'] = canonical(metadata)
            return True
        if action == 'finish':
            if req.get('outcome') not in self.OUTCOMES:
                raise ProviderDenied('Invalid outcome.')
            if row is None or row['outcome'] not in ('reserved', req['outcome']):
                raise ProviderDenied('Unknown or conflicting reservation.')
            row['outcome'] = req['outcome']
            return True
        if action == 'inspect':
            if row is None:
                if req.get('missing_ok') is True:
                    return None
                raise ProviderDenied('Unknown audit event.')
            return {'event': row['event'], 'metadata': json.loads(row['metadata']), 'outcome': row['outcome']}
        if action == 'events' and uid == 0:
            return [{'id': row['event'], 'metadata': json.loads(row['metadata']), 'outcome': row['outcome']}
                    for row in rows.values()]
        raise ProviderDenied('Audit operation denied.')


def open_key_store(test, key_class, authority, **roles):
    """The open secret store of ``key_class`` in a private directory that the test removes. ``roles`` are the
    caller uids of ``OpenSecretStore`` (``resolver_uid``, ``registrar_uid``, ...). The reserve, annotate and
    finish requests of its key service go to ``store.audit``, a ``MemoryAudit``, so that the test can read them.
    The other audit requests go to the open store's own stand-in, which keeps no record."""
    from workspaces.secret_store import OpenSecretRecords, OpenSecretStore
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    store = OpenSecretStore(OpenSecretRecords(directory.name, key_class), authority, **roles)
    test.addCleanup(store.close)
    store.audit, sink = MemoryAudit(None), store.core.audit
    store.core.audit = lambda request: (store.audit if request.get('action') in RECORDED else sink)(request)
    return store
