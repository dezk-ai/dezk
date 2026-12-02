"""The change feed of one node's dispatch service (ADR 0282 decision 2).

The dispatch service and the node authority report each committed change here: a
dispatch write names its run, and a change of the node authority, a drain or a seal names
the whole node. A caller polls the feed and keeps a check result only while the feed
shows that nothing changed for that run. A change carries no authority: it only
tells a caller to read again. This is an application guard, not a security boundary.
"""
from collections import deque
from .identifiers import json_copy
import threading
import time
from uuid import UUID, uuid4

from .firecracker import ProviderDenied

# The changes kept for callers that poll late; a caller further behind gets a gap.
LIMIT = 4096
# More runs than this in one answer are given as a change of the whole node.
RUNS_PER_ANSWER = 256
# A caller polls this often; a kept result is used only while the last answer is this new.
POLL_SECONDS = .025
FRESH_SECONDS = .1
# After a failed poll the caller waits this long; it keeps nothing meanwhile, so every check reads.
FAILED_POLL_SECONDS = 1.0
# A kept result is not used this near its lease or its run deadline.
EXPIRY_MARGIN_SECONDS = 1.0
# A guard only: a node has at most a few hundred live runs, and each retire drops its result.
# More kept results than this are all dropped, and the next checks read.
KEPT_LIMIT = 65536


def report(core, run=None):
    """Report a committed change of a core that has a feed; a core without one reports nothing."""
    feed = getattr(core, 'feed', None)
    if feed is not None:
        feed.changed(run)


class ChangeFeed:
    """A sequence of changes for one process lifetime; a new process has a new epoch."""

    def __init__(self):
        self.epoch = str(uuid4())
        self._lock = threading.Lock()
        self._sequence = 0
        self._changes = deque(maxlen=LIMIT)

    def changed(self, run=None):
        """Report a committed change of one run, or of the whole node when ``run`` is None.

        The callers pass a run identifier that they checked; this parse is only a guard."""
        if run is not None:
            run = str(UUID(run))
        with self._lock:
            self._sequence += 1
            self._changes.append((self._sequence, run))

    def since(self, epoch, after):
        """The changes after ``after`` in ``epoch``; a gap when they are not all kept."""
        with self._lock:
            sequence = self._sequence
            oldest = self._changes[0][0] if self._changes else sequence + 1
            if epoch != self.epoch or not oldest - 1 <= after <= sequence:
                return dict(epoch=self.epoch, sequence=sequence, gap=True, node=False, runs=[])
            items = [run for number, run in self._changes if number > after]
        runs = sorted({run for run in items if run is not None})
        node = None in items or len(runs) > RUNS_PER_ANSWER
        return dict(epoch=self.epoch, sequence=sequence, gap=False, node=node, runs=[] if node else runs)


class DispatchChangesService:
    """The read-only socket service of the feed, for the dispatch readers."""

    def __init__(self, feed, *, reader_uids):
        if not isinstance(feed, ChangeFeed) or not reader_uids or any(
                type(uid) is not int or uid < 0 for uid in reader_uids):
            raise ProviderDenied('Dispatch change readers required.')
        self.feed, self.reader_uids = feed, frozenset(reader_uids)

    def handle(self, request, uid):
        if type(uid) is not int or uid not in self.reader_uids:
            raise ProviderDenied('Dispatch change reader denied.')
        if (type(request) is not dict or set(request) != {'action', 'epoch', 'after'}
                or request['action'] != 'changes' or type(request['after']) is not int or request['after'] < 0
                or request['epoch'] is not None and type(request['epoch']) is not str):
            raise ProviderDenied('Invalid dispatch change request.')
        return self.feed.since(request['epoch'], request['after'])


class DispatchCopy:
    """A caller's kept check results, used only while the change feed shows no change (ADR 0282).

    A full check marks the feed sequence before it reads, and its result is kept only if
    no change after that mark names its run or the node. A kept result is used only while
    the last feed answer is at most ``FRESH_SECONDS`` old and the grant is not near its
    lease or run deadline. Any other case, and any feed failure, reads as before.
    This is an application guard, not a security boundary.
    """

    def __init__(self, path, *, server_uid, clock=time.monotonic, wall=None):
        self.path, self.server_uid, self._clock = str(path), server_uid, clock
        # The wall clock of the grants' lease and run deadline, as NodeDispatchClient.call reads it.
        self.wall = wall or (lambda: time.time_ns() / 1_000_000_000)
        self._lock = threading.Lock()
        self._epoch, self._sequence, self._node = None, 0, 0
        # What lookup and mark read without the lock, replaced as one tuple under the lock.
        self._published = (None, 0, None)
        self._kept, self._changed = {}, {}
        # ADR 0282 amendment of 2026-11-12 (decision F): node authority reads of this process, kept
        # until a change names the node. A dispatch change of one run does not touch them.
        self._node_kept = {}
        self._thread, self._stop = None, threading.Event()

    def start(self):
        if self._thread is not None:
            return  # Each check calls this; once the poll thread runs it takes no lock.
        with self._lock:
            if self._thread is None and not self._stop.is_set():
                self._thread = threading.Thread(target=self._run, name='dispatch-changes', daemon=True)
                self._thread.start()

    def close(self):
        """End the poll thread; every later check reads."""
        self._stop.set()
        with self._lock:
            self._published = (self._epoch, self._sequence, None)
            self._kept.clear()
            self._node_kept.clear()

    def _run(self):
        while not self._stop.is_set():
            self._stop.wait(POLL_SECONDS if self.poll() else FAILED_POLL_SECONDS)

    def poll(self):
        from .service_rpc import rpc
        with self._lock:
            request = {'action': 'changes', 'epoch': self._epoch, 'after': self._sequence}
        try:
            answer = rpc(self.path, request, expected_uid=self.server_uid)
            if (type(answer) is not dict or set(answer) != {'epoch', 'sequence', 'gap', 'node', 'runs'}
                    or type(answer['epoch']) is not str or type(answer['sequence']) is not int
                    or type(answer['gap']) is not bool or type(answer['node']) is not bool
                    or type(answer['runs']) is not list or any(type(run) is not str for run in answer['runs'])):
                raise ValueError
        except Exception:  # noqa: BLE001 - a feed that fails keeps nothing usable.
            with self._lock:
                self._published = (self._epoch, self._sequence, None)
                self._kept.clear()
                self._node_kept.clear()
            return False
        with self._lock:
            sequence = answer['sequence']
            if answer['gap'] or answer['epoch'] != self._epoch or sequence < self._sequence:
                self._epoch, self._node = answer['epoch'], sequence
                self._kept.clear()
                self._node_kept.clear()
                self._changed.clear()
            else:
                if answer['node']:
                    self._node = sequence
                    self._kept.clear()
                    self._node_kept.clear()
                for run in answer['runs']:
                    self._kept.pop(run, None)
                    self._changed[run] = sequence
                if len(self._changed) > 2 * LIMIT:
                    self._changed = {run: number for run, number in self._changed.items() if number > sequence - LIMIT}
            self._sequence = sequence
            self._published = (self._epoch, sequence, self._clock())
        return True

    def _fresh(self, heard):
        return heard is not None and self._clock() - heard <= FRESH_SECONDS

    def lookup(self, run):
        """The kept grant of ``run``, or None when it must be read.

        Each check of a turn calls this, so it reads without the lock. It tests freshness
        before it reads the entry, so a poll between the two reads can only remove the entry. A kept
        grant is a private copy that nothing changes."""
        # Freshness first, then the entry (review of an internal merge request): an entry that a poll removes after the
        # test is not found, and one that keep stores after it passed keep's checks of the newer position.
        if not self._fresh(self._published[2]):
            return None
        item = self._kept.get(run)
        if item is None:
            return None
        grant = item[0]
        if self.wall() + EXPIRY_MARGIN_SECONDS >= min(grant['expires_at'], grant['run_deadline']):
            with self._lock:
                if self._kept.get(run) is item:
                    del self._kept[run]
            return None
        return json_copy(grant)

    def node_lookup(self, key):
        """The kept node authority read of ``key``, or None when it must be read (decision F).
        Freshness first, then the entry, as in ``lookup``. The value is shared: a caller only reads it."""
        if not self._fresh(self._published[2]):
            return None
        item = self._node_kept.get(key)
        if item is None:
            return None
        if self.wall() + EXPIRY_MARGIN_SECONDS >= item[1]:
            with self._lock:
                if self._node_kept.get(key) is item:
                    del self._node_kept[key]
            return None
        return item[0]

    def node_keep(self, key, value, mark, expires_at):
        """Keep a node authority read, unless a change after ``mark`` names the node."""
        with self._lock:
            if (mark is None or mark[0] != self._epoch or mark[1] < self._node
                    or mark[1] < self._sequence - LIMIT):
                return
            if len(self._node_kept) >= KEPT_LIMIT:
                self._node_kept.clear()
            self._node_kept[key] = (value, expires_at)

    def mark(self):
        """The feed position before a full check reads, or None when the feed is not fresh."""
        epoch, sequence, heard = self._published
        return (epoch, sequence) if self._fresh(heard) else None

    def keep(self, run, grant, mark):
        """Keep a full check's grant, unless a change after ``mark`` names its run or the node."""
        kept = json_copy(grant)  # The copy runs before the lock.
        with self._lock:
            if (mark is None or mark[0] != self._epoch or mark[1] < self._node
                    or self._changed.get(run, 0) > mark[1] or mark[1] < self._sequence - LIMIT):
                return
            if len(self._kept) >= KEPT_LIMIT:
                self._kept.clear()
            self._kept[run] = (kept, mark[1])
