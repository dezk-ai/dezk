"""ADR 0162 committed source reads and bounded retention."""
from dataclasses import dataclass
from datetime import timedelta

from django.db import connection, transaction

from django.utils import timezone

from .models import AuthorityChange


def prune_changes(*, processed_ids, now=None):
    """Remove acknowledged rows only, after one hour.

    IDs are allocated before commit on PostgreSQL. A high cursor alone is not
    proof that a lower ID was observed: its transaction could commit later.
    The reader must supply the exact IDs it has processed.
    """
    now = timezone.now() if now is None else now
    count, _ = AuthorityChange.objects.filter(
        pk__in=processed_ids, at__lt=now - timedelta(hours=1)).delete()
    return count


def record_changes(tenants, source):
    """Append change rows from application code, as a source trigger does.

    The caller holds the source write's transaction, so the rows commit or roll
    back with it. PostgreSQL delivers the notification only at that commit.
    """
    tenants = sorted({str(tenant) for tenant in tenants})
    if not tenants:
        return
    AuthorityChange.objects.bulk_create([AuthorityChange(tenant=tenant, source=source) for tenant in tenants])
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            for tenant in tenants:
                cursor.execute("SELECT pg_notify('authority_change', %s)", [tenant])


CHANGE_BATCH_SIZE = 10_000


@dataclass(frozen=True)
class Change:
    id: int
    tenant: str | None
    source: str


@dataclass(frozen=True)
class ChangeBatch:
    rows: tuple[Change, ...]
    more: bool = False


def read_changes(after):
    """Read a committed ID prefix, without retaining locks during publication.

    PostgreSQL allocates sequence IDs before commit. The short SHARE lock waits
    for prior log writers, and prevents later inserts from allocating an ID
    until this read ends. A cursor cannot then skip a later committed lower ID.
    A durable block rejects an enclosing runtime transaction that would retain
    that lock while doing publication work.
    """
    def rows_after_cursor():
        return list(AuthorityChange.objects.filter(pk__gt=after).order_by('pk').values_list(
            'id', 'tenant', 'source')[:CHANGE_BATCH_SIZE + 1])

    if connection.vendor == 'postgresql':
        with transaction.atomic(durable=True):
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '1s'")
                cursor.execute('LOCK TABLE "publication_authoritychange" IN SHARE MODE')
            rows = rows_after_cursor()
    else:
        raise NotImplementedError('The authority reader database is unsupported.')

    return ChangeBatch(tuple(Change(pk, str(tenant) if tenant is not None else None, source)
                             for pk, tenant, source in rows[:CHANGE_BATCH_SIZE]), len(rows) > CHANGE_BATCH_SIZE)


def prune_processed(cursor, pending, *, now):
    """Prune a bounded set from the fenced prefix, excluding unfinished work."""
    rows = AuthorityChange.objects.filter(pk__lte=cursor, at__lt=now - timedelta(hours=1))
    if pending:
        rows = rows.filter(tenant__isnull=False).exclude(tenant__in=pending)
    ids = list(rows.order_by('pk').values_list('pk', flat=True)[:500])
    return prune_changes(processed_ids=ids, now=now) if ids else 0
