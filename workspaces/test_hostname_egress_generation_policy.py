"""Tests for immutable generation-scoped hostname policy selection."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from testing.hostname_state_test_support import SelectedHostnameStores
from .firecracker import ProviderDenied
from .hostname_egress_generation_policy import (
    GenerationHostnamePolicyStore,
    GenerationPolicyLifecycle,
)
from .hostname_egress_runtime import generation_context
from .hostname_policy import _digest
from .public_suffixes import public_suffixes
from .hostname_policy_binding import HostnamePolicyBindingStore


NOW = 2_000_000_000
TEAM = "11111111-1111-4111-8111-111111111111"


def source(mode="team-only", *, revision=1):
    rule = lambda hostname: {  # noqa: E731
        "hostname": hostname,
        "protocol": "https",
        "ports": [443],
        "starts_at": None,
        "expires_at": None,
    }
    return {
        "schema": 1,
        "mode": mode,
        "policy_revision": revision,
        "platform_revision": 1,
        "evaluated_at": NOW,
        "expires_at": NOW + 300,
        "company_defaults": [],
        "company_restrictions": [],
        "company_locks": [],
        "teams": [{"team": TEAM, "grants": [rule("portal.example.com")],
                   "restrictions": []}],
        "platform_denials": [],
        "mandatory_mediation": [],
    }


class GenerationHostnamePolicyStoreTests(SelectedHostnameStores, TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.root.chmod(0o700)
        self.store = GenerationHostnamePolicyStore(
            self.root / "generation-policies.sqlite3", initialize=True)
        self.addCleanup(self.store.close)
        self.owner = {name: str(uuid4()) for name in ("tenant", "subject", "workspace")}
        self.context = generation_context(
            {"owner": self.owner, "generation": 1}, "team-only")


    def test_mode_context_generation_and_revision_conflicts_fail_closed(self):
        with self.assertRaisesRegex(ProviderDenied, "mode conflicts"):
            self.store.install(self.context, source("allow-all"))
        self.store.install(self.context, source())
        with self.assertRaisesRegex(ProviderDenied, "conflicts"):
            self.store.install(self.context, source(revision=2))
        conflict = deepcopy(self.context)
        conflict["mode"] = "allow-all"
        with self.assertRaisesRegex(ProviderDenied, "policy context"):
            self.store.require(conflict, now=NOW)


    def test_only_a_fenced_row_is_pruned_and_its_generation_stays_spent(self):
        self.store.install(self.context, source())
        self.assertFalse(self.store.prune_fenced(self.context))
        self.store.fence(self.context)
        self.assertTrue(self.store.prune_fenced(self.context))
        self.assertFalse(self.store.prune_fenced(self.context))
        self.assertEqual(self.store.tenant_contexts(self.owner["tenant"]), [])
        self.assertTrue(self.store.fence(self.context)["duplicate"])
        with self.assertRaisesRegex(ProviderDenied, "replay denied"):
            self.store.install(self.context, source())
        generation_two = generation_context({"owner": self.owner, "generation": 2}, "team-only")
        self.assertFalse(self.store.install(generation_two, source(revision=2))["duplicate"])

    def test_a_wildcard_is_bounded_by_the_pinned_suffix_artifact(self):
        # The vendored public suffix list is the pinned artifact (2026-09-18):
        # a wildcard below a registrable name installs, one on a suffix does not.
        value = source()
        value["teams"][0]["grants"][0]["hostname"] = "*.example.com"
        self.assertFalse(self.store.install(self.context, value)["duplicate"])
        value["teams"][0]["grants"][0]["hostname"] = "*.co.uk"
        with self.assertRaisesRegex(ProviderDenied, "invalid"):
            self.store.install(generation_context({"owner": self.owner, "generation": 2}, "team-only"), value)


class Runtime:
    mode = "team-only"

    def __init__(self):
        self.calls = []
        self.fail_start = False
        self.fail_fence = False

    def start(self, state):
        self.calls.append(("start", deepcopy(state)))
        if self.fail_start:
            raise ProviderDenied("runtime failed")
        return {"runtime": "ready"}

    def fence(self, state):
        self.calls.append(("fence", deepcopy(state)))
        if self.fail_fence:
            raise ProviderDenied("runtime failed")
        return {"runtime": "absent"}


class GenerationPolicyLifecycleTests(SelectedHostnameStores, TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.root.chmod(0o700)
        self.store = GenerationHostnamePolicyStore(
            self.root / "generation-policies.sqlite3", initialize=True)
        self.addCleanup(self.store.close)
        self.runtime = Runtime()
        self.state = {
            "owner": {name: str(uuid4()) for name in ("tenant", "subject", "workspace")},
            "generation": 1,
        }
        self.contexts = []
        self.lifecycle = GenerationPolicyLifecycle(
            self.runtime,
            self.store,
            lambda context: self.contexts.append(context) or source(),
        )

    def test_policy_is_pinned_before_closed_runtime_starts(self):
        self.assertEqual(self.lifecycle.start(self.state), {"runtime": "ready"})
        self.assertEqual(len(self.contexts), 1)
        context = generation_context(self.state, "team-only")
        self.assertEqual(self.contexts[0], context)
        self.assertEqual(self.store.require(context, now=NOW)["mode"], "team-only")
        self.assertEqual(self.runtime.calls[0][0], "start")

    def test_policy_expiry_names_the_pinned_policy_end_and_nothing_before_install(self):
        # 2026-09-18: a held generation must end before the supervisor fences it
        # at policy expiry; the host reads that moment here.
        self.assertIsNone(self.lifecycle.policy_expiry(self.state, now=source()["evaluated_at"]))
        self.lifecycle.start(self.state)
        expected = self.store.require(
            self.contexts[0], now=source()["evaluated_at"])["expires_at"]
        self.assertEqual(self.lifecycle.policy_expiry(self.state, now=source()["evaluated_at"]), expected)
        self.assertIsNone(self.lifecycle.policy_expiry(self.state, now=expected))
        self.lifecycle.fence(self.state)
        self.assertIsNone(self.lifecycle.policy_expiry(self.state, now=source()["evaluated_at"]))

    def test_guardian_configuration_requires_the_node_world(self):
        """The lifecycle no longer names its stores to a guardian."""
        binding_store = HostnamePolicyBindingStore(
            self.root / "bindings.sqlite3", initialize=True)
        window_audit = self.window_store(self.root / "window-audit.sqlite3")
        self.addCleanup(binding_store.close)
        self.addCleanup(window_audit.close)
        lifecycle = GenerationPolicyLifecycle(
            self.runtime, self.store, lambda _context: source(),
            binding_store=binding_store, window_audit_store=window_audit, world_root=self.root)
        lifecycle.start(self.state)
        with self.assertRaisesRegex(ProviderDenied, "Node network ownership is required"):
            lifecycle.guardian_configuration(self.state)
        self.assertEqual(lifecycle.fence(self.state), {"runtime": "absent"})

    def test_missing_policy_or_runtime_failure_never_leaves_policy_active(self):
        missing = GenerationPolicyLifecycle(
            self.runtime, self.store,
            lambda _context: (_ for _ in ()).throw(ProviderDenied("missing")),
        )
        with self.assertRaisesRegex(ProviderDenied, "startup failed"):
            missing.start(self.state)
        self.runtime.fail_start = True
        with self.assertRaisesRegex(ProviderDenied, "startup failed"):
            self.lifecycle.start(self.state)
        with self.assertRaisesRegex(ProviderDenied, "unavailable"):
            self.store.require(generation_context(self.state, "team-only"), now=NOW)
