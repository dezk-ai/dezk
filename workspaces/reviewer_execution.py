"""Durable, single-evaluation reviewer core with injected host-only transport.

This application guard grants no action authority. Its private ledger reserves
audit capacity and the review token budget together before effects; the
review model transport lives in `review_model`.
"""
from copy import deepcopy
import json
import threading

from .alignment import _bounded_digest, _digest_result, default_context, verify_result
from .firecracker import ProviderDenied
from .reviewer_store_contract import ReviewOperation as Op
from .reviewer_transport import REQUEST_LIMIT, RESPONSE_LIMIT, _binding, _digest, _encode, _request_checked


def profile_checked(value):
    if type(value) is not dict or set(value) != {'endpoint', 'model', 'instructions', 'max_output_tokens'}:
        raise ValueError('Invalid trusted reviewer profile.')
    if any(type(value[key]) is not str or not value[key] or len(value[key].encode()) > 65536
           for key in ('endpoint', 'model', 'instructions')):
        raise ValueError('Invalid trusted reviewer routing.')
    if type(value['max_output_tokens']) is not int or not 1 <= value['max_output_tokens'] <= 4096:
        raise ValueError('Invalid reviewer output limit.')
    return deepcopy(value)

# ADR 0083 amendment 2026-10-02: review tokens are reserved against a review
# budget of their own, never the bot model budget. A run's reviews share this
# many tokens unless the reviewer configuration names another bound.
DEFAULT_REVIEW_TOKEN_BUDGET = 2_000_000


class ReviewBudgetExhausted(ProviderDenied):
    """The review token budget cannot cover one more model request."""


def review_token_budget(value=None):
    """The configured review token budget, or the default when none is named."""
    if value is None:
        return DEFAULT_REVIEW_TOKEN_BUDGET
    if type(value) is not int or not 0 <= value < 2**53:
        raise ProviderDenied('Invalid review token budget.')
    return value


def unavailable_result(request, reason):
    """The closed result of a review that could not be answered validly:
    `hold` when required and `unavailable` when advisory, never `pass`."""
    mode = request['mode']
    if mode not in ('required', 'advisory') or type(reason) is not str or not reason:
        raise ValueError('Invalid unavailable review.')
    return _digest_result(
        default_context(request['statement'])['version'],
        _bounded_digest(request['subject'], request['content'], request['operation']),
        decision='hold' if mode == 'required' else 'unavailable', mode=mode, reason=reason)


class ReviewerExecutionLedger:
    """Review accounting over checked PostgreSQL reviewer records.

    ADR 0198: there is no SQLite reviewer ledger to fall back to.
    Tests pass the in-process double of ``reviewer_store_memory``.
    """
    def __init__(self, records, *, binding, profile, usage_sink=None):
        if usage_sink is not None and not callable(usage_sink):
            raise ValueError('Invalid reviewer usage sink.')
        self.binding, self.profile = _binding(binding), profile_checked(profile)
        self.usage_sink = usage_sink
        # Optional call observer supplied on the usage sink; registers its own statements on these records.
        self.observer = getattr(usage_sink, 'review_observer', None)
        self.records = records
        try:
            records.check_profile(_digest({'binding': self.binding, 'profile': self.profile}),
                                  performance_enabled=self.observer is not None)
            if self.observer is not None:
                records.admit(self.observer.operations)
        except BaseException:
            records.close()
            raise

    @classmethod
    def from_records(cls, records, *, binding, profile, usage_sink=None):
        return cls(records, binding=binding, profile=profile, usage_sink=usage_sink)

    def close(self):
        self.records.close()

    def project_usage(self,nonce):
        if self.usage_sink is None:return
        with self.records.transaction(readonly=True):
            state,usage,reserved,terminal=self.records.execute(Op.USAGE,(nonce,)).fetchone()
            if reserved==0:return
            extra=self.observer.projected(self.records,nonce) if self.observer is not None else {}
        reported = json.loads(usage) if usage is not None else None
        answer = self.usage_sink(nonce,state if terminal else 'reserved',reported,**extra)
        # A sink may record on these records that it took the terminal usage of the review.
        acknowledge = getattr(self.usage_sink, 'acknowledge', None)
        if terminal and answer is True and acknowledge is not None:
            acknowledge(self.records, binding=self.binding, nonce=nonce, outcome=state, usage=reported)

    def reserve(self,request,reserve):
        if type(reserve) is not int or not 1<=reserve<2**63:
            raise ProviderDenied('Invalid reviewer budget reservation.')
        digest,nonce=_digest(request),request['nonce']
        replay=None
        with self.records.transaction():
            row=self.records.execute(Op.REPLAY,(nonce,)).fetchone()
            if row is not None:
                if row[0]!=digest:raise ProviderDenied('Reviewer request conflicts.')
                if row[1] not in ('completed','denied') or row[2] is None:
                    raise ProviderDenied('Reviewer attempt cannot be replayed.')
                replay=json.loads(row[2])
            else:
                available,capacity=self.records.execute(Op.ACCOUNT).fetchone()
                if self.records.execute(Op.COUNT).fetchone()[0]>=capacity:
                    raise ProviderDenied('Reviewer audit or budget capacity unavailable.')
                if available<reserve:raise ReviewBudgetExhausted('Review token budget exhausted.')
                self.records.execute(Op.CHARGE,(reserve,))
                self.records.execute(Op.RESERVE,(nonce,digest,reserve,reserve))
                if self.observer is not None:self.observer.bind(self.records,nonce)
        if replay is not None:
            self.project_usage(nonce)
            return replay
        try:
            self.project_usage(nonce)
        except BaseException:
            # A failed usage reservation never admits a provider request.
            # Finishing the unattempted nonce returns the reserved budget.
            try:self.finish(request,'denied')
            except Exception:pass
            raise
        return None

    def exhausted(self,request,result):
        with self.records.transaction():
            capacity=self.records.execute(Op.CAPACITY).fetchone()[0]
            if (self.records.execute(Op.NONCE_COUNT,(request['nonce'],)).fetchone()[0]
                    or self.records.execute(Op.COUNT).fetchone()[0]>=capacity):
                raise ProviderDenied('Reviewer audit or budget capacity unavailable.')
            self.records.execute(Op.EXHAUSTED,(request['nonce'],_digest(request),_encode(result).decode(),
                _encode({'input_tokens':0,'output_tokens':0}).decode()))

    def review_usage(self):
        reviews=input_tokens=output_tokens=charged=0
        with self.records.transaction(readonly=True):
            for usage,cost in self.records.execute(Op.USAGE_TOTALS):
                reviews+=1;charged+=cost
                if usage is not None:
                    value=json.loads(usage)
                    input_tokens+=value['input_tokens'];output_tokens+=value['output_tokens']
            remaining=self.records.execute(Op.BALANCE).fetchone()[0]
        return dict(reviews=reviews,input_tokens=input_tokens,output_tokens=output_tokens,charged=charged,remaining=remaining)

    def attempt(self,request):
        # Commit uncertainty before the injected effect. Restart cannot replay it.
        with self.records.transaction():
            changed=self.records.execute(Op.ATTEMPT,(request['nonce'],_digest(request))).rowcount
            if changed!=1:raise ProviderDenied('Reviewer attempt is unavailable.')

    def finish(self,request,outcome,*,result=None,usage=None,observation=None):
        if outcome not in {'completed','denied','failed','unknown'}:
            raise ValueError('Invalid reviewer terminal outcome.')
        with self.records.transaction():
            row=self.records.execute(Op.FINISH_ROW,(request['nonce'],_digest(request))).fetchone()
            if row is None or row[2]!=0 or row[0] not in ('reserved','unknown'):
                raise ProviderDenied('Reviewer terminal outcome conflicts.')
            if row[0]=='reserved' and (outcome!='denied' or usage is not None or result is not None):
                raise ProviderDenied('Reviewer effect was not admitted.')
            charge=0 if row[0]=='reserved' else row[1] if usage is None else sum(usage.values())
            if not 0<=charge<=row[1]:raise ProviderDenied('Reviewer accounting exceeds reservation.')
            self.records.execute(Op.REFUND,(row[1]-charge,))
            self.records.execute(Op.FINISH,(outcome,charge,None if result is None else _encode(result).decode(),
                None if usage is None else _encode(usage).decode(),request['nonce']))
            if observation is not None:
                if self.observer is None:raise ProviderDenied('Reviewer call observation conflicts.')
                self.observer.record(self,request,observation)
        self.project_usage(request['nonce'])


class GovernedReviewerEvaluator:
    def __init__(self, ledger, *, transport, authorize):
        if not isinstance(ledger, ReviewerExecutionLedger) or not callable(transport) or not callable(authorize):
            raise ValueError('Governed reviewer dependencies unavailable.')
        self.ledger, self.transport, self.authorize = ledger, transport, authorize
        self._active = threading.Lock()

    def __call__(self, *args, **kwargs):
        raise ProviderDenied('Exact reviewer request envelope required.')

    def evaluate_request(self, request):
        if not self._active.acquire(blocking=False):
            raise ProviderDenied('Recursive or concurrent reviewer evaluation denied.')
        try:
            request = deepcopy(_request_checked(request, self.ledger.binding))
            raw = _encode(request)
            if len(raw) > REQUEST_LIMIT or self.authorize(deepcopy(request)) is not True:
                raise ProviderDenied('Reviewer request unavailable.')
            profile = self.ledger.profile
            input_bound = len(raw) + len(profile['instructions'].encode()) + 1024
            reserve = input_bound + profile['max_output_tokens']
            try:
                retained = self.ledger.reserve(request, reserve)
            except ReviewBudgetExhausted:
                # ADR 0083: an exhausted review budget fails the review as
                # `hold` or `unavailable`; it never borrows from the bot budget.
                result = unavailable_result(request, 'The review token budget is exhausted.')
                self.ledger.exhausted(request, result)
                return result
            if retained is not None:
                return retained
            try:
                if self.authorize(deepcopy(request)) is not True:
                    raise ProviderDenied('Reviewer authority ended before evaluation.')
            except Exception:
                self.ledger.finish(request, 'denied')
                raise
            self.ledger.attempt(request)
            try:
                reply = self.transport(deepcopy(profile), deepcopy(request),
                                       input_token_limit=input_bound,
                                       output_token_limit=profile['max_output_tokens'])
                if (type(reply) is not dict or set(reply) != {'request_digest', 'outcome', 'result', 'usage'}
                        or reply['request_digest'] != _digest(request)
                        or reply['outcome'] not in ('completed', 'failed')
                        or len(_encode(reply)) > RESPONSE_LIMIT):
                    raise ValueError('Reviewer provider result conflicts.')
                usage = reply['usage']
                if (type(usage) is not dict or set(usage) != {'input_tokens', 'output_tokens'}
                        or any(type(value) is not int or value < 0 for value in usage.values())
                        or usage['input_tokens'] > input_bound
                        or usage['output_tokens'] > profile['max_output_tokens']):
                    raise ValueError('Reviewer usage conflicts.')
                result = reply['result']
                if reply['outcome'] == 'failed':
                    if result is not None:
                        raise ValueError('Failed reviewer returned a result.')
                    outcome = 'failed'
                else:
                    if (not verify_result(result, request['statement'], subject=request['subject'],
                                          content=request['content'], operation=request['operation'])
                            or result['mode'] != request['mode']):
                        raise ValueError('Reviewer result binding denied.')
                    outcome = 'completed' if result['decision'] == 'pass' else 'denied'
            except BaseException:
                self.ledger.finish(request, 'unknown', observation=self.call_observation())
                raise
            self.ledger.finish(request, outcome, result=result, usage=usage, observation=self.call_observation())
            if outcome == 'failed' or self.authorize(deepcopy(request)) is not True:
                raise ProviderDenied('Reviewer result unavailable.')
            return result
        finally:
            self._active.release()

    def call_observation(self):
        """Return the observer's record for this review's model call, or None."""
        observer = self.ledger.observer
        return None if observer is None else observer.observation(self.transport)
