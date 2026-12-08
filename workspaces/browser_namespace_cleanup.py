"""Online retirement of closed browser execution namespaces (ADR 0229).

The browser tool launcher closes a run's browser namespace when its service
stops, but nothing cleaned a closed namespace, so its review and policy rows
stayed. The root model-ledger launcher runs this sweep after its own hourly
sweep: each namespace that closed more than the ADR 0210 retention age ago and
is not retired is cleaned in bounded pages through
:meth:`BrowserExecutionRecords.cleanup`, which checks the closure, the
blockers and the age again under the namespace lock. A namespace with a
blocker, a hold or another refusal stays as it is for a later sweep.

A sweep reads at most NAMESPACES_PER_SWEEP namespaces after a cursor that
moves forward over every listed namespace, skipped ones included, and wraps to
the oldest after a short batch. A held or blocked batch thus cannot keep later
namespaces from their turn.
These checks are application guards, not operating-system boundaries.
"""
import json
import os

from .browser_execution_contract import BrowserNamespace
from .browser_execution_database import BrowserConnectionFactory
from .browser_execution_records import BrowserExecutionRecords, PostgreSQLBrowserBackend
from .firecracker import ProviderDenied
from .retention import RETENTION_SECONDS

PAGE_ROWS = 128
PAGES_PER_NAMESPACE = 64
NAMESPACES_PER_SWEEP = 512


def retire(records, authority, page):
    """Clean one namespace from ``page`` on; return True once it is retired."""
    for _ in range(PAGES_PER_NAMESPACE):
        result = records.cleanup(authority, page=page, limit=PAGE_ROWS)
        if result.retired:
            return True
        page += 1
    return False


class BrowserNamespaceSweep:
    """The browser namespace sweep of one runtime; it keeps the cursor between sweeps."""

    def __init__(self, limit=NAMESPACES_PER_SWEEP):
        self.limit = limit
        self.after = None  # (closed_at, namespace) of the last listed namespace, or None for the oldest.

    def _listed(self, backend, now):
        after = '' if self.after is None else ' AND (closed_at,namespace)>(%s,%s::uuid)'
        values = (backend.epoch, now - RETENTION_SECONDS, *(self.after or ()), self.limit)
        with backend.transaction(readonly=True):
            rows = backend._execute(
                'SELECT closed_at,namespace,tenant,subject,workspace,run,generation,statement,review_capacity,'
                'policy_capacity,cleanup_page,cleanup_acknowledged FROM browser_execution.namespaces '
                'WHERE epoch=%s AND retired_at IS NULL AND closed_at IS NOT NULL AND closed_at<%s' + after +
                ' ORDER BY closed_at,namespace LIMIT %s', values).fetchall()
        # Move past every listed row before any cleanup, so that a refusal or an error cannot hold the cursor.
        self.after = (rows[-1][0], str(rows[-1][1])) if len(rows) == self.limit else None
        return rows

    def run(self, new_backend, authority, *, now):
        """Clean the eligible namespaces after the cursor; return the number retired.

        ``new_backend()`` opens a new backend of the browser store.
        """
        backend = new_backend()
        try:
            rows = self._listed(backend, now)
        finally:
            backend.close()
        retired = 0
        for _, _, tenant, subject, workspace, run, generation, statement, reviews, policies, page, acknowledged in rows:
            # A refusal, an unreadable row or an unreadable stored outcome, also while the backend and the records
            # open, leaves this namespace as it is and goes on to the next row, so that one namespace cannot stop
            # the rest of the batch.
            backend = records = None
            try:
                binding = BrowserNamespace(dict(tenant=tenant, subject=subject, workspace=workspace), run, generation,
                                           json.loads(statement), reviews, policies)
                backend = new_backend()
                records = BrowserExecutionRecords(backend, binding)
                retired += retire(records, authority, page + (1 if acknowledged else 0))
            except (ProviderDenied, TypeError, ValueError, KeyError, AttributeError):
                pass
            finally:
                if records is not None:
                    records.close()
                elif backend is not None:
                    backend.close()
        return retired

    def run_capability(self, capability, authority, *, now):
        """Sweep the browser store that ``capability`` selects."""
        # The profile owner is the launcher's effective uid, as for the browser tool launcher (root on an install).
        factory = BrowserConnectionFactory(capability, expected_uid=os.geteuid())
        p = factory.profile
        try:
            return self.run(lambda: PostgreSQLBrowserBackend(factory, database_identity=p.database_identity,
                                                             store=p.store, runtime_role=p.user, epoch=p.epoch),
                            authority, now=now)
        finally:
            factory.close()
