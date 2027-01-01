"""Real node socket and broker checks; OS enforcer and provider are test doubles."""
from copy import deepcopy
from dataclasses import replace
import os
import threading
from unittest.mock import patch
from uuid import uuid4

from .service_rpc import serve
from .firecracker import ProviderDenied
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture, BatchTransport, completed, text_event
from .model_node_policy import NodeModelPolicyAdapter
from .node_authority import NodeAuthorityBinding, NodeAuthorityDocument, SessionEligibility, SubjectAuthority
from .node_authority_runtime import DurableNodeAuthority, NodeAuthorityReadService
from .test_node_authority import Enforcer


class NodeModelPolicyFixture(ModelBrokerV2Fixture):
    def setUp(self):
        super().setUp()
        # A node document that is not current is a lapse the policy read holds
        # on (60 s live); these tests judge the denial that stands past it.
        from . import node_authority_runtime
        patcher = patch.object(node_authority_runtime, 'FRESHNESS_WAIT_SECONDS', 0)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = 1_000_000
        self.binding = NodeAuthorityBinding(str(uuid4()), self.owner['tenant'], str(uuid4()))
        self.policy = SubjectAuthority(self.owner['subject'], ('model:respond',), (), (), ())
        self.session = SessionEligibility(self.grant['session_digest'], self.owner['subject'],
            self.owner['workspace'], 1, 0, self.now + 30_000)
        directory = self.root / 'node'
        directory.mkdir(mode=0o700)
        from testing.node_fixture_records import FixtureNodeRecords
        self.node_records = FixtureNodeRecords(self.binding)
        self.node = DurableNodeAuthority(directory, self.binding, records=self.node_records.open_backend(),
                                         wall_ms=lambda: self.now)
        self.addCleanup(self.node.close)
        self.path = self.root / 'node.sock'
        self.server = serve(self.path, NodeAuthorityReadService(self.node,
            reader_uids=frozenset({os.getuid()})), os.getgid())
        self.server.__enter__()
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.clock_patch = patch('workspaces.node_authority_runtime.time.time_ns', side_effect=lambda: self.now * 1_000_000)
        self.clock_patch.start()
        self.addCleanup(self.clock_patch.stop)

    def stop_server(self):
        self.server.shutdown()
        self.thread.join(timeout=2)
        self.server.__exit__(None, None, None)

    def install(self, revision=1, restriction=0, sessions=None):
        document = NodeAuthorityDocument(self.binding, revision, restriction,
            self.now, self.now + 30_000, (self.policy,),
            (self.session,) if sessions is None else sessions)
        self.node.install(document.encode(), Enforcer())

    def adapter(self, **kwargs):
        return NodeModelPolicyAdapter(self.path, binding=self.binding, server_uid=os.getuid(),
            admission=self.grant, ceiling=kwargs.pop('ceiling', ('model:respond',)),
            wall=lambda: self.now / 1000, **kwargs)


class NodeModelPolicyTests(NodeModelPolicyFixture):


    async def test_revoked_session_during_credentials_denies_before_provider(self):
        self.install()
        def credential(grant, request):
            self.install(revision=2, sessions=())
            return 'host-secret'
        transport = BatchTransport([])
        result = await self.broker(transport, policy_adapter=self.adapter(), credential=credential).respond_v2(
            'trusted', self.request())
        self.assertEqual(result['outcome'], 'denied')
        self.assertEqual(transport.calls, [])

    async def test_an_unrelated_restriction_during_credentials_is_the_same_policy(self):
        """ADR 0067: an active run keeps its admitted ceiling intersected with
        current restrictions; a restriction mark that leaves this run allowed
        (another login's revocation) does not end the round."""
        self.install()
        def credential(grant, request):
            self.install(revision=2, restriction=1)
            return 'host-secret'
        transport = BatchTransport([completed(text_event('answer'))])
        result = await self.broker(transport, policy_adapter=self.adapter(), credential=credential).respond_v2(
            'trusted', self.request())
        self.assertEqual(result['outcome'], 'completed')
        self.assertEqual(len(transport.calls), 1)

    async def test_a_restriction_removing_the_model_during_credentials_denies(self):
        self.install()
        def credential(grant, request):
            self.policy = replace(self.policy, operations=('tool:file',))
            self.install(revision=2, restriction=1)
            return 'host-secret'
        transport = BatchTransport([])
        result = await self.broker(transport, policy_adapter=self.adapter(), credential=credential).respond_v2(
            'trusted', self.request())
        self.assertEqual(result['outcome'], 'denied')
        self.assertEqual(transport.calls, [])


    async def test_a_republished_document_during_credentials_is_the_same_policy(self):
        """The document's revision moves with every publisher cycle (a refreshed
        login copy, a renewed expiry); a round whose admission straddles one is
        under the same policy while the restriction mark stands."""
        self.grant['expires_at'] = self.now / 1000 + 1
        self.install()
        revisions = iter((3, 4))  # The retry reads the key again.
        def review(grant, context):
            # Context preparation outlives the first snapshot. Only the trusted
            # channel supplies the renewed lease for this same admitted run.
            self.now += 2000
            self.grant['expires_at'] = self.now / 1000 + 10
            self.install(revision=2)
            return self.review(grant, context)
        def credential(grant, request):
            self.now += 2000
            self.install(revision=next(revisions))
            return 'host-secret'
        case = self

        class SilentFirst(BatchTransport):
            retry_pre_send_connect_timeout = True

            async def events(self, payload, secret):
                if not self.calls:
                    # The model says nothing until the read times out. The lease of the run was renewed
                    # meanwhile, and the first snapshot has ended: the same call is sent once more.
                    self.calls.append((payload, secret))
                    case.now += 12_000
                    case.grant['expires_at'] = case.now / 1000 + 10
                    raise TimeoutError
                async for event in super().events(payload, secret):
                    yield event
        transport = SilentFirst([[], completed(text_event('answer'))])
        result = await self.broker(transport, policy_adapter=self.adapter(), credential=credential,
            agent_review=review, wall=lambda:self.now / 1000).respond_v2('trusted', self.request())
        self.assertEqual(result['outcome'], 'completed')
        self.assertEqual(len(transport.calls), 2)


    def test_original_owner_run_and_session_binding_cannot_change(self):
        self.install()
        adapter = self.adapter()
        for key, value in [('run', str(uuid4())), ('session_digest', 'b' * 64),
                           ('session_epoch', 2), ('permission_revision', 1)]:
            with self.subTest(key=key), self.assertRaises(ProviderDenied):
                adapter({**self.grant, key: value}, {'model': 'synthetic'})
        for key in ('tenant', 'subject', 'workspace'):
            grant = deepcopy(self.grant)
            grant['owner'][key] = str(uuid4())
            with self.subTest(key=key), self.assertRaises(ProviderDenied):
                adapter(grant, {'model': 'synthetic'})

        with self.assertRaisesRegex(ProviderDenied, 'expired'):
            adapter({**self.grant,'expires_at':self.now / 1000-1}, {'model':'synthetic'})

    def test_node_session_must_match_original_workspace_and_revisions(self):
        adapter = self.adapter()
        for revision, changes in enumerate(({'workspace': str(uuid4())}, {'session_epoch': 2},
                                             {'permission_revision': 1}), 1):
            self.session = replace(self.session, **changes)
            self.install(revision=revision)
            with self.assertRaises(ProviderDenied):
                adapter(self.grant, {'model': 'synthetic'})

    def test_unsupported_obligations_and_limits_are_not_dropped(self):
        adapter = self.adapter()
        for revision, changes in enumerate(({'obligations': ('review:required',)},
                                            {'obligations': (), 'resource_ceilings': (('tokens', 10),)}), 1):
            self.policy = replace(self.policy, **changes)
            self.install(revision=revision)
            with self.assertRaisesRegex(ProviderDenied, 'requirements unsupported'):
                adapter(self.grant, {'model': 'synthetic'})


    def test_restart_needs_reenforcement_even_with_saved_policy(self):
        self.install()
        adapter = self.adapter()
        adapter(self.grant, {'model': 'synthetic'})
        self.node.close()
        replacement = DurableNodeAuthority(self.root / 'node', self.binding, records=self.node_records.open_backend(),
                                           wall_ms=lambda: self.now)
        self.addCleanup(replacement.close)
        self.server.core.store = replacement
        with self.assertRaises(ProviderDenied):
            adapter(self.grant, {'model': 'synthetic'})
