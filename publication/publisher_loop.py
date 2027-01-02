"""ADR 0162 host driver seam; this is an application guard."""
from contextlib import closing
from datetime import datetime
import time
from typing import Protocol

from django.db import InterfaceError, OperationalError, connection
from django.utils import timezone

from .authority_changes import prune_processed, read_changes
from workspaces.metric_hooks import record
from workspaces.stream_wake import AUTHORITY_DUE


class PublisherDriver(Protocol):
    def step(self) -> None:
        """Process source changes and due timers; failures grant no authority."""
        ...

    def wait(self) -> None:
        """Wait until the next timer or wake signal; reconnect after a failure."""
        ...

    def close(self) -> None:
        """Release the private listener connection."""
        ...


MAINTENANCE_SECONDS = 5
CATCH_UP_SECONDS = 60
# A notice that work waits for its authority starts a maintenance pass, but not within this time of the last one.
AUTHORITY_DUE_SECONDS = 1
SQLITE_POLL_SECONDS = 1
POLL_HEALTH_SECONDS = 1
POLL_HEALTH_LEAD_SECONDS = 0.1


def _log(message, exc):
    # Note: a refusal of a tree that lost a guard hook or part gives its text, so it shows in the log.
    from workspaces.edition import EditionRefused
    reason = f'{type(exc).__name__}: {exc}' if isinstance(exc, EditionRefused) else type(exc).__name__
    print(f'{time.strftime("%H:%M:%S")} Publication {message}: reason={reason}', flush=True)


class PostgresWake:
    """A separate autocommit connection; notification payloads grant no authority."""
    def __init__(self):
        self.connection = None

    def connect(self):
        """True on a new connection, so the loop rebuilds and catches up."""
        if self.connection is not None and not self.connection.closed:
            return False
        import psycopg
        self.close()
        candidate = psycopg.connect(**{**connection.get_connection_params(),
                                      'autocommit': True, 'connect_timeout': 1})
        try:
            from django.conf import settings
            expected = getattr(settings, 'CONTROL_PLANE_DATABASE_IDENTITY', None)
            if expected is not None:
                from control_plane.database_profile import verify_listener_identity
                verify_listener_identity(candidate, expected)
            candidate.execute('LISTEN authority_change')
            candidate.execute('LISTEN authority_due')
        except Exception:
            candidate.close()
            raise
        self.connection = candidate
        return True

    def wait(self, seconds):
        """Whether the change log can have news, or AUTHORITY_DUE when stored work waits for its authority."""
        if self.connection is None:
            time.sleep(min(SQLITE_POLL_SECONDS, seconds))
            return True
        try:
            with closing(self.connection.notifies(timeout=seconds, stop_after=1)) as notices:
                notice = next(notices, None)
                return AUTHORITY_DUE if notice is not None and notice.channel == 'authority_due' else notice is not None
        except Exception:
            self.close()
            raise

    def heartbeat(self):
        """ADR 0225: tell the chat edges that control-plane notices reach this database."""
        if self.connection is not None and not self.connection.closed:
            self.connection.execute("SELECT pg_catalog.pg_notify('runtime_change', 'control')")

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None


class PublicationLoop:
    """Changed-company work plus optional shared five-second maintenance.

    publish(tenants, full=False) returns (successful source bounds, failures).
    maintain(known, pending, renew=bool) returns companies needing full work.
    With shared maintenance, one company publishes per step in round-robin order.
    Without that callback the legacy full maintenance pass remains.
    A failure remains pending. Each successful result is a tenant -> datetime
    or None entry; the next source time is independent of a notification.
    """
    def __init__(self, companies, publish, *, reader=None, prune=None, wake=None,
                 wall=None, monotonic=None, sleep=None, poll_cache=None, content_changes=None, source_changes=None, maintain=None):
        self.companies, self.publish = companies, publish
        self.reader = read_changes if reader is None else reader
        self.prune = prune_processed if prune is None else prune
        self.wake = wake
        self.poll_cache = poll_cache
        self.content_changes = content_changes
        self.source_changes = source_changes
        self.maintain = maintain
        self.stream_ok = False
        self.force_full = False
        self.wall = timezone.now if wall is None else wall
        self.monotonic = time.monotonic if monotonic is None else monotonic
        self.sleep = time.sleep if sleep is None else sleep
        self.cursor = 0
        self.known = ()
        self._last_publication = None
        self.pending, self.bounds, self.retry_at, self.errors = set(), {}, {}, {}
        self.read_requested = True
        self.maintained_at = self.maintenance_at = self.read_at = self.prune_at = 0.0
        self.heartbeat_at = 0.0

    def step(self):
        started, outcome = time.monotonic(), 'failed'
        try:
            result = self._step()
            outcome = ('healthy' if not self.pending and not self.errors and self.stream_ok
                       and not self.read_requested and not self.force_full else 'degraded')
            return result
        except BaseException:
            self._invalidate_listener()
            raise
        finally:
            record('publication', outcome, started, pending=len(self.pending))

    def _invalidate_listener(self):
        """A database error can precede any error on the separate LISTEN socket."""
        self.stream_ok = False
        if self.poll_cache is not None:
            self.poll_cache.unavailable()
        if self.wake is not None:
            self.wake.close()

    def _read(self, at, listener_ok):
        self.read_requested = False
        self.read_at = at + (CATCH_UP_SECONDS if self.wake is not None else SQLITE_POLL_SECONDS)
        try:
            batch = self.reader(self.cursor)
        except Exception as exc:
            _log('change log unavailable', exc)
            if self.source_changes is not None:
                self.source_changes.reset()
            self.pending.update(self.known)
            self.force_full = True
            if self.content_changes is not None:
                self.content_changes.reset()
            self.read_at = at + SQLITE_POLL_SECONDS
            self._invalidate_listener()
            return False
        else:
            self.stream_ok = listener_ok and not batch.more
            for row in batch.rows:
                if self.source_changes is not None:
                    self.source_changes.changed(row.tenant, row.source)
                if self.content_changes is not None:
                    self.content_changes.changed(row.tenant, row.source)
                affected = self.known if row.tenant is None else (row.tenant,)
                if self.poll_cache is not None:
                    self.poll_cache.invalidate(None if row.tenant is None else affected)
                for tenant in affected:
                    if tenant in self.known:
                        self.pending.add(tenant)
                        self.retry_at.pop(tenant, None)
                if row.source == 'world_assignment':
                    self.maintenance_at = 0.0
                self.cursor = row.id
            self.read_requested = batch.more
            return True

    def _step(self):
        at, now = self.monotonic(), self.wall()
        self.heartbeat_at = at + POLL_HEALTH_SECONDS
        lead = POLL_HEALTH_LEAD_SECONDS if self.poll_cache is not None else 0
        reconnect = False
        listener_ok = True
        if self.wake is not None:
            try:
                reconnect = self.wake.connect()
                if reconnect:
                    if self.source_changes is not None:
                        self.source_changes.reset()
                    if self.poll_cache is not None:
                        self.poll_cache.unavailable()
                    if self.content_changes is not None:
                        self.content_changes.reset()
            except Exception as exc:
                _log('listener unavailable', exc)
                listener_ok = False
                self.stream_ok = False
                if self.poll_cache is not None:
                    self.poll_cache.unavailable()
                self.read_requested = True
        maintenance = at >= self.maintenance_at - lead or reconnect
        if maintenance:
            previous = set(self.known)
            self.known = tuple(self.companies())
            if self.source_changes is not None:
                self.source_changes.retain(self.known)
            if self.content_changes is not None:
                self.content_changes.retain(self.known)
            if self.poll_cache is not None:
                self.poll_cache.retain(self.known)
            self.pending.intersection_update(self.known)
            self.bounds = {key: value for key, value in self.bounds.items() if key in self.known}
            self.retry_at = {key: value for key, value in self.retry_at.items() if key in self.known}
            self.errors = {key: value for key, value in self.errors.items() if key in self.known}
            self.pending.update(set(self.known) - previous if self.maintain is not None else self.known)
            self.maintained_at, self.maintenance_at = at, at + MAINTENANCE_SECONDS
        if reconnect:
            self.cursor = 0
            self.read_requested = True
            self.force_full = True
        if self.read_requested or at >= self.read_at - lead:
            # A later successful build cannot revive this step's lost listener.
            listener_ok = self._read(at, listener_ok) and listener_ok
        if self.read_requested:
            # Older committed batches must not invalidate a build just made.
            # Keep each read bounded and refuse memory polls until catch-up.
            if self.poll_cache is not None:
                self.poll_cache.suspend()
            return dict(self.errors)
        if self.source_changes is not None:
            missed = self.source_changes.sweep(now)
            self.pending.update(missed)
            for tenant in missed:
                self.retry_at.pop(tenant, None)
                if self.content_changes is not None:
                    self.content_changes.recheck(tenant)
            if missed and self.poll_cache is not None:
                self.poll_cache.invalidate(missed)
        full = self.force_full
        expired = {tenant for tenant, bound in self.bounds.items() if bound is not None and now >= bound}
        self.pending.update(expired)
        if self.content_changes is not None:
            for tenant in expired:
                self.content_changes.expired(tenant)
        # A fresh tick keeps unchanged polls live while maintenance runs.
        # A stalled operation still loses health after one second.
        if self.poll_cache is not None:
            if self.stream_ok and not self.read_requested:
                self.poll_cache.verified(min(self.read_at, self.maintenance_at, at + POLL_HEALTH_SECONDS))
            else:
                self.poll_cache.suspend()
        maintained = False
        if self.maintain is not None and (maintenance or self.pending) and not full:
            try:
                work = set(self.maintain(self.known, set(self.pending), renew=maintenance))
                if not work.issubset(self.known):
                    raise ValueError('Maintenance selected an unserved company.')
                self.pending.update(work)
                maintained = True
            except Exception as exc:
                _log('shared maintenance unavailable', exc)
                self.pending.update(self.known)
                self.force_full = full = True
                if self.source_changes is not None:
                    self.source_changes.reset()
                if self.content_changes is not None:
                    self.content_changes.reset()
                self._invalidate_listener()
                listener_ok = False
        ordered = self.known
        if self.maintain is not None and self._last_publication in ordered:
            start = ordered.index(self._last_publication) + 1
            ordered = ordered[start:] + ordered[:start]
        selected = tuple(tenant for tenant in ordered if tenant in self.pending
                         and (full or at >= self.retry_at.get(tenant, 0)))
        if self.maintain is not None and selected:
            selected = selected[:1]
            self._last_publication = selected[-1]
        failures = {}
        if selected:
            if self.maintain is not None and self.source_changes is not None:
                for tenant in selected:
                    self.source_changes.changed(tenant)
            if self.poll_cache is not None:
                # Deferred companies also have no current publication proof.
                self.poll_cache.invalidate(self.pending if self.maintain is not None else selected)
            succeeded, failures = self.publish(selected, full=full)
            if any(isinstance(error, (InterfaceError, OperationalError)) for error in failures.values()):
                self._invalidate_listener()
                listener_ok = False
            # Omitted results are failures too: never drop pending work on a partial reply.
            for tenant in selected:
                if tenant in succeeded and tenant not in failures:
                    bound = succeeded[tenant]
                    if bound is not None and (not isinstance(bound, datetime) or bound.tzinfo is None):
                        raise ValueError('Publication source bound invalid.')
                    self.bounds[tenant] = bound
                    self.pending.discard(tenant)
                    self.retry_at.pop(tenant, None)
                    self.errors.pop(tenant, None)
                else:
                    self.errors[tenant] = failures.get(tenant, RuntimeError('Publication did not complete.'))
                    self.bounds.pop(tenant, None)
                    self.retry_at[tenant] = at + MAINTENANCE_SECONDS
            self.force_full = False
            if self.poll_cache is not None:
                self._read(self.monotonic(), listener_ok)
        if maintained and not selected and self.poll_cache is not None:
            self._read(self.monotonic(), listener_ok)
        if self.poll_cache is not None:
            if self.stream_ok and not self.read_requested:
                # Completed work has fresh log evidence. Keep the other deadlines.
                completed_at = self.monotonic()
                self.poll_cache.verified(min(self.read_at, self.maintenance_at,
                                             completed_at + POLL_HEALTH_SECONDS))
            else:
                self.poll_cache.suspend()
        if at >= self.prune_at:
            self.prune_at = at + CATCH_UP_SECONDS
            try:
                self.prune(self.cursor, self.pending, now=now)
            except Exception as exc:
                _log('change log retention deferred', exc)
                if isinstance(exc, (InterfaceError, OperationalError)):
                    self._invalidate_listener()
            if self.wake is not None:
                try:
                    self.wake.heartbeat()
                except Exception as exc:
                    # The edges restore the page timers after 150 s without one.
                    _log('page notice heartbeat deferred', exc)
                    self._invalidate_listener()
        return dict(self.errors)

    def wait(self):
        at = self.monotonic()
        timers = [self.maintenance_at, self.read_at, self.prune_at]
        if self.source_changes is not None:
            timers.append(self.source_changes.next_at())
        timers += [self.retry_at.get(tenant, at) for tenant in self.pending]
        delay = min(timers) - at
        bounds = [(value - self.wall()).total_seconds() for value in self.bounds.values() if value is not None]
        seconds = max(0.2, min([delay, *bounds]))
        if self.read_requested:
            seconds = 0.2
        if self.poll_cache is not None:
            # Begin checks before their hard health limit. The ordinary
            # 200 ms retry floor must not sleep across this wake time.
            check_at = min(self.read_at, self.maintenance_at, self.heartbeat_at)
            seconds = min(seconds, max(0, check_at - POLL_HEALTH_LEAD_SECONDS - at))
        if self.wake is None:
            self.sleep(seconds)
        else:
            try:
                notified = self.wake.wait(seconds)
                if notified == AUTHORITY_DUE:
                    self.maintenance_at = min(self.maintenance_at, self.maintained_at + AUTHORITY_DUE_SECONDS)
                    return
                if notified and self.poll_cache is not None:
                    self.poll_cache.suspend()
                self.read_requested |= notified
            except Exception as exc:
                _log('listener disconnected', exc)
                self.stream_ok = False
                if self.poll_cache is not None:
                    self.poll_cache.unavailable()
                self.read_requested = True
                self.sleep(min(SQLITE_POLL_SECONDS, seconds))

    def close(self):
        if self.poll_cache is not None:
            self.poll_cache.unavailable()
        if self.source_changes is not None:
            self.source_changes.reset()
        if self.wake is not None:
            self.wake.close()
