"""Bounded daily purges of short-lived control-plane records (slice A).

The ADR 0229 amendment "Control-plane purges" gives each table, its window and
its reason. The content publisher calls `purge_records` at start and then daily.
Each batch is one transaction, so an error stops the pass between batches and
leaves no half-deleted batch. A company with a hold of an extension on its records
(``held_companies``) keeps its rows. An extension adds the purges of its own tables in the
same pass (the named part ``added_purges``, docs/editions.md). These purges write no
audit record for each row; they are application guards, not security boundaries.
"""
import logging
import time
from datetime import timedelta

from django.db import transaction
from django.db.models import Q

BATCH = 1000  # rows in one transaction
LIMIT = 20000  # rows of one table in one pass
SECONDS = 60.0  # time cap of one pass; the next pass continues
PROPOSAL_DAYS = 30  # terminal administrator proposals and their discovery jobs
# The keep period of refused sign-ins and decided egress requests, in days, in both editions.
MAX_DAYS = 92


def record_holds():
    """The record holds of the extension of this tree (the named part ``hold_rules``), or None in an open tree,
    which places none. A tree that declares its extensions takes the part whatever DEZK_EDITION says, and
    refuses (``EditionRefused``) when it registers none, so a hand-set edition never turns a hold off."""
    from workspaces.edition import COMMERCIAL, open_tree
    if open_tree():
        return None
    from workspaces.extensions import provided
    return provided('hold_rules', {'DEZK_EDITION': COMMERCIAL})


PLACED_HOLDS_REFUSED = ('This database keeps records that this edition cannot release, so this edition does not '
                        'start on it.')


def refuse_placed_holds():
    """In an open tree, refuse (``EditionRefused``) a start on a database with a placed hold row: for example a
    database that a commercial install wrote. The open edition has no page that releases a hold, so it does not run
    and leave such a hold without effect. A tree with extensions keeps its holds (:func:`record_holds`). An
    application guard at start, not a security boundary."""
    from workspaces.edition import EditionRefused, open_tree
    if not open_tree():
        return
    from .models import IncidentHoldRecord, LegalHold
    if (LegalHold.objects.filter(status=LegalHold.Status.PLACED).exists()
            or IncidentHoldRecord.objects.filter(status=IncidentHoldRecord.Status.PLACED).exists()):
        raise EditionRefused(PLACED_HOLDS_REFUSED)


def held_companies():
    """Companies with a hold of an extension on their records; their rows stay. The open edition places none.
    The part answers a set of company ids (``uuid.UUID``); another answer refuses (``EditionRefused``)
    before any purge, because a set of other values would exclude no row."""
    holds = record_holds()
    if holds is None:
        return set()
    from workspaces.extensions import exact
    return exact(holds.held_companies(), 'uuids', 'the held companies')


def delete_batches(query, *, deadline, batch=None, limit=None, first=None):
    """Delete the rows of `query` in batches of `batch`, at most `limit`, until `deadline`.

    `first(ids)` runs in the transaction of each batch before its delete, for a
    row that must leave before the batch (a PROTECT reference). Returns the count.
    """
    batch, limit = batch or BATCH, limit or LIMIT
    label, deleted = query.model._meta.label, 0
    while deleted < limit and time.monotonic() < deadline:
        ids = list(query.order_by().values_list('pk', flat=True)[:min(batch, limit - deleted)])
        if not ids:
            break
        with transaction.atomic():
            if first is not None:
                first(ids)
            deleted += query.model.objects.filter(pk__in=ids).delete()[1].get(label, 0)
    return deleted


def purge_records(*, now, seconds=None, batch=None, limit=None):
    """Run one bounded pass of every slice A purge; return the count for each table.

    An error stops the pass and is logged; earlier batches stay committed.
    """
    from . import models
    deadline = time.monotonic() + (seconds or SECONDS)
    batch, limit = batch or BATCH, limit or LIMIT
    held = held_companies()
    counts = {}

    def run(name, query, **options):
        counts[name] = delete_batches(query, deadline=deadline, batch=batch, limit=limit, **options)

    from workspaces.extensions import provided
    try:
        extension = provided('added_purges')
        if extension is not None:
            extension.first(run, now=now, held=held)
        cutoff = now - timedelta(days=PROPOSAL_DAYS)
        # A pending proposal past its expiry is terminal too; a decided one needs both times past the window.
        run('AdminProposal', models.AdminProposal.objects.filter(
            Q(decided_at__isnull=True) | Q(decided_at__lt=cutoff), expires_at__lt=cutoff)
            .exclude(organization_id__in=held),
            first=None if extension is None else extension.proposal_references)
        run('EgressAccessRequest', models.EgressAccessRequest.objects.filter(
            state__in=(models.EgressAccessRequest.State.APPROVED, models.EgressAccessRequest.State.REJECTED,
                       models.EgressAccessRequest.State.EXPIRED),
            decided_at__lt=now - timedelta(days=MAX_DAYS)).exclude(organization_id__in=held))
        if extension is not None:
            extension.last(run, counts, now=now, held=held, deadline=deadline, batch=batch, limit=limit,
                           keep_days=MAX_DAYS)
    except Exception as exc:
        logging.getLogger(__name__).error('Control-plane record purge stopped: %s', type(exc).__name__)
    return counts
