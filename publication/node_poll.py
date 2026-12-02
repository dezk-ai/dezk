"""ADR 0162 shared poll contract; these checks are application guards."""


class NodePollCache:
    """Publisher-owned checked bytes, bounded by source and driver health times."""
    def __init__(self, node, world=None, *, wall=None, monotonic=None):
        import threading
        import time
        from django.utils import timezone
        self.node, self.world = node, world
        self.wall = timezone.now if wall is None else wall
        self.monotonic = time.monotonic if monotonic is None else monotonic
        self._lock = threading.Lock()
        self._entries = {}
        self._versions = {}
        self._serial = 0
        self._healthy_until = 0.0

    def invalidate(self, tenants=None):
        with self._lock:
            if tenants is None:
                self._entries.clear()
                self._versions.clear()
            else:
                for tenant in tenants:
                    self._entries.pop(tenant, None)
                    if tenant in self._versions:
                        self._serial += 1
                        self._versions[tenant] = self._serial

    def suspend(self):
        with self._lock:
            self._healthy_until = 0.0

    def unavailable(self):
        with self._lock:
            self._entries.clear()
            self._versions.clear()
            self._healthy_until = 0.0

    def retain(self, tenants):
        with self._lock:
            served = set(tenants)
            self._entries = {key: value for key, value in self._entries.items() if key in served}
            self._versions = {key: value for key, value in self._versions.items() if key in served}

    def verified(self, until):
        with self._lock:
            self._healthy_until = until

    def version(self, tenant):
        with self._lock:
            if tenant not in self._versions:
                self._serial += 1
                self._versions[tenant] = self._serial
            return self._versions[tenant]

    def store(self, document, source_bound, *, expected=None):
        from workspaces.node_authority import NodeAuthorityDocument
        from .node_authority import _document_bound
        if type(document) is not NodeAuthorityDocument or document.binding.node != self.node:
            raise ValueError('Checked node document required.')
        bound = _document_bound(document)
        if source_bound is not None:
            bound = min(bound, source_bound)
        # The monotonic deadline is fixed when this evidence is stored.
        # A wall clock rollback cannot extend a source or session deadline.
        deadline = self.monotonic() + (bound - self.wall()).total_seconds()
        raw = document.encode()
        with self._lock:
            if expected is not None and self._versions.get(document.binding.tenant) != expected:
                return
            if document.binding.tenant not in self._versions:
                self._serial += 1
                self._versions[document.binding.tenant] = self._serial
            self._entries[document.binding.tenant] = (document.binding, raw, bound, deadline, document.issued_at_ms)

    def get(self, node, tenant, world, *, epoch=None):
        from workspaces.node_authority import CLOCK_MARGIN_MS
        with self._lock:
            at, now = self.monotonic(), self.wall()
            if node != self.node or world != self.world or at >= self._healthy_until:
                return None
            entry = self._entries.get(tenant)
            if entry is None:
                return None
            binding, raw, bound, deadline, issued = entry
            if (epoch is not None and epoch != binding.tenant_epoch) or now >= bound or at >= deadline:
                return None
            if issued > int(now.timestamp() * 1000) + CLOCK_MARGIN_MS:
                return None
            return raw
