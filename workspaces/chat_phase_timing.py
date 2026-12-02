"""Bounded host diagnostics, never an input to admission or authorization."""
import logging
import math
import time

from .firecracker import durable_json


# The closed stage names of the stored timing rows. A stage that this edition never marks keeps its stored name, so
# that a timing row of each edition has the same closed set.
STAGES = frozenset({
    'startup_capacity_wait', 'admission_started', 'session_ready', 'spend_ready', 'boot_ready',
    'dispatch_started', 'dispatched', 'browser_ready', 'model_returned', 'admission_failed',
    'model_launch_started', 'configuration_ready', 'audit_ready', 'reviewer_ready',
    'browser_tools_bound', 'browser_tools_absent', 'site_logins_ready', 'ledger_ready', 'gate_ready', 'worker_spawned',
    'node_policy_selected', 'policy_delivered',
    'worker_entered', 'imports_ready', 'identity_ready', 'worker_lease_acquired',
    'worker_run_entered', 'worker_audit_ready', 'worker_policy_ready',
    'worker_session_ready', 'worker_stores_ready', 'worker_assembly_ready',
    'guest_channel_ready', 'gate_wait_started', 'gate_acquired', 'gate_wait_failed',
})


class PhaseTimeline:
    """The fake clock and recorder contract is shared by host and worker tests."""

    def __init__(self, *, wall=time.time, monotonic=time.monotonic):
        self.wall, self.monotonic = wall, monotonic
        self.rows = []

    def mark(self, stage):
        if stage not in STAGES or len(self.rows) >= 128:
            return
        try:
            wall, monotonic = self.wall(), self.monotonic()
            if any(type(value) not in (int, float) or not math.isfinite(value)
                   or value < 0 for value in (wall, monotonic)):
                return
            self.rows.append({'stage': stage, 'at': wall, 'monotonic': monotonic})
        except Exception:
            # A diagnostic clock must never deny or grant a turn.
            return

    def persist(self, path):
        try:
            path.parent.mkdir(mode=0o700, exist_ok=True)
            durable_json(path, self.rows)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                'Chat phase timing not recorded: %s', type(exc).__name__)
