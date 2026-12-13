"""Shared source reads and unchanged lease writes for the trusted publisher.

Changes retain the existing audit path.
These checks are application guards, not an isolation boundary.
"""
from django.contrib.sessions.models import Session
from django.db import connection, transaction

from tenancy.models import RoomBot, RoomMember
from .desktop import (eligibility_payload, eligibility_renews, refresh_values,
                      restriction_pending, source_is_current)
from .models import (AppWakeAuthority, DesktopEligibility, DesktopEligibilityPublication,
                     RoomTurnAuthority, ScheduleAuthority, TenantAuthority)


# Bound each CASE update while retaining the enclosing source transaction.
ELIGIBILITY_UPDATE_BATCH_SIZE = 500


def _write_eligibility_renewals(rows):
    """Write checked lease values without per-field CASE expressions on PostgreSQL.

    The caller holds the eligibility and source locks in its transaction.
    Every value is a parameter; the table and column names are fixed here.
    Other databases retain the ORM implementation and its field conversions.
    """
    fields = ('validated_at', 'valid_until', 'revision', 'absolute_login_expiry', 'session_limit')
    if connection.vendor != 'postgresql':
        return DesktopEligibility.objects.bulk_update(rows, fields, batch_size=ELIGIBILITY_UPDATE_BATCH_SIZE)
    value_sql = '(%s::text, %s::timestamptz, %s::timestamptz, %s::bigint, %s::timestamptz, %s::timestamptz)'
    with connection.cursor() as cursor:
        for start in range(0, len(rows), ELIGIBILITY_UPDATE_BATCH_SIZE):
            batch = rows[start:start + ELIGIBILITY_UPDATE_BATCH_SIZE]
            parameters = [value for row in batch for value in (row.pk, *(getattr(row, field) for field in fields))]
            cursor.execute(
                'UPDATE "publication_desktopeligibility" AS target SET '
                'validated_at = source.validated_at, valid_until = source.valid_until, '
                'revision = source.revision, absolute_login_expiry = source.absolute_login_expiry, '
                'session_limit = source.session_limit FROM (VALUES ' + ', '.join([value_sql] * len(batch)) + ') '
                'AS source (session_digest, validated_at, valid_until, revision, absolute_login_expiry, session_limit) '
                'WHERE target.session_digest = source.session_digest', parameters)


class SourceBatch:
    """Current source rows, read under the existing eligibility-first lock order.

    This object is valid only within the transaction that created it.
    Missing rows fail the same checks as the individual query path.
    """
    def __init__(self, rows):
        self.rows = {row.pk: row for row in rows}
        self.sessions = {row.pk: row for row in Session.objects.select_for_update().filter(
            pk__in=sorted({row.session_key for row in rows if row.session_key})).order_by('pk')}
        self.schedules = {row.pk: row for row in ScheduleAuthority.objects.select_for_update().filter(
            pk__in={row.schedule_id for row in rows if row.schedule_id is not None}).order_by('pk')}
        self.turns = {row.pk: row for row in RoomTurnAuthority.objects.select_for_update().filter(
            pk__in={row.room_turn_id for row in rows if row.room_turn_id is not None}).order_by('pk')}
        self.app_wakes = {row.pk: row for row in AppWakeAuthority.objects.select_for_update().filter(
            pk__in={row.app_wake_id for row in rows if row.app_wake_id is not None}).order_by('pk')}
        self.bots = set(RoomBot.objects.filter(
            pk__in={row.room_bot_id for row in self.turns.values()}, room__deleted_at=None,
            state=RoomBot.State.ACCEPTED).values_list('pk', 'room_id', 'owner_id'))
        self.members = set(RoomMember.objects.filter(
            room_id__in={row.room_id for row in self.turns.values()}, left_at=None
        ).values_list('room_id', 'membership_id'))


def locked_eligibilities(tenants, *, due_before=None):
    # FOR NO KEY UPDATE, as publication.desktop._load takes these rows.
    rows = (DesktopEligibility.objects.select_for_update(of=('self', 'user', 'membership', 'workspace'), no_key=True)
        .select_related('user', 'membership__organization', 'workspace', 'schedule', 'room_turn', 'app_wake')
        .filter(membership__organization_id__in=tenants, revoked_at__isnull=True).order_by('pk'))
    if due_before is not None:
        rows = rows.filter(valid_until__lt=due_before)
    return list(rows)


def refresh_eligibilities(issuer, tenants, *, now, renew_below, due_only=False, coalesce=False):
    """Select due leases only when the driver has unchanged-source evidence.

    Direct and legacy callers retain source checks for every live lease.
    The due selector grants no authority; the locked batch rechecks each row.
    """
    if coalesce and not due_only:
        raise ValueError('Coalescing requires unchanged-source due selection.')
    tenants = tuple(tenants)
    due_before = now + renew_below if due_only else None
    if due_only and not DesktopEligibility.objects.filter(
            membership__organization_id__in=tenants, revoked_at__isnull=True,
            valid_until__lt=due_before).exists():
        return
    if coalesce:
        # Once a batch is needed, align its healthy peers in the same source
        # transaction. A later pass must not repeat it for each startup phase.
        due_before, renew_below = None, None
    return _refresh_eligibilities(issuer, tenants, now=now, renew_below=renew_below, due_before=due_before)


@transaction.atomic
def _refresh_eligibilities(issuer, tenants, *, now, renew_below, due_before):
    """Batch unchanged renewals, then check changes through the existing path.

    Only renewals of an already published payload are published with no new
    record for the audit sink. A failure rolls back the batch; the caller can retry per company.
    """
    rows = locked_eligibilities(tenants, due_before=due_before)
    if not rows:
        return
    tenants = {row.membership.organization_id for row in rows}
    sources = SourceBatch(rows)
    authorities = {row.pk: row for row in TenantAuthority.objects.select_for_update().filter(
        pk__in=tenants).order_by('pk')}
    previous = {}
    for record in DesktopEligibilityPublication.objects.filter(
            eligibility_id__in=sources.rows, published=True).order_by('revision'):
        previous[record.eligibility_id] = record
    current, lost = [], []
    for row in rows:
        (current if source_is_current(row, now, sources=sources) else lost).append(row)
    for row in lost:
        issuer.refresh(row.pk, now, renew_below=renew_below)
    if lost:
        # Source loss can reserve a new restriction while these rows are
        # locked. Read its barrier before renewing another eligibility.
        authorities = {row.pk: row for row in TenantAuthority.objects.filter(pk__in=tenants)}
    changed, records, fallback = [], [], []
    pending = {}
    for row in current:
        authority = authorities.get(row.membership.organization_id)
        if renew_below is not None and row.valid_until - now >= renew_below:
            continue
        if authority is None:
            continue
        # Source loss has already reserved its restrictions and these authority
        # rows remain locked. A held tenant needs one document check, not one
        # full decode for each healthy peer. Never retain this beyond the batch.
        if authority.pk not in pending:
            pending[authority.pk] = restriction_pending(authority)
        if pending[authority.pk]:
            continue
        refresh_values(row, now)
        payload = eligibility_payload(row)
        if not eligibility_renews(payload, previous.get(row.pk)):
            fallback.append(row.pk)
            continue
        changed.append(row)
        records.append(DesktopEligibilityPublication(eligibility=row,
            organization_id=row.membership.organization_id, revision=row.revision,
            payload=payload, renewal=True, published=True, audit_acknowledged=True))
    if changed:
        _write_eligibility_renewals(changed)
        # Delete only the prior renewals of these locked eligibilities.
        # The new records are inserted afterwards, so this cannot delete them.
        DesktopEligibilityPublication.objects.filter(
            eligibility_id__in=[row.pk for row in changed], renewal=True, published=True).delete()
        DesktopEligibilityPublication.objects.bulk_create(records)
    for digest in fallback:
        issuer.refresh(digest, now, renew_below=renew_below)


class NodeBatch:
    def __init__(self, tenants, documents):
        from django.db.models import F, Max
        from .models import AuthorityRecord
        from .node_authority import extension_inputs
        rows = locked_eligibilities(tenants)
        self.sources = SourceBatch(rows)
        self.by_tenant = {}
        for row in rows:
            self.by_tenant.setdefault(str(row.membership.organization_id), []).append(row)
        # What the inputs of an extension read of the whole batch at once; the open edition reads nothing.
        inputs = extension_inputs()
        self.extension = None if inputs is None else inputs.batch_reads(tenants, documents)
        self.published = set(DesktopEligibilityPublication.objects.filter(
            eligibility_id__in=self.sources.rows, published=True, audit_acknowledged=True,
            organization_id=F('eligibility__membership__organization_id')
        ).values_list('eligibility_id', 'revision'))
        self.authorities = {str(row.pk): row for row in TenantAuthority.objects.select_for_update(of=('self',))
            .select_related('organization').filter(pk__in=tenants).order_by('pk')}
        self.high_water = {str(row['organization_id']): row['revision'] for row in AuthorityRecord.objects.filter(
            organization_id__in=tenants, kind=AuthorityRecord.Kind.RESTRICTION
        ).values('organization_id').annotate(revision=Max('revision'))}


def renew_nodes(networks, *, now, coalesce=False):
    from .node_authority import _checked, _published
    from .node_sources import held
    networks = {network.binding: network for network in networks}
    if not networks:
        return set()
    if all(network.source_evidence is not None for network in networks.values()):
        # Read and validate stored bytes on every pass, including after an
        # outer rollback. An empty unchanged pass needs no write transaction.
        candidates = _node_candidates(networks, now=now, coalesce=coalesce)
        remembered = _renew_driven_nodes(networks, candidates, now=now) if candidates else []
    else:
        if coalesce:
            raise ValueError('Coalescing requires unchanged-source evidence.')
        remembered = _renew_nodes(networks, now=now)
    # The writes have completed. Each entry also names the document hash, so
    # an outer rollback makes it fail against the stored document.
    for binding, current, document, expires, bound in remembered:
        raw = document.encode()
        _published[binding] = held(current, now, raw, expires=expires)
        _checked[binding] = held(current, now, raw, expires=min(bound, expires))
    by_binding = networks
    for binding, _, document, _, _ in remembered:
        raw = document.encode()
        evidence = by_binding[binding].source_evidence
        if evidence is not None:
            evidence.renewed(binding, raw)
        by_binding[binding].document = document
    return {binding.tenant for binding, *_ in remembered}


@transaction.atomic
def _renew_nodes(networks, *, now):
    """Direct callers keep candidate and source reads in one transaction."""
    return _write_node_renewals(networks, _node_candidates(networks, now=now), now=now)


@transaction.atomic
def _renew_driven_nodes(networks, candidates, *, now):
    """Lock and recheck driven candidates before any renewal write."""
    return _write_node_renewals(networks, candidates, now=now)


def _node_candidates(networks, *, now, coalesce=False):
    """Select unchanged due documents; a selection grants no authority."""
    import hashlib
    from workspaces.node_authority import NodeAuthorityDocument
    from .models import NodeAuthorityPublication
    from .node_authority import _published, _renewal_due, _sources
    if not networks:
        return []
    publications = {(str(row.organization_id), str(row.node)): row for row in NodeAuthorityPublication.objects.filter(
        organization_id__in={binding.tenant for binding in networks})}
    candidates, due = [], False
    for binding in networks:
        evidence = networks[binding].source_evidence
        row = publications.get((binding.tenant, binding.node))
        entry = _published.get(binding) if evidence is None else (
            evidence.get(binding, bytes(row.document), now) if row is not None else None)
        if entry is None or row is None:
            if evidence is not None:
                evidence.changed(binding.tenant)
            continue
        raw = bytes(row.document)
        stored = networks[binding].document
        if (type(stored) is not NodeAuthorityDocument or stored.binding != binding
                or stored.encode() != raw):
            stored = NodeAuthorityDocument.decode(raw)
        if stored.binding != binding:
            continue
        current_due = _renewal_due(stored, int(now.timestamp() * 1000))
        if not current_due and not coalesce:
            continue
        if evidence is not None:
            current, expires = entry.sources, evidence.expiry(entry)
        else:
            current, expires = _sources(binding.tenant, entry.since), entry.expires
            if not entry.holds(current, now, hashlib.sha256(raw).hexdigest()):
                continue
        candidates.append((binding, row, stored, current, expires))
        due |= current_due
    return candidates if not coalesce or due else []


def _write_node_renewals(networks, candidates, *, now):
    """The caller holds the transaction; eligibility locks precede documents."""
    from django.utils import timezone
    from workspaces.errors import ProviderDenied
    from .models import NodeAuthorityPublication
    from .node_authority import _candidate, _document_bound, _publication_source_current
    if not candidates:
        return []
    batch = NodeBatch({binding.tenant for binding, *_ in candidates}, [item[2] for item in candidates])
    locked = {row.pk: row for row in NodeAuthorityPublication.objects.select_for_update().filter(
        pk__in=[item[1].pk for item in candidates]).order_by('pk')}
    changed, authorities, remembered = [], {}, []
    for binding, row, stored, current, expires in candidates:
        latest = locked.get(row.pk)
        if latest is None or bytes(latest.document) != bytes(row.document):
            continue
        row = latest
        try:
            document, authority = _candidate(binding, stored.policies, now=now, lifetime_seconds=30,
                values=(stored.model_settings, stored.network_attachment), batch=batch)
            if not document.renews(stored):
                continue
            checked_at = timezone.now()
            evidence = networks[binding].source_evidence
            if evidence is not None and evidence.get(binding, bytes(row.document), checked_at) is None:
                continue
            if checked_at >= expires or (current.bound is not None and checked_at >= current.bound):
                continue
            _publication_source_current(document, checked_at, rebuild=False, batch=batch)
        except ProviderDenied:
            continue  # the normal company path rebuilds or refuses it
        authority.node_revision = document.revision
        authorities[authority.pk] = authority
        row.document, row.updated_at = document.encode(), now
        changed.append(row)
        remembered.append((binding, current, document, expires, _document_bound(document)))
    if changed:
        NodeAuthorityPublication.objects.bulk_update(changed, ('document', 'updated_at'))
        TenantAuthority.objects.bulk_update(list(authorities.values()), ('node_revision',))
    return remembered
