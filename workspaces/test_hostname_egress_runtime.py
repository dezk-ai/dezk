"""Application tests for the host-owned hostname egress lifecycle seam."""
from copy import deepcopy
from unittest import TestCase
from uuid import uuid4

from .firecracker import ProviderDenied
from .hostname_egress_runtime import (
    HostnameEgressLifecycle,
    generation_context,
    launch_mode,
    receipt,
)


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
