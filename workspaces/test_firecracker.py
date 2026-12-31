from concurrent.futures import ThreadPoolExecutor
import hashlib
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase

from .firecracker import JailerBackend, LocalWorkspaceStore, Owner, ProviderDenied
from .storage_profile import BaseSeriesChanged, storage_profile_checked
from pathlib import Path
from unittest import TestCase, mock


class SimulatedHost:
    """Failure-injection double, not microVM or OS-boundary evidence."""

    image_revision = "test-image"

    def __init__(self):
        self.live = set()
        self.disks = set()
        self.fail_start = False
        self.fail_fence = False

    def allocate_uid(self):
        return 100000 + len(self.disks)

    def create_disk(self, state):
        self.disks.add(state["owner"]["workspace"])
        return {"test_disk": state["owner"]["workspace"]}

    def start(self, state):
        self.live.add((state["owner"]["workspace"], state["generation"]))
        if self.fail_start:
            raise RuntimeError("crash after process launch")

    def running(self, state):
        return (state["owner"]["workspace"], state["generation"]) in self.live

    def unstarted_retirement_confirmed(self, state, generation):
        return (state["state"] == "stopped" and generation == state["generation"] + 1
                and (state["owner"]["workspace"], generation) not in self.live)

    def fence(self, state):
        if self.fail_fence:
            raise RuntimeError("fencing acknowledgement lost")
        self.live.discard((state["owner"]["workspace"], state["generation"]))


class LocalProviderTests(SimpleTestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.host = SimulatedHost()
        self.store = LocalWorkspaceStore(self.temporary.name, self.host)
        self.alice = Owner(uuid4(), uuid4(), uuid4())
        self.provision = uuid4()
        self.store.provision(self.alice, self.provision)

    def restart(self):
        return LocalWorkspaceStore(self.temporary.name, self.host)

    def replace_controller(self, *, preserve_live=True):
        """Replace process-local provider state while retaining durable host state.

        This is an application test double.  ``preserve_live=False`` models the
        process-loss fact supplied by a completed whole-host reboot; it does not
        test an operating-system fencing boundary.
        """
        replacement = SimulatedHost()
        replacement.disks = self.host.disks
        if preserve_live:
            replacement.live = self.host.live
        self.host = replacement
        self.store = LocalWorkspaceStore(self.temporary.name, replacement)
        return self.store

    def test_foreign_owners_and_missing_objects_are_denied(self):
        for owner in (Owner(self.alice.tenant, uuid4(), self.alice.workspace),
                      Owner(uuid4(), uuid4(), self.alice.workspace),
                      Owner(self.alice.tenant, self.alice.subject, uuid4())):
            with self.subTest(owner=owner), self.assertRaisesMessage(ProviderDenied, "Workspace unavailable"):
                self.store.inspect(owner)
            with self.assertRaises(ProviderDenied):
                self.store.boot(owner, uuid4(), 0)
        self.assertFalse(self.host.live)

    def test_duplicate_provision_and_boot_survive_restart(self):
        self.restart().provision(self.alice, self.provision)
        command = uuid4()
        first = self.store.boot(self.alice, command, 0)
        self.assertEqual(self.restart().boot(self.alice, command, 0), first)
        self.assertEqual(len(self.host.disks), 1)
        self.assertEqual(len(self.host.live), 1)
        with self.assertRaises(ProviderDenied):
            self.store.boot(self.alice, uuid4(), 0)
        # A booted workspace is not fenced unstarted.
        with self.assertRaises(ProviderDenied):
            self.store.fence_unstarted(self.alice, uuid4())
        # A fresh room workspace: its first generation is fenced with no boot, once.
        room = Owner(uuid4(), uuid4(), uuid4())
        self.store.provision(room, uuid4())
        live = set(self.host.live)
        fence = uuid4()
        fenced = self.store.fence_unstarted(room, fence)
        self.assertEqual((fenced["state"], fenced["generation"], fenced["last_fenced_generation"]),
                         ("stopped", 2, 1))
        self.assertEqual(self.host.live, live)
        self.assertEqual(self.restart().fence_unstarted(room, fence), fenced)
        with self.assertRaises(ProviderDenied):
            self.store.fence_unstarted(room, uuid4())
        self.assertEqual(self.store.boot(room, uuid4(), 2, boot_mode="automated")["generation"], 3)
        # docs/editions.md: the hooks of ``computer.saving`` get each journal before its save, and a backend's
        # boot selection guard holds each boot's image selection. An open tree has neither.
        from contextlib import nullcontext
        from unittest.mock import patch
        from . import firecracker as provider_module
        saved, guarded, contribution = [], [], provider_module._tree_contribution

        def observed(event, **arguments):
            if event == "computer.saving":
                saved.append(arguments["state"]["state"])
            return contribution(event, **arguments)
        self.host.boot_selection = lambda: guarded.append(self.host) or nullcontext()
        third = Owner(uuid4(), uuid4(), uuid4())
        with patch.object(provider_module, "_tree_contribution", side_effect=observed):
            self.store.provision(third, uuid4())
            booted = self.store.boot(third, uuid4(), 0)
        del self.host.boot_selection
        self.assertEqual((guarded, saved[-2:], booted["state"]), ([self.host], ["starting", "running"], "running"))
        # A hold, a backend without the observation and a false observation are refused.
        held = Owner(uuid4(), uuid4(), uuid4())
        self.store.provision(held, uuid4())
        # A hold that an extension stored (docs/editions.md, an internal change: the open provider only refuses under it).
        with self.store.workspace_locked(held):
            state = self.store._load(held)
            state["hold"] = {"id": str(uuid4()), "owner": "incident", "reason": "test", "placed_at": 1.0,
                             "generation": state["generation"], "disk_generation": state["disk_generation"]}
            self.store._save(held, state)
        with self.assertRaises(ProviderDenied):
            self.store.fence_unstarted(held, uuid4())
        plain = Owner(uuid4(), uuid4(), uuid4())
        self.store.provision(plain, uuid4())
        for observed in (None, lambda _state, _generation: False):
            self.host.unstarted_retirement_confirmed = observed
            with self.assertRaises(ProviderDenied):
                self.store.fence_unstarted(plain, uuid4())
            self.assertEqual(self.store.inspect(plain)["generation"], 0)
        # Note: an extension checks and clears the fields that it keeps in a record (computer.loading,
        # computer.starting). An open tree reads none, so the record of a root that an extension wrote (its stored name) loads
        # and boots as it is.
        from testing.edition_test_support import as_open_edition
        kept = {"generation": 7, "first_run": "unchecked"}
        with as_open_edition():
            with self.store.workspace_locked(room):
                state = self.store._load(room)
                self.store._save(room, {**state, "bot_participation": kept})
            self.assertEqual(self.restart().inspect(room)["bot_participation"], kept)
            self.store.stop(room, 3)
            self.assertEqual(self.store.boot(room, uuid4(), 4)["bot_participation"], kept)

    def test_provision_persists_host_generated_immutable_storage_profile(self):
        state = self.store.inspect(self.alice)
        profile = state["storage_profile"]
        self.assertEqual(profile["format"], "immutable-root-v1")
        self.assertEqual(profile["owner"], self.alice.fields())
        self.assertEqual(profile["disk_generation"], state["disk_generation"])
        self.assertEqual(len(profile["lower_digest"]), 64)
        self.assertEqual(len(profile["kernel_digest"]), 64)
        self.assertEqual(self.restart().inspect(self.alice)["storage_profile"], profile)

    def test_storage_profile_backend_drift_is_evidence_until_boot(self):
        profile = self.store.inspect(self.alice)["storage_profile"]
        self.host.storage_profile = lambda state: {
            **profile, "lower_digest": "f" * 64}
        self.assertEqual(self.store.inspect(self.alice)["storage_profile"], profile)
        with self.assertRaises(ProviderDenied):
            self.store.boot(self.alice, uuid4(), 0)
        self.assertEqual(self.store.inspect(self.alice)["state"], "stopped")

    def test_start_crash_requires_fencing_before_new_generation(self):
        self.host.fail_start = True
        with self.assertRaises(RuntimeError):
            self.store.boot(self.alice, uuid4(), 0)
        recovered = self.restart()
        self.assertEqual(recovered.inspect(self.alice)["state"], "starting")
        with self.assertRaises(ProviderDenied):
            recovered.boot(self.alice, uuid4(), 1)
        self.assertEqual(recovered.stop(self.alice, 1)["generation"], 2)
        self.assertFalse(self.host.live)
        self.host.fail_start = False
        self.assertEqual(recovered.boot(self.alice, uuid4(), 2)["generation"], 3)
        self.assertEqual(len(self.host.live), 1)

    def test_replacement_controller_fences_named_generation_without_process_handle(self):
        self.store.boot(self.alice, uuid4(), 0)
        recovered = self.replace_controller()
        self.assertEqual(recovered.stop(self.alice, 1)["generation"], 2)
        self.assertFalse(self.host.live)
        replacement = recovered.boot(self.alice, uuid4(), 2)
        with self.assertRaises(ProviderDenied):
            recovered.stop(self.alice, 1)
        self.assertIn((self.alice.fields()["workspace"], replacement["generation"]),
                      self.host.live)

    def test_completed_host_reboot_reconciles_journal_before_replacement(self):
        self.store.boot(self.alice, uuid4(), 0)
        recovered = self.replace_controller(preserve_live=False)
        self.assertEqual(recovered.inspect(self.alice)["state"], "running")
        with self.assertRaises(ProviderDenied):
            recovered.boot(self.alice, uuid4(), 1)
        self.assertEqual(recovered.stop(self.alice, 1)["generation"], 2)
        replacement = recovered.boot(self.alice, uuid4(), 2)
        with self.assertRaises(ProviderDenied):
            recovered.stop(self.alice, 1)
        self.assertIn((self.alice.fields()["workspace"], replacement["generation"]),
                      self.host.live)

    def test_failed_fence_never_reports_stopped(self):
        self.store.boot(self.alice, uuid4(), 0)
        self.host.fail_fence = True
        with self.assertRaises(RuntimeError):
            self.store.stop(self.alice, 1)
        self.assertEqual(self.restart().inspect(self.alice)["state"], "stopping")
        with self.assertRaises(ProviderDenied):
            self.restart().boot(self.alice, uuid4(), 1)
        self.host.fail_fence = False
        self.restart().stop(self.alice, 1)
        self.assertFalse(self.host.live)

    def test_pre_stop_runs_while_journal_is_running_and_cannot_skip_fence(self):
        self.store.boot(self.alice, uuid4(), 0)
        observed = []
        fence = self.host.fence

        def prepare(state):
            observed.append(('prepare', self.store.peek(self.alice)['state']))
            raise RuntimeError('synthetic guest flush failed')

        def fenced(state):
            observed.append(('fence', self.store.peek(self.alice)['state']))
            fence(state)

        self.host.prepare_stop = prepare
        self.host.fence = fenced
        self.store.stop(self.alice, 1)
        self.assertEqual(observed, [('prepare', 'running'), ('fence', 'stopping')])
        self.assertFalse(self.host.live)

    def test_successful_fence_with_lost_reply_reconciles_before_successor(self):
        self.store.boot(self.alice, uuid4(), 0)
        fence = self.host.fence
        replies = 0

        def lose_first_reply(state):
            nonlocal replies
            fence(state)
            replies += 1
            if replies == 1:
                raise RuntimeError("fencing acknowledgement lost")

        self.host.fence = lose_first_reply
        with self.assertRaisesMessage(RuntimeError, "fencing acknowledgement lost"):
            self.store.stop(self.alice, 1)
        self.assertFalse(self.host.live)
        self.assertEqual(self.restart().inspect(self.alice)["state"], "stopping")
        stopped = self.restart().stop(self.alice, 1)
        self.assertEqual((stopped["state"], stopped["generation"], stopped["last_fenced_generation"]),
                         ("stopped", 2, 1))
        successor = self.restart().boot(self.alice, uuid4(), 2)
        with self.assertRaises(ProviderDenied):
            self.restart().stop(self.alice, 1)
        self.assertIn((self.alice.fields()["workspace"], successor["generation"]), self.host.live)

    def test_retired_generation_cannot_stop_replacement(self):
        self.store.boot(self.alice, uuid4(), 0)
        self.store.stop(self.alice, 1)
        self.store.boot(self.alice, uuid4(), 2)
        with self.assertRaises(ProviderDenied):
            self.store.stop(self.alice, 1)
        self.assertTrue(self.host.live)

    def test_stop_retry_after_lost_acknowledgement_is_idempotent(self):
        self.store.boot(self.alice, uuid4(), 0)
        stopped = self.store.stop(self.alice, 1)
        self.assertEqual(self.restart().stop(self.alice, 1), stopped)
        self.assertFalse(self.host.live)

    def test_tampered_manifest_fails_before_launch(self):
        path = self.store._path(self.alice)
        path.write_text(path.read_text().replace('"disk_generation":1', '"disk_generation":2'))
        with self.assertRaises(ProviderDenied):
            self.store.boot(self.alice, uuid4(), 0)
        self.assertFalse(self.host.live)

    def test_changed_immutable_image_requires_migration(self):
        self.host.image_revision = "other-image"
        self.assertEqual(self.restart().inspect(self.alice)["image"], "test-image")
        with self.assertRaises(ProviderDenied):
            self.restart().boot(self.alice, uuid4(), 0)

    def test_compatible_overlay_pin_boots_without_adoption_receipts(self):
        def profile(state):
            return {
                "schema": 1, "format": "overlayfs-v1",
                "lower_digest": hashlib.sha256(self.host.image_revision.encode()).hexdigest(),
                "architecture": "x86_64", "kernel_digest": "a" * 64,
                "cpu_template": "none", "owner": state["owner"],
                "disk_generation": state["disk_generation"],
            }

        self.host.storage_profile = profile
        state = self.store.inspect(self.alice)
        state["storage_profile"] = profile(state)
        self.store._save(self.alice, state)
        self.host.image_revision = "compatible-patch"
        running = self.restart().boot(self.alice, uuid4(), 0)
        self.assertEqual(running["image"], "compatible-patch")
        self.assertEqual(running["storage_profile"]["lower_digest"], hashlib.sha256(
            b"compatible-patch").hexdigest())
        self.assertNotIn("offline_image_update", running)
        self.assertFalse((self.store.root / "image-updates").exists())

    def test_running_old_pin_can_be_fenced_before_compatible_boot(self):
        def profile(state):
            return {
                "schema": 1, "format": "overlayfs-v1",
                "lower_digest": hashlib.sha256(self.host.image_revision.encode()).hexdigest(),
                "architecture": "x86_64", "kernel_digest": "a" * 64,
                "cpu_template": "none", "owner": state["owner"],
                "disk_generation": state["disk_generation"],
            }

        self.host.storage_profile = profile
        state = self.store.inspect(self.alice)
        state["storage_profile"] = profile(state)
        self.store._save(self.alice, state)
        self.store.boot(self.alice, uuid4(), 0)
        self.host.image_revision = "compatible-patch"
        self.assertEqual(self.restart().inspect(self.alice)["image"], "test-image")
        stopped = self.restart().stop(self.alice, 1)
        self.assertEqual(stopped["image"], "test-image")
        running = self.restart().boot(self.alice, uuid4(), 2)
        self.assertEqual(running["image"], "compatible-patch")

    def test_compatible_pin_rejects_other_profile_changes(self):
        def profile(state):
            return {
                "schema": 1, "format": "overlayfs-v1",
                "lower_digest": hashlib.sha256(self.host.image_revision.encode()).hexdigest(),
                "architecture": "x86_64", "kernel_digest": "a" * 64,
                "cpu_template": "none", "owner": state["owner"],
                "disk_generation": state["disk_generation"],
            }

        self.host.storage_profile = profile
        state = self.store.inspect(self.alice)
        state["storage_profile"] = profile(state)
        self.store._save(self.alice, state)
        self.host.image_revision = "incompatible-patch"
        # ADR 0231: a new base series is refused as its own kind, so the host can
        # route it to Repair system; the disk stays stopped either way.
        for change, refusal in (({"kernel_digest": "b" * 64}, "incompatible"),
                                ({"base_series": "ubuntu-26.04"}, "Repair system")):
            with self.subTest(change=change):
                self.host.storage_profile = lambda state, change=change: {**profile(state), **change}
                with self.assertRaisesMessage(ProviderDenied, refusal) as raised:
                    self.restart().boot(self.alice, uuid4(), 0)
                self.assertEqual(isinstance(raised.exception, BaseSeriesChanged), "base_series" in change)
                self.assertEqual(self.store.inspect(self.alice)["state"], "stopped")
        # ADR 0055 amendment of 2026-11-18: only a listed kernel of the same series starts in place.
        series = {"a" * 64: "6.18", "c" * 64: "6.18", "d" * 64: "6.19"}
        with patch.dict("workspaces.storage_profile.KERNEL_SERIES", series, clear=True):
            for kernel in ("b" * 64, "d" * 64):
                self.host.storage_profile = lambda state, kernel=kernel: {**profile(state), "kernel_digest": kernel}
                with self.assertRaisesMessage(ProviderDenied, "incompatible"):
                    self.restart().boot(self.alice, uuid4(), 0)
            self.host.storage_profile = lambda state: {**profile(state), "kernel_digest": "c" * 64}
            running = self.restart().boot(self.alice, uuid4(), 0)
            self.assertEqual(running["storage_profile"]["kernel_digest"], "c" * 64)
        # The original base is the default and is never written into a profile.
        explicit = storage_profile_checked({**profile(state), "base_series": "ubuntu-24.04"})
        self.assertEqual(explicit, storage_profile_checked(profile(state)))
        self.assertNotIn("base_series", explicit)
        with self.assertRaises(ProviderDenied):
            storage_profile_checked({**profile(state), "base_series": "ubuntu-22.04"})

    def test_corrupt_compatible_pin_fails_before_launch(self):
        expected_digest = hashlib.sha256(b"verified image").hexdigest()

        def profile(state):
            return {
                "schema": 1, "format": "overlayfs-v1",
                "lower_digest": expected_digest if self.host.image_revision == "compatible-patch"
                else hashlib.sha256(b"old image").hexdigest(),
                "architecture": "x86_64", "kernel_digest": "a" * 64,
                "cpu_template": "none", "owner": state["owner"],
                "disk_generation": state["disk_generation"],
            }

        self.host.storage_profile = profile
        state = self.store.inspect(self.alice)
        state["storage_profile"] = profile(state)
        self.store._save(self.alice, state)
        image = self.store.root / "selected-image"
        image.write_bytes(b"corrupt image")
        original_start = self.host.start

        def verifying_start(candidate):
            JailerBackend.verify(image, expected_digest)
            original_start(candidate)

        self.host.image_revision = "compatible-patch"
        self.host.start = verifying_start
        with self.assertRaisesMessage(ProviderDenied, "Pinned artifact mismatch"):
            self.restart().boot(self.alice, uuid4(), 0)
        self.assertFalse(self.host.live)
        attempted = self.store.inspect(self.alice)
        self.assertEqual((attempted["state"], attempted["image"]),
                         ("starting", "compatible-patch"))

    def test_unrelated_workspace_boots_overlap_under_owner_locks(self):
        bob = Owner(self.alice.tenant, uuid4(), uuid4())
        self.store.provision(bob, uuid4())
        barrier = Barrier(2)
        original = self.host.start

        def concurrent_start(state):
            barrier.wait(timeout=2)
            original(state)

        with patch.object(self.host, "start", side_effect=concurrent_start):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = [
                    pool.submit(self.store.boot, owner, uuid4(), 0)
                    for owner in (self.alice, bob)
                ]
                states = [result.result(timeout=3) for result in results]
        self.assertEqual({state["owner"]["workspace"] for state in states}, {
            self.alice.fields()["workspace"], bob.fields()["workspace"]})

    def test_same_workspace_boots_remain_serial_and_single_writer(self):
        entered = Event()
        release = Event()
        calls = 0
        calls_lock = Lock()
        original = self.host.start

        def blocked_start(state):
            nonlocal calls
            with calls_lock:
                calls += 1
            entered.set()
            self.assertTrue(release.wait(timeout=2))
            original(state)

        with patch.object(self.host, "start", side_effect=blocked_start):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.store.boot, self.alice, uuid4(), 0)
                self.assertTrue(entered.wait(timeout=1))
                second = pool.submit(self.store.boot, self.alice, uuid4(), 0)
                self.assertFalse(second.done())
                release.set()
                self.assertEqual(first.result(timeout=2)["generation"], 1)
                with self.assertRaises(ProviderDenied):
                    second.result(timeout=2)
        self.assertEqual(calls, 1)

    def test_store_wide_lock_excludes_workspace_lock(self):
        attempted = Event()
        acquired = Event()

        def take_workspace_lock():
            attempted.set()
            with self.store.workspace_locked(self.alice):
                acquired.set()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.store.locked():
                result = pool.submit(take_workspace_lock)
                self.assertTrue(attempted.wait(timeout=1))
                self.assertFalse(acquired.wait(timeout=.05))
            result.result(timeout=2)
        self.assertTrue(acquired.is_set())


class LauncherAPIModeTests(SimpleTestCase):
    def test_launcher_has_no_api_socket_and_the_diagnostic_file_bound(self):
        from .browser_provider import BrowserBackend
        for backend in (JailerBackend.__new__(JailerBackend), BrowserBackend.__new__(BrowserBackend)):
            with self.subTest(backend=type(backend).__name__):
                self.assertEqual(backend.api_arguments({}), ["--no-api"])
                self.assertEqual(backend.file_size_limit(), 134217728)
        # --private-uid-exclusion also covers JailerBackend.allocate_uid().
        import os
        from .service_identities import (
            UID_EXCLUSION_ENV, format_uid_exclusions, normalize_uid_exclusions, parse_uid_exclusion_env,
        )
        self.assertEqual(parse_uid_exclusion_env(""), ())
        self.assertEqual(parse_uid_exclusion_env("100000-109999,300000-300099"),
                         ((100000, 109999), (300000, 300099)))
        self.assertEqual(format_uid_exclusions(((100000, 109999), (300000, 300099))),
                         "100000-109999,300000-300099")
        for bad in ("100000", "200-100", "0-10", "100-2147483648", "100-200,", " 100-200", "abc-def", 123):
            with self.subTest(bad_env=bad), self.assertRaises(ProviderDenied):
                parse_uid_exclusion_env(bad)
        for bad_ranges in ("100-200", ((True, 2),), ((0, 10),), ((200, 100),), ((100,),)):
            with self.subTest(bad_ranges=bad_ranges), self.assertRaises(ProviderDenied):
                normalize_uid_exclusions(bad_ranges)
        with TemporaryDirectory() as root:
            from .service_identities import IdentityReservations
            real_reservations = IdentityReservations(directory=root)
            reservations = mock.Mock()
            reservations.reserve.side_effect = lambda candidates, count, tag, extra_used=(): [next(iter(candidates))]
            with patch("workspaces.service_identities.IdentityReservations", return_value=reservations):
                backend = JailerBackend.__new__(JailerBackend)
                backend.root = Path(root)
                backend.excluded_uids = ((100000, 109999),)
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop(UID_EXCLUSION_ENV, None)
                    self.assertEqual(backend.allocate_uid(), 110000)
                backend.excluded_uids = ()
                with patch.dict(os.environ, {UID_EXCLUSION_ENV: "100000-109999"}, clear=False):
                    self.assertEqual(backend.allocate_uid(), 110000)
                with patch.dict(os.environ, {UID_EXCLUSION_ENV: "100000-109999"}, clear=False):
                    backend.excluded_uids = ((110000, 110005),)
                    self.assertEqual(backend.allocate_uid(), 110006)
                with patch.dict(os.environ, {UID_EXCLUSION_ENV: "bad"}, clear=False):
                    with self.assertRaises(ProviderDenied):
                        backend.allocate_uid()
                # Exhausted range passes no candidates and IdentityReservations.reserve() fails closed.
                backend.excluded_uids = ((100000, 199999),)
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop(UID_EXCLUSION_ENV, None)
                    seen = []
                    reservations.reserve.side_effect = lambda candidates, count, tag, extra_used=(): (
                        seen.append(list(candidates)) or real_reservations.reserve(
                            candidates, count, tag=tag, extra_used=extra_used))
                    with self.assertRaisesRegex(ProviderDenied, "Identity range exhausted"):
                        backend.allocate_uid()
                    self.assertEqual(seen, [[]])


# --- Merged from workspaces/test_jailer_process_map.py ---

class JailerProcessMapTests(TestCase):
    def backend(self, root):
        backend = JailerBackend.__new__(JailerBackend)
        backend.processes = {}
        backend.jail_id = lambda state: state['id']
        backend.cgroup = lambda state: Path(root) / 'absent-cgroup'
        backend.jail = lambda state: Path(root) / 'jail'
        return backend

    def test_fence_forgets_a_reaped_jailer(self):
        with TemporaryDirectory() as root:
            backend = self.backend(root)
            process = mock.Mock()
            process.poll.return_value = 0
            backend.processes['one'] = process
            backend.fence({'id': 'one'})
            self.assertEqual(backend.processes, {})
            process.wait.assert_called_once_with(timeout=5)

    def test_a_failed_reap_keeps_the_jailer_for_the_next_fence(self):
        with TemporaryDirectory() as root:
            backend = self.backend(root)
            process = mock.Mock()
            process.poll.return_value = None
            process.wait.side_effect = TimeoutError()
            backend.processes['one'] = process
            with self.assertRaises(TimeoutError):
                backend.fence({'id': 'one'})
            self.assertIn('one', backend.processes)
