"""The run context of route writes from a real node socket (ADR 0230); no provider."""
from copy import deepcopy
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from .service_rpc import serve
from .firecracker import ProviderDenied
from .provider_write_context import NodeProviderWriteContext
from .node_authority import NodeAuthorityBinding, NodeAuthorityDocument, SessionEligibility, SubjectAuthority
from .node_authority_runtime import DurableNodeAuthority, NodeAuthorityReadService
from testing.node_fixture_records import FixtureNodeRecords
from .test_node_authority import Enforcer


class NodeExampleWriteContextTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        root.chmod(0o700)
        self.f = f = SimpleNamespace(now=1000.)
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.run = str(uuid4())
        self.admission = {name: str(uuid4()) for name in ('bot_version', 'conversation', 'message')}
        self.admission.update(owner=self.owner, run=self.run, generation=4,
            session_digest='a' * 64, session_epoch=1, permission_revision=0, statement_version=1,
            expires_at=1030., run_deadline=1100., consumers={})
        self.current_run = Mock(side_effect=lambda owner, run: deepcopy(self.admission))
        self.binding = NodeAuthorityBinding(str(uuid4()), self.owner['tenant'], str(uuid4()))
        (root / 'node').mkdir(mode=0o700)
        self.node = DurableNodeAuthority(root / 'node', self.binding, records=FixtureNodeRecords(self.binding),
                                         wall_ms=lambda: int(f.now * 1000))
        self.addCleanup(self.node.close)
        # docs/editions.md: the context reads only the names it is given.
        operations = ('connector:google:calendar.create', 'connector:google:drive.create', 'connector:google:gmail.send')
        self.admission.update(schema=2, node_binding={'node': self.binding.node, 'tenant': self.binding.tenant,
            'tenant_epoch': self.binding.tenant_epoch}, ceiling=list(operations))
        self.policy = SubjectAuthority(self.owner['subject'], operations, ('connector:google',), (), ())
        self.session = SessionEligibility('a' * 64, self.owner['subject'], self.owner['workspace'], 1, 0, 1030000)
        self.revision = 0
        self.install()
        self.path = root / 'node.sock'
        self.server = serve(self.path, NodeAuthorityReadService(self.node,
            reader_uids=frozenset({os.getuid()})), os.getgid())
        self.server.__enter__()
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        self.thread.start()
        self.addCleanup(self.close_server)
        clock = patch('workspaces.node_authority_runtime.time.time_ns', side_effect=lambda: int(f.now * 1e9))
        clock.start()
        self.addCleanup(clock.stop)
        self.context = NodeProviderWriteContext(self.path, binding=self.binding, server_uid=os.getuid(),
                                              current_run=self.current_run, wall=lambda: f.now)

    def close_server(self):
        self.server.shutdown()
        self.thread.join(timeout=2)
        self.server.__exit__(None, None, None)

    def install(self, *, restriction=1, sessions=None):
        self.revision += 1
        self.node.install(NodeAuthorityDocument(self.binding, self.revision, restriction, 1000000, 1030000,
            (self.policy,), (self.session,) if sessions is None else sessions).encode(), Enforcer())

    def read(self):
        return self.context.route_context(self.owner, self.run)

    def test_route_context_binds_the_run_invocation_and_the_effective_policy(self):
        """ADR 0230: a remembered approval binds the bot run, the company epoch and the member's
        effective policy; an ordinary republication keeps it and a policy change does not."""
        before = self.read()
        self.assertEqual(before['invocation'], {**{key: self.admission[key] for key in
                                                   ('bot_version', 'conversation', 'message')},
                                                'tenant_epoch': self.binding.tenant_epoch})
        self.assertEqual((before['run_deadline'], set(before)),
                         (1100., {'invocation', 'policy_digest', 'run_deadline'}))
        self.install()
        self.assertEqual(self.read(), before)
        self.policy = replace(self.policy, operations=self.policy.operations[:1])
        self.install(restriction=2)
        self.assertNotEqual(self.read()['policy_digest'], before['policy_digest'])
        # ADR 0157 item 6: a regulated profile turns remembered approvals off.
        self.policy = replace(self.policy, remembered_approvals=False)
        self.install(restriction=3)
        self.assertIs(self.read()['remembered_approvals'], False)
        self.policy = replace(self.policy, obligations=('synthetic-obligation',))
        self.install(restriction=4)
        with self.assertRaises(ProviderDenied): self.read()

    def test_wrong_owner_run_session_and_expiry_deny(self):
        original = deepcopy(self.admission)
        for change in ({'schema': 1}, {'run': str(uuid4())}, {'owner': {**self.owner, 'tenant': str(uuid4())}},
                       {'session_epoch': 2}, {'permission_revision': 1}, {'run_deadline': 999.},
                       {'node_binding': {**original['node_binding'], 'node': str(uuid4())}}):
            self.admission = {**original, **change}
            with self.subTest(change=change), self.assertRaises(ProviderDenied): self.read()
        self.admission = original
        self.install(sessions=())
        with self.assertRaises(ProviderDenied): self.read()

    def test_a_freshness_lapse_is_held_and_a_lasting_one_denies(self):
        # The node reader refuses while the next document is installed; an
        # approved Drive write was recorded failed on one such lapse
        # (iteration 82, 2026-09-21). The context holds through a brief lapse.
        from .firecracker import FreshnessUnavailable
        from . import provider_write_context as module
        real = module.read_node_authority
        lapses = [2]
        def flaky(*args, **kwargs):
            if lapses[0]:
                lapses[0] -= 1
                raise FreshnessUnavailable('Current node authority is unavailable during installation.')
            return real(*args, **kwargs)
        before = self.read()
        with patch.object(module, 'read_node_authority', side_effect=flaky), \
                patch.object(module, 'AUTHORITY_HOLD_INTERVAL', 0):
            self.assertEqual(self.read(), before)
        self.assertEqual(lapses[0], 0)
        with patch.object(module, 'read_node_authority',
                          side_effect=FreshnessUnavailable('Current node authority is unavailable.')), \
                patch.object(module, 'AUTHORITY_HOLD_SECONDS', 0), patch.object(module, 'AUTHORITY_HOLD_INTERVAL', 0):
            with self.assertRaises(ProviderDenied): self.read()
