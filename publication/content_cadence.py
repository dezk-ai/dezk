"""Change-log evidence for metadata stages; these are application guards.

The content service still owns standing turns and selected reference lists.
This state never supplies identity or authority to a running turn.
"""
from datetime import timedelta

ROOM_SOURCES = frozenset({'room', 'room_member', 'room_bot', 'user', 'membership'})
ROOM_TURN_SOURCES = ROOM_SOURCES | {'organization', 'workspace', 'membership_role', 'room_turn_authority'}
ROOM_RESEND_SECONDS = 60
CATALOG_REFRESH_SECONDS = 50


class ContentCadence:
    def __init__(self):
        self.rooms = {}
        self.room_turns = {}
        self.catalog = {}
        self.room_payloads, self.members, self.catalog_values = {}, {}, {}
        self.reach = {}  # tenant -> the company's activity history reach in days
        # change-log source -> {tenant: monotonic time an extension's pass is next due}; a change of that source
        # makes the pass due at once.
        self.extension_due = {}
        self.readable_platform = ...  # bounded public documentation under current change-log evidence
        self.refs = {}  # (tenant, subject) -> (exact refs, next read time)

    def _clear_due(self):
        for due in self.extension_due.values():
            due.clear()

    def _forget_catalog(self, tenant):
        if tenant is None:
            self.members.clear()
            self.catalog_values.clear()
        else:
            self.members.pop(tenant, None)
            self.catalog_values = {key: value for key, value in self.catalog_values.items() if key[0] != tenant}

    def next_at(self):
        return min([*self.rooms.values(), *self.catalog.values()], default=float('inf'))

    def changed(self, tenant, source):
        if tenant is None or source == 'platform_skill':
            self.readable_platform = ...
        # Catalog eligibility depends on more than the catalog row itself:
        # teams, models and membership can also remove an offered revision.
        self._forget_catalog(tenant)
        if tenant is None:
            self.room_payloads.clear()
            self.reach.clear()
            self._clear_due()
            self.room_turns.clear()
            self.rooms.clear()
            self.catalog.clear()
        else:
            self.extension_due.get(source, {}).pop(tenant, None)
            if source in ROOM_TURN_SOURCES:
                self.room_turns.pop(tenant, None)
            if source in ROOM_SOURCES:
                self.room_payloads.pop(tenant, None)
                self.reach.pop(tenant, None)
                self.rooms.pop(tenant, None)
            # ADR 0178: the organization row holds the activity history reach. It is
            # read again and sent at the rooms' next resend, within a minute, without
            # scanning the rooms again.
            if source == 'organization':
                self.reach.pop(tenant, None)
            self.catalog.pop(tenant, None)

    def recheck(self, tenant):
        self.readable_platform = ...
        # A sweep mismatch has no trusted change record to narrow the stages.
        self.room_payloads.pop(tenant, None)
        self.reach.pop(tenant, None)
        for due in self.extension_due.values():
            due.pop(tenant, None)
        self.room_turns.pop(tenant, None)
        self._forget_catalog(tenant)
        self.rooms.pop(tenant, None)
        self.catalog.pop(tenant, None)

    def expired(self, tenant):
        # A team start/end or a model-policy time can pass with no write.
        self._forget_catalog(tenant)
        self.catalog.pop(tenant, None)

    def reset(self):
        self.readable_platform = ...
        self.room_payloads.clear()
        self.reach.clear()
        self._clear_due()
        self.room_turns.clear()
        self.members.clear()
        self.catalog_values.clear()
        self.rooms.clear()
        self.catalog.clear()
        self.refs.clear()

    def retain(self, tenants):
        served = set(tenants)
        self.room_payloads = {key: value for key, value in self.room_payloads.items() if key in served}
        self.reach = {key: value for key, value in self.reach.items() if key in served}
        for due in self.extension_due.values():
            for key in [key for key in due if key not in served]:
                del due[key]
        self.room_turns = {key: value for key, value in self.room_turns.items() if key in served}
        self.members = {key: value for key, value in self.members.items() if key in served}
        self.catalog_values = {key: value for key, value in self.catalog_values.items() if key[0] in served}
        self.rooms = {key: value for key, value in self.rooms.items() if key in served}
        self.catalog = {key: value for key, value in self.catalog.items() if key in served}
        self.refs = {key: value for key, value in self.refs.items() if key[0] in served}

    def next_bound(self, tenant, *, wall, monotonic):
        times = [values[tenant] for values in (self.rooms, self.catalog) if tenant in values]
        return wall + timedelta(seconds=max(0, min(times) - monotonic)) if times else None
