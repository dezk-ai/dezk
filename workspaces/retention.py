"""Retention of platform bookkeeping ledgers (ADR 0078).

A bookkeeping ledger keeps a row for one day and purges at least hourly while its
service runs. The closed delivery-turn rows keep a finished row for one hour and purge
every five minutes (the ADR 0078 amendment of 2026-11-11); an extension's ledger may use
the same window. A purge removes rows past the window whose outcome is
terminal; it never removes a row a recovery path can still read (a reservation, an
unknown outcome awaiting reconciliation). Each ledger purges when it opens, at its
interval, and before its capacity ceiling refuses a reservation, so the ceiling bounds
the rows of one window and never stops the platform on its own.
"""
from .model_protocol import MAX_RUN_SECONDS
from .metric_hooks import observe

import logging
import sys
import time

RETENTION_SECONDS = 86400
PURGE_INTERVAL_SECONDS = 3600
# ADR 0078 amendment of 2026-11-11: the delivery-turn rows get rows from each turn. Their finished rows
# are kept one hour, and they purge every five minutes, so a ceiling bounds an hour of turns, not a day. An
# extension's turn ledger may use the same window.
TURN_LEDGER_RETENTION_SECONDS = 3600
TURN_LEDGER_PURGE_INTERVAL_SECONDS = 300
# An internal issue, ADR 0227 section 3: the ceiling of the controller policy ledger for a new install, sized to hold 960 s of
# rows at 500 text turns each second. A migration raises an existing install to it; a ceiling only rises.
CONTROLLER_POLICY_CAPACITY = 2_097_152
# A ledger at its ceiling removes this part of its ceiling of oldest finished rows at a time, and at most
# CEILING_PURGE_MAX_ROWS in one statement (review of an internal merge request).
CEILING_PURGE_DIVISOR = 100
CEILING_PURGE_MAX_ROWS = 10_000
# ... and only rows older than the longest run (ADR 0073) and a margin: until its run ends, a
# finished row is what makes a replay of its request observe and not write (review of an internal merge request).
CEILING_PURGE_MIN_AGE_SECONDS = MAX_RUN_SECONDS + 60


# ADR 0227 amendment "ceiling check cadence": a turn ledger checks its ceiling once in this part of
# its ceiling of writes of a process, and at each write while it is full.
CEILING_CHECK_DIVISOR = 100


class CeilingCadence:
    """When a turn ledger object checks its ceiling: at its first write, then once in each hundredth of
    the ceiling of its writes, and at each write while its last check found the ledger full. The count
    and the full state are of one ledger object, or with a key of one ledger in the process
    (``ceiling_cadence``); a race between threads only moves a check by a few writes. The ceiling is a disk bound, not an exact one."""

    def __init__(self):
        self.writes, self.full = None, False

    def due(self, capacity):
        # A new ledger object checks at its first write (review of an internal merge request): the runtime opens a policy
        # store for each dispatch tick, and such a store writes too few rows to reach a later check.
        if self.full or self.writes is None:
            self.writes = 0
            return True
        self.writes += 1
        if self.writes < max(1, capacity // CEILING_CHECK_DIVISOR):
            return False
        self.writes = 0
        return True

    def checked(self, available):
        self.full = not available
        return available


_SHARED_CADENCES = {}


def ceiling_cadence(ledger, key=None):
    """The cadence of a ledger object, or with ``key`` the one cadence of that ledger in this process
    (review of an internal merge request): the controller opens a policy store for each dispatch tick, and its stores share
    one count, so each tick does not count the ledger at its first write."""
    if key is None:
        return ledger.__dict__.setdefault('_ceiling_cadence', CeilingCadence())
    return _SHARED_CADENCES.setdefault(key, CeilingCadence())


def purge_at_ceiling(ledger, capacity, purge_oldest, now=None):
    """ADR 0078 amendment "purge at the ceiling": a ledger that gets rows from each turn and is
    full after its window purge removes its oldest finished rows that are older than the longest run,
    so the ceiling bounds its disk. A ledger with no such row still refuses. Returns the rows removed."""
    now = time.time() if now is None else now
    removed = purge_oldest(max(1, min(capacity // CEILING_PURGE_DIVISOR, CEILING_PURGE_MAX_ROWS)),
                           now - CEILING_PURGE_MIN_AGE_SECONDS)
    if removed:
        logging.getLogger(__name__).warning(
            'Ledger at its ceiling removed its oldest finished rows: ledger=%s removed=%s capacity=%s',
            ledger, removed, capacity)
    return removed


_PURGED_AT = {}


class RetainedLedger:
    """Mixin: ``purge(now)`` is the store's own; this adds the cadence of ``purge_interval``.

    ``maintain`` is what a serving loop calls each pass and what a store calls
    before it reserves; it purges only when a purge interval has elapsed, so
    the call is cheap on every other pass.
    """

    _purged_at = None
    purge_interval = PURGE_INTERVAL_SECONDS

    def maintain(self, now=None):
        now = time.time() if now is None else now
        # A ledger whose records name a ledger key keeps one purge time in the process. The
        # controller opens a policy store for each dispatch tick, and each new store purged at once.
        key = getattr(getattr(self, 'records', None), 'ledger_key', None)
        last = _PURGED_AT.get(key) if key is not None else self._purged_at
        if last is not None and now - last < self.purge_interval:
            return 0
        with observe('job', 'bookkeeping_retention'):
            removed = self.purge(now)
        self._purged_at = now
        if key is not None:
            _PURGED_AT[key] = now
        return removed

    def purge(self, now=None):
        raise NotImplementedError


def maintain_all(stores, label):
    """Run ``maintain`` on each store that has one; a failure is logged, never raised.

    The serving loop is not the place to fail: a purge that cannot run leaves
    the ledger exactly as bounded as it was, and the ceiling still applies.
    """
    for store in stores:
        maintain = getattr(store, 'maintain', None)
        if maintain is None:
            continue
        try:
            maintain()
        except Exception as exc:  # noqa: BLE001 - logged, never raised into the loop
            print(f"{time.strftime('%H:%M:%S')} {label} retention purge failed: {type(exc).__name__}",
                  file=sys.stderr, flush=True)
