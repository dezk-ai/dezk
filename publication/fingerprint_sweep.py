"""Observed change evidence and a staggered safety sweep: application guards."""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import time

from .node_sources import Fingerprint, fingerprint

SWEEP_SECONDS = 300
RETRY_SECONDS = 5


@dataclass(frozen=True)
class Evidence:
    sources: Fingerprint
    since: datetime
    bound: datetime | None
    document: str
    until: float
    source_until: float


class FingerprintSweep:
    """Publisher-thread evidence only; the poll has its own locked cache.

    Full builds capture the baseline before assembly. Observed changes remove
    evidence before any renewal. A sweep never grants evidence without a build.
    """
    def __init__(self, *, monotonic=None, reader=None):
        self.monotonic = time.monotonic if monotonic is None else monotonic
        self.reader = fingerprint if reader is None else reader
        self.entries, self.deadlines = {}, {}
        self.versions, self.serial = {}, 0

    def changed(self, tenant, source=None):
        if tenant is None:
            self.versions.clear()
        elif tenant in self.versions:
            self.serial += 1
            self.versions[tenant] = self.serial
        self.entries = {key: value for key, value in self.entries.items()
                        if tenant is not None and key.tenant != tenant}

    def reset(self):
        self.entries.clear()
        self.deadlines.clear()
        self.versions.clear()

    def retain(self, tenants):
        self.entries = {key: value for key, value in self.entries.items() if key.tenant in tenants}
        self.deadlines = {key: value for key, value in self.deadlines.items() if key in tenants}
        self.versions = {key: value for key, value in self.versions.items() if key in tenants}

    def next_at(self):
        return min(self.deadlines.values(), default=float('inf'))

    def _next(self, tenant):
        # Stable phases keep restart and company ordering from aligning scans.
        phase = int(hashlib.sha256(tenant.encode()).hexdigest()[:16], 16) / 2**64 * SWEEP_SECONDS
        at = self.monotonic()
        return ((at - phase) // SWEEP_SECONDS + 1) * SWEEP_SECONDS + phase

    def read(self, tenant, since):
        return self.reader(tenant, since=since, renewable_bounds=False)

    def get(self, binding, raw, now):
        entry = self.entries.get(binding)
        if (entry is None or self.monotonic() >= entry.until
                or (entry.bound is not None and now >= entry.bound)
                or hashlib.sha256(raw).hexdigest() != entry.document):
            return None
        return entry

    def version(self, tenant):
        if tenant not in self.versions:
            self.serial += 1
            self.versions[tenant] = self.serial
        return self.versions[tenant]

    def remember(self, binding, sources, now, document, compiled_bound, *, expected=None, observed_at=None):
        if expected is not None and self.versions.get(binding.tenant) != expected:
            return
        if sources is None:
            self.changed(binding.tenant)
            return
        bounds = [value for value in (sources.bound, compiled_bound) if value is not None]
        bound = min(bounds) if bounds else None
        at = self.monotonic() if observed_at is None else observed_at
        source_until = at + (bound - now).total_seconds() if bound else float('inf')
        until = min(at + SWEEP_SECONDS, source_until)
        self.entries[binding] = Evidence(sources, now, bound, hashlib.sha256(document.encode()).hexdigest(),
                                         until, source_until)
        self.deadlines.setdefault(binding.tenant, self._next(binding.tenant))

    def renewed(self, binding, raw):
        entry = self.entries.get(binding)
        if entry is not None:
            self.entries[binding] = replace(entry, document=hashlib.sha256(raw).hexdigest())

    def sweep(self, now):
        """Return companies requiring full work; errors remove all their evidence."""
        changed = set()
        for tenant, deadline in list(self.deadlines.items()):
            if self.monotonic() < deadline:
                continue
            self.deadlines[tenant] = self._next(tenant)
            entries = [(key, value) for key, value in self.entries.items() if key.tenant == tenant]
            if not entries:
                changed.add(tenant)
                continue
            try:
                current = self.read(tenant, now)
                if current is None:
                    raise ValueError('Company source unavailable.')
                differences = {name for _, entry in entries for name in
                    set(entry.sources.parts) | set(current.parts)
                    if entry.sources.parts.get(name) != current.parts.get(name)}
                if any(entry.sources.digest != current.digest for _, entry in entries):
                    changed.add(tenant)
                    names = ','.join(sorted(differences)) or 'settings'
                    print(f'{time.strftime("%H:%M:%S")} Publication fingerprint mismatch: '
                          f'tenant={tenant} source={names}', flush=True)
                else:
                    # Keep the original source/compiled bound. The sweep does not
                    # prove a computation after a time-only source transition.
                    for key, entry in entries:
                        until = min(self.monotonic() + SWEEP_SECONDS, entry.source_until)
                        self.entries[key] = replace(entry, until=until)
            except Exception as exc:
                changed.add(tenant)
                self.deadlines[tenant] = self.monotonic() + RETRY_SECONDS
                print(f'{time.strftime("%H:%M:%S")} Publication fingerprint sweep unavailable: '
                      f'tenant={tenant} reason={type(exc).__name__}', flush=True)
            if tenant in changed:
                self.changed(tenant)
        return changed

    @staticmethod
    def expiry(entry):
        return entry.bound or datetime.max.replace(tzinfo=timezone.utc)
