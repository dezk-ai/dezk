"""Retention for desktop eligibility publications.

A publication row records one revision of a member's desktop access.
After that access has ended (revoked or expired) for ``RETENTION``, only its
last published revision is kept. These rows are the publisher's working state,
not an audit record.

A runaway publisher wrote about 900,000 such rows from 16 to 30 September 2026.
The sweep deletes in bounded batches, so a backlog clears over several runs.
Unpublished rows wait for their audit and are never deleted here.

`purge_ended_eligibility` (ADR 0229 amendment "Ended authority records")
then removes the ended rows themselves. A consumer never needs the last
publication: node authority and the publishers read live rows only. Some ended
rows still refuse a new grant, so their conditions are part of the contract:
a login's row stays until its login can no longer return, and a revoked
schedule authority goes only for a schedule that has left the content service's
standing list. These purges are application guards, not security boundaries.
"""
from datetime import timedelta
import logging
import time

from django.db.models import Exists, OuterRef, Q, Subquery

from .models import AppWakeAuthority, DesktopEligibility, DesktopEligibilityPublication, RoomTurnAuthority, ScheduleAuthority

RETENTION = timedelta(days=30)
BATCH = 5000
STANDING_RETENTION = timedelta(hours=24)  # ADR 0229 class A: run state of a room turn or a schedule
# The publisher records these only for a schedule that left the standing list. A
# terminal schedule never returns to it. Another reason keeps its row as a refusal.
FINISHED_SCHEDULE = ('ended', 'canceled', 'fired', 'expired')


def purge_ended_publications(*, now, limit=20000):
    """Delete superseded publications of access ended before ``now - RETENTION``.

    Returns the number of rows deleted, at most ``limit``."""
    cutoff = now - RETENTION
    ended = DesktopEligibility.objects.filter(Q(revoked_at__lt=cutoff) | Q(valid_until__lt=cutoff))
    newest = DesktopEligibilityPublication.objects.filter(
        eligibility=OuterRef('eligibility'), published=True).order_by('-revision').values('revision')[:1]
    superseded = (DesktopEligibilityPublication.objects
                  .filter(published=True, eligibility__in=ended, revision__lt=Subquery(newest)))
    deleted = 0
    while deleted < limit:
        ids = list(superseded.values_list('pk', flat=True)[:min(BATCH, limit - deleted)])
        if not ids:
            break
        deleted += DesktopEligibilityPublication.objects.filter(pk__in=ids).delete()[0]
    return deleted


def purge_ended_eligibility(*, now, seconds=None, batch=None, limit=None):
    """Delete ended eligibility, then authority rows nothing references; return the count for each.

    Order: publication, eligibility, authority (each reference is PROTECT). A company
    under a hold keeps its rows, and an eligibility with an unpublished row waits for
    its audit. An error stops the pass and is logged; earlier batches stay committed.
    """
    from tenancy.record_purges import SECONDS, delete_batches, held_companies
    deadline = time.monotonic() + (seconds or SECONDS)
    held = held_companies()
    login_cutoff, standing_cutoff = now - RETENTION, now - STANDING_RETENTION
    waiting = DesktopEligibilityPublication.objects.filter(eligibility=OuterRef('pk'), published=False)
    ended = (DesktopEligibility.objects.exclude(membership__organization_id__in=held)
             .exclude(Exists(waiting)))
    # The Django session of a revoked login may outlive the revocation, and this row
    # is what refuses it, so both of its login limits must have passed as well.
    logins = ended.filter(schedule__isnull=True, room_turn__isnull=True, app_wake__isnull=True, revoked_at__lt=login_cutoff,
                          absolute_login_expiry__lt=login_cutoff, session_limit__lt=login_cutoff)
    standing = ended.filter(Q(schedule__isnull=False) | Q(room_turn__isnull=False) | Q(app_wake__isnull=False),
                            revoked_at__lt=standing_cutoff)

    def publications(ids):
        DesktopEligibilityPublication.objects.filter(eligibility_id__in=ids).delete()

    counts = {}

    def run(name, query, **options):
        counts[name] = delete_batches(query, deadline=deadline, batch=batch, limit=limit, **options)

    try:
        run('DesktopEligibility.login', logins, first=publications)
        run('DesktopEligibility.standing', standing, first=publications)
        # A turn past its end is refused at once if it is listed again, so ends_at closes it.
        run('RoomTurnAuthority', RoomTurnAuthority.objects.filter(
            revoked_at__lt=standing_cutoff, ends_at__lt=standing_cutoff, eligibilities__isnull=True)
            .exclude(membership__organization_id__in=held))
        # An app wake ends when it is revoked or when its time passes.
        run('AppWakeAuthority', AppWakeAuthority.objects.filter(
            Q(revoked_at__lt=standing_cutoff) | Q(ends_at__lt=standing_cutoff), eligibilities__isnull=True)
            .exclude(membership__organization_id__in=held))
        run('ScheduleAuthority', ScheduleAuthority.objects.filter(
            revoked_at__lt=standing_cutoff, revocation_reason__in=FINISHED_SCHEDULE, eligibilities__isnull=True)
            .exclude(membership__organization_id__in=held))
    except Exception as exc:
        logging.getLogger(__name__).error('Ended authority record purge stopped: %s', type(exc).__name__)
    return counts
