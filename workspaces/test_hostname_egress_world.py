"""Tests for construction of the host-owned hostname egress stack."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from uuid import uuid4

from .firecracker import ProviderDenied
from .hostname_egress_namespace import NamespacePacketBoundary
from .hostname_egress_generation_policy import GenerationPolicyLifecycle
from .hostname_egress_world import GenerationEgressServices
from .hostname_egress_runtime import HostnameEgressSupervisor
from .hostname_policy_binding import HostnamePolicyBindingStore
from .hostname_egress_world import build_hostname_egress
from testing.hostname_postgresql_test_support import POSTGRES, HostnameParentFixture


@skipUnless(POSTGRES, "Requires private verified-TLS PostgreSQL.")
class HostnameEgressWorldTests(HostnameParentFixture, TestCase):
    reuse_hostname_connections = True

    def world(self, root, **options):
        self.parent.world_root = str(Path(root).resolve())
        return build_hostname_egress(root, records_parent=self.parent, **options)

    def test_world_builds_exact_runtime_components_and_private_roots(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "egress"
            lifecycle = self.world(root, mode="team-only")
            self.assertEqual(lifecycle.mode, "team-only")
            self.assertIsInstance(lifecycle.adapter, HostnameEgressSupervisor)
            self.assertIsInstance(lifecycle.adapter.packets, NamespacePacketBoundary)
            self.assertIsInstance(lifecycle.adapter.services, GenerationEgressServices)
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)
            self.assertEqual((root / "supervisor").stat().st_mode & 0o777, 0o700)
            self.assertEqual((root / "services").stat().st_mode & 0o777, 0o700)

    def test_invalid_mode_or_public_existing_root_is_denied(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "egress"
            root.mkdir(mode=0o755)
            with self.assertRaisesRegex(ProviderDenied, "Private hostname"):
                self.world(root, mode="allow-all")
            root.chmod(0o700)
            with self.assertRaisesRegex(ProviderDenied, "launch mode"):
                self.world(root, mode="demo")
            # Issue 461: no world runs without the selected PostgreSQL hostname state.
            with self.assertRaisesRegex(ProviderDenied, "Selected current hostname capability required"):
                build_hostname_egress(root, mode="allow-all")


    def test_public_dns_configuration_is_host_selected_and_generation_bound(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "egress"
            lifecycle = self.world(
                root,
                mode="allow-all",
                policy_source=lambda context: {},
                resolver_endpoints=[["127.0.0.53", 53]],
                mapping_capacity=32,
            )
            self.addCleanup(lifecycle.store.close)
            self.addCleanup(lifecycle.binding_store.close)
            context = {
                "schema": 1,
                "owner": {field: str(uuid4()) for field in (
                    "tenant", "subject", "workspace")},
                "generation": 3,
                "mode": "allow-all",
            }
            from .hostname_egress_runtime import generation_context
            context = generation_context(context, "allow-all")
            services = lifecycle.runtime.adapter.services
            configuration = services.dns_configuration(context)
            self.assertEqual(configuration["context"], context)
            self.assertEqual(configuration["resolver_endpoints"], [["127.0.0.53", 53]])
            self.assertEqual(configuration["mapping_capacity"], 32)
            self.assertEqual(
                configuration["window_audit_store"],
                str(lifecycle.window_audit_store.path.resolve()),
            )
            self.assertEqual(Path(configuration["state_root"]).stat().st_mode & 0o777,
                             0o700)
            # ADR 0120: without its PostgreSQL selection no generation service
            # records an observation; no SQLite store exists.
            self.assertNotIn("observation_store", configuration)
            self.assertNotIn("observation_store", services.address_configuration(context))
            self.assertFalse((root / "network-observations.sqlite3").exists())

    def test_public_dns_requires_policy_and_bounded_configuration(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "egress"
            with self.assertRaisesRegex(ProviderDenied, "requires a policy"):
                self.world(
                    root, mode="allow-all",
                    resolver_endpoints=[["127.0.0.53", 53]])
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "egress"
            with self.assertRaisesRegex(ProviderDenied, "configuration is invalid"):
                self.world(
                    root, mode="allow-all", policy_source=lambda context: {},
                    resolver_endpoints=[["not-an-address", 53]])
