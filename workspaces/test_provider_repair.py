from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from unittest.mock import patch

from django.test import SimpleTestCase

from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied
from testing.controller_admission_test_support import ControllerAdmissionPostgreSQLFixture
from .repair_audit import RepairAuditStore
from .test_firecracker import SimulatedHost
from .workspace_repair import WorkspaceRepairCoordinator


class Crash(BaseException):
    pass


class RepairHost(SimulatedHost):
    def __init__(self):
        super().__init__()
        self.identities = {}
        self.clones = []
        self.retired = set()
        self.start_failure = None
        self.on_clone = None
        self.on_start = None
        self.on_retire = None

    def storage_profile(self, state):
        return {
            "schema": 1,
            "format": "overlayfs-v1",
            "lower_digest": "a" * 64,
            "architecture": "x86_64",
            "kernel_digest": "b" * 64,
            "cpu_template": "none",
            "owner": state["owner"],
            "disk_generation": state["disk_generation"],
        }

    def create_disk(self, state):
        key = (state["owner"]["workspace"], state["disk_generation"])
        self.identities.setdefault(key, {"test_disk": f"{key[0]}:{key[1]}"})
        return self.identities[key]

    def clone_disk_for_repair(self, predecessor, candidate, binding_digest):
        if self.on_clone is not None:
            self.on_clone()
        self.clones.append((predecessor["disk_generation"], candidate["disk_generation"], binding_digest))
        return self.create_disk(candidate)

    def reconcile_repair_clone(self, predecessor, candidate):
        return None

    def retire_disk(self, state):
        if self.on_retire is not None:
            self.on_retire()
        self.retired.add((state["owner"]["workspace"], state["disk_generation"]))

    def start(self, state):
        if self.on_start is not None:
            self.on_start()
        super().start(state)
        if self.start_failure is not None:
            raise self.start_failure


class ProviderRepairTests(ControllerAdmissionPostgreSQLFixture, SimpleTestCase):
    databases = {'default'}

    def setUp(self):
        self.fresh_controller_admission()
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.host = RepairHost()
        self.owner = Owner(uuid4(), uuid4(), uuid4())
        self.store = LocalWorkspaceStore(self.directory.name, self.host)
        self.store.provision(self.owner, uuid4())
        self.audit = RepairAuditStore.from_records(self.controller_repair_audit_records())
        self.addCleanup(self.audit.close)
        self.actor = {"kind": "customer", "id": str(uuid4())}
        self.exclusions = []

    def request(self, expected_generation=0, command=None):
        return {
            "operation": "workspace.repair",
            "version": 1,
            "command_id": str(command or uuid4()),
            "expected_revision": expected_generation + 10,
            "reason": "repair package state",
            "preserve_home": True,
        }

    def exclusion(self, proof):
        self.exclusions.append(proof)
        return True

    def repair(self, request, expected_generation=0):
        return self.store.repair(
            self.owner,
            request,
            expected_generation,
            actor=self.actor,
            audit=self.audit,
            exclusion=self.exclusion,
        )

    def test_success_commits_one_fenced_successor_then_retires_predecessor(self):
        request = self.request()
        original_profile = self.host.storage_profile
        with patch.object(self.host, 'storage_profile', side_effect=lambda state: {
                **original_profile(state), 'kernel_digest': 'c' * 64}):
            result = self.repair(request)
        self.assertEqual(result['storage_profile']['kernel_digest'], 'c' * 64)
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(result["disk_generation"], 2)
        self.assertEqual(result["generation"], 2)
        self.assertEqual(result["repair"]["phase"], "completed")
        self.assertEqual(len(self.host.clones), 1)
        self.assertFalse(self.host.live)
        self.assertIn((self.owner.fields()["workspace"], 1), self.host.retired)
        self.assertEqual(
            self.audit.inspect(result["repair"]["binding"]["event"])["status"],
            "completed",
        )
        calls = (list(self.host.clones), set(self.host.retired), list(self.exclusions))
        replay = self.repair(request)
        self.assertEqual(replay, result)
        self.assertEqual((self.host.clones, self.host.retired, self.exclusions), calls)

    def test_lost_start_reply_is_fenced_and_never_replayed(self):
        request = self.request()
        self.host.start_failure = Crash()
        with self.assertRaises(Crash):
            self.repair(request)
        retained = self.store.inspect(self.owner)
        self.assertEqual(retained["repair"]["phase"], "start_attempted")
        self.assertTrue(self.host.live)
        self.host.start_failure = None
        recovered = LocalWorkspaceStore(self.directory.name, self.host)
        result = recovered.repair(
            self.owner,
            request,
            0,
            actor=self.actor,
            audit=self.audit,
            exclusion=self.exclusion,
        )
        self.assertEqual(result["repair"]["phase"], "failed")
        self.assertEqual(result["disk_generation"], 1)
        self.assertEqual(len(self.host.clones), 1)
        self.assertFalse(self.host.live)

    def test_failed_candidate_generation_is_not_reused(self):
        first = self.request()
        self.host.start_failure = RuntimeError("not ready")
        failed = self.repair(first)
        self.assertEqual(failed["repair"]["phase"], "failed")
        self.assertEqual(failed["disk_generation"], 1)
        self.host.start_failure = None
        second = self.request(expected_generation=2)
        repaired = self.repair(second, expected_generation=2)
        self.assertEqual(repaired["disk_generation"], 3)
        self.assertEqual([item[:2] for item in self.host.clones], [(1, 2), (1, 3)])

    def test_missing_exclusion_and_audit_capacity_block_storage_effects(self):
        request = self.request()
        before = self.store.inspect(self.owner)
        with self.assertRaises(ProviderDenied):
            self.store.repair(
                self.owner,
                request,
                0,
                actor=self.actor,
                audit=self.audit,
                exclusion=lambda proof: False,
            )
        self.assertEqual(self.host.clones, [])

        # Fill the provider's fixed receipt capacity with retained terminal receipts.
        import hashlib
        from .desktop_authority import canonical_bytes
        full = self.audit
        with full._records.transaction():
            for _ in range(full.capacity):
                binding = {
                    "schema": 1,
                    "operation": "workspace.repair",
                    "command_id": str(uuid4()),
                    "event": str(uuid4()),
                    "request": str(uuid4()),
                    "owner": self.owner.fields(),
                    "actor": self.actor,
                    "attempt_id": str(uuid4()),
                    "expected_revision": 1,
                    "source_generation": 0,
                    "source_disk_generation": 1,
                    "request_digest": "c" * 64,
                    "target_profile_digest": "d" * 64,
                }
                encoded = canonical_bytes(binding).decode("ascii")
                full._records.insert(dict(event=binding["event"], request=binding["request"], binding=encoded,
                    binding_digest=hashlib.sha256(encoded.encode("ascii")).hexdigest(),
                    status="completed", reason="completed"))
        with self.assertRaisesMessage(ProviderDenied, "capacity unavailable"):
            self.store.repair(
                self.owner,
                request,
                0,
                actor=self.actor,
                audit=full,
                exclusion=self.exclusion,
            )
        self.assertEqual(self.host.clones, [])
        self.assertEqual(self.store.inspect(self.owner), before)

    def test_lost_terminal_audit_reply_retries_without_repeating_effects(self):
        request = self.request()
        finish = self.audit.finish
        lost = True

        def lose_once(*arguments):
            nonlocal lost
            if lost:
                lost = False
                raise RuntimeError("lost audit reply")
            return finish(*arguments)

        self.audit.finish = lose_once
        with self.assertRaisesMessage(RuntimeError, "lost audit reply"):
            self.repair(request)
        retained = self.store.inspect(self.owner)
        self.assertEqual(retained["repair"]["phase"], "predecessor_retired")
        effects = (list(self.host.clones), set(self.host.retired))
        self.audit.finish = finish
        completed = self.repair(request)
        self.assertEqual(completed["repair"]["phase"], "completed")
        self.assertEqual((self.host.clones, self.host.retired), effects)

    def test_lost_failure_audit_reply_retries_after_candidate_cleanup(self):
        request = self.request()
        self.host.start_failure = RuntimeError("not ready")
        finish = self.audit.finish
        lost = True

        def lose_once(*arguments):
            nonlocal lost
            if lost:
                lost = False
                raise RuntimeError("lost failure audit reply")
            return finish(*arguments)

        self.audit.finish = lose_once
        with self.assertRaisesMessage(RuntimeError, "lost failure audit reply"):
            self.repair(request)
        retained = self.store.inspect(self.owner)
        self.assertEqual(retained["repair"]["phase"], "candidate_retired")
        effects = (list(self.host.clones), set(self.host.retired))
        self.host.start_failure = None
        self.audit.finish = finish
        failed = self.repair(request)
        self.assertEqual(failed["repair"]["phase"], "failed")
        self.assertEqual((self.host.clones, self.host.retired), effects)

    def test_conflicting_request_or_actor_cannot_resume_intent(self):
        request = self.request()
        self.host.start_failure = Crash()
        with self.assertRaises(Crash):
            self.repair(request)
        with self.assertRaises(ProviderDenied):
            self.store.repair(
                self.owner,
                {**request, "reason": "different"},
                0,
                actor=self.actor,
                audit=self.audit,
                exclusion=self.exclusion,
            )
        with self.assertRaises(ProviderDenied):
            self.store.repair(
                self.owner,
                request,
                0,
                actor={"kind": "customer", "id": str(uuid4())},
                audit=self.audit,
                exclusion=self.exclusion,
            )

    def test_coordinator_holds_repair_slot_through_effects_and_releases_after_terminal(self):
        running = self.store.boot(self.owner, uuid4(), 0)
        stopped = self.store.stop(self.owner, running["generation"])
        admission_path = Path(self.directory.name) / "admission.sqlite3"
        retired = set()
        admission = self.admission_queue(
            admission_path,
            eligible=lambda *arguments: True,
            generation=lambda owner: self.store.inspect(self.owner)["generation"],
            fenced=lambda proof: proof["slot"] in retired and not self.host.live,
        )
        self.addCleanup(admission.close)
        request = self.request()

        def must_be_exclusive():
            with self.assertRaises(ProviderDenied):
                admission.acquire(self.owner.fields(), "desktop")

        self.host.on_clone = must_be_exclusive
        self.host.on_start = must_be_exclusive
        self.host.on_retire = must_be_exclusive
        retired.add(request["command_id"])
        coordinator = WorkspaceRepairCoordinator(
            self.store, admission, self.audit, actor=self.actor
        )
        result = coordinator.execute(self.owner, request, stopped["generation"])
        self.assertEqual(result["status"], "completed")
        self.assertIsNone(admission.workspace(self.owner.fields())["slot"])
        self.assertEqual(admission.acquire(self.owner.fields(), "desktop")["kind"], "desktop")

    def test_coordinator_replays_exact_slot_after_provider_generation_advances(self):
        running = self.store.boot(self.owner, uuid4(), 0)
        stopped = self.store.stop(self.owner, running["generation"])
        admission_path = Path(self.directory.name) / "replay-admission.sqlite3"
        retired = set()
        admission = self.admission_queue(
            admission_path,
            eligible=lambda *arguments: True,
            generation=lambda owner: self.store.inspect(self.owner)["generation"],
            fenced=lambda proof: proof["slot"] in retired and not self.host.live,
        )
        self.addCleanup(admission.close)
        request = self.request()
        coordinator = WorkspaceRepairCoordinator(
            self.store, admission, self.audit, actor=self.actor
        )
        self.host.start_failure = Crash()
        with self.assertRaises(Crash):
            coordinator.execute(self.owner, request, stopped["generation"])
        self.assertEqual(
            admission.workspace(self.owner.fields())["slot"], request["command_id"]
        )
        self.host.start_failure = None
        retired.add(request["command_id"])
        result = coordinator.execute(self.owner, request, stopped["generation"])
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(admission.workspace(self.owner.fields())["slot"])

    def test_completed_coordinator_replay_is_idempotent_after_slot_release(self):
        admission_path = Path(self.directory.name) / "completed-replay-admission.sqlite3"
        admission = self.admission_queue(
            admission_path,
            eligible=lambda *arguments: True,
            generation=lambda owner: self.store.inspect(self.owner)["generation"],
            fenced=lambda proof: True,
        )
        self.addCleanup(admission.close)
        coordinator = WorkspaceRepairCoordinator(
            self.store, admission, self.audit, actor=self.actor
        )
        request = self.request()
        running = self.store.boot(self.owner, uuid4(), 0)
        stopped = self.store.stop(self.owner, running["generation"])
        # The coordinator releases a completed repair slot after the first call.
        first = coordinator.execute(self.owner, request, stopped["generation"])
        self.assertEqual(first["status"], "completed")
        second = coordinator.execute(self.owner, request, stopped["generation"])
        self.assertEqual(second, first)

    def test_retained_repair_reconciles_after_authority_revocation(self):
        allowed = True
        admission = self.admission_queue(
            Path(self.directory.name) / "revoked-replay-admission.sqlite3",
            eligible=lambda *arguments: allowed,
            generation=lambda owner: self.store.inspect(self.owner)["generation"],
            fenced=lambda proof: not self.host.live,
        )
        self.addCleanup(admission.close)
        coordinator = WorkspaceRepairCoordinator(
            self.store, admission, self.audit, actor=self.actor
        )
        request = self.request()
        running = self.store.boot(self.owner, uuid4(), 0)
        stopped = self.store.stop(self.owner, running["generation"])
        original_save = self.store._save
        crashed = False

        def crash_after_candidate_fence(owner, state):
            nonlocal crashed
            original_save(owner, state)
            if not crashed and state.get("repair", {}).get("phase") == "ready":
                crashed = True
                raise Crash()

        self.store._save = crash_after_candidate_fence
        with self.assertRaises(Crash):
            coordinator.execute(self.owner, request, stopped["generation"])
        self.store._save = original_save
        self.assertEqual(self.store.inspect(self.owner)["repair"]["phase"], "ready")
        self.assertEqual(len(self.host.live), 1)
        allowed = False
        result = coordinator.execute(self.owner, request, stopped["generation"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason_code"], "missing_authority")
        self.assertFalse(self.host.live)
        self.assertIsNone(admission.workspace(self.owner.fields())["slot"])

    def test_pre_intent_provider_denial_cancels_reserved_slot(self):
        admission = self.admission_queue(
            Path(self.directory.name) / "pre-intent-admission.sqlite3",
            eligible=lambda *arguments: True,
            generation=lambda owner: self.store.inspect(self.owner)["generation"],
            fenced=lambda proof: True,
        )
        self.addCleanup(admission.close)
        coordinator = WorkspaceRepairCoordinator(
            self.store, admission, self.audit, actor=self.actor
        )
        request = self.request()
        running = self.store.boot(self.owner, uuid4(), 0)
        stopped = self.store.stop(self.owner, running["generation"])
        self.audit.reserve = lambda binding: (_ for _ in ()).throw(
            ProviderDenied("audit unavailable"))
        with self.assertRaises(ProviderDenied):
            coordinator.execute(self.owner, request, stopped["generation"])
        self.assertIsNone(admission.workspace(self.owner.fields())["slot"])

    def test_exclusion_revocation_after_candidate_fence_cleans_up_as_missing_authority(self):
        request = self.request()
        calls = 0

        def revoke_after_reservation(proof):
            nonlocal calls
            calls += 1
            return calls == 1

        state = self.store.repair(
            self.owner, request, 0, actor=self.actor, audit=self.audit,
            exclusion=revoke_after_reservation,
        )
        self.assertEqual(state["repair"]["phase"], "failed")
        self.assertEqual(state["repair"]["terminal"], "missing_authority")
        self.assertEqual(state["disk_generation"], 1)
        self.assertFalse(self.host.live)
        self.assertIn((self.owner.fields()["workspace"], 2), self.host.retired)
        self.assertEqual(
            self.audit.inspect(state["repair"]["binding"]["event"])["status"],
            "failed",
        )

    def test_uncertain_candidate_fence_reconciles_to_completed(self):
        request = self.request()
        self.host.fail_fence = True
        unresolved = self.repair(request)
        self.assertEqual(
            unresolved["repair"]["phase"], "candidate_fence_uncertain"
        )
        self.assertEqual(unresolved["repair"]["terminal"], "unknown")
        self.assertEqual(
            self.audit.inspect(unresolved["repair"]["binding"]["event"])["status"],
            "unresolved",
        )
        saved = []
        original_save = self.store._save

        def record_save(owner, state):
            repair = state.get("repair")
            if isinstance(repair, dict):
                saved.append((repair.get("phase"), repair.get("terminal")))
            original_save(owner, state)

        self.host.fail_fence = False
        with patch.object(self.store, "_save", side_effect=record_save):
            completed = self.repair(request)
        self.assertIn(("candidate_fenced", None), saved)
        self.assertEqual(completed["repair"]["phase"], "completed")
        self.assertEqual(completed["repair"]["terminal"], "completed")
        self.assertEqual(
            self.audit.inspect(completed["repair"]["binding"]["event"])["status"],
            "completed",
        )
