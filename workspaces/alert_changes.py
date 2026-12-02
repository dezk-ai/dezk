"""In-process change marks for alert sources.

A writer of an alert source row marks its tenant in the same process that
serves the notifier's ``alerts.since`` reads. The notifier asks for marks first
and reads only the marked tenants' sources, so an idle company costs no
database query. Marks are made before the writing transaction commits, so a
mark stays reported for GRACE_SECONDS, longer than the 5-second runtime
transaction bound. A restarted process has a new boot value and the notifier
then reads every source. The notifier's periodic full pass covers any other
miss. This is an application guard, not an authorization boundary.
"""
import threading
import time
from uuid import uuid4

GRACE_SECONDS = 10.0


class AlertChanges:
    def __init__(self, clock=time.monotonic):
        self.boot, self.position, self.marks = uuid4().hex, 0, {}
        self.lock, self.clock = threading.Lock(), clock

    def mark(self, tenant):
        with self.lock:
            self.position += 1
            self.marks[str(tenant)] = (self.position, self.clock())

    def since(self, after):
        """Tenants marked after ``after``, or within the grace period."""
        if not (after is None or (type(after) is int and after >= 0)):
            raise ValueError('Invalid alert change position.')
        with self.lock:
            now = self.clock()
            tenants = sorted(tenant for tenant, (position, marked) in self.marks.items()
                             if after is None or position > after or now - marked < GRACE_SECONDS)
            return {'boot': self.boot, 'position': self.position, 'tenants': tenants}


CHANGES = AlertChanges()


def alert_changes(allowed, request):
    """Answer the notifier's ``alerts.changes`` read from this process's marks."""
    from .firecracker import ProviderDenied
    if (not allowed or type(request) is not dict or set(request) != {'action', 'after'}
            or request['action'] != 'alerts.changes'):
        raise ProviderDenied('Invalid alert change read.')
    try:
        return CHANGES.since(request['after'])
    except ValueError:
        raise ProviderDenied('Invalid alert change read.') from None
