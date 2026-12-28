"""Online retirement of finished model-ledger run namespaces (ADR 0229).

ADR 0229 class A run state leaves about a day after its run ends. The root
model-ledger launcher sweeps its allocation root at most hourly: it closes a
namespace once its run can no longer write, and cleans a closed namespace in
bounded pages once the ADR 0210 retention age has passed.

Dispatch sets each run's deadline at most MAX_RUN_SECONDS after its grant, and
the model broker refuses every operation after that deadline, so a namespace
allocated more than CLOSE_AFTER_SECONDS ago has no live writer. The ADR 0210
blockers still refuse closure while work is pending, unresolved or
unacknowledged. Under the ADR 0229 amendment of 2026-10-30, the closure is the
write fence, a page writes no audit record, and only a runtime hold
for the tenant refuses cleanup.
These are application guards, not operating-system boundaries.
"""
from contextlib import contextmanager
from pathlib import Path

from .alert_selection import profile_binding
from .background_questions import QUESTION_WAIT_SECONDS
from .operator_records import read_record
from .errors import ProviderDenied
from .model_ledger_launch import checked_request
from .model_protocol import MAX_RUN_SECONDS
from .dispatch_queue import RESUME_SECONDS
from .namespace_retirement_contract import NamespaceState
from .boot_identity import same_binding

# ADR 0316: a later attempt of a turn writes to the turn's namespace. Its last attempt starts at most RESUME_SECONDS
# after the first run ended, and then runs for at most MAX_RUN_SECONDS. It can also wait for its member's answers.
CLOSE_AFTER_SECONDS = 2 * MAX_RUN_SECONDS + RESUME_SECONDS + QUESTION_WAIT_SECONDS + 3600
SWEEP_INTERVAL_SECONDS = 3600
PAGE_ROWS = 128
PAGES_PER_NAMESPACE = 64
REFUSAL = 'Run namespace cleanup unavailable or held.'


class OnlineRetention:
    """The NamespaceRetentionAuthority for online class A retention.

    ``held(tenant)`` answers whether a runtime hold for the tenant is placed; any
    answer other than False refuses the page.
    """
    def __init__(self, held):
        self.held = held

    @contextmanager
    def maintenance(self, scope):
        if self.held(scope.tenant) is not False:
            raise ProviderDenied(REFUSAL)
        yield

    def reserve(self, scope, request, page, limit):
        """ADR 0229: bookkeeping retention reserves no audit record."""

    def finish(self, scope, request, page, limit, result):
        """ADR 0229: bookkeeping retention records no audit outcome."""


def retire(lifecycle, authority):
    """Advance one namespace as far as it may go now; return its state.

    A refusal (live work, retention age, hold) leaves the namespace exactly as
    it was for a later sweep and returns None.
    """
    try:
        status = lifecycle.status()
        if status.state is NamespaceState.OPEN:
            status = lifecycle.close_namespace()
        for _ in range(PAGES_PER_NAMESPACE):
            if status.state is NamespaceState.RETIRED:
                break
            page = status.cleanup_page + (1 if status.cleanup_acknowledged else 0)
            lifecycle.cleanup(authority, page=page, limit=PAGE_ROWS)
            status = lifecycle.status()
        return status.state
    except ProviderDenied:
        return None


def attempt_can_end(root, namespace, *, now):
    """ADR 0316: whether a later attempt that starts ``now`` ends before the sweep may close its turn's namespace.

    A later attempt never allocates a namespace, so a namespace with no completed allocation refuses it. The resume
    window is checked when the queue resumes a turn, and an attempt can wait in the queue after that; this check
    holds at the launch of each attempt."""
    try:
        age = now - (Path(root) / namespace / 'outcome.json').lstat().st_mtime
    except OSError:
        return False
    return age <= CLOSE_AFTER_SECONDS - MAX_RUN_SECONDS


def allocations(root, factory, *, now):
    """Completed allocations of this profile old enough to close: (namespace, owner, run)."""
    binding = profile_binding(factory.profile, factory.expected_uid)
    for directory in sorted(Path(root).iterdir()):
        try:
            outcome = directory / 'outcome.json'
            if now - outcome.lstat().st_mtime < CLOSE_AFTER_SECONDS:
                continue
            request = checked_request(read_record(directory / 'request.json'))
            done = read_record(outcome)
            if (request['namespace'] != directory.name or not same_binding(binding, request['binding'])
                    or done.get('state') != 'complete' or done.get('namespace') != directory.name):
                continue
        except (OSError, ValueError, TypeError, KeyError, ProviderDenied):
            continue  # Incomplete, foreign or unreadable evidence stays for explicit reconciliation.
        yield directory.name, request['owner'], request['run']


def sweep(root, factory, authority, *, now):
    """Advance each old allocation; return the namespaces that are retired.

    A current profile has schema version 2 (``runtime_postgresql_version``), which has the run namespace lifecycle.
    """
    retired = []
    for namespace, owner, run in allocations(root, factory, now=now):
        backend = None
        try:
            backend = factory.open_backend(namespace)
            state = retire(backend.lifecycle(owner=owner, run=run), authority)
        except ProviderDenied:
            state = None
        finally:
            if backend is not None:
                backend.close()
        if state is NamespaceState.RETIRED:
            retired.append(namespace)
    return retired
