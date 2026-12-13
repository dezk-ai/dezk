"""Process-local review records for tests.

This is not a runtime backend.
The runtime keeps browser reviews in the PostgreSQL ``browser_execution`` schema
(``BrowserReviewRecords``, ADR 0198).
These records end with their process; they are not durable evidence.
"""
from contextlib import contextmanager
import threading

from workspaces.desktop_authority import canonical_bytes


class FixtureReviewRecords:
    """Keep the rows of one ``ReviewStore`` subclass in this process only."""

    def __init__(self, store_class, statement, *, capacity=4096):
        self.binding = store_class.BINDING
        self.initial = dict(store_class.EXTRA_COLUMNS)
        self.configuration = (capacity, canonical_bytes(statement).decode('ascii'))
        self.rows = {}
        self.lock = threading.RLock()

    def close(self):
        pass

    @contextmanager
    def transaction(self):
        with self.lock:
            # Writes replace whole rows, so a shallow copy restores the old state.
            saved = dict(self.rows)
            try:
                yield
            except BaseException:
                self.rows = saved
                raise

    def review_configuration(self):
        return self.configuration

    def review_row(self, request):
        with self.lock:
            row = self.rows.get(request)
            return None if row is None else dict(row)

    def review_count(self):
        with self.lock:
            return len(self.rows)

    def review_insert(self, values):
        request, binding, proposal, proposal_digest, result, result_digest = values
        with self.lock:
            if request in self.rows:
                raise ValueError('Duplicate review request.')
            self.rows[request] = {
                'request': request, self.binding: binding, 'proposal': proposal,
                'proposal_digest': proposal_digest, 'result': result,
                'result_digest': result_digest, **self.initial}

    def _update(self, request, binding, **changes):
        with self.lock:
            row = self.rows.get(request)
            if row is not None and row[self.binding] == binding:
                self.rows[request] = {**row, **changes}

    def review_attempt(self, request, binding):
        self._update(request, binding, state='attempted')

    def review_finish(self, request, binding, state, response):
        self._update(request, binding, state=state, response=response)


def fixture_review_store(store_class, statement, *, capacity=4096):
    """Return one ``store_class`` over new process-local fixture records."""
    return store_class(FixtureReviewRecords(store_class, statement, capacity=capacity),
                       statement, capacity=capacity)
