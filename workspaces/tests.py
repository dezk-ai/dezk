from io import StringIO
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase

from tenancy.company_control_guards import denies
from tenancy.models import Membership, Organization, User
from tenancy.policy import WorkspaceOperation

from .models import (
    Dispatch,
    Workspace,
)


class WorkspaceServiceTests(TestCase):
    def setUp(self):
        self.first_org = Organization.objects.create(name="First", slug="first")
        self.second_org = Organization.objects.create(name="Second", slug="second")
        self.alice = User.objects.create_user(username="alice")
        self.bob = User.objects.create_user(username="bob")
        self.carol = User.objects.create_user(username="carol")
        self.admin = User.objects.create_user(username="admin")
        self.alice_subject = Membership.objects.create(
            organization=self.first_org, user=self.alice
        )
        self.bob_subject = Membership.objects.create(
            organization=self.first_org, user=self.bob
        )
        self.carol_subject = Membership.objects.create(
            organization=self.second_org, user=self.carol
        )
        Membership.objects.create(
            organization=self.first_org,
            user=self.admin,
            role=Membership.Role.SECURITY_ADMIN,
        )
        self.alice_workspace = Workspace.objects.create(subject=self.alice_subject)
        self.bob_workspace = Workspace.objects.create(subject=self.bob_subject)
        self.carol_workspace = Workspace.objects.create(subject=self.carol_subject)

    def test_workspace_ownership_is_immutable(self):
        self.alice_workspace.observed_state = Workspace.State.STOPPED
        self.alice_workspace.save(update_fields=("observed_state",))

        self.alice_workspace.subject = self.bob_subject
        with self.assertRaises(ValidationError):
            self.alice_workspace.save()

    def test_workspace_state_transitions(self):
        workspace = self.bob_workspace
        workspace.transition_desired(Workspace.State.AWAKE)
        workspace.transition_observed(Workspace.State.STOPPED)
        workspace.refresh_from_db()
        self.assertEqual((workspace.desired_state, workspace.observed_state), (Workspace.State.AWAKE, Workspace.State.STOPPED))

        # Returning to ABSENT is forbidden.
        for field in ("desired_state", "observed_state"):
            with self.subTest(field=field):
                setattr(workspace, field, Workspace.State.ABSENT)
                with self.assertRaises(ValidationError):
                    workspace.clean()
                with self.assertRaises(ValidationError):
                    workspace.save()
                workspace.refresh_from_db()

        # DELETED is strictly terminal on both desired_state and observed_state.
        stale = Workspace.objects.get(pk=workspace.pk)
        workspace.transition_desired(Workspace.State.DELETED)
        workspace.transition_observed(Workspace.State.DELETED)
        with self.assertRaises(ValidationError):
            workspace.transition_desired(Workspace.State.AWAKE)
        with self.assertRaises(ValidationError):
            workspace.transition_observed(Workspace.State.STOPPED)
        # Same-state save stays allowed, and stale non-state update_fields must not fail transition guards.
        workspace.save(update_fields=("last_error", "updated_at"))
        stale.last_error = "transient"
        stale.save(update_fields=("last_error", "updated_at"))

    def test_database_allows_only_one_active_dispatch(self):
        Dispatch.objects.create(
            workspace=self.alice_workspace,
            workspace_generation=1,
            capability_ceiling={"browser": True},
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            Dispatch.objects.create(
                workspace=self.alice_workspace,
                workspace_generation=1,
                capability_ceiling={"browser": False},
            )

    def test_lockdown_profile_denies_windows_routes_and_connector_writes(self):
        self.first_org.workspace_profile = Organization.WorkspaceProfile.LOCKDOWN
        self.first_org.save(update_fields=("workspace_profile",))

        for operation in (WorkspaceOperation.BROWSER_WINDOW, WorkspaceOperation.UNMEDIATED_ROUTE,
                          WorkspaceOperation.CONNECTOR_WRITE):
            with self.subTest(operation=operation):
                self.assertTrue(denies(self.first_org, operation))
        for operation in (WorkspaceOperation.MEDIATED_READ, WorkspaceOperation.OTHER):
            with self.subTest(operation=operation):
                self.assertFalse(denies(self.first_org, operation))

        self.first_org.workspace_profile = "invalid"
        with self.assertRaises(ValueError):
            denies(self.first_org, WorkspaceOperation.OTHER)

class KvmPreflightTests(TestCase):
    @patch("workspaces.management.commands.check_kvm_host.shutil.which")
    @patch("workspaces.management.commands.check_kvm_host.get_kvm_api_version")
    @patch("workspaces.management.commands.check_kvm_host.os.path.exists")
    def test_reports_ready_host(self, exists, api_version, which):
        exists.return_value = True
        api_version.return_value = 12
        which.side_effect = lambda name: "/usr/bin/firecracker" if name == "firecracker" else None
        output = StringIO()

        call_command("check_kvm_host", stdout=output)

        self.assertIn("qualification_ready=true", output.getvalue())

    @patch("workspaces.management.commands.check_kvm_host.shutil.which", return_value=None)
    @patch("workspaces.management.commands.check_kvm_host.get_kvm_api_version", return_value=11)
    @patch("workspaces.management.commands.check_kvm_host.os.path.exists", return_value=True)
    def test_rejects_unsupported_kvm_api(self, _exists, _api_version, _which):
        output = StringIO()

        call_command("check_kvm_host", stdout=output)

        self.assertIn("kvm_api_version=11", output.getvalue())
        self.assertIn("kvm_usable=false", output.getvalue())

    @patch("workspaces.management.commands.check_kvm_host.os.path.exists", return_value=False)
    def test_require_fails_without_kvm(self, _exists):
        with self.assertRaises(CommandError):
            call_command("check_kvm_host", require=True, stdout=StringIO())


# Create your tests here.


class FirecrackerStateMachineTests(SimpleTestCase):
    def test_explicit_vm_and_repair_state_machines(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from .firecracker import (
            LocalWorkspaceStore,
            ProviderDenied,
            REPAIR_ACTIVE_PHASES,
            REPAIR_PHASE_TRANSITIONS,
            REPAIR_TERMINAL_PHASES,
            REPAIR_UNCERTAIN_PHASES,
            VM_TRANSITIONS,
            _transition_repair_phase,
            _transition_state,
            _validate_repair_state,
            _validate_state,
        )

        self.assertEqual(VM_TRANSITIONS["deleted"], frozenset())
        self.assertEqual(REPAIR_ACTIVE_PHASES | REPAIR_TERMINAL_PHASES, set(REPAIR_PHASE_TRANSITIONS))
        self.assertTrue(REPAIR_UNCERTAIN_PHASES <= REPAIR_ACTIVE_PHASES)

        # Illegal outer transitions rejected by _transition_state.
        for src, dst in (("deleted", "stopped"), ("stopped", "running"), ("provisioning", "running")):
            with self.subTest(src=src, dst=dst), self.assertRaises(ProviderDenied):
                _transition_state({"state": src}, dst)

        # Idempotent retry/stop edges and provisioning->deleting allowed.
        self.assertEqual(_transition_state({"state": "starting"}, "starting")["state"], "starting")
        self.assertEqual(_transition_state({"state": "stopped"}, "stopping")["state"], "stopping")
        self.assertEqual(_transition_state({"state": "provisioning"}, "deleting")["state"], "deleting")

        # Extension journal_states and Enterprise 'computer-restoring' remain operable.
        with patch("workspaces.firecracker.journal_states", side_effect=lambda kind: ("hibernated",) if kind == "asleep" else ()):
            self.assertEqual(_transition_state({"state": "hibernated"}, "stopping")["state"], "stopping")
            self.assertEqual(_transition_state({"state": "hibernated"}, "starting")["state"], "starting")
            self.assertEqual(_transition_state({"state": "hibernated"}, "deleting")["state"], "deleting")
            self.assertEqual(_transition_state({"state": "computer-restoring"}, "stopped")["state"], "stopped")
            with self.assertRaises(ProviderDenied):
                _transition_state({"state": "unknown_ext_state"}, "stopping")

        # Enterprise outer states pass _validate_state; empty or non-string outer states do not.
        _validate_state({"state": "computer-restoring"})
        for bad_outer in ("", 123, None):
            with self.subTest(bad_outer=bad_outer), self.assertRaises(ProviderDenied):
                _validate_state({"state": bad_outer})

        # Corrupted previous outer state does not block overwriting with a valid record.
        _validate_state({"state": "stopped"}, previous={"state": 123})
        _validate_state({"state": "stopped"}, previous={"state": ""})

        # Valid repair transitions and stale terminal='unknown' clearing.
        state = {"state": "repairing", "repair": {"phase": "ready"}}
        _transition_repair_phase(state, "candidate_fence_uncertain")
        self.assertEqual(state["repair"]["terminal"], "unknown")
        _transition_repair_phase(state, "candidate_fenced")
        self.assertNotIn("terminal", state["repair"])
        _validate_state(state)

        # Illegal repair phase transitions, non-terminal exits (symmetric), and terminal mismatches rejected.
        with self.assertRaises(ProviderDenied):
            _transition_repair_phase({"state": "repairing", "repair": {"phase": "audit_reserved"}}, "completed")
        with self.assertRaises(ProviderDenied):
            _validate_state(
                {"state": "running", "repair": {"phase": "completed", "terminal": "completed"}},
                previous={"state": "repairing", "repair": {"phase": "audit_reserved"}},
            )
        with self.assertRaises(ProviderDenied):
            _validate_repair_state("stopped", {"phase": "ready"})
        with self.assertRaises(ProviderDenied):
            _validate_repair_state("repairing", {"phase": "candidate_fenced", "terminal": "unknown"})

        # Clearing a finished terminal repair record outside 'repairing' is allowed.
        _validate_state({"state": "stopped"}, previous={"state": "stopped", "repair": {"phase": "completed", "terminal": "completed"}})
        _validate_state({"state": "stopped"}, previous={"state": "stopped", "repair": {"phase": "failed", "terminal": "disk-error"}})

        # Metadata-only records without 'state' stay valid (unless 'repair' is present).
        _validate_state({"owner": {}, "image": "rev-1"})
        with self.assertRaises(ProviderDenied):
            _validate_state({"repair": {"phase": "completed", "terminal": "completed"}})

        # Damaged journal files return None from _read_raw_state so _save can overwrite them,
        # and real _save() round-trips enforce repair self-loops and reject illegal transitions.
        with TemporaryDirectory() as tmp:
            store = LocalWorkspaceStore.__new__(LocalWorkspaceStore)
            store.root = Path(tmp)
            store.key = b"test-key"
            owner = SimpleNamespace(fields=lambda: {"workspace": "ws-1"})
            path = store._path(owner)
            path.write_text("{not valid json")
            self.assertIsNone(store._read_raw_state(owner))
            path.write_text('{"state": "not-a-dict"}')
            self.assertIsNone(store._read_raw_state(owner))

            store._save(owner, {"state": "repairing", "repair": {"phase": "ready"}})
            # Re-saving same active phase (e.g. intermediate metadata or hook save) succeeds.
            store._save(owner, {"state": "repairing", "repair": {"phase": "ready"}})
            with self.assertRaises(ProviderDenied):
                store._save(owner, {"state": "stopped", "repair": {"phase": "completed", "terminal": "completed"}})

