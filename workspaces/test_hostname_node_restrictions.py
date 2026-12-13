"""Durable denial and real supervisor sequencing; packet/process drivers are fakes."""
import threading
from unittest import TestCase, mock, skipUnless
from uuid import uuid4

from .firecracker import ProviderDenied
from .hostname_egress_generation_policy import GenerationHostnamePolicyStore, GenerationPolicyLifecycle
from .hostname_egress_runtime import HostnameEgressLifecycle, generation_context
from .hostname_egress_runtime import HostnameEgressSupervisor
from .hostname_node_network import NodeNetworkRestrictions
from .node_authority import NodeAuthorityBinding
from .node_authority_runtime import DurableNodeAuthority
from testing.node_fixture_records import FixtureNodeRecords
from .test_hostname_egress_generation_policy import source, NOW
from .test_hostname_egress_supervisor import Component
from testing.hostname_postgresql_test_support import POSTGRES, HostnameParentFixture


@skipUnless(POSTGRES, 'Requires private verified-TLS PostgreSQL.')
class NodeNetworkRestrictionTests(HostnameParentFixture, TestCase):
    reuse_hostname_connections = True

    def setUp(self):
        super().setUp()
        self.store = GenerationHostnamePolicyStore(self.root / 'policies.db', records=self.parent.world_records('policy'))
        self.addCleanup(self.store.close)
        self.events = []
        self.packets = Component(self.events, 'packets')
        self.services = Component(self.events, 'services')
        supervisor_root = self.root / 'supervisor'
        supervisor_root.mkdir(mode=0o700)
        self.supervisor = HostnameEgressSupervisor(supervisor_root, packets=self.packets, services=self.services,
            records_parent=self.parent, prepare_generation=lambda context: self.parent.prepare_generation(
                context, capacity=8))
        self.lifecycle = GenerationPolicyLifecycle(HostnameEgressLifecycle(self.supervisor, mode='team-only'),
            self.store, lambda context: source())
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.state = {'owner': self.owner, 'generation': 1}
        node_root = self.root / 'node'
        node_root.mkdir(mode=0o700)
        self.binding = NodeAuthorityBinding(str(uuid4()), self.owner['tenant'], str(uuid4()))
        self.node = DurableNodeAuthority(node_root, self.binding, records=FixtureNodeRecords(self.binding))
        self.addCleanup(self.node.close)
        self.adapter = NodeNetworkRestrictions(self.node, self.lifecycle)
        self.lifecycle.start(self.state)
        self.events.clear()


    def test_foreign_tenant_keeps_its_network_policy(self):
        foreign = {'owner': {key: str(uuid4()) for key in self.owner}, 'generation': 1}
        self.lifecycle.start(foreign)
        self.adapter.require_revision(2)
        self.assertIsNotNone(self.store.require(generation_context(foreign, 'team-only'), now=NOW))

    def test_failed_cleanup_retries_same_revision_and_retired_records(self):
        self.services.conflict = 'services-stopped'
        with self.assertRaisesRegex(ProviderDenied, 'unconfirmed'):
            self.adapter.require_revision(2)
        self.assertIn('services-absent', self.events)
        self.events.clear()
        self.services.conflict = None
        self.adapter.require_revision(2)
        self.assertIn('packets-withdrawn', self.events)
        self.assertIn('services-stopped', self.events)


    def test_node_disk_failure_still_withdraws_network(self):
        with mock.patch.object(self.node, '_remember', side_effect=OSError('disk unavailable')):
            with self.assertRaises(ProviderDenied):
                self.adapter.require_revision(2)
        self.assertIn('packets-withdrawn', self.events)
        with self.assertRaises(ProviderDenied):
            self.store.require(generation_context(self.state, 'team-only'), now=NOW)


    def test_lifecycle_lock_orders_another_store_instance_start(self):
        other = GenerationHostnamePolicyStore(self.store.path, records=self.parent.world_records('policy'))
        self.addCleanup(other.close)
        lifecycle = GenerationPolicyLifecycle(self.lifecycle.runtime, other, lambda context: source())
        entered = threading.Event()
        done = threading.Event()
        result = []
        def start():
            entered.set()
            try:
                lifecycle.start({**self.state, 'generation': 2})
            except ProviderDenied:
                result.append('denied')
            finally:
                done.set()
        with self.store.lifecycle_lock():
            thread = threading.Thread(target=start)
            thread.start()
            self.assertTrue(entered.wait(2))
            self.assertFalse(done.wait(.05))
            self.store.deny_tenant(self.owner['tenant'], 2)
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, ['denied'])

    def test_denial_storage_failure_still_attempts_physical_cleanup(self):
        with mock.patch.object(self.store, 'deny_tenant', side_effect=OSError('disk unavailable')):
            with self.assertRaisesRegex(ProviderDenied, 'unconfirmed'):
                self.adapter.require_revision(2)
        self.assertIn('packets-withdrawn', self.events)
        self.assertIn('services-stopped', self.events)
