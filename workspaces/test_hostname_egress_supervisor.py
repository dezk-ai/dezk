"""Tests for durable generation-scoped hostname egress supervision."""
from copy import deepcopy
from unittest import TestCase, skipUnless
from uuid import uuid4

from .firecracker import ProviderDenied
from .hostname_egress_runtime import generation_context
from .hostname_egress_runtime import HostnameEgressSupervisor, component_receipt
from testing.hostname_postgresql_test_support import POSTGRES, HostnameParentFixture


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
        self.assertEqual(self.supervisor.start(deepcopy(self.context))["state"], "ready")
        self.assertEqual(self.events, ["packets-denied", "services-ready"])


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
