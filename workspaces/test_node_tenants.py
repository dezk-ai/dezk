"""ADR 0107 slice 17c: per-company node journals and company-routed reads."""
from dataclasses import asdict, replace
from hashlib import sha256
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import threading
import time
from unittest import TestCase
from uuid import uuid4

from testing.hostname_state_test_support import SelectedHostnameStores
from .hostname_policy_binding import HostnamePolicyBindingStore
from .service_rpc import rpc, serve
from .firecracker import FreshnessUnavailable, ProviderDenied
from .node_authority import NodeAuthorityBinding, NodeAuthorityDocument, SessionEligibility, SubjectAuthority
from .node_authority_runtime import (DurableNodeAuthority, NodeAuthorityReadService, NodeAuthorityRegistry,
                                     read_node_authority, read_node_binding)
from .test_node_authority import Enforcer


class Company:
    def __init__(self, node, now, digest=None):
        self.binding = NodeAuthorityBinding(node, str(uuid4()), str(uuid4()))
        self.subject, self.workspace = str(uuid4()), str(uuid4())
        self.digest = digest or sha256(uuid4().bytes).hexdigest()
        self.policy = SubjectAuthority(self.subject, ('browser.read',), ('example.com',), ('audit',),
                                       (('model_tokens', 1000),))
        self.session = SessionEligibility(self.digest, self.subject, self.workspace, 2, 7, now + 30_000)

    def document(self, now, revision=8):
        return NodeAuthorityDocument(self.binding, revision, 6, now - 1_000, now + 60_000,
                                     (self.policy,), (self.session,))

    def owner(self):
        return {'tenant': self.binding.tenant, 'subject': self.subject, 'workspace': self.workspace}


class RegistryTests(TestCase):
    def setUp(self):
        self.now = time.time_ns() // 1_000_000
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'node'
        self.root.mkdir(mode=0o700)
        node = str(uuid4())
        self.a, self.b = Company(node, self.now), Company(node, self.now)
        from testing.node_fixture_records import FixtureNodeRecords
        self.node_records = FixtureNodeRecords(self.a.binding)
        self.launch = DurableNodeAuthority(self.root, self.a.binding, records=self.node_records.open_backend(),
                                           wall_ms=lambda: self.now)
        self.addCleanup(self.launch.close)
        self.registry = NodeAuthorityRegistry(self.root, self.launch, records_factory=self.node_records)
        self.addCleanup(self.registry.close)
        self.launch.install(self.a.document(self.now).encode(), Enforcer())
        self.other = self.registry.add(self.b.binding)
        self.other.wall_ms = lambda: self.now
        self.other.install(self.b.document(self.now).encode(), Enforcer())
        self.service = NodeAuthorityReadService(self.registry, reader_uids=frozenset({os.getuid()}))

    def test_each_company_has_a_private_journal(self):
        directory = self.root / 'tenants' / self.b.binding.tenant
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ['node.lock'])
        self.assertIs(self.registry.add(self.b.binding), self.other)
        with self.assertRaises(ProviderDenied):
            self.registry.add(replace(self.b.binding, tenant_epoch=str(uuid4())))
        with self.assertRaises(ProviderDenied):
            self.registry.add(NodeAuthorityBinding(str(uuid4()), str(uuid4()), str(uuid4())))
        with self.assertRaises(ProviderDenied):
            self.registry.get(str(uuid4()))
        self.assertEqual(self.registry.tenants(), sorted([self.a.binding.tenant, self.b.binding.tenant]))

    def test_journal_reopens_after_close(self):
        self.registry.close()
        registry = NodeAuthorityRegistry(self.root, self.launch, records_factory=self.node_records)
        self.addCleanup(registry.close)
        with self.assertRaises(ProviderDenied):
            NodeAuthorityRegistry(self.root, self.launch)
        reopened = registry.add(self.b.binding)
        self.assertEqual(reopened.binding, self.b.binding)

    def handle(self, request):
        return self.service.handle(request, os.getuid())

    def test_resolve_without_company_finds_exactly_one(self):
        result = self.handle({'action': 'node.resolve', 'session_digest': self.b.digest, 'minimum_revision': 0})
        self.assertEqual(result['applied']['binding'], asdict(self.b.binding))
        result = self.handle({'action': 'node.resolve', 'session_digest': self.a.digest, 'minimum_revision': 0})
        self.assertEqual(result['applied']['binding'], asdict(self.a.binding))
        with self.assertRaises(ProviderDenied):
            self.handle({'action': 'node.resolve', 'session_digest': sha256(b'x').hexdigest(), 'minimum_revision': 0})

    def test_a_digest_published_by_two_companies_is_refused(self):
        clash = Company(self.a.binding.node, self.now, digest=self.a.digest)
        store = self.registry.add(clash.binding)
        store.wall_ms = lambda: self.now
        store.install(clash.document(self.now).encode(), Enforcer())
        with self.assertRaises(ProviderDenied):
            self.handle({'action': 'node.resolve', 'session_digest': self.a.digest, 'minimum_revision': 0})

    def test_named_company_never_reads_another(self):
        with self.assertRaises(ProviderDenied):
            self.handle({'action': 'node.resolve', 'session_digest': self.b.digest, 'minimum_revision': 0,
                         'tenant': self.a.binding.tenant})
        result = self.handle({'action': 'node.resolve', 'session_digest': self.b.digest, 'minimum_revision': 0,
                              'tenant': self.b.binding.tenant})
        self.assertEqual(result['session']['subject'], self.b.subject)
        with self.assertRaises(ProviderDenied):
            self.handle({'action': 'node.resolve', 'session_digest': self.b.digest, 'minimum_revision': 0,
                         'tenant': str(uuid4())})

    def test_owner_follows_its_company(self):
        result = self.handle({'action': 'node.owner', 'owner': self.b.owner(), 'minimum_revision': 0})
        self.assertEqual(result['applied']['binding'], asdict(self.b.binding))
        foreign = {**self.b.owner(), 'tenant': self.a.binding.tenant}
        with self.assertRaises(ProviderDenied):
            self.handle({'action': 'node.owner', 'owner': foreign, 'minimum_revision': 0})
        unknown = {**self.b.owner(), 'tenant': str(uuid4())}
        with self.assertRaises(ProviderDenied):
            self.handle({'action': 'node.owner', 'owner': unknown, 'minimum_revision': 0})

    def test_applied_and_binding_default_to_launch_or_name_a_company(self):
        launch = self.handle({'action': 'node.applied', 'minimum_revision': 0})
        self.assertEqual(launch['binding'], asdict(self.a.binding))
        other = self.handle({'action': 'node.applied', 'minimum_revision': 0, 'tenant': self.b.binding.tenant})
        self.assertEqual(other['binding'], asdict(self.b.binding))
        self.assertEqual(self.handle({'action': 'node.binding', 'tenant': self.b.binding.tenant}),
                         asdict(self.b.binding))
        with self.assertRaises(ProviderDenied):
            self.handle({'action': 'node.binding', 'tenant': str(uuid4())})

    def test_a_lapse_in_one_company_is_retried_only_when_nothing_resolves(self):
        self.other.invalidate()
        result = self.handle({'action': 'node.resolve', 'session_digest': self.a.digest, 'minimum_revision': 0})
        self.assertEqual(result['session']['subject'], self.a.subject)
        with self.assertRaises(FreshnessUnavailable):
            self.handle({'action': 'node.resolve', 'session_digest': self.b.digest, 'minimum_revision': 0})

    def test_single_company_clients_fail_closed_on_another_company(self):
        path = Path(self.temp.name) / 'node.sock'
        with serve(path, self.service) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
            thread.start()
            try:
                result = read_node_authority(path, binding=self.a.binding, server_uid=os.getuid(),
                                             session_digest=self.a.digest)
                self.assertEqual(result['session']['subject'], self.a.subject)
                with self.assertRaisesRegex(ProviderDenied, 'binding mismatch'):
                    read_node_authority(path, binding=self.a.binding, server_uid=os.getuid(),
                                        session_digest=self.b.digest)
                self.assertEqual(read_node_binding(path, server_uid=os.getuid(), tenant=self.b.binding.tenant),
                                 self.b.binding)
                with self.assertRaises(ProviderDenied):
                    rpc(path, {'action': 'node.binding', 'tenant': str(uuid4())}, expected_uid=os.getuid())
            finally:
                server.shutdown()
                thread.join(5)

    def test_single_journal_service_keeps_its_closed_shapes(self):
        single = NodeAuthorityReadService(self.launch, reader_uids=frozenset({os.getuid()}))
        for request in ({'action': 'node.binding', 'tenant': self.a.binding.tenant},
                        {'action': 'node.applied', 'minimum_revision': 0, 'tenant': self.a.binding.tenant}):
            with self.subTest(request=request), self.assertRaises(ProviderDenied):
                single.handle(request, os.getuid())
        with self.assertRaises(ProviderDenied):
            single.handle({'action': 'node.resolve', 'session_digest': self.b.digest, 'minimum_revision': 0},
                          os.getuid())


class NetworkWorldTenantTests(SelectedHostnameStores, TestCase):
    """The network owner selects each generation's company journal."""

    def setUp(self):
        from .node_network_world import NodeNetworkWorld
        self.now = time.time_ns() // 1_000_000
        node = str(uuid4())
        self.a, self.b = Company(node, self.now), Company(node, self.now)

        class Store:
            def __init__(self, company):
                self.binding, self.company, self.installed, self.valid = company.binding, company, [], True

            def install(self, raw, network):
                self.installed.append(raw)

            def policy(self, subject):
                if subject != self.company.subject:
                    raise ProviderDenied('Current node subject policy is unavailable.')
                return replace(self.company.policy, hostname_policy=None)

            def applied(self):
                return True

            def invalidate(self):
                self.valid = False

            def close(self):
                pass

        class Source:
            def __init__(self, failing=False):
                self.failing = failing

            def current(self, binding):
                if self.failing:
                    denied = ProviderDenied('Host service denied the operation.')
                    denied.rpc_service, denied.rpc_action = 'node-publication.sock', 'node.current'
                    raise denied
                return b'{}'

        class Packets:
            def __init__(self):
                self.denied = []

            def deny(self, context):
                self.denied.append(context['owner']['tenant'])

        class Lifecycle:
            def __init__(self):
                self.runtime = type('R', (), {'adapter': type('A', (), {'packets': Packets()})()})()

        self.Store, self.Source = Store, Source
        self.lifecycle = Lifecycle()
        # The world start guard reads the real private binding journal.
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.lifecycle.binding_store = HostnamePolicyBindingStore(
            Path(temporary.name)/'bindings.sqlite3', initialize=True)
        self.addCleanup(self.lifecycle.binding_store.close)
        from unittest import mock

        class Network:
            def __init__(self, node, lifecycle):
                self.node = node

            def start(self, state):
                return 'started'

            def fence(self, state):
                return 'fenced'

            def renew(self, state):
                pass
        patcher = mock.patch('workspaces.node_network_world.NodeHostnameNetwork', Network)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.world = NodeNetworkWorld(Store(self.a), self.lifecycle, Source())
        self.world.add_tenant(Store(self.b), Source())
        self.world.ready = True

    def state(self, company):
        return {'owner': company.owner(), 'generation': 3, 'workspace': company.workspace,
                'network': 'none'}

    def test_start_uses_the_owner_company_policy(self):
        from unittest import mock
        with mock.patch('workspaces.node_network_world.receipt', side_effect=lambda context, status: status):
            self.assertEqual(self.world.start(self.state(self.b)), 'ready')
            self.assertEqual(self.lifecycle.runtime.adapter.packets.denied, [self.b.binding.tenant])
            unknown = Company(self.a.binding.node, self.now)
            with self.assertRaisesRegex(ProviderDenied, 'owner unavailable'):
                self.world.start(self.state(unknown))

    def test_another_company_refresh_failure_does_not_stop_the_launch_company(self):
        self.world.tenants[self.b.binding.tenant] = (self.world.tenants[self.b.binding.tenant][0],
                                                     self.world.tenants[self.b.binding.tenant][1],
                                                     self.Source(failing=True))
        from unittest import mock
        line = ('Node network refresh unavailable for one company: tenant={} seconds={} ProviderDenied: Host service '
                'denied the operation. refused_by=node-publication.sock:node.current')
        # The line names the company and the service and action that refused. A refusal is expected for a
        # moment after a start, so it is a warning only once it has lasted 10 seconds.
        with self.assertLogs('workspaces.node_network_world', 'INFO') as logs, \
                mock.patch('workspaces.node_network_world.time.monotonic', side_effect=[100, 105, 111]):
            for _ in range(3):
                self.world.refresh()
        self.assertTrue(self.world.ready)
        tenant = self.b.binding.tenant
        self.assertEqual(logs.output, [f'INFO:workspaces.node_network_world:{line.format(tenant, 0)}',
                                       f'INFO:workspaces.node_network_world:{line.format(tenant, 5)}',
                                       f'WARNING:workspaces.node_network_world:{line.format(tenant, 11)}'])
        self.world.source = self.Source(failing=True)
        with self.assertRaises(ProviderDenied):
            self.world.refresh()

    def test_a_different_node_cannot_join(self):
        stranger = Company(str(uuid4()), self.now)
        with self.assertRaises(ProviderDenied):
            self.world.add_tenant(self.Store(stranger), self.Source())
