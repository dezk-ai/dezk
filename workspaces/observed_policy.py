"""The observed candidate a generation's services evaluate beside the enforced
policy (ADR 0120 observe mode).

`NodeHostnameNetwork` writes the compiled candidate to each live generation
root as `observed-policy.json` and removes it when the observation ends. The
DNS authority and the address gateway read it through this loader after an
admitted flow, to report what the candidate would have denied. The file is
never read to admit a flow: a missing, oversized, or invalid file means no
observation, and the enforced policy decides exactly as before.

An application guard, never a boundary.
"""
import os
import stat
import time

from .firecracker import ProviderDenied
from .node_authority import checked_hostname_policy


OBSERVED_POLICY_FILE = 'observed-policy.json'
MAX_OBSERVED_BYTES = 256 * 1024
STAT_INTERVAL = 1.0


class ObservedPolicyLoader:
    """Return the generation's observed candidate, or None.

    The file is stat'ed at most once per `interval` seconds and re-read only
    when its identity (inode, size, mtime) changed. An invalid file counts as
    an invalid load and reads as absent until it changes again."""

    def __init__(self, root, *, clock=time.monotonic, interval=STAT_INTERVAL):
        if not callable(clock) or type(interval) not in (int, float) or interval < 0:
            raise ProviderDenied('Observed policy loader configuration is invalid.')
        self.path = os.path.join(os.fspath(root), OBSERVED_POLICY_FILE)
        self.clock = clock
        self.interval = interval
        self.counts = {'loads': 0, 'invalid': 0}
        self._checked_at = None
        self._identity = None
        self._value = None

    def _load(self):
        descriptor = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                raise ProviderDenied('Observed policy file is not private.')
            if info.st_size > MAX_OBSERVED_BYTES:
                raise ProviderDenied('Observed policy file is too large.')
            raw = os.read(descriptor, MAX_OBSERVED_BYTES + 1)
        finally:
            os.close(descriptor)
        if len(raw) > MAX_OBSERVED_BYTES:
            raise ProviderDenied('Observed policy file is too large.')
        return checked_hostname_policy(raw)

    def current(self):
        now = self.clock()
        if self._checked_at is not None and now - self._checked_at < self.interval:
            return self._value
        self._checked_at = now
        try:
            info = os.lstat(self.path)
        except OSError:
            self._identity, self._value = None, None
            return None
        identity = (info.st_ino, info.st_size, info.st_mtime_ns)
        if identity == self._identity:
            return self._value
        self._identity = identity
        self.counts['loads'] += 1
        try:
            self._value = self._load()
        except Exception:
            self.counts['invalid'] += 1
            self._value = None
        return self._value
