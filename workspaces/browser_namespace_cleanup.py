"""Online retirement of closed browser execution namespaces (ADR 0229).

The browser tool launcher closes a run's browser namespace when its service
stops, but nothing cleaned a closed namespace, so its review and policy rows
stayed. The root model-ledger launcher runs this sweep after its own hourly
sweep: each namespace that closed more than the ADR 0210 retention age ago and
is not retired is cleaned in bounded pages through
:meth:`BrowserExecutionRecords.cleanup`, which checks the closure, the
blockers and the age again under the namespace lock. A namespace with a
blocker, a hold or another refusal stays as it is for a later sweep.
These checks are application guards, not operating-system boundaries.
"""
import json
import os

from .browser_execution_contract import BrowserNamespace
from .browser_execution_database import BrowserConnectionFactory
from .browser_execution_records import PostgreSQLBrowserBackend
from .firecracker import ProviderDenied
from .retention import RETENTION_SECONDS

PAGE_ROWS = 128
PAGES_PER_NAMESPACE = 64
NAMESPACES_PER_SWEEP = 512


def closed_namespaces(factory, *, now, limit=NAMESPACES_PER_SWEEP):
    """The bindings of this store's namespaces that closed before the retention age and are not retired."""
    p = factory.profile
    backend = PostgreSQLBrowserBackend(factory, database_identity=p.database_identity, store=p.store,
                                       runtime_role=p.user, epoch=p.epoch)
    try:
        with backend.transaction(readonly=True):
            rows = backend._execute(
                'SELECT tenant,subject,workspace,run,generation,statement,cleanup_page,cleanup_acknowledged '
                'FROM browser_execution.namespaces WHERE epoch=%s AND retired_at IS NULL AND closed_at IS NOT NULL '
                'AND closed_at<%s ORDER BY closed_at LIMIT %s', (p.epoch, now - RETENTION_SECONDS, limit)).fetchall()
    finally:
        backend.close()
    for tenant, subject, workspace, run, generation, statement, page, acknowledged in rows:
        try:
            binding = BrowserNamespace(dict(tenant=tenant, subject=subject, workspace=workspace), run, generation,
                                       json.loads(statement))
        except (TypeError, ValueError):
            continue  # An unreadable row stays for explicit reconciliation.
        yield binding, page + (1 if acknowledged else 0)


def retire(records, authority, page):
    """Clean one closed namespace from ``page`` on; return True once it is retired."""
    for _ in range(PAGES_PER_NAMESPACE):
        result = records.cleanup(authority, page=page, limit=PAGE_ROWS)
        if result.retired:
            return True
        page += 1
    return False


def sweep(capability, authority, *, now):
    """Clean each eligible namespace of the browser store that ``capability`` selects; return the number retired."""
    # The profile owner is the launcher's effective uid, as for the browser tool launcher (root on an install).
    factory = BrowserConnectionFactory(capability, expected_uid=os.geteuid())
    retired = 0
    try:
        for binding, page in list(closed_namespaces(factory, now=now)):
            records = None
            try:
                records = factory.open_namespace(binding)
                retired += retire(records, authority, page)
            except ProviderDenied:
                pass  # Blocked, held or changed: the namespace stays for a later sweep.
            finally:
                if records is not None:
                    records.close()
    finally:
        factory.close()
    return retired
