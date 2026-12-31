"""Tests for durable generation-scoped hostname egress supervision."""
import os
from copy import deepcopy
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from .firecracker import ProviderDenied
from .hostname_egress_runtime import generation_context
from .hostname_egress_runtime import HostnameEgressSupervisor, component_receipt
from testing.hostname_postgresql_test_support import POSTGRES, HostnameParentFixture
from .hostname_egress_runtime import HostnameEgressLifecycle, receipt


class Component:
    def __init__(self, events, kind):
        self.events = events
        self.kind = kind
        self.conflict = None

    def _call(self, method, context, state):
        self.events.append(method)
        value = component_receipt(context, state)
        if self.conflict == method:
            value["context_digest"] = "0" * 64
        return value

    def deny(self, context):
        return self._call("packets-denied", context, "packets-denied")

    def withdraw(self, context):
        return self._call("packets-withdrawn", context, "packets-withdrawn")

    def start(self, context):
        return self._call("services-started", context, "services-started")

    def ready(self, context):
        return self._call("services-ready", context, "services-ready")

    def stop(self, context):
        return self._call("services-stopped", context, "services-stopped")

    def absent(self, context):
        state = self.kind + "-absent"
        return self._call(state, context, state)


@skipUnless(POSTGRES, "Requires private verified-TLS PostgreSQL.")
class HostnameEgressSupervisorTests(HostnameParentFixture, TestCase):
    reuse_hostname_connections = True

    def setUp(self):
        super().setUp()
        self.events = []
        self.packets = Component(self.events, "packets")
        self.services = Component(self.events, "services")
        self.context = generation_context({
            "owner": {name: str(uuid4()) for name in ("tenant", "subject", "workspace")},
            "generation": 4,
        }, "team-only")
        self.supervisor = HostnameEgressSupervisor(
            self.root, packets=self.packets, services=self.services, records_parent=self.parent,
            prepare_generation=lambda context: self.parent.prepare_generation(
                context, capacity=8))

    def test_start_keeps_packets_denied_until_services_are_ready(self):
        self.assertEqual(self.supervisor.start(deepcopy(self.context))["state"], "ready")
        self.assertEqual(self.events, [
            "packets-denied", "services-started", "services-ready", "packets-denied",
        ])
        self.events.clear()
        # A child process that starts during a step holds a copy of the lock's descriptor until its exec. The step
        # still releases the lock, or the next step is refused (load test, 2026-12-31).
        copies, opened = [], self.supervisor._open
        self.addCleanup(lambda: [os.close(copy) for copy in copies])

        def open_and_copy(*args, **kwargs):
            lock, database, state = opened(*args, **kwargs)
            copies.append(os.dup(lock))
            return lock, database, state
        with patch.object(self.supervisor, "_open", open_and_copy):
            self.assertEqual(self.supervisor.start(deepcopy(self.context))["state"], "ready")
            self.assertEqual(self.events, ["packets-denied", "services-ready"])
            self.assertEqual(self.supervisor.fence(deepcopy(self.context))["state"], "fenced")
            self.assertEqual(self.supervisor.absent(deepcopy(self.context))["state"], "absent")


    def test_start_failure_attempts_complete_ordered_cleanup(self):
        self.services.conflict = "services-ready"
        with self.assertRaisesRegex(ProviderDenied, "startup failed"):
            self.supervisor.start(self.context)
        self.assertEqual(self.events[-4:], [
            "packets-withdrawn", "packets-absent", "services-stopped", "services-absent",
        ])
        with self.assertRaisesRegex(ProviderDenied, "requires recovery"):
            self.supervisor.start(self.context)


    def test_private_root_and_unconfirmed_missing_journal_are_denied(self):
        public = self.root / "public"
        public.mkdir(mode=0o755)
        with self.assertRaisesRegex(ProviderDenied, "Private hostname"):
            HostnameEgressSupervisor(public, packets=self.packets, services=self.services,
                                     records_parent=self.parent)
        # Issue 461: no supervisor journals without the selected PostgreSQL hostname state.
        with self.assertRaisesRegex(ProviderDenied, "Selected current hostname capability required"):
            HostnameEgressSupervisor(self.root, packets=self.packets, services=self.services)
        with self.assertRaises(ProviderDenied):
            self.supervisor.absent(self.context)
        self.parent.prepare_generation(self.context, capacity=8)
        self.packets.conflict = "packets-withdrawn"
        with self.assertRaisesRegex(ProviderDenied, "cleanup is unconfirmed"):
            self.supervisor.fence(self.context)
        self.packets.conflict = None
        self.assertEqual(self.supervisor.fence(self.context)["state"], "fenced")
        self.assertEqual(self.supervisor.absent(self.context)["state"], "absent")


# --- Merged from workspaces/test_hostname_egress_runtime.py ---

class Adapter:
    def __init__(self):
        self.calls = []
        self.conflict = None

    def _result(self, operation, context, state):
        self.calls.append((operation, deepcopy(context)))
        value = receipt(context, state)
        if self.conflict == operation:
            value["context_digest"] = "0" * 64
        return value

    def start(self, context):
        return self._result("start", context, "ready")

    def fence(self, context):
        return self._result("fence", context, "fenced")

    def absent(self, context):
        return self._result("absent", context, "absent")

class HostnameEgressLifecycleTests(TestCase):
    def setUp(self):
        self.state = {
            "owner": {key: str(uuid4()) for key in ("tenant", "subject", "workspace")},
            "generation": 7,
        }
        self.adapter = Adapter()


    def test_guest_supplied_identity_has_no_field_in_the_contract(self):
        context = generation_context({**self.state, "tenant": str(uuid4()),
                                      "requested_mode": "allow-all"}, "team-only")
        self.assertEqual(context["owner"], self.state["owner"])
        self.assertEqual(context["mode"], "team-only")
        self.assertEqual(set(context), {"schema", "owner", "generation", "mode",
                                        "context_digest"})


    def test_conflicting_start_receipt_denies_readiness(self):
        self.adapter.conflict = "start"
        with self.assertRaisesRegex(ProviderDenied, "receipt conflicts"):
            HostnameEgressLifecycle(self.adapter, mode="team-only").start(self.state)

    def test_invalid_identity_or_generation_fails_closed(self):
        for state in ({}, {**self.state, "generation": 0},
                      {**self.state, "owner": {**self.state["owner"], "tenant": "guest"}}):
            with self.subTest(state=state), self.assertRaises(ProviderDenied):
                generation_context(state, "none")
