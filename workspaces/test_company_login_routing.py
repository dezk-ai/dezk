"""ADR 0107 slice 17e: logins, dispatch, and consumers follow the owner's company."""
from dataclasses import asdict, replace
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from .bot_dispatch import ROLES
from .content_node_policy import NodeContentPolicyAdapter
from .conversation_node_authority import NodeConversationAuthority
from .service_rpc import serve
from .desktop_node_authority import NodeDesktopAuthority
from .firecracker import ProviderDenied
from .model_node_policy import NodeModelPolicyAdapter
from .node_authority import (NodeAuthorityBinding, NodeAuthorityDocument, SessionEligibility, SubjectAuthority,
                             _canonical)
from .node_authority_runtime import (DurableNodeAuthority, NodeAuthorityReadService, NodeAuthorityRegistry,
                                     company_binding)
from .node_dispatch import NodeDispatchClient, NodeDispatchService
from .test_node_authority import Enforcer

OPERATIONS = ('bot:dispatch', 'conversation:access', 'conversation:deliver', 'model:respond')


class Company:
    def __init__(self, node, now):
        self.binding = NodeAuthorityBinding(node, str(uuid4()), str(uuid4()))
        self.subject, self.workspace = str(uuid4()), str(uuid4())
        self.digest = sha256(uuid4().bytes).hexdigest()
        self.policy = SubjectAuthority(self.subject, tuple(sorted((*OPERATIONS, 'desktop:window'))), (), (), ())
        self.session = SessionEligibility(self.digest, self.subject, self.workspace, 1, 0, now + 30_000,
                                          csrf='c' * 32)

    def document(self, now, revision=1):
        settings = {'selection': None, 'key': {'state': 'never-registered', 'current': None}}
        return NodeAuthorityDocument(self.binding, revision, 0, now, now + 30_000,
                                     (self.policy,), (self.session,),
                                     model_settings=_canonical(settings)).encode()

    def owner(self):
        return {'tenant': self.binding.tenant, 'subject': self.subject, 'workspace': self.workspace}

    def claim(self):
        return {'owner': self.owner(), 'generation': 1, 'slot': str(uuid4()), 'kind': 'bot',
                'context': {'conversation': str(uuid4()), 'message': str(uuid4()), 'bot_version': str(uuid4()),
                            'statement_version': 1, 'session_digest': self.digest, 'permission_revision': 0}}


class TwoCompanyNode(TestCase):
    """A node serving a launch company and one more, over its real read socket."""

    multi = True

    def setUp(self):
        self.now = 1_000_000
        clock = patch('workspaces.node_authority_runtime.time.time_ns', side_effect=lambda: self.now * 1_000_000)
        clock.start()
        self.addCleanup(clock.stop)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        node = str(uuid4())
        self.a, self.b = Company(node, self.now), Company(node, self.now)
        (self.root / 'node').mkdir(mode=0o700)
        from .node_fixture_records import FixtureNodeRecords
        self.node_records = FixtureNodeRecords(self.a.binding)
        self.launch = DurableNodeAuthority(self.root / 'node', self.a.binding, records=self.node_records.open_backend(),
                                           wall_ms=lambda: self.now)
        self.addCleanup(self.launch.close)
        self.launch.install(self.a.document(self.now), Enforcer())
        registry = NodeAuthorityRegistry(self.root / 'node', self.launch, records_factory=self.node_records)
        self.addCleanup(registry.close)
        other = registry.add(self.b.binding)
        other.wall_ms = lambda: self.now
        other.install(self.b.document(self.now), Enforcer())
        store = registry if self.multi else self.launch
        self.path = self.serve('node.sock', NodeAuthorityReadService(store, reader_uids=frozenset({os.getuid()})))
        self.config = {'socket': str(self.path), 'binding': asdict(self.a.binding), 'server_uid': os.getuid()}

    def serve(self, name, core):
        path = self.root / name
        server = serve(path, core, os.getgid())
        server.__enter__()
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()

        def stop():
            server.shutdown()
            thread.join(timeout=2)
            server.__exit__(None, None, None)
        self.addCleanup(stop)
        return path

    def dispatch(self):
        (self.root / 'dispatch').mkdir(mode=0o700)
        placements = {role: {'id': role, 'incarnation': str(uuid4())} for role in ROLES}
        core = NodeDispatchService(self.root / 'dispatch', node_path=self.path, binding=self.a.binding,
            node_uid=os.getuid(), controller_uid=os.getuid(), reader_uids=frozenset({os.getuid() + 1}),
            placements=placements, ceiling=OPERATIONS, wall=lambda: self.now / 1000,
            records=self.node_records.open_backend())
        self.addCleanup(core.close)
        path = self.serve('dispatch.sock', core)
        return NodeDispatchClient(path, binding=self.a.binding, server_uid=os.getuid())


class LoginRoutingTests(TwoCompanyNode):
    def test_a_login_resolves_in_its_own_company(self):
        reader = NodeConversationAuthority(self.config)
        for company in (self.a, self.b):
            payload = reader.session(company.digest)['payload']
            self.assertEqual((payload['owner'], payload['binding']), (company.owner(), asdict(company.binding)))
            checked = reader.check({'payload': payload})
            self.assertEqual(checked['owner'], company.owner())
        self.assertEqual(reader.authority(self.b.binding.tenant)['manifest_revision'], 1)

    def test_a_reference_cannot_swap_its_company_or_epoch(self):
        reader = NodeConversationAuthority(self.config)
        payload = reader.session(self.b.digest)['payload']
        swaps = (
            {**payload, 'binding': asdict(self.a.binding)},
            {**payload, 'owner': {**payload['owner'], 'tenant': self.a.binding.tenant}},
            {**payload, 'binding': asdict(replace(self.b.binding, tenant_epoch=str(uuid4())))},
            {**payload, 'binding': asdict(replace(self.b.binding, node=str(uuid4())))},
        )
        for value in swaps:
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                reader.check({'payload': value})


    def test_dispatch_grants_carry_the_owner_company_binding(self):
        client = self.dispatch()
        for company in (self.a, self.b):
            grant = client.call({'action': 'admit', 'claim': company.claim(), 'run_deadline': self.now / 1000 + 60})
            self.assertEqual(grant['node_binding'], asdict(company.binding))
            self.assertEqual(client.check(grant['run']), grant)
            content = NodeContentPolicyAdapter({**self.config, 'ceiling': ['conversation:deliver']},
                                               wall=lambda: self.now / 1000)
            self.assertEqual(content(grant, {})['policy_effect'], 'allow')
            model = NodeModelPolicyAdapter(self.path, binding=company.binding, server_uid=os.getuid(),
                admission=grant, ceiling=('model:respond',), wall=lambda: self.now / 1000,
                named=company is self.b)
            self.assertEqual(model(grant, {'model': 'm'})['policy_effect'], 'allow')


    def test_desktop_login_and_model_settings_follow_the_company(self):
        from .node_model_registry import NodeModelRegistry
        desktop = NodeDesktopAuthority(self.config)
        for company in (self.a, self.b):
            value = desktop.session(company.digest)
            self.assertEqual(value['owner'], company.owner())
            with patch('workspaces.desktop_node_authority.time.time', return_value=self.now / 1000):
                self.assertIs(desktop.current(value), True)
                self.assertIs(desktop.current({**value, 'owner': self.b.owner() if company is self.a
                                                                   else self.a.owner()}), False)
        registry = NodeModelRegistry(self.config)
        self.assertIsNone(registry.selection(self.b.binding.tenant))
        with self.assertRaisesMessage(ProviderDenied, 'Node model settings tenant conflicts.'):
            registry.selection(str(uuid4()))

    def test_the_model_key_served_check_follows_the_nodes_companies(self):
        """ADR 0070 amendment 2026-10-12: the key authority admits a company
        only when the node holds its journal."""
        from .node_model_registry import NodeModelRegistry
        registry = NodeModelRegistry(self.config)
        self.assertIs(registry.serves(self.a.binding.tenant), True)
        if self.multi:
            self.assertIs(registry.serves(self.b.binding.tenant), True)
        else:
            with self.assertRaisesMessage(ProviderDenied, 'Model-key company is not served by this world.'):
                registry.serves(self.b.binding.tenant)
        with self.assertRaisesMessage(ProviderDenied, 'Model-key company is not served by this world.'):
            registry.serves(str(uuid4()))

    def assertRaisesMessage(self, exception, message):
        return self.assertRaisesRegex(exception, '^' + message.replace('.', r'\.') + '$')


class WorldModelPolicyTests(TestCase):
    def test_model_policy_follows_the_grant_company(self):
        from .node_world_runtime import NodeWorldRuntime
        launch = NodeAuthorityBinding(str(uuid4()), str(uuid4()), str(uuid4()))
        other = NodeAuthorityBinding(launch.node, str(uuid4()), str(uuid4()))
        world = NodeWorldRuntime.__new__(NodeWorldRuntime)
        world.login_config = {'socket': '/run/node.sock', 'binding': asdict(launch), 'server_uid': 0}
        owner = {'tenant': other.tenant, 'subject': str(uuid4()), 'workspace': str(uuid4())}
        policy = world.model_policy({'owner': owner, 'node_binding': asdict(other)})
        self.assertEqual((policy['binding'], policy['named']), (asdict(other), True))
        policy = world.model_policy({'owner': {**owner, 'tenant': launch.tenant}, 'node_binding': asdict(launch)})
        self.assertNotIn('named', policy)
        for grant in ({'owner': owner, 'node_binding': asdict(launch)},
                      {'owner': owner, 'node_binding': asdict(replace(other, node=str(uuid4())))}, {}):
            with self.subTest(grant=grant), self.assertRaises(ProviderDenied):
                world.model_policy(grant)


class LazyStoreTests(TestCase):
    def service(self, root, keys):
        import threading as _threading
        from .conversation_service import ConversationService
        tenant = str(uuid4())
        owner = {'tenant': tenant, 'subject': str(uuid4()), 'workspace': str(uuid4())}

        class Consumer:
            def session(self, digest):
                return {'payload': {'owner': owner}}

            def custody_access(self, content):
                return {'payload': content['payload']}

            def validate_custody_session(self, content, custody):
                pass
        service = ConversationService.__new__(ConversationService)
        service.consumer, service.role, service.root = Consumer(), 'content', str(root)
        service.keys = {(tenant, owner['subject']): object()} if keys else {}
        service.admit_key, service.store_lock = None, _threading.Lock()
        return service, tenant


    def test_no_store_without_a_resolved_login_and_key(self):
        with TemporaryDirectory() as temp:
            root = Path(temp) / 'content'
            root.mkdir(mode=0o700)
            service, tenant = self.service(root, keys=False)
            self.assertIsNone(service.access('d' * 64))
            self.assertFalse((root / f'{tenant}.sqlite3').exists())
