"""Process-local permission decision records and a content audit double for synthetic fixtures and qualification
programs.

This is not a runtime backend.
The runtime keeps permission decisions in PostgreSQL (ADR 0198).
Qualification programs and tests that need only a decision store use these records.
These records end with their process; they are not durable evidence.
"""
from contextlib import contextmanager, nullcontext
import threading

from workspaces.errors import ProviderDenied


class FixturePolicyRecords:
    """Keep the rows of one ``PolicyDecisionStore`` in this process only.

    ``reopen`` gives a new view of the same rows, as a restarted process sees its store.
    """

    def __init__(self, capacity=4096, *, rows=None, attempts=None, lock=None, turns=None):
        self.capacity = capacity
        self.rows = {} if rows is None else rows
        self.attempts = {} if attempts is None else attempts
        self.turns = {} if turns is None else turns
        self.lock = threading.RLock() if lock is None else lock
        self.closed = False

    def reopen(self):
        return FixturePolicyRecords(self.capacity, rows=self.rows, attempts=self.attempts, lock=self.lock,
                                    turns=self.turns)

    def close(self):
        self.closed = True

    def _check(self):
        if self.closed:
            raise ProviderDenied('Policy audit store closed.')

    @contextmanager
    def transaction(self):
        self._check()
        with self.lock:
            # Writes replace whole rows, so shallow copies restore the old state.
            saved = dict(self.rows), dict(self.attempts), dict(self.turns)
            try:
                yield
            except BaseException:
                for table, rows in zip((self.rows, self.attempts, self.turns), saved, strict=True):
                    table.clear()
                    table.update(rows)
                raise

    def read_with_ledger(self, ledger_records):
        """A process-local store shares no database snapshot with the ledger."""
        self._check()
        return nullcontext()

    def policy_capacity(self):
        self._check()
        return self.capacity

    def policy_count(self):
        self._check()
        return len(self.rows)

    def policy_row(self, request):
        self._check()
        row = self.rows.get(request)
        return None if row is None else dict(row)

    def policy_insert(self, values):
        request, policy_input, digest, recorded_at = values
        with self.transaction():
            if request in self.rows:
                raise ProviderDenied('Duplicate policy request.')
            self.rows[request] = {
                'request': request, 'policy_input': policy_input, 'policy_input_digest': digest,
                'decision': None, 'result_digest': None, 'state': 'reserved', 'outcome': None,
                'recorded_at': recorded_at}

    def _update(self, request, **changes):
        with self.transaction():
            row = self.rows.get(request)
            if row is None:
                return 0
            self.rows[request] = {**row, **changes}
            return 1

    def policy_decide(self, values):
        decision, result_digest, request = values
        return self._update(request, decision=decision, result_digest=result_digest, state='decided')

    def policy_outcome(self, values):
        outcome, request = values
        return self._update(request, outcome=outcome)

    def policy_finish(self, values):
        outcome, request = values
        return self._update(request, state='finished', outcome=outcome)

    def policy_purge(self, cutoff):
        with self.transaction():
            expired = [request for request, row in self.rows.items()
                       if row['recorded_at'] < cutoff and row['state'] == 'finished']
            for request in expired:
                # The delivery attempt goes with its finished decision.
                self.attempts.pop(request, None)
                del self.rows[request]
            return len(expired)

    # The content delivery broker keeps one delivery attempt beside each decision.
    def delivery_initialize(self):
        self._check()

    def delivery_attempt(self, request):
        self._check()
        row = self.attempts.get(request)
        return None if row is None else (row['digest'], row['state'])

    def delivery_insert_attempt(self, request, digest):
        with self.transaction():
            if request in self.attempts:
                raise ProviderDenied('Duplicate delivery attempt.')
            self.attempts[request] = {'digest': digest, 'state': 'reserved'}

    def delivery_transition_attempt(self, state, request):
        with self.transaction():
            row = self.attempts.get(request)
            if row is None or row['state'] not in ('reserved', 'lapsed'):
                return False
            self.attempts[request] = {**row, 'state': state}
            return True

    def delivery_lapse_attempt(self, request):
        with self.transaction():
            row = self.attempts.get(request)
            if row is not None and row['state'] == 'attempted':
                self.attempts[request] = {**row, 'state': 'lapsed'}

    def turn_row(self, request):
        row = self.turns.get(request)
        return None if row is None else (row['tenant'], row['event'], row['budget'], row['expires_at'], row['closed'])

    def turn_insert(self, request, tenant, event, budget, expires_at, recorded_at):
        self.turns.setdefault(request, dict(tenant=tenant, event=event, budget=budget, expires_at=expires_at,
                                            recorded_at=recorded_at, closed=None))

    def turn_extend(self, request, expires_at):
        row = self.turns.get(request)
        if row is not None and row['closed'] is None and row['expires_at'] < expires_at:
            self.turns[request] = {**row, 'expires_at': expires_at}

    def turn_close(self, request, closed):
        row = self.turns.get(request)
        if row is not None and row['closed'] is None:
            self.turns[request] = {**row, 'closed': closed}

    def turn_purge(self, cutoff):
        expired = [request for request, row in self.turns.items()
                   if row['closed'] is not None and row['closed'] < cutoff]
        for request in expired:
            del self.turns[request]
        return len(expired)

    def turns_expired(self, now, limit):
        rows = sorted((row['expires_at'], request, row['tenant'], row['event'])
                      for request, row in self.turns.items() if row['closed'] is None and row['expires_at'] < now)
        return [row[1:] for row in rows[:limit]]


def fixture_policy_store(*, capacity=4096, records=None):
    """Return one ``PolicyDecisionStore`` over new (or the given) process-local records."""
    from workspaces.policy_decision import PolicyDecisionStore
    return PolicyDecisionStore.from_records(
        FixturePolicyRecords(capacity) if records is None else records, capacity=capacity)


class FixtureContentAudit:
    """A test double for the content audit socket of ADR 0275, in this process only.

    docs/editions.md: this double is not an audit service of the deliveries and keeps no durable record. It keeps each
    turn's outcome in ``records.events``, so a broker test can read what the broker asked for. It checks the open
    request shapes of ``workspaces.content_delivery`` (a reservation of the outcome fields, and a finish with the
    event and the outcome); a commercial tree's requests are checked by its delivery record part
    (``content_delivery.reservation_records``). It has no capacity ceiling and no purge.
    """

    def __init__(self, allowed_uid):
        from types import SimpleNamespace
        from workspaces.content_delivery import reservation_records
        self.allowed_uid = allowed_uid
        self.records = SimpleNamespace(events={})
        self.lock = threading.Lock()
        self.part = reservation_records()

    def close(self):
        pass

    def _reservation(self, metadata):
        from workspaces.admission_owner import owner_checked
        from workspaces.content_delivery import TURN_WRITE_BUDGET, turn_request
        from workspaces.conversations import identifier
        from workspaces.edition import open_tree
        if not open_tree():
            return self.part.request_checked({'action': 'reserve', 'metadata': metadata})
        if (not isinstance(metadata, dict) or set(metadata) != {'request', 'owner', 'run', 'generation', 'message',
                                                               'budget'}
                or type(metadata['generation']) is not int or metadata['generation'] < 1
                or type(metadata['budget']) is not int or not 1 <= metadata['budget'] <= TURN_WRITE_BUDGET):
            raise ProviderDenied('Invalid content delivery reservation.')
        owner_checked(metadata['owner'])
        for name in ('request', 'run', 'message'):
            identifier(metadata[name])
        if metadata['request'] != turn_request(metadata):
            raise ProviderDenied('Invalid content delivery reservation.')
        return metadata

    def handle(self, request, uid):
        from uuid import uuid5
        from workspaces.content_delivery import DELIVERY_NAMESPACE
        from workspaces.desktop_authority import canonical_bytes
        if uid != self.allowed_uid or not isinstance(request, dict):
            raise ProviderDenied('Content delivery audit caller denied.')
        action = request.get('action')
        with self.lock:
            if action == 'reserve' and set(request) == {'action', 'metadata'}:
                metadata = self._reservation(request['metadata'])
                event = str(uuid5(DELIVERY_NAMESPACE, canonical_bytes(metadata).decode('ascii')))
                self.records.events.setdefault(event, {'request': metadata['request'], 'outcome': 'reserved'})
                return event
            row = self.records.events.get(request.get('event'))
            if row is None or action not in ('entries', 'finish'):
                raise ProviderDenied('Content delivery audit operation denied.')
            # Note: an open tree's finish names only the event and the outcome.
            from workspaces.edition import open_tree
            if not open_tree():
                self.part.request_checked(request)
            elif action != 'finish' or set(request) != {'action', 'event', 'outcome'}:
                raise ProviderDenied('Invalid content delivery finish.')
            if action == 'finish':
                if request.get('outcome') not in {'confirmed', 'unknown'} or row['outcome'] not in (
                        'reserved', request['outcome']):
                    raise ProviderDenied('Conflicting content delivery audit outcome.')
                row['outcome'] = request['outcome']
            return True


def fixture_content_audit(allowed_uid):
    """Return one :class:`FixtureContentAudit` (a test double, not an audit service)."""
    return FixtureContentAudit(allowed_uid)


class FixtureDeliveryLedger:
    """The delivery entries of a conversation store, in this process only (ADR 0275).

    The content store writes an entry in the transaction of its write. Here the entry
    is kept when the effect returns, which is the same order for a test effect.
    """

    def __init__(self, entries=None):
        self.entries = {} if entries is None else entries
        self.lock = threading.RLock()

    def _store(self, pending, outcome):
        with self.lock:
            turn = self.entries.setdefault(pending['turn'], {})
            if pending['closed'] and pending['entry'] not in turn:
                raise ProviderDenied('Content delivery turn already finished.')
            if pending['entry'] in turn:
                old = turn[pending['entry']]
                if ((old['digest'], old['result_digest']) != (pending['digest'], pending['result_digest'])
                        and not pending.get('keeps_first_decision')):
                    raise ProviderDenied('Conflicting content delivery entry.')
                return
            if len(turn) >= pending['budget']:
                raise ProviderDenied('Content delivery turn budget exceeded.')
            turn[pending['entry']] = {
                'operation': pending['operation'], 'round': pending['round'],
                'position': 'terminal' if pending['position'] == 'terminal' else int(pending['position']),
                'digest': pending['digest'], 'result_digest': pending['result_digest'], 'outcome': outcome}

    @contextmanager
    def delivery_entry(self, pending):
        yield
        self._store(pending, 'confirmed')

    def delivery_denied(self, pending):
        self._store(pending, 'denied')

    def delivery_entries(self, turn):
        with self.lock:
            return [dict(value) for _, value in sorted(self.entries.get(turn, {}).items())]

    def close(self):
        pass
