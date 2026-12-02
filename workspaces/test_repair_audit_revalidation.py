from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from testing.controller_admission_test_support import ControllerAdmissionPostgreSQLFixture
from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied
from .repair_audit import RepairAuditStore
from .test_provider_repair import RepairHost


class CorruptingAudit:
    def __init__(self, store):
        self.store = store

    def reserve(self, binding):
        return self.store.reserve(binding)

    def finish(self, event, request, outcome):
        return self.store.finish(event, request, outcome)

    def inspect(self, event):
        receipt = self.store.inspect(event)
        return {**receipt, "binding_digest": "0" * 64}


class RepairAuditRevalidationTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    def test_conflicting_reservation_blocks_clone_before_effect(self):
        self.fresh_controller_admission()
        with TemporaryDirectory() as temporary:
            host = RepairHost()
            owner = Owner(uuid4(), uuid4(), uuid4())
            store = LocalWorkspaceStore(temporary, host)
            state = store.provision(owner, uuid4())
            audit = RepairAuditStore.from_records(self.controller_repair_audit_records())
            try:
                request = {
                    "operation": "workspace.repair", "version": 1,
                    "command_id": str(uuid4()), "expected_revision": 0,
                    "reason": "audit revalidation", "preserve_home": True,
                }
                corrupting = CorruptingAudit(audit)
                with self.assertRaises(ProviderDenied):
                    store.repair(owner, request, state["generation"],
                                 actor={"kind": "customer", "id": str(uuid4())},
                                 audit=corrupting, exclusion=lambda proof: True)
                self.assertEqual(host.clones, [])
            finally:
                audit.close()
