"""One retained helper process per subject, reused across that subject's turns.

The interactive launcher keeps a reviewer service per
workspace across serial turns (ADR 0068). Several owners' turns run on
threads of one launcher, so the get-or-create for a subject must be one
step: two turns arriving together for the same subject would otherwise each
build a process and one would be dropped unclosed. A process whose child
has exited is replaced, and the old handle is closed first.

The step is per subject. Building a helper spawns a process, and holding one
registry-wide lock across that build made every other workspace's first turn
of a restart wait behind it, on top of the launcher's own start-up.
"""
import threading


class RetainedProcesses:
    """A registry of subject -> live helper, with one lock around get-or-create."""

    def __init__(self, build, *, register=None):
        if not callable(build) or (register is not None and not callable(register)):
            raise TypeError("RetainedProcesses needs callables")
        self.build, self.register = build, register
        self.entries = {}
        self.lock = threading.Lock()
        self.subject_locks = {}

    @staticmethod
    def alive(entry):
        child = getattr(entry, "child", None)
        return child is not None and child.poll() is None

    def _subject_lock(self, subject):
        with self.lock:
            return self.subject_locks.setdefault(subject, threading.Lock())

    def get(self, subject):
        """The subject's live helper, building or replacing it under its own lock.

        Another subject's build never blocks this one; this subject's two
        concurrent turns still build exactly one process between them.
        """
        with self.lock:
            entry = self.entries.get(subject)
            if entry is not None and self.alive(entry):
                return entry
        with self._subject_lock(subject):
            with self.lock:
                previous = self.entries.get(subject)
            if previous is not None and self.alive(previous):
                return previous
            if previous is not None:
                previous.close()
            entry = self.build(subject)
            with self.lock:
                self.entries[subject] = entry
            if self.register is not None:
                self.register(subject, entry)
            return entry

    def drop(self, subject):
        """Close and forget one subject's helper, if any; a later get rebuilds it."""
        with self._subject_lock(subject):
            with self.lock:
                entry = self.entries.pop(subject, None)
            if entry is not None:
                entry.close()
        return entry is not None

    def close_all(self):
        with self.lock:
            entries, self.entries = list(self.entries.values()), {}
            self.subject_locks = {}
        for entry in entries:
            entry.close()
