"""In-process test double of the PostgreSQL reviewer records.

It keeps one run account in process memory, with the operations of
``reviewer_store_postgresql``. It is not a store, has no durability and is
never a runtime fallback: a live reviewer refuses without PostgreSQL.
"""
from contextlib import contextmanager
from copy import deepcopy

from .firecracker import ProviderDenied
from .model_ledger_shapes import AuditRows
from .reviewer_store_contract import ReviewOperation as Op
from .reviewer_transport import _binding, _digest

REFUSAL = 'Reviewer storage unavailable or conflicting.'


class MemoryReviewerAccount:
    """One run account; a new records object over it stands for a restart."""

    def __init__(self, binding, profile, *, budget, capacity, performance_enabled=False):
        from .reviewer_execution import profile_checked
        self.identity = _digest({'binding': _binding(binding), 'profile': profile_checked(profile)})
        self.available, self.capacity = budget, capacity
        self.performance_enabled = performance_enabled
        self.reviews = {}
        self.fail_writes = False
        self.provenance = None

    def records(self):
        return MemoryReviewerRecords(self)

    def first(self, *fields):
        """The named fields of the oldest review, as a tuple."""
        row = next(iter(self.reviews.values()))
        return tuple(row[field] for field in fields)


class MemoryReviewerFactory:
    """Stands for ``ReviewerConnectionFactory``: one account for each run identity."""

    def __init__(self, *_profile):
        self.accounts = {}

    def open_backend(self, *, binding, model_profile, budget, capacity, performance_enabled):
        account = MemoryReviewerAccount(binding, model_profile, budget=budget, capacity=capacity,
                                        performance_enabled=performance_enabled)
        return self.accounts.setdefault(account.identity, account).records()

    def account(self, binding, profile):
        return self.accounts[MemoryReviewerAccount(binding, profile, budget=0, capacity=0).identity]

    def close(self):
        pass


class MemoryReviewerRecords:
    # The double stands for the record operations, not for a stored schema, so it names no schema version (formerly
    # version 1); a reader of a store's version takes it as a store without stored acknowledgements.

    def __init__(self, account):
        self.account, self.active, self.closed = account, None, False
        self.extensions = ()

    def check_execution_provenance(self, provenance):
        """The PostgreSQL records compare the call's provenance with the one that the allocation stored. This double
        has no allocation, so it keeps the call."""
        self.account.provenance = provenance

    def check_profile(self, identity, *, performance_enabled):
        if (identity, performance_enabled) != (self.account.identity, self.account.performance_enabled):
            raise ProviderDenied(REFUSAL)

    def admit(self, operations):
        """As the PostgreSQL records: an extension's closed statements, which answer here through their own
        ``in_memory`` over the review rows."""
        if not self.account.performance_enabled or not callable(getattr(operations, 'in_memory', None)):
            raise ProviderDenied(REFUSAL)
        self.extensions = (*self.extensions, operations)

    @contextmanager
    def transaction(self, *, readonly=False):
        if self.closed or self.active is not None:
            raise ProviderDenied(REFUSAL)
        saved = deepcopy((self.account.available, self.account.reviews))
        self.active = readonly
        try:
            yield
        except BaseException:
            self.account.available, self.account.reviews = saved
            raise
        finally:
            self.active = None

    def execute(self, operation, parameters=()):
        extension = next((kind for kind in self.extensions if isinstance(operation, kind)), None)
        if self.active is None or not isinstance(operation, Op) and extension is None:
            raise ProviderDenied(REFUSAL)
        account, reviews = self.account, self.account.reviews
        if extension is not None:
            if not operation.value.startswith('SELECT') and (self.active or account.fail_writes):
                raise ProviderDenied(REFUSAL)
            rows, count = extension.in_memory(reviews, operation, parameters)
            return AuditRows(rows, count)
        rows = None
        if operation in (Op.REPLAY, Op.USAGE, Op.NONCE_COUNT):
            row = reviews.get(parameters[0])
            fields = {Op.REPLAY: ('digest', 'state', 'result'),
                      Op.USAGE: ('state', 'usage', 'reserved', 'terminal')}.get(operation)
            if operation is Op.NONCE_COUNT:
                rows = [(int(row is not None),)]
            else:
                rows = [] if row is None else [tuple(row[field] for field in fields)]
        elif operation is Op.ACCOUNT:
            rows = [(account.available, account.capacity)]
        elif operation is Op.CAPACITY:
            rows = [(account.capacity,)]
        elif operation is Op.COUNT:
            rows = [(len(reviews),)]
        elif operation is Op.USAGE_TOTALS:
            rows = [(row['usage'], row['charged']) for row in reviews.values()]
        elif operation is Op.BALANCE:
            rows = [(account.available,)]
        elif operation is Op.FINISH_ROW:
            row = reviews.get(parameters[0])
            rows = [] if row is None or row['digest'] != parameters[1] else [
                (row['state'], row['reserved'], row['terminal'])]
        if rows is not None:
            return AuditRows(rows, len(rows))
        if self.active or account.fail_writes:
            raise ProviderDenied(REFUSAL)
        return AuditRows([], self._write(operation, parameters))

    def _write(self, operation, parameters):
        account, reviews = self.account, self.account.reviews
        if operation in (Op.CHARGE, Op.REFUND):
            available = account.available + (parameters[0] if operation is Op.REFUND else -parameters[0])
            if available < 0:
                raise ProviderDenied(REFUSAL)
            account.available = available
            return 1
        if operation in (Op.RESERVE, Op.EXHAUSTED):
            nonce, digest = parameters[:2]
            if nonce in reviews:
                raise ProviderDenied(REFUSAL)
            row = dict(digest=digest, state='reserved', reserved=parameters[2], charged=parameters[3],
                       result=None, usage=None, terminal=0)
            if operation is Op.EXHAUSTED:
                row.update(state='denied', reserved=0, charged=0, result=parameters[2],
                           usage=parameters[3], terminal=1)
            reviews[nonce] = row
            return 1
        if operation is Op.ATTEMPT:
            row = reviews.get(parameters[0])
            if row is None or row['digest'] != parameters[1] or row['state'] != 'reserved':
                return 0
            row['state'] = 'unknown'
            return 1
        nonce = parameters[-1]
        row = reviews.get(nonce)
        if row is None:
            return 0
        if operation is Op.FINISH:
            row.update(state=parameters[0], charged=parameters[1], result=parameters[2],
                       usage=parameters[3], terminal=1)
        else:
            raise ProviderDenied(REFUSAL)
        return 1

    def close(self):
        if self.active is not None:
            raise ProviderDenied(REFUSAL)
        self.closed = True


def memory_ledger(binding, profile, *, budget, capacity, account=None):
    """A reviewer ledger over a new in-process account, or over ``account`` after a restart."""
    from .reviewer_execution import ReviewerExecutionLedger
    if account is None:
        account = MemoryReviewerAccount(binding, profile, budget=budget, capacity=capacity, performance_enabled=False)
    return ReviewerExecutionLedger(account.records(), binding=binding, profile=profile)
