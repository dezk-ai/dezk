"""World composition through real private endpoints; no microVM claim."""
from pathlib import Path
import hashlib
import os
import tempfile
import time
from unittest import TestCase
from uuid import uuid4

from .bot_dispatch import ROLES
from .firecracker import ProviderDenied
from .node_authority import NodeAuthorityBinding, NodeAuthorityDocument, SessionEligibility, SubjectAuthority
from .node_bot_runtime import NodeBotRun
from testing.node_fixture_records import FixtureNodeFactory, FixtureNodeRecords
from .node_world_runtime import NodeWorldRuntime, WORLD_OPERATIONS
from .test_node_authority import Enforcer
from testing.edition_test_support import as_open_edition


class NodeWorldRuntimeTests(TestCase):
    def setUp(self):
        # A node document that is not current is a lapse the dispatcher's
        # login read holds on (60 s live); these tests judge the denial past it.
        from unittest.mock import patch
        from . import node_authority_runtime
        from . import content_node_policy, conversation_node_authority
        # A request read holds on a lapse for 5 s, in one-second steps; these tests judge the denial past it.
        for module, name in ((node_authority_runtime, 'FRESHNESS_WAIT_SECONDS'),
                             (content_node_policy, 'REQUEST_FRESHNESS_WAIT_SECONDS'),
                             (conversation_node_authority, 'REQUEST_FRESHNESS_WAIT_SECONDS')):
            patcher = patch.object(module, name, 0)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.binding = NodeAuthorityBinding(str(uuid4()), str(uuid4()), str(uuid4()))
        self.subject, self.workspace = str(uuid4()), str(uuid4())
        self.digest = hashlib.sha256(b'node world login').hexdigest()
        self.placements = {role: {'id': str(uuid4()), 'incarnation': str(uuid4())} for role in ROLES}
        self.node_records = FixtureNodeRecords(self.binding)
        self.runtime = self.open()
        self.addCleanup(lambda: self.runtime.close())
        self.claim = {'owner': {'tenant': self.binding.tenant, 'subject': self.subject, 'workspace': self.workspace},
            'generation': 1, 'slot': str(uuid4()), 'kind': 'bot', 'context': {
                'conversation': str(uuid4()), 'message': str(uuid4()), 'bot_version': str(uuid4()),
                'statement_version': 1, 'session_digest': self.digest, 'permission_revision': 0}}

    def open(self, **options):
        return NodeWorldRuntime(self.root / 'state', self.root / ('sockets-' + uuid4().hex[:6]), self.binding,
            group=os.getgid(), readers=frozenset({os.getuid() + 1}), placements=self.placements,
            publisher_uid=os.getuid(), node_factory=FixtureNodeFactory(self.node_records, self.root / 'state'),
            **options)

    def install(self, revision=1, operations=WORLD_OPERATIONS, sessions=True):
        now = int(time.time() * 1000)
        policy = SubjectAuthority(self.subject, operations, (), (), ())
        session = SessionEligibility(self.digest, self.subject, self.workspace, 1, 0, now + 30000)
        document = NodeAuthorityDocument(self.binding, revision, revision - 1, now, now + 30000,
            (policy,), (session,) if sessions else ())
        self.runtime.node.install(document.encode(), Enforcer())

    def test_runtime_wake_socket_only_schedules_work(self):
        from .service_rpc import rpc
        self.assertFalse(self.runtime.wake.wait(0))
        self.assertIs(rpc(self.runtime.wake_config['socket'], {'action': 'node.wake'},
                          expected_uid=self.runtime.wake_config['server_uid']), True)
        self.assertTrue(self.runtime.wake.wait(0))
        with self.assertRaises(ProviderDenied):
            self.runtime.node.applied()
        # docs/editions.md: only a part takes a profile of further node services, so the open edition refuses one.
        # The part checks the profile, and its suite checks the refusal text.
        with as_open_edition():
            with self.assertRaisesRegex(ProviderDenied, r'^This is not offered in this edition\.$'):
                self.open(activity_profile={'incarnation': str(uuid4())})
        with self.assertRaises(ProviderDenied):
            self.open(activity_profile={'incarnation': str(uuid4())})

        with tempfile.TemporaryDirectory() as mux_dir:
            mux_root = Path(mux_dir)
            (mux_root / 'state').mkdir(mode=0o700)
            mux_runtime = NodeWorldRuntime(
                mux_root / 'state', mux_root / 'sockets', self.binding,
                group=os.getgid(), readers=frozenset({os.getuid() + 1}), placements=self.placements,
                publisher_uid=os.getuid(), node_factory=FixtureNodeFactory(self.node_records, mux_root / 'state'),
                mux_socket=mux_root / 'launcher' / 'domain.sock')
            try:
                self.assertEqual(mux_runtime.login_config['socket'], str(mux_root / 'launcher' / 'domain.sock#node'))
                self.assertEqual([p.name for p in (mux_root / 'launcher').iterdir()], ['domain.sock'])
                self.assertIs(rpc(mux_runtime.wake_config['socket'], {'action': 'node.wake'},
                                  expected_uid=mux_runtime.wake_config['server_uid']), True)
                self.assertTrue(mux_runtime.wake.wait(0))
            finally:
                mux_runtime.close()
            self.assertFalse((mux_root / 'launcher' / 'domain.sock').exists())

    def test_one_source_admits_renews_and_retires_without_consumer_publications(self):
        import socket
        import threading
        self.install()
        # A login read that has not sent its request does not hold the next one back.
        held = socket.socket(socket.AF_UNIX)
        self.addCleanup(held.close)
        held.connect(self.runtime.login_config['socket'])
        read = []
        reader = threading.Thread(target=lambda: read.append(self.runtime.source.session(self.digest)), daemon=True)
        reader.start()
        reader.join(1)  # Less than the 3-second request timeout of the server.
        self.assertEqual(len(read), 1)
        source = read[0]['payload']
        self.assertEqual(source['owner'], self.claim['owner'])
        context = self.runtime.source.policy_context(self.claim, source)
        self.assertEqual(context['policy_effect'], 'allow')
        run = NodeBotRun(self.claim, client=self.runtime.client, current=lambda _: True)
        first = run.publish(run_deadline=time.time() + 120)
        self.install(2)
        self.assertEqual(run.publish()['sequence'], first['sequence'] + 1)
        self.assertEqual(len(self.node_records.rows.runs), 1)
        self.assertTrue(run.retire())
        with self.assertRaises(ProviderDenied):
            self.runtime.client.check(self.claim['slot'])

    def test_restriction_revocation_and_restart_cannot_restore_admission(self):
        self.install()
        run = NodeBotRun(self.claim, client=self.runtime.client, current=lambda _: True)
        run.publish(run_deadline=time.time() + 120)
        self.install(2, operations=('conversation:access',))
        with self.assertRaises(ProviderDenied):
            run.authorize()
        self.install(3, sessions=False)
        with self.assertRaises(ProviderDenied):
            self.runtime.source.session(self.digest)
        self.runtime.close()
        self.runtime = self.open()
        with self.assertRaises(ProviderDenied):
            self.runtime.source.session(self.digest)
        self.install(4)
        with self.assertRaises(ProviderDenied):
            self.runtime.client.check(self.claim['slot'])

    def test_effect_configuration_removes_legacy_authority_and_keeps_audit(self):
        legacy = {'role': 'content', 'database': '/legacy.db', 'public_key': 'key',
            'effects': {'delivery': {'policy_database': '/delivery.db', 'audit_socket': '/audit.sock',
                                    'restriction_revision': 1, 'policy_revisions': {'company': 1}}}}
        value = self.runtime.effect_config(legacy)
        self.assertNotIn('database', value)
        self.assertNotIn('public_key', value)
        self.assertEqual(value['node_sessions'], self.runtime.login_config)
        self.assertEqual(value['effects']['delivery']['audit_socket'], '/audit.sock')
        self.assertEqual(value['effects']['delivery']['node_policy']['socket'], self.runtime.login_config['socket'])
        # ADR 0282 decision 4: a caller gets the change feed, and keeps check results, only with the switch on.
        from .node_bot_runtime import configured_dispatch_client
        self.assertNotIn('changes', value['node_dispatch'])
        self.assertIsNone(configured_dispatch_client(value['node_dispatch']).copy)
        self.runtime.close()
        self.runtime = self.open(dispatch_copies=True)
        dispatch = self.runtime.effect_config(legacy)['node_dispatch']
        self.assertEqual(dispatch['changes'], {'socket': self.runtime.changes_config['socket']})
        self.assertIsNotNone(configured_dispatch_client(dispatch).copy)
        with self.assertRaises(ProviderDenied):
            configured_dispatch_client(dict(dispatch, changes={'socket': dispatch['changes']['socket'], 'extra': 1}))

    def test_world_source_carries_only_current_trusted_csrf(self):
        from dataclasses import replace
        self.install()
        current = self.runtime.node._candidate
        session = replace(current.sessions[0], csrf='x' * 32)
        self.runtime.node.install(replace(current, revision=2, sessions=(session,)).encode(), Enforcer())
        self.assertEqual(self.runtime.source.session(self.digest)['payload']['csrf'], 'x' * 32)
        for value in ('short', 'é' * 32, 123):
            with self.assertRaises(ProviderDenied):
                replace(session, csrf=value)

    def test_dispatch_restriction_preserves_authorized_history_identity(self):
        self.install(operations=('conversation:access',))
        source = self.runtime.source.session(self.digest)['payload']
        self.assertEqual(source['owner'], self.claim['owner'])
        self.assertEqual(self.runtime.source.policy_context(self.claim, source)['policy_effect'], 'deny')
        run = NodeBotRun(self.claim, client=self.runtime.client, current=lambda _: True)
        with self.assertRaises(ProviderDenied):
            run.publish(run_deadline=time.time() + 120)
