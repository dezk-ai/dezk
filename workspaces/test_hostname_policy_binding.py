"""Hostile lifecycle tests for hostname policy application-authority metadata."""

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from testing.hostname_state_test_support import SelectedHostnameStores
from .hostname_policy import compile_policy
from .hostname_policy_binding import (
    HostnamePolicyBindingDenied,
    HostnamePolicyBindingError,
    HostnamePolicyBindingStore,
    create_binding,
    binding_covers,
)


NOW = 2_000_000_000
SUFFIXES = {"com"}


def rule(hostname):
    return {
        "hostname": hostname,
        "protocol": "https",
        "ports": [443],
        "starts_at": None,
        "expires_at": None,
    }


def policy(*, revision=1, expires_at=NOW + 100, hostname="portal.example.com"):
    return compile_policy({
        "schema": 1,
        "mode": "defaults-plus-team",
        "policy_revision": revision,
        "platform_revision": 1,
        "evaluated_at": NOW,
        "expires_at": expires_at,
        "company_defaults": [rule(hostname)],
        "company_restrictions": [],
        "company_locks": [],
        "teams": [],
        "platform_denials": [],
        "mandatory_mediation": [],
    }, public_suffixes=SUFFIXES)


class HostnamePolicyBindingTests(SelectedHostnameStores, unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        Path(self.temporary.name).chmod(0o700)
        self.path = Path(self.temporary.name) / "bindings.sqlite"
        self.store = HostnamePolicyBindingStore(self.path, initialize=True)
        self.addCleanup(self.store.close)
        self.owner = {field: str(uuid4()) for field in ("tenant", "subject", "workspace")}
        self.window = str(uuid4())
        self.policy = policy()

    def install(self, *, policy_value=None, owner=None, generation=1, window=None,
                window_expires_at=NOW + 50, now=NOW):
        return self.store.install(
            self.policy if policy_value is None else policy_value,
            owner=self.owner if owner is None else owner,
            generation=generation,
            window=self.window if window is None else window,
            window_expires_at=window_expires_at,
            now=now,
        )

    def require(self, *, policy_value=None, owner=None, generation=1, window=None, now=NOW):
        return self.store.require(
            self.policy if policy_value is None else policy_value,
            owner=self.owner if owner is None else owner,
            generation=generation,
            window=self.window if window is None else window,
            now=now,
        )


    def test_same_generation_rejects_window_policy_and_expiry_conflicts(self):
        self.install()
        conflicts = (
            {"window": str(uuid4())},
            {"policy_value": policy(revision=2)},
            {"window_expires_at": NOW + 51},
        )
        for changes in conflicts:
            with self.subTest(changes=changes), self.assertRaisesRegex(
                    HostnamePolicyBindingError, "bound|conflicting binding"):
                self.install(**changes)


    def test_exact_window_close_allows_a_new_window_in_the_same_generation(self):
        self.install()
        self.assertEqual(
            self.store.current(
                self.policy, owner=self.owner, generation=1, now=NOW),
            self.require(),
        )
        first = self.store.close_window(
            owner=self.owner, generation=1, window=self.window)
        retry = self.store.close_window(
            owner=self.owner, generation=1, window=self.window)
        self.assertFalse(first["duplicate"])
        self.assertTrue(retry["duplicate"])
        with self.assertRaises(HostnamePolicyBindingDenied):
            self.require()
        with self.assertRaises(HostnamePolicyBindingDenied):
            self.store.current(
                self.policy, owner=self.owner, generation=1, now=NOW)
        replacement = str(uuid4())
        self.install(window=replacement)
        self.require(window=replacement)
        with self.assertRaises(HostnamePolicyBindingDenied):
            self.require()


    def test_closed_window_preserves_owner_and_generation_replay_checks(self):
        self.install(generation=3)
        self.store.close_window(owner=self.owner, generation=3, window=self.window)
        for generation in (1, 2):
            with self.assertRaises(HostnamePolicyBindingDenied):
                self.store.require_generation_open(owner=self.owner, generation=generation)
        for generation in (3, 4):
            self.store.require_generation_open(owner=self.owner, generation=generation)
        for field in ('tenant', 'subject'):
            with self.assertRaises(HostnamePolicyBindingDenied):
                self.store.require_generation_open(owner={**self.owner, field: str(uuid4())}, generation=4)


    def test_old_window_close_cannot_retire_its_same_generation_successor(self):
        self.install()
        self.store.close_window(owner=self.owner, generation=1, window=self.window)
        replacement = str(uuid4())
        self.install(window=replacement)
        with self.assertRaises(HostnamePolicyBindingDenied):
            self.store.close_window(
                owner=self.owner, generation=1, window=self.window)
        self.require(window=replacement)

    def test_window_renewal_is_exact_monotonic_and_idempotent(self):
        self.install(window_expires_at=NOW + 20)
        first = self.store.renew(
            self.policy,
            owner=self.owner,
            generation=1,
            window=self.window,
            window_expires_at=NOW + 40,
            now=NOW + 1,
        )
        retry = self.store.renew(
            self.policy,
            owner=self.owner,
            generation=1,
            window=self.window,
            window_expires_at=NOW + 40,
            now=NOW + 2,
        )
        self.assertFalse(first["duplicate"])
        self.assertTrue(retry["duplicate"])
        self.assertEqual(self.require(now=NOW + 30)["expires_at"], NOW + 40)
        with self.assertRaisesRegex(HostnamePolicyBindingError, "renewal conflicts"):
            self.store.renew(
                self.policy,
                owner=self.owner,
                generation=1,
                window=self.window,
                window_expires_at=NOW + 30,
                now=NOW + 2,
            )


    def test_fence_before_first_window_prevents_late_install(self):
        self.assertFalse(self.store.fence(owner=self.owner, generation=3)['duplicate'])
        for generation in (1, 2, 3):
            with self.assertRaises(HostnamePolicyBindingError):
                self.install(generation=generation, window=str(uuid4()))
        self.install(generation=4, window=str(uuid4()))

    def test_newer_generation_without_window_can_fence_after_previous_retirement(self):
        self.install()
        self.store.fence(owner=self.owner, generation=1)
        self.assertFalse(self.store.fence(owner=self.owner, generation=3)['duplicate'])
        self.assertTrue(self.store.fence(owner=self.owner, generation=3)['duplicate'])
        with self.assertRaises(HostnamePolicyBindingError):
            self.install(generation=3, window=str(uuid4()))
        self.install(generation=4, window=str(uuid4()))


    def test_tampered_policy_or_durable_binding_fails_closed(self):
        self.install()
        tampered = deepcopy(self.policy)
        tampered["mode"] = "allow-all"
        with self.assertRaises(HostnamePolicyBindingError):
            self.require(policy_value=tampered)
        row = self.selected_sql(self.store,
            "SELECT binding FROM binding_workspaces WHERE workspace=?",
            (self.owner["workspace"],),
        ).fetchone()[0]
        self.selected_sql(self.store,
            "UPDATE binding_workspaces SET binding=? WHERE workspace=?",
            (row.replace('"generation":1', '"generation":9'),
             self.owner["workspace"]),
        )
        with self.assertRaises(HostnamePolicyBindingError):
            self.require()


    def test_invalid_closed_inputs_are_rejected(self):
        invalid_owners = ({**self.owner, "generation": 1},
                          {**self.owner, "tenant": "not-a-uuid"})
        for owner in invalid_owners:
            with self.assertRaises(HostnamePolicyBindingError):
                self.install(owner=owner)
        for generation in (0, True, 1.0):
            with self.assertRaises(HostnamePolicyBindingError):
                self.install(generation=generation)
