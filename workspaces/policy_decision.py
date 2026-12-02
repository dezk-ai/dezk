"""Deterministic broker policy decisions and durable application evidence.

This module is an application guard and does not enforce a broker effect.
"""
from contextlib import contextmanager
import hashlib
import json
import math
import time

from .conversations import identifier
from .desktop_authority import canonical_bytes, digest_checked, identity_checked
from .admission_owner import owner_checked
from .firecracker import ProviderDenied
from .retention import PURGE_INTERVAL_SECONDS, RETENTION_SECONDS, RetainedLedger, ceiling_cadence, purge_at_ceiling
from .synchronized import LeafLock, ThreadLeafLock, synchronized


OPERATION_CLASSES = frozenset({
    'automation', 'computer-use', 'connector', 'delegation', 'file',
    'memory', 'model', 'session', 'shell', 'tool',
})
INPUT_FIELDS = {
    'schema', 'owner', 'generation', 'run', 'dispatch', 'request', 'operation_class',
    'operation', 'arguments_digest', 'destination_digest', 'audience_digest',
    'ceiling', 'ceiling_digest', 'required_capability', 'restriction_revision',
    'current_restriction_revision', 'policy_revisions', 'current_policy_revisions',
    'policy_effect', 'obligations', 'obligation_receipts', 'evaluated_at',
    'expires_at', 'reevaluate_at',
}
RECEIPT_FIELDS = {
    'obligation', 'binding_digest', 'source', 'source_digest',
    'valid_from', 'expires_at',
}
TERMINAL_OUTCOMES = frozenset({'denied', 'canceled', 'unknown', 'confirmed', 'failed'})
TERMINAL_FIELDS = {'state', 'result_digest', 'evidence_digest'}


def _digest(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def compile_terminal_outcome(*, state, result, evidence):
    """Compile bounded terminal result and evidence into a closed digest record."""
    if state not in TERMINAL_OUTCOMES:
        raise ProviderDenied('Invalid broker policy outcome.')
    if state in {'confirmed', 'failed'}:
        result_digest = _digest(result)
    else:
        if result is not None:
            raise ProviderDenied('Invalid broker policy outcome.')
        result_digest = None
    return {
        'state': state,
        'result_digest': result_digest,
        'evidence_digest': _digest(evidence),
    }


def _revisions(value):
    if (not isinstance(value, dict) or not value or len(value) > 64
            or any(not isinstance(name, str) or not name for name in value)
            or any(type(revision) is not int or revision < 0
                   for revision in value.values())):
        raise ProviderDenied('Invalid broker policy revisions.')
    for name in value:
        try:
            identity_checked(name)
        except (TypeError, ValueError) as exc:
            raise ProviderDenied('Invalid broker policy revisions.') from exc
    return json.loads(canonical_bytes(value))


def _time(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ProviderDenied('Invalid broker policy time.')
    return value


def _check_receipts(value):
    receipts = value['obligation_receipts']
    if not isinstance(receipts, list) or len(receipts) > 64:
        raise ProviderDenied('Invalid broker obligation receipts.')
    receipt_obligations = []
    for receipt in receipts:
        if not isinstance(receipt, dict) or set(receipt) != RECEIPT_FIELDS:
            raise ProviderDenied('Invalid broker obligation receipt.')
        try:
            identity_checked(receipt['obligation'])
            identity_checked(receipt['source'])
            digest_checked(receipt['binding_digest'])
            digest_checked(receipt['source_digest'])
        except (TypeError, ValueError) as exc:
            raise ProviderDenied('Invalid broker obligation receipt.') from exc
        _time(receipt['valid_from'])
        _time(receipt['expires_at'])
        if (receipt['obligation'] not in value['obligations']
                or not receipt['valid_from'] < receipt['expires_at']):
            raise ProviderDenied('Invalid broker obligation receipt.')
        receipt_obligations.append(receipt['obligation'])
    if len(receipt_obligations) != len(set(receipt_obligations)):
        raise ProviderDenied('Conflicting broker obligation receipts.')
    return receipts


def compile_policy_input(*, owner, generation, run, dispatch, request, operation_class,
                         operation, arguments, destination, audience, ceiling,
                         required_capability, restriction_revision,
                         current_restriction_revision, policy_revisions,
                         current_policy_revisions, policy_effect, obligations=(),
                         obligation_receipts=(), evaluated_at, expires_at,
                         reevaluate_at):
    """Compile trusted exact values into one closed deterministic policy input."""
    owner = json.loads(owner_checked(owner))
    identifier(run)
    identifier(dispatch)
    identifier(request)
    if type(generation) is not int or generation < 1:
        raise ProviderDenied('Invalid broker workspace generation.')
    if operation_class not in OPERATION_CLASSES:
        raise ProviderDenied('Unsupported broker operation class.')
    try:
        if (not isinstance(operation, str) or not 1 <= len(operation) <= 128
                or any(not (char.isascii() and (char.isalnum() or char in '._-'))
                       for char in operation)):
            raise ValueError
        identity_checked(required_capability)
    except (TypeError, ValueError) as exc:
        raise ProviderDenied('Invalid broker operation.') from exc
    if (not isinstance(ceiling, (list, tuple)) or not ceiling
            or list(ceiling) != sorted(set(ceiling))):
        raise ProviderDenied('Invalid frozen broker ceiling.')
    for capability in ceiling:
        try:
            identity_checked(capability)
        except (TypeError, ValueError) as exc:
            raise ProviderDenied('Invalid frozen broker ceiling.') from exc
    if (type(restriction_revision) is not int or restriction_revision < 0
            or type(current_restriction_revision) is not int
            or current_restriction_revision < 0):
        raise ProviderDenied('Invalid broker restriction revision.')
    policy_revisions = _revisions(policy_revisions)
    current_policy_revisions = _revisions(current_policy_revisions)
    if policy_effect not in {'allow', 'deny'}:
        raise ProviderDenied('Invalid broker policy effect.')
    if (not isinstance(obligations, (list, tuple)) or len(obligations) > 64
            or list(obligations) != sorted(set(obligations))):
        raise ProviderDenied('Invalid broker obligations.')
    for obligation in obligations:
        try:
            identity_checked(obligation)
        except (TypeError, ValueError) as exc:
            raise ProviderDenied('Invalid broker obligations.') from exc
    evaluated_at = _time(evaluated_at)
    expires_at = _time(expires_at)
    reevaluate_at = _time(reevaluate_at)
    if expires_at <= 0 or reevaluate_at <= 0 or reevaluate_at > expires_at:
        raise ProviderDenied('Invalid broker policy validity interval.')
    value = {
        'schema': 1, 'owner': owner, 'generation': generation, 'run': run,
        'dispatch': dispatch, 'request': request, 'operation_class': operation_class,
        'operation': operation, 'arguments_digest': _digest(arguments),
        'destination_digest': _digest(destination), 'audience_digest': _digest(audience),
        'ceiling': list(ceiling), 'ceiling_digest': _digest(list(ceiling)),
        'required_capability': required_capability,
        'restriction_revision': restriction_revision,
        'current_restriction_revision': current_restriction_revision,
        'policy_revisions': policy_revisions,
        'current_policy_revisions': current_policy_revisions,
        'policy_effect': policy_effect, 'obligations': list(obligations),
        'obligation_receipts': list(obligation_receipts),
        'evaluated_at': evaluated_at, 'expires_at': expires_at,
        'reevaluate_at': reevaluate_at,
    }
    canonical = json.loads(canonical_bytes(value))
    _check_receipts(canonical)
    return canonical


def obligation_binding_digest(value, obligation):
    """Bind one satisfaction receipt to the exact governed action and policy."""
    checked = validate_policy_input(value, validate_receipts=False)
    if obligation not in checked['obligations']:
        raise ProviderDenied('Unknown broker obligation.')
    binding = {key: checked[key] for key in (
        'owner', 'generation', 'run', 'dispatch', 'request', 'operation_class', 'operation',
        'arguments_digest', 'destination_digest', 'audience_digest', 'ceiling_digest',
        'required_capability', 'restriction_revision', 'current_restriction_revision',
        'policy_revisions', 'current_policy_revisions', 'policy_effect',
        'evaluated_at', 'expires_at', 'reevaluate_at')}
    binding['obligation'] = obligation
    return _digest(binding)


def validate_policy_input(value, *, validate_receipts=True):
    """Validate and canonicalize one closed policy input."""
    if not isinstance(value, dict) or set(value) != INPUT_FIELDS or value.get('schema') != 1:
        raise ProviderDenied('Invalid broker policy input.')
    canonical = json.loads(canonical_bytes(value))
    base = compile_policy_input(
        owner=canonical['owner'], generation=canonical['generation'],
        run=canonical['run'], dispatch=canonical['dispatch'], request=canonical['request'],
        operation_class=canonical['operation_class'], operation=canonical['operation'],
        arguments={'digest': canonical['arguments_digest']},
        destination={'digest': canonical['destination_digest']},
        audience={'digest': canonical['audience_digest']}, ceiling=canonical['ceiling'],
        required_capability=canonical['required_capability'],
        restriction_revision=canonical['restriction_revision'],
        current_restriction_revision=canonical['current_restriction_revision'],
        policy_revisions=canonical['policy_revisions'],
        current_policy_revisions=canonical['current_policy_revisions'],
        policy_effect=canonical['policy_effect'], obligations=canonical['obligations'],
        obligation_receipts=(), evaluated_at=canonical['evaluated_at'],
        expires_at=canonical['expires_at'], reevaluate_at=canonical['reevaluate_at'])
    for name in ('arguments_digest', 'destination_digest', 'audience_digest'):
        try:
            digest_checked(canonical[name])
        except (TypeError, ValueError) as exc:
            raise ProviderDenied('Invalid broker request digest.') from exc
        base[name] = canonical[name]
    if base['ceiling_digest'] != canonical['ceiling_digest']:
        raise ProviderDenied('Conflicting frozen broker ceiling.')
    receipts = canonical['obligation_receipts']
    if not isinstance(receipts, list) or len(receipts) > 64:
        raise ProviderDenied('Invalid broker obligation receipts.')
    base['obligation_receipts'] = receipts
    if validate_receipts:
        _check_receipts(base)
    return base


def _decision(value, decision, reasons):
    obligations = value.get('obligations', [])
    if (not isinstance(obligations, list)
            or any(not isinstance(item, str) for item in obligations)):
        obligations = []
    expires_at = value.get('expires_at', 0)
    reevaluate_at = value.get('reevaluate_at', 0)
    if type(expires_at) not in (int, float) or not math.isfinite(expires_at):
        expires_at = 0
    if type(reevaluate_at) not in (int, float) or not math.isfinite(reevaluate_at):
        reevaluate_at = 0
    body = {
        'schema': 1, 'decision': decision, 'reason_codes': sorted(set(reasons)),
        'obligations': obligations,
        'policy_input_digest': _digest(value), 'expires_at': expires_at,
        'reevaluate_at': reevaluate_at,
    }
    return {**body, 'result_digest': _digest(body)}


def evaluate_policy(value):
    """Return a byte-stable allow or deny without reading ambient state."""
    try:
        value = validate_policy_input(value)
    except ProviderDenied:
        try:
            invalid = json.loads(canonical_bytes(value))
            if not isinstance(invalid, dict):
                invalid = {'invalid': invalid}
        except Exception:
            invalid = {'invalid': True}
        return _decision(invalid, 'deny', ['invalid-input'])
    reasons = []
    if value['restriction_revision'] != value['current_restriction_revision']:
        reasons.append('stale-restriction')
    if value['policy_revisions'] != value['current_policy_revisions']:
        reasons.append('stale-policy')
    if value['evaluated_at'] >= value['expires_at']:
        reasons.append('expired')
    if value['evaluated_at'] >= value['reevaluate_at']:
        reasons.append('revalidation-required')
    if value['required_capability'] not in value['ceiling']:
        reasons.append('capability-denied')
    if value['policy_effect'] != 'allow':
        reasons.append('policy-deny')
    satisfied = set()
    for receipt in value['obligation_receipts']:
        obligation = receipt['obligation']
        if (obligation in value['obligations']
                and receipt['binding_digest'] == obligation_binding_digest(value, obligation)
                and receipt['valid_from'] <= value['evaluated_at'] < receipt['expires_at']):
            satisfied.add(obligation)
    if set(value['obligations']) != satisfied:
        reasons.append('obligation-unsatisfied')
    if reasons:
        return _decision(value, 'deny', reasons)
    return _decision(value, 'allow', ['allowed'])


def _stored_policy_input(value):
    """Compact local storage only; decision and replay bindings keep their shape."""
    stored = {**value, 'schema': 2}
    dispatch = stored.pop('dispatch')
    if dispatch != stored['run']:
        stored['lineage'] = dispatch
    return canonical_bytes(stored).decode('ascii')


class _Written:
    """A row read in this write transaction, with the fields that its update wrote. Every policy
    records class stores the given values as they are, so no read after the update is needed."""
    def __init__(self, row, **written):
        self.row, self.written = row, written

    def __getitem__(self, key):
        return self.written[key] if key in self.written else self.row[key]


def _one(changed):
    """An update must change the one row it read, or the answer would not be the stored record."""
    if changed != 1:
        raise ProviderDenied('Broker policy decision unavailable.')


def _retained_policy_input(row):
    """Read old or compact rows without changing historical decision digests."""
    try:
        value = json.loads(row['policy_input'])
        if isinstance(value, dict) and type(value.get('schema')) is int and value['schema'] == 2:
            fields = INPUT_FIELDS - {'dispatch'}
            if set(value) not in (fields, fields | {'lineage'}):
                raise ValueError
            if 'lineage' in value and value['lineage'] == value['run']:
                raise ValueError
            dispatch = value.pop('lineage', value['run'])
            value.update(schema=1, dispatch=dispatch)
        value = validate_policy_input(value)
        if value['request'] != row['request'] or _digest(value) != row['policy_input_digest']:
            raise ValueError
        return value
    except (ValueError, TypeError, KeyError) as exc:
        raise ProviderDenied('Invalid retained broker policy input.') from exc


class PolicyDecisionStore(RetainedLedger):
    """Reserve and retain exact policy decisions and terminal audit evidence.

    The window and the purge interval are those of the records: the content delivery policy
    records name the shorter ones of the ADR 0078 amendment of 2026-11-11; the controller, model
    worker, browser and fixture records keep a day and an hourly purge."""

    @property
    def purge_interval(self):
        return getattr(self.records, 'purge_interval', PURGE_INTERVAL_SECONDS)

    @classmethod
    def from_records(cls,records,*,capacity=4096):
        result=cls.__new__(cls)
        result.db=None;result.records=records;result.capacity=capacity
        # ADR 0276: records with a transaction for each thread let threads run at the same time.
        result.lock=(ThreadLeafLock if getattr(records,'concurrent',False) else LeafLock)('policy')
        if type(capacity) is not int or capacity<1 or records.policy_capacity()!=capacity:
            records.close();raise ProviderDenied('Policy audit configuration changed.')
        result.maintain()
        return result

    @synchronized
    def close(self):
        self.records.close()

    def _purge(self, now):
        """Inside the caller's transaction: a finished decision past the
        window goes, with the delivery attempt the content broker keeps
        beside it; a reserved or decided one stays, since a broker recovering
        an effect reads its retained input (ADR 0078, and its amendment of
        2026-11-11 for the content delivery policy records)."""
        cutoff = float(now) - getattr(self.records, 'retention_seconds', RETENTION_SECONDS)
        purged = self.records.policy_purge(cutoff)
        # ADR 0275: a closed delivery turn goes with the decisions of its window.
        turn_purge = getattr(self.records, 'turn_purge', None)
        return purged + (turn_purge(cutoff) if turn_purge is not None else 0)

    def purge(self, now=None):
        now = time.time() if now is None else now
        with self.transaction():
            return self._purge(now)

    def _capacity_available(self):
        """Inside a write transaction: purge before the ceiling refuses. The records that purge at their
        ceiling (ADR 0078 amendment) check it at the cadence of ADR 0227; the others at each write."""
        oldest = getattr(self.records, 'policy_purge_oldest', None)
        if oldest is None:
            return self._ceiling_available(None)
        cadence = ceiling_cadence(self, getattr(self.records, 'ledger_key', None))
        if not cadence.due(self.capacity):
            return True
        return cadence.checked(self._ceiling_available(oldest))

    def _ceiling_available(self, oldest):
        probe = getattr(self.records, 'policy_capacity_available', None)
        available = (lambda: probe(self.capacity)) if probe is not None else (
            lambda: self.records.policy_count() < self.capacity)
        if available():
            return True
        self._purge(time.time())
        if available():
            return True
        # ADR 0078 amendment "purge at the ceiling": only the records of the content delivery policy
        # and the controller admission decisions name it; the others still refuse.
        if oldest is None:
            return False
        purge_at_ceiling(getattr(self.records, 'ledger_name', type(self.records).__name__), self.capacity, oldest)
        return available()

    @synchronized
    def policy_input(self, request):
        """Return one retained trusted input for broker crash recovery."""
        identifier(request)
        row = self.records.policy_row(request)
        if row is None:
            raise ProviderDenied('Broker policy decision unavailable.')
        return _retained_policy_input(row)

    @synchronized
    def find_policy_input(self, request):
        """Return a retained input or None without masking corrupt evidence."""
        identifier(request)
        row = self.records.policy_row(request)
        if row is None:
            return None
        return _retained_policy_input(row)

    @synchronized
    def inspect(self, request):
        """Return the closed durable policy record for trusted coordination."""
        identifier(request)
        row = self.records.policy_row(request)
        if row is None:
            raise ProviderDenied('Broker policy decision unavailable.')
        return self._public(row)

    @contextmanager
    def transaction(self):
        # The lock spans the transaction: no other thread's statement lands
        # between BEGIN and COMMIT on this connection.
        with self.lock:
            with self.records.transaction():
                yield

    @staticmethod
    def _checked_input(request, value):
        identifier(request)
        value = validate_policy_input(value)
        if value['request'] != request:
            raise ProviderDenied('Conflicting broker policy request.')
        return value, _stored_policy_input(value), _digest(value)

    def _reserve_in(self, request, value, encoded, digest):
        """Inside the caller's write transaction."""
        row = self.records.policy_row(request)
        if row is not None:
            if canonical_bytes(_retained_policy_input(row)) != canonical_bytes(value):
                raise ProviderDenied('Conflicting broker policy reservation.')
            return row
        if not self._capacity_available():
            raise ProviderDenied('Broker policy audit capacity unavailable.')
        self.records.policy_insert((request, encoded, digest, time.time()))
        return self.records.policy_row(request)

    @synchronized
    def reserve(self, request, value):
        value, encoded, digest = self._checked_input(request, value)
        # This store is opened in-process by the dispatcher and the content
        # broker, with no serving loop to call the hourly hook; a write is.
        self.maintain()
        with self.transaction():
            return self._public(self._reserve_in(request, value, encoded, digest))

    @synchronized
    def decide(self, request, value):
        """Reserve capacity and record only the locally recomputed decision."""
        return self.record(request, value)

    @synchronized
    def record(self, request, value, supplied=None):
        """Reserve and record the decision in one write transaction (ADR 0276 section 3)."""
        value, encoded_input, digest = self._checked_input(request, value)
        decision = evaluate_policy(value)
        if supplied is not None and supplied != decision:
            raise ProviderDenied('Conflicting broker policy decision.')
        encoded = canonical_bytes(decision).decode('ascii')
        self.maintain()
        with self.transaction():
            row = self._reserve_in(request, value, encoded_input, digest)
            if row['state'] == 'reserved':
                _one(self.records.policy_decide((encoded, decision['result_digest'], request)))
                row = _Written(row, decision=encoded, result_digest=decision['result_digest'], state='decided')
            elif (row['decision'], row['result_digest']) != (
                    encoded, decision['result_digest']):
                raise ProviderDenied('Conflicting broker policy decision.')
            return self._public(row)

    @synchronized
    def finish(self, request, value, outcome):
        identifier(request)
        if (not isinstance(outcome, dict) or set(outcome) != TERMINAL_FIELDS
                or outcome.get('state') not in TERMINAL_OUTCOMES):
            raise ProviderDenied('Invalid broker policy outcome.')
        state = outcome['state']
        try:
            digest_checked(outcome['evidence_digest'])
            if outcome['result_digest'] is not None:
                digest_checked(outcome['result_digest'])
        except (TypeError, ValueError) as exc:
            raise ProviderDenied('Invalid broker policy outcome.') from exc
        if ((state in {'confirmed', 'failed'}) !=
                (outcome['result_digest'] is not None)):
            raise ProviderDenied('Invalid broker policy outcome.')
        encoded_outcome = canonical_bytes(outcome).decode('ascii')
        value = validate_policy_input(value)
        with self.transaction():
            row = self.records.policy_row(request)
            if (row is None or row['state'] == 'reserved'
                    or canonical_bytes(_retained_policy_input(row)) != canonical_bytes(value)):
                raise ProviderDenied('Broker policy decision unavailable.')
            decision = json.loads(row['decision'])
            if decision['decision'] == 'deny' and state != 'denied':
                raise ProviderDenied('Denied broker policy cannot record an effect.')
            if row['state'] == 'finished' and row['outcome'] != encoded_outcome:
                prior = json.loads(row['outcome'])
                if prior['state'] == 'unknown' and state in {'confirmed', 'failed'}:
                    _one(self.records.policy_outcome((encoded_outcome, request)))
                else:
                    raise ProviderDenied('Conflicting broker policy outcome.')
            if row['state'] == 'decided':
                _one(self.records.policy_finish((encoded_outcome, request)))
            return self._public(_Written(row, outcome=encoded_outcome, state='finished'))

    @staticmethod
    def _public(row):
        return {
            'request': row['request'], 'policy_input_digest': row['policy_input_digest'],
            'decision': json.loads(row['decision']) if row['decision'] else None,
            'state': row['state'],
            'outcome': json.loads(row['outcome']) if row['outcome'] else None,
        }
