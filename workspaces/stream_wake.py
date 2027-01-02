"""Wake open chat streams when runtime rows change.

Writers send ``pg_notify`` on one channel of the runtime database. Admission
sends it inside the write transaction; the content service sends it after its
write commits, coalesced. PostgreSQL delivers a notice only after the sending
transaction commits, so a woken reader sees the write. Each chat edge process
holds one listener connection and wakes the streams that follow a key. An open
page with no change then costs no database read.

A key is a digest, so a payload names no tenant, subject or room. A notice
grants nothing: a woken stream runs its usual authenticated reads, and any
database role can send a notice. This is an application guard, not a
security boundary.
"""
import asyncio
import hashlib
import logging
import math
import re
import threading
import time

CHANNEL = 'runtime_change'
# Every stream reads once: a sender started and may have lost earlier notices.
EVERY = 'every'
# The content service stored work that waits for its authority, such as a background job. This key goes to a
# channel of the publisher, which then does its next maintenance pass now. It names no company and grants nothing.
AUTHORITY_DUE = 'authority-due'
NOTIFY = ("SELECT pg_catalog.pg_notify(CASE key WHEN 'authority-due' THEN 'authority_due' "
          "ELSE 'runtime_change' END, key) FROM unnest(%s::text[]) AS key")
KEY = re.compile('[0-9a-f]{32}')
# A page that reconnects within this time learns whether its member changed while
# it was away; the page itself counts a longer gap as a change.
RECENT_SECONDS = 15.
# ADR 0225: control-plane surfaces of a page, and the publisher's heartbeat that
# shows their notices reach this database. The connector services send
# 'approvals' when a member's write approvals change. A tool kind
# can add its own topics (:func:`topics`).
TOPICS = ('apps', 'model', 'rooms', 'announcements', 'approvals')
CONTROL = 'control'
CONTROL_SECONDS = 150.


def _key(*parts):
    return hashlib.sha256('\0'.join(parts).encode()).hexdigest()[:32]


def owner_key(owner):
    """A member's conversations and admission rows."""
    return _key('owner', owner['tenant'], owner['subject'])


def room_key(tenant, room):
    return _key('room', tenant, room)


def account_key(tenant, subject, topic):
    return _key('account', tenant, subject, topic)


def company_key(tenant, topic):
    return _key('company', tenant, topic)


def platform_key(topic):
    return _key('platform', topic)


# The publisher published the authority of a room turn, a background job or an agent message, so one can be due.
# The key names no company, and the chat runtime reads its due lists as before.
ROOM_DUE = _key('room-due')


def topics():
    """The account topics: :data:`TOPICS`, then the topics of the tool kind that gives ``wake_topics``. The open edition adds none."""
    from .extensions import part
    return TOPICS + tuple(part('tools', 'wake_topics') or ())


def account_keys(owner):
    """ADR 0225: the member, company and platform key of each topic -> (topic, scope)."""
    keys = {}
    for topic in topics():
        keys[account_key(owner['tenant'], owner['subject'], topic)] = (topic, 'member')
        keys[company_key(owner['tenant'], topic)] = (topic, 'company')
        keys[platform_key(topic)] = (topic, 'platform')
    return keys


class WakeSender:
    """Coalesce keys for ``delay`` seconds and send them in one statement.

    ``send`` takes a sorted list of keys. A failed send keeps its keys and
    retries, at most once a second, so a database outage loses no notice."""
    delay = 0.1
    retry_seconds = 1.0

    def __init__(self, send):
        self.send, self.pending, self.closed = send, {EVERY}, False
        self.condition = threading.Condition()
        self.thread = threading.Thread(target=self._run, name='stream-wake-sender', daemon=True)
        self.thread.start()

    def mark(self, key):
        with self.condition:
            self.pending.add(key)
            self.condition.notify()

    def _run(self):
        while True:
            with self.condition:
                while not self.pending and not self.closed:
                    self.condition.wait()
                if self.closed:
                    return
            time.sleep(self.delay)
            with self.condition:
                keys, self.pending = sorted(self.pending), set()
            try:
                self.send(keys)
            except Exception as exc:
                logging.getLogger(__name__).warning('Stream wake send failed: %s', type(exc).__name__)
                with self.condition:
                    self.pending.update(keys)
                time.sleep(self.retry_seconds)

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify()
        self.thread.join(5)


class Follow:
    """One stream's wake: ``event`` is set by a notice for one of its keys,
    and ``fired`` holds those keys until the stream takes them."""
    def __init__(self, keys):
        self.keys, self.fired, self.event = frozenset(keys), set(), asyncio.Event()

    def take(self):
        fired, self.fired = self.fired, set()
        self.event.clear()
        return fired


class WakeHub:
    """The streams of one edge process by key; call it on the event loop only.

    Streams rely on notices only while ``healthy``: the listener is connected.
    A new connection wakes every stream once, for a notice lost while it was
    down. The hub also keeps the keys of the last ``RECENT_SECONDS``, for a
    stream that opens after a dropped one."""
    def __init__(self, clock=time.monotonic):
        self.streams, self.healthy, self.clock = {}, False, clock
        # Key -> time of its last notice, oldest first; and the last time every key changed.
        self.fired_at, self.everyone_at = {}, -math.inf
        # Thread-safe followers outside the event loop, such as the statement pins.
        self.observers = []
        self.control_at = -math.inf

    def follow(self, keys):
        follow = Follow(keys)
        for key in follow.keys:
            self.streams.setdefault(key, set()).add(follow)
        return follow

    def leave(self, follow):
        for key in follow.keys:
            streams = self.streams.get(key)
            if streams is not None:
                streams.discard(follow)
                if not streams:
                    del self.streams[key]

    def wake(self, keys):
        for observer in self.observers:
            observer.wake(keys)
        now = self.clock()
        for key in keys:
            if key == CONTROL:
                self.control_at = now
                continue
            if key == EVERY:
                self.everyone_at = now
            else:
                self.fired_at.pop(key, None)
                self.fired_at[key] = now
            woken = ({stream for streams in self.streams.values() for stream in streams}
                     if key == EVERY else self.streams.get(key, ()))
            for stream in woken:
                stream.fired.update(stream.keys if key == EVERY else (key,))
                stream.event.set()
        while self.fired_at:
            oldest = next(iter(self.fired_at))
            if now - self.fired_at[oldest] < RECENT_SECONDS:
                break
            del self.fired_at[oldest]

    def control_live(self):
        """ADR 0225: control-plane notices reach the listener."""
        return self.healthy and self.clock() - self.control_at < CONTROL_SECONDS

    def changed_recently(self, key):
        """True when a notice named ``key``, or every key, in the last ``RECENT_SECONDS``."""
        return self.clock() - max(self.fired_at.get(key, -math.inf), self.everyone_at) < RECENT_SECONDS

    def set_health(self, healthy):
        for observer in self.observers:
            observer.set_health(healthy)
        if healthy and not self.healthy:
            self.healthy = True
            self.wake((EVERY,))
        elif not healthy and self.healthy:
            self.healthy = False
            # Each stream goes back to its signature poll at its next tick.
            for streams in self.streams.values():
                for stream in streams:
                    stream.event.set()


def statement_key(tenant):
    """A company's published statement (ADR 0024 amendment of 2026-11-12)."""
    return company_key(tenant, 'statement')


class StatementNotices:
    """Which pinned company statements a change notice made stale; safe from any thread.

    A pin is current only while the listener is connected, the notice of its company has not come since
    it was pinned, and no reconnection happened since. Otherwise the host pins again, as it did before.
    This is an application guard: a notice grants nothing, and a lost notice ends with a reconnection."""

    def __init__(self):
        self.lock, self.healthy, self.epoch, self.stale = threading.Lock(), False, 0, set()

    def wake(self, keys):
        with self.lock:
            if EVERY in keys:
                self.epoch += 1
                self.stale.clear()
            self.stale.update(key for key in keys if KEY.fullmatch(key))

    def set_health(self, healthy):
        with self.lock:
            if healthy != self.healthy:
                self.healthy = healthy
                self.epoch += 1
                self.stale.clear()

    def begin(self, tenant):
        """Before a pin: forget this company's notice and return the mark the pin is taken under."""
        with self.lock:
            self.stale.discard(statement_key(tenant))
            return self.epoch if self.healthy else None

    def current(self, tenant, mark):
        with self.lock:
            return (mark is not None and self.healthy and mark == self.epoch
                    and statement_key(tenant) not in self.stale)


class WakeListener:
    """One thread that holds the LISTEN connection and passes keys to the hub.

    ``connect`` returns an autocommit connection that already listens on
    ``CHANNEL``. The thread only forwards payloads, so it never holds the
    server's notification queue."""
    timeout = 1.0
    backoff_seconds = (1, 2, 5, 10, 30)

    def __init__(self, connect, hub, loop):
        self.connect, self.hub, self.loop = connect, hub, loop
        self.closed, self.connection = threading.Event(), None
        self.thread = threading.Thread(target=self._run, name='stream-wake-listener', daemon=True)

    def start(self):
        self.thread.start()

    def _health(self, healthy):
        try:
            self.loop.call_soon_threadsafe(self.hub.set_health, healthy)
        except RuntimeError:
            self.closed.set()

    def _run(self):
        failures = 0
        while not self.closed.is_set():
            try:
                self.connection = self.connect()
                self._health(True)
                failures = 0
                while not self.closed.is_set():
                    for notice in self.connection.notifies(timeout=self.timeout):
                        if notice.channel == CHANNEL and (notice.payload in (EVERY, CONTROL) or KEY.fullmatch(notice.payload)):
                            self.loop.call_soon_threadsafe(self.hub.wake, (notice.payload,))
            except Exception as exc:
                if not self.closed.is_set():
                    logging.getLogger(__name__).warning('Stream wake listener failed: %s', type(exc).__name__)
            finally:
                self._health(False)
                connection, self.connection = self.connection, None
                if connection is not None:
                    connection.close()
            self.closed.wait(self.backoff_seconds[min(failures, len(self.backoff_seconds) - 1)])
            failures += 1

    def close(self):
        self.closed.set()
        self.thread.join(self.timeout + 5)
