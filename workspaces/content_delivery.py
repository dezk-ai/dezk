"""Policy-enforced delivery of visible private conversation content.

The coordinator is a broker application path over a host-owned content store.
The policy compiler and stores are application guards. The open edition keeps no audit record (NullAudit).
"""
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from .identifiers import json_copy
import functools
import hashlib
import logging
import math
import threading
import os
import time
from uuid import UUID, uuid5

from .conversations import bounded_text, identifier
from .desktop_authority import canonical_bytes
from .edition import audit_accepted
from .errors import FreshnessUnavailable, ProviderDenied
from .model_protocol import MAX_ROUNDS
from .policy_decision import PolicyDecisionStore, compile_policy_input, evaluate_policy
from .retention import TURN_LEDGER_PURGE_INTERVAL_SECONDS, TURN_LEDGER_RETENTION_SECONDS, RetainedLedger


DELIVERY_NAMESPACE = UUID('ad89f56c-7b6f-4ae6-b0a4-5c72203fd781')
RECORD_OPERATIONS = frozenset({'conversation.agent-record', 'conversation.alignment',
                               'conversation.source', 'conversation.citations',
                               'conversation.plugins', 'conversation.plugin-loads',
                               'conversation.bot-alert', 'agent.message', 'agent.job',
                               'agent.jobs', 'agent.goal'})
TURN_WRITE_BUDGET = 4096
TURN_CLOSE_MARGIN = 300  # Seconds after the grant expires before maintenance closes an open turn.
# A write under a later grant moves the turn's deadline once it is this many seconds later, so a
# long turn is not closed while it still writes, and most writes add no query.
TURN_EXTEND_STEP = 60
TURN_CACHE_LIMIT = 4096
POLICY_CONTEXT_FIELDS = {
    'ceiling', 'required_capability', 'restriction_revision',
    'current_restriction_revision', 'policy_revisions',
    'current_policy_revisions', 'policy_effect', 'evaluated_at',
    'expires_at', 'reevaluate_at',
}


def lapsed(exc):
    """A lapse of published freshness, raised here or relayed from a service
    this one called and marked retryable (the node dispatch read from the
    content service, 2026-09-19): nothing was judged, the caller asks again."""
    return isinstance(exc, FreshnessUnavailable) or getattr(exc, 'retryable', False) is True


_CORRECTION_ABSENT = object()


def _tenant_scoped(method):
    """ADR 0276: the broker's policy transactions for a grant wait only for writers of the grant's tenant."""
    @functools.wraps(method)
    def scoped(self, grant, *args, **kwargs):
        with self._tenant_scope(grant['owner']['tenant'] if isinstance(grant, dict) and isinstance(
                grant.get('owner'), dict) else None):
            return method(self, grant, *args, **kwargs)
    return scoped


def turn_request(grant):
    """The one reservation request of a turn generation: the same for every write of it."""
    return str(uuid5(DELIVERY_NAMESPACE, canonical_bytes({
        'owner': grant['owner'], 'run': grant['run'], 'generation': grant['generation'],
        'message': grant['message'], 'operation': 'conversation.turn'}).decode('ascii')))


def hex_digest(value):
    """Whether ``value`` is a lowercase hexadecimal SHA-256 digest."""
    return isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value)


def reservation_records():
    """The record composer of a delivery turn's reservation and finish: None in an open tree, whose sink (NullAudit)
    takes the outcome fields and records nothing; in a commercial tree the named part, which this call resolves, and
    refuses (``EditionRefused``) when the part is missing or composes nothing. The tree decides, not the environment
. A broker resolves it when it is built, before any effect."""
    from .edition import COMMERCIAL, open_tree
    if open_tree():
        return None
    from .edition import EditionRefused
    from .extensions import provided
    records = provided('turn_finish_pages', {'DEZK_EDITION': COMMERCIAL})
    if not all(callable(getattr(records, name, None))
               for name in ('turn_reservation', 'finish_requests', 'request_checked')):
        raise EditionRefused('The delivery record part is malformed.')
    return records


def turn_reservation(records, fields):
    """The reservation request of one turn from its outcome ``fields``: the fields in an open tree, and the record
    that the composer ``records`` of :func:`reservation_records` composes in a commercial tree. The tree decides, not
    the composer: a commercial tree never sends the bare fields."""
    from .edition import EditionRefused, open_tree
    if open_tree():
        return dict(fields)
    if records is None:
        raise EditionRefused('The delivery record part is malformed.')
    return records.turn_reservation(fields)


def finish_requests(records, event, outcome, entries):
    """The requests that finish one turn, from its outcome fields: its reservation ``event``, its ``outcome`` and
    ``entries``, a call that reads the turn's stored entries. An open tree's sink (NullAudit) takes one finish with
    the event and the outcome and records nothing, so nothing reads the entries; a commercial tree's composer
    ``records`` (:func:`reservation_records`) composes its pages of the entries."""
    from .edition import EditionRefused, open_tree
    if open_tree():
        return [{'action': 'finish', 'event': event, 'outcome': outcome}]
    if records is None:
        raise EditionRefused('The delivery record part is malformed.')
    return records.finish_requests(event, outcome, entries())


def _marks_advanced(retained, current):
    """True when every restriction mark and policy revision of ``current`` is
    at or past the retained one, with the same policy keys."""
    for name in ('restriction_revision', 'current_restriction_revision'):
        if current[name] < retained[name]:
            return False
    for name in ('policy_revisions', 'current_policy_revisions'):
        if set(current[name]) != set(retained[name]) or any(
                current[name][key] < retained[name][key] for key in retained[name]):
            return False
    return True


def configured_content_delivery_broker(config, *, content_database=None):
    """Select explicit node policy or the existing synthetic fixture adapter."""
    fields = {'policy_database', 'audit_socket', 'audit_uid', 'capacity',
              'restriction_revision', 'policy_revisions'}
    node_fields = {'policy_database', 'audit_socket', 'audit_uid', 'capacity', 'node_policy'}
    # docs/editions.md decision 5: an open-edition delivery names ``edition`` and no audit socket; it records
    # each delivery through NullAudit and makes no audit claim. The tree chooses the sink: the configuration
    # names the open edition exactly when this is an open tree, so a commercial tree never delivers without its
    # audit service and an open tree never calls an audit socket.
    from .edition import COMMERCIAL, OPEN, audit_sink, open_tree
    open_edition = isinstance(config, dict) and config.get('edition') == 'open'
    if open_edition != open_tree():
        raise ProviderDenied('Invalid content delivery fixture configuration.')
    if open_edition:
        if 'audit_socket' in config or 'audit_uid' in config:
            raise ProviderDenied('Invalid content delivery fixture configuration.')
        config = {**{key: value for key, value in config.items() if key != 'edition'},
                  'audit_socket': None, 'audit_uid': None}
    if not isinstance(config, dict) or set(config) not in (fields, node_fields):
        raise ProviderDenied('Invalid content delivery fixture configuration.')
    if content_database is None:
        # ADR 0198: delivery permission decisions are in the content database only; no SQLite fallback.
        raise ProviderDenied('Content delivery database required.')
    from .content_node_policy import NodeContentPolicyAdapter
    node_adapter = NodeContentPolicyAdapter(config['node_policy']) if 'node_policy' in config else None
    from .content_database import open_content_delivery_policy
    policy = open_content_delivery_policy(content_database,expected_uid=os.geteuid(),capacity=config['capacity'])

    def adapter(grant, metadata):
        now = time.time()
        revision = config['restriction_revision']
        revisions = config['policy_revisions']
        return {
            'ceiling': ['conversation:deliver'],
            'required_capability': 'conversation:deliver',
            'restriction_revision': revision,
            'current_restriction_revision': revision,
            'policy_revisions': revisions,
            'current_policy_revisions': revisions,
            'policy_effect': 'allow',
            'evaluated_at': now,
            'expires_at': min(grant['expires_at'], now + 60),
            'reevaluate_at': min(grant['expires_at'], now + 30),
        }

    broker = ContentDeliveryBroker(
        policy, node_adapter if node_adapter is not None else adapter,
        audit_sink(config['audit_socket'], expected_uid=config['audit_uid'], edition=OPEN if open_tree() else COMMERCIAL),
        wall=time.time)
    broker.close = policy.close
    return broker


class DeliveryTurnStore(RetainedLedger):
    """The reservation of the deliveries of each turn (ADR 0275), over the content delivery records.

    ADR 0275 amendment of 2026-11-12: a delivery keeps no policy decision, so this store
    holds only the turn rows. It purges a closed turn, with its entries, after the records' window."""

    def __init__(self, records):
        if not all(callable(getattr(records, name, None)) for name in (
                'transaction', 'turn_row', 'turn_insert', 'turn_close', 'turn_purge', 'turns_expired', 'close')):
            raise ProviderDenied('Trusted content delivery turn records are unavailable.')
        from .synchronized import LeafLock, ThreadLeafLock
        self.records = records
        # ADR 0276: records with a transaction for each thread let threads run at the same time.
        self.lock = (ThreadLeafLock if getattr(records, 'concurrent', False) else LeafLock)('delivery-turns')
        self.maintain()

    @property
    def purge_interval(self):
        return getattr(self.records, 'purge_interval', TURN_LEDGER_PURGE_INTERVAL_SECONDS)

    @contextmanager
    def transaction(self):
        with self.lock:
            with self.records.transaction():
                yield

    def purge(self, now=None):
        now = time.time() if now is None else now
        cutoff = float(now) - getattr(self.records, 'retention_seconds', TURN_LEDGER_RETENTION_SECONDS)
        with self.transaction():
            return self.records.turn_purge(cutoff)

    def close(self):
        self.records.close()


class ContentDeliveryBroker:
    """Authorize exact visible-answer writes and reserve each turn with the sink before each effect."""

    def __init__(self, turns, policy_adapter, audit, *, wall):
        # Note: the record composer is resolved first, so a commercial tree without it refuses
        # before any write.
        self.records = reservation_records()
        if isinstance(turns, PolicyDecisionStore):
            # A fixture's decision store: only its turn rows are used.
            turns = DeliveryTurnStore(turns.records)
        if (not isinstance(turns, DeliveryTurnStore)
                or not callable(policy_adapter) or not callable(audit)
                or not callable(wall)):
            raise ProviderDenied('Trusted content delivery admission is unavailable.')
        self.turns = turns
        self.policy_adapter = policy_adapter
        self.audit = audit
        self.wall = wall
        self._turns, self._turns_lock = OrderedDict(), threading.Lock()
        self.turns.records.delivery_initialize()

    @staticmethod
    def _request(grant, operation, position):
        key = canonical_bytes({
            'owner': grant['owner'], 'run': grant['run'],
            'generation': grant['generation'], 'message': grant['message'],
            'operation': operation, 'position': position,
        }).decode('ascii')
        return str(uuid5(DELIVERY_NAMESPACE, key))

    @staticmethod
    def _destination(grant):
        return {'kind': 'private-conversation',
                'conversation': grant['conversation'], 'message': grant['message']}

    @staticmethod
    def _audience(grant):
        return {'kind': 'private', 'tenant': grant['owner']['tenant'],
                'subject': grant['owner']['subject']}

    def _input(self, grant, operation, position, arguments):
        identifier(grant['run'])
        identifier(grant['conversation'])
        identifier(grant['message'])
        if type(grant['generation']) is not int or grant['generation'] < 1:
            raise ProviderDenied('Invalid content delivery generation.')
        request = self._request(grant, operation, position)
        destination = self._destination(grant)
        audience = self._audience(grant)
        try:
            context = self.policy_adapter(json_copy(grant), {
                'request': request, 'operation': operation,
                'arguments_digest': hashlib.sha256(
                    canonical_bytes(arguments)).hexdigest(),
                'destination_digest': hashlib.sha256(
                    canonical_bytes(destination)).hexdigest(),
                'audience_digest': hashlib.sha256(
                    canonical_bytes(audience)).hexdigest(),
            })
        except Exception as exc:
            if lapsed(exc):
                raise  # a hold at the node reader, not an absent policy
            raise ProviderDenied('Trusted content delivery policy is unavailable.') from exc
        if not isinstance(context, dict) or set(context) != POLICY_CONTEXT_FIELDS:
            raise ProviderDenied('Trusted content delivery policy is unavailable.')
        value = compile_policy_input(
            owner=grant['owner'], generation=grant['generation'], run=grant['run'],
            dispatch=grant['run'], request=request, operation_class='session',
            operation=operation, arguments=arguments,
            destination=destination, audience=audience, ceiling=context['ceiling'],
            required_capability=context['required_capability'],
            restriction_revision=context['restriction_revision'],
            current_restriction_revision=context['current_restriction_revision'],
            policy_revisions=context['policy_revisions'],
            current_policy_revisions=context['current_policy_revisions'],
            policy_effect=context['policy_effect'], obligations=(),
            evaluated_at=context['evaluated_at'], expires_at=context['expires_at'],
            reevaluate_at=context['reevaluate_at'])
        return request, value

    def _reserve(self, metadata):
        """Reserve one turn with the sink before its first write.

        A recording sink answers a repeated reservation with the same event, so a
        transport failure before its reply (the sink still starting,
        or answering late while the host is busy: 2026-09-19, 50 s after a
        restart, the first turn's transcript record died on an 8 s socket
        wait) is a hold the caller repeats, not a judgement on the write. A
        denial the service itself returned stays final.
        """
        try:
            event = self.audit({'action': 'reserve', 'metadata': metadata})
        except ProviderDenied as exc:
            if (getattr(exc, 'rpc_phase', None) in ('connect', 'send', 'receive')
                    and getattr(exc, 'rpc_error_class', None) != 'ProviderDenied'):
                exc.retryable = True
            raise
        identifier(event)
        return event

    def _tenant_scope(self, tenant):
        scope = getattr(self.turns.records, 'tenant_scope', None)
        return scope(tenant) if scope is not None and tenant is not None else nullcontext()

    @_tenant_scoped
    def _execute(self, grant, operation, position, arguments, *, recheck, effect, recover, ledger):
        """Admit and write one visible-answer change.

        ADR 0275 amendment of 2026-11-12: the policy evaluation and the fresh recheck run in memory,
        and no delivery decision, attempt or outcome row is written. The turn reservation and the entry
        that commits with the write keep the policy digests. A repeated or uncertain write is retried as
        a new write: the content store's position key and its replay checks make it exactly once, so
        ``recover`` is not called.
        """
        if not callable(recheck) or not callable(effect) or not callable(recover):
            raise ProviderDenied('Trusted content delivery effect or recovery is unavailable.')
        self._ledger_checked(ledger)
        request, value = self._input(grant, operation, position, arguments)
        decision = evaluate_policy(value)
        if decision['decision'] != 'allow':
            raise ProviderDenied('Content delivery policy denied.')
        digest = decision['policy_input_digest']
        turn, event, closed = self._turn(grant)
        # A retry is evaluated again, so its digests can differ; the entry keeps the decision under which the
        # write first committed, and the store's replay check proves the content is the same.
        pending = dict(self._pending(turn, operation, None, position, digest, decision['result_digest'], closed),
                       keeps_first_decision=True)

        def admit_write():
            # ADR 0282 decision 1: the fresh read is not a step, so the recheck after it is the fence.
            _, current = self._input(grant, operation, position, arguments)
            # ADR 0073: a restriction mark that moved while this run's session,
            # ceiling and effect stand is another session's narrowing (a login
            # reaching its limit raised the mark inside the advice_drafting turn
            # on iteration 92, 2026-09-21, and the lapsed append was denied
            # here); the fresh read above already refused a revoked session. A
            # mark behind the retained one is a stale document, still a change.
            times = {'evaluated_at', 'expires_at', 'reevaluate_at'}
            marks = {'restriction_revision', 'current_restriction_revision',
                     'policy_revisions', 'current_policy_revisions'}
            if (canonical_bytes({k: v for k, v in current.items() if k not in times | marks}) !=
                    canonical_bytes({k: v for k, v in value.items() if k not in times | marks})
                    or not _marks_advanced(value, current)
                    or evaluate_policy(current)['decision'] != 'allow'):
                from .denials import diagnostic
                changed = ProviderDenied('Current content delivery policy changed.')
                changed.diagnostic = diagnostic('delivery-policy-changed')
                raise changed
            if recheck() is not True:
                raise ProviderDenied('Content delivery authority ended.')
            now = self.wall()
            if (type(now) not in (int, float) or not math.isfinite(now)
                    or now < max(value['evaluated_at'], current['evaluated_at'])
                    or now >= min(value['expires_at'], value['reevaluate_at'],
                                  current['expires_at'], current['reevaluate_at'])):
                raise ProviderDenied('Current content delivery policy expired.')
        try:
            admit_write()
        except Exception as exc:
            if not lapsed(exc):
                # A lapse (published freshness ending mid-turn, 2026-09-18) wrote nothing and the caller
                # retries the same request; any other refusal is final, and its entry says so.
                self._denied(ledger, pending)
            raise
        # ADR 0275: the entry commits with the write, so the turn's finish lists it only if it was stored.
        with ledger.delivery_entry(pending):
            result = effect()
        if operation == 'conversation.finish' and not closed:
            # _turn read or made this turn's open reservation for this call; no second read of it.
            self._close(turn, event, ledger, 'confirmed', checked=True)
        return result

    @_tenant_scoped
    def record(self, grant, operation, round_number, position, record_digest, *, effect, ledger):
        """Write one exact transcript or guard record inside the turn's reservation (ADR 0275).

        These records carry no visible-answer delivery policy. The turn reservation
        bounds the write before it happens, and its entry, with the exact content
        digest, commits in the write's own transaction.
        """
        if operation not in RECORD_OPERATIONS or not callable(effect):
            raise ProviderDenied('Invalid content record operation.')
        self._ledger_checked(ledger)
        identifier(grant['run'])
        identifier(grant['message'])
        if type(grant['generation']) is not int or grant['generation'] < 1:
            raise ProviderDenied('Invalid content record generation.')
        if (type(round_number) is not int or not 1 <= round_number <= MAX_ROUNDS
                or type(position) is not int or position < 0 or not hex_digest(record_digest)):
            raise ProviderDenied('Invalid content record operation.')
        turn, _event, closed = self._turn(grant)
        pending = self._pending(turn, operation, round_number, position, record_digest, None, closed)
        try:
            with ledger.delivery_entry(pending):
                return effect()
        except ProviderDenied as exc:
            if not lapsed(exc):
                # The write was refused; its entry says so, unless the write itself committed.
                self._denied(ledger, pending)
            raise

    @staticmethod
    def _ledger_checked(ledger):
        if not all(callable(getattr(ledger, name, None)) for name in
                   ('delivery_entry', 'delivery_denied', 'delivery_entries')):
            raise ProviderDenied('Trusted content delivery entries are unavailable.')

    @staticmethod
    def _pending(turn, operation, round_number, position, digest, result_digest, closed):
        return {'entry': f'{turn}:{operation}:{round_number}:{position}', 'turn': turn, 'operation': operation,
                'round': round_number, 'position': str(position), 'digest': digest,
                'result_digest': result_digest, 'budget': TURN_WRITE_BUDGET, 'closed': closed}

    @_tenant_scoped
    def keep_open(self, grant):
        """A round read moves an open turn's deadline as a write does.

        A delegated child's rounds write nothing to the content service, so a turn that delegated work for
        longer than the close margin was closed while it ran. A turn with no reservation yet stays without one.
        """
        identifier(grant['run'])
        identifier(grant['message'])
        self._turn(grant, reserve=False)

    def _turn(self, grant, *, reserve=True):
        """The turn's one reservation: made before its first write, then reused (ADR 0275 section 1).

        Returns the reservation request, its event, and whether the turn's finish is already stored.
        A write to a closed turn must match an entry that the turn already has.
        With ``reserve`` false, a turn with no reservation returns None and gets none.
        """
        request = turn_request(grant)
        deadline = float(grant['expires_at']) + TURN_CLOSE_MARGIN
        with self._turns_lock:
            cached = self._turns.get(request)
        if cached is not None:
            event, stored = cached
            if deadline >= stored + TURN_EXTEND_STEP:
                self._extend(request, event, deadline)
            return request, event, False
        # ADR 0276: a read takes a read transaction, not the write lock.
        row = self.turns.records.turn_row(request)
        if row is not None and row[4] is not None:
            return request, row[1], True
        if row is not None and deadline >= float(row[3]) + TURN_EXTEND_STEP:
            self._extend(request, row[1], deadline)
            return request, row[1], False
        if row is None and not reserve:
            return None
        if row is None:
            event = self._reserve(turn_reservation(self.records, {
                'request': request, 'owner': grant['owner'], 'run': grant['run'], 'generation': grant['generation'],
                'message': grant['message'], 'budget': TURN_WRITE_BUDGET}))
            with self.turns.transaction():
                self.turns.records.turn_insert(request, grant['owner']['tenant'], event, TURN_WRITE_BUDGET,
                                                      deadline, self.wall())
            stored = deadline
        else:
            event, stored = row[1], float(row[3])
        with self._turns_lock:
            self._turns[request] = (event, stored)
            while len(self._turns) > TURN_CACHE_LIMIT:
                self._turns.popitem(last=False)
        return request, event, False

    def _extend(self, request, event, deadline):
        """Move an open turn's deadline to its newest grant's; a turn maintenance already closed stays so."""
        with self.turns.transaction():
            self.turns.records.turn_extend(request, deadline)
        with self._turns_lock:
            self._turns[request] = (event, deadline)

    def _denied(self, ledger, pending):
        try:
            ledger.delivery_denied(pending)
        except ProviderDenied:
            pass  # The refused write stored nothing, and the turn's finish does not list it.

    def _close(self, turn, event, ledger, outcome, *, checked=False):
        """One finish with the exact entries of the turn (ADR 0275 section 3); a closed turn is left as it is.
        ``checked``: the caller knows the reservation is open. A recording sink answers the same finish
        again and refuses another one, and the update closes only an open turn."""
        if not checked:
            row = self.turns.records.turn_row(turn)
            if row is None or row[4] is not None:
                return
        for request in finish_requests(self.records, event, outcome, lambda: ledger.delivery_entries(turn)):
            if not audit_accepted(self.audit(request)):
                raise ProviderDenied('Content delivery audit outcome unavailable.')
        with self.turns.transaction():
            self.turns.records.turn_close(turn, self.wall())
        with self._turns_lock:
            self._turns.pop(turn, None)

    def close_expired(self, open_ledger, now=None, limit=32):
        """Finish the reservations of turns that ended with no terminal finish, after their deadline."""
        now = self.wall() if now is None else now
        rows = self.turns.records.turns_expired(now, limit)
        closed = 0
        for turn, tenant, event in rows:
            try:
                ledger = open_ledger(tenant)
                try:
                    finished = any(entry['operation'] == 'conversation.finish' and entry['outcome'] == 'confirmed'
                                   for entry in ledger.delivery_entries(turn))
                    with self._tenant_scope(tenant):
                        self._close(turn, event, ledger, 'confirmed' if finished else 'unknown')
                finally:
                    ledger.close()
                closed += 1
            except Exception:
                logging.getLogger(__name__).warning('Content delivery turn not closed yet: turn=%s', turn)
        return closed

    def append(self, grant, sequence, text, *, recheck, effect, recover, ledger, transcript=None):
        """Append once after the exact policy allows it and the turn is reserved.

        With ``transcript`` the one effect also stores that agent transcript
        record, so the policy input binds its round, position and digest.
        """
        if type(sequence) is not int or sequence < 0:
            raise ProviderDenied('Invalid content delivery sequence.')
        bounded_text(text, 16 * 1024)
        arguments = {'message': grant['message'], 'sequence': sequence, 'text': text}
        if transcript is not None:
            arguments['transcript'] = transcript
        return self._execute(
            grant, 'conversation.append', sequence, arguments,
            recheck=recheck, effect=effect, recover=recover, ledger=ledger)

    def finish(self, grant, outcome, *, recheck, effect, recover, ledger, corrected=_CORRECTION_ABSENT):
        """Finish once after the exact policy allows it and the turn is reserved."""
        if outcome not in {'completed', 'failed', 'canceled', 'round_limit'}:
            raise ProviderDenied('Invalid content delivery outcome.')
        payload = {'message': grant['message'], 'outcome': outcome}
        if corrected is not _CORRECTION_ABSENT:
            if outcome != 'round_limit' or type(corrected) is not bool:
                raise ProviderDenied('Invalid content delivery correction.')
            payload['corrected'] = corrected
        return self._execute(
            grant, 'conversation.finish', 'terminal', payload,
            recheck=recheck, effect=effect, recover=recover, ledger=ledger)
