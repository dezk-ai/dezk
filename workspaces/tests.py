from io import StringIO
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import IntegrityError, transaction
from django.test import TestCase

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
        workspace = Workspace.objects.create(subject=self.bob_subject) if not hasattr(self, "bob_workspace") else self.bob_workspace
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
        workspace.transition_desired(Workspace.State.DELETED)
        workspace.transition_observed(Workspace.State.DELETED)
        with self.assertRaises(ValidationError):
            workspace.transition_desired(Workspace.State.AWAKE)
        with self.assertRaises(ValidationError):
            workspace.transition_observed(Workspace.State.STOPPED)
        # Same-state save stays allowed.
        workspace.save(update_fields=("last_error", "updated_at"))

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
