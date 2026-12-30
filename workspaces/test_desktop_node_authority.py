"""Real shared-node socket; guardian kernel and audit effects are test doubles."""
import asyncio
from copy import deepcopy
from dataclasses import asdict, replace
import hashlib
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from .browser_network import Guardian, FIXTURE_ROUTE
from .service_rpc import rpc, serve
from .desktop_gateway import AuthorityRegistry, publication_server
from .desktop_node_authority import NodeDesktopAuthority, NodeGenerationAuthority
from .firecracker import ProviderDenied
from .node_authority import AtomicNodeAuthority, NodeAuthorityBinding, NodeAuthorityDocument, SessionEligibility, SubjectAuthority
from .node_authority_runtime import NodeAuthorityReadService, read_node_owner
from .test_node_authority import Enforcer


class DesktopNodeTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.binding = NodeAuthorityBinding(str(uuid4()), str(uuid4()), str(uuid4()))
        self.owner = {'tenant': self.binding.tenant, 'subject': str(uuid4()), 'workspace': str(uuid4())}
        self.cookie = 'desktop-node-cookie'
        self.session = SessionEligibility(hashlib.sha256(self.cookie.encode()).hexdigest(),
            self.owner['subject'], self.owner['workspace'], 1, 0,
            int(time.time() * 1000) + 30000, csrf='x' * 32)
        self.policy = SubjectAuthority(self.owner['subject'], ('bot:dispatch', 'desktop:window'), (), (), ())
        self.node = AtomicNodeAuthority(self.binding)
        self.path = str(Path(self.tmp.name) / 'node.sock')
        self.server = serve(self.path, NodeAuthorityReadService(self.node,
            reader_uids=frozenset({os.getuid()})), os.getgid())
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        self.thread.start()
        self.addCleanup(self.stop)
        self.config = {'socket': self.path, 'binding': asdict(self.binding), 'server_uid': os.getuid()}
        self.reader = NodeDesktopAuthority(self.config)
        self.install()

    def stop(self):
        self.server.shutdown()
        self.thread.join(timeout=2)
        self.server.server_close()

    def install(self, revision=1, sessions=None):
        now = int(time.time() * 1000)
        self.node.install(NodeAuthorityDocument(self.binding, revision, revision, now, now + 60000,
            (self.policy,), (self.session,) if sessions is None else sessions).encode(), Enforcer())

    def guardian(self):
        state = {'owner': self.owner, 'generation': 1}
        guardian = Guardian(state, self.tmp.name, '/fake-audit.sock',
            authority_config={'node_sessions': self.config, 'consumer_id': str(uuid4()), 'incarnation': str(uuid4())},
            hostname_egress_config={'network_owner': 'node'})
        guardian.current = Mock()
        guardian.window, guardian.mode, guardian.route = str(uuid4()), 'user-interactive', FIXTURE_ROUTE
        guardian.deadline = time.monotonic() + 20
        self.addCleanup(guardian.close)
        return guardian

    def renewal(self, guardian):
        return {'action': 'node_desktop_renew', 'owner': self.owner, 'generation': 1,
            'window': guardian.window, 'attachment': str(uuid4()), 'slot': str(uuid4()),
            'binding': self.reader.lookup(self.cookie), 'sequence': 1,
            'session_limit': time.time() + 1790, 'idle_deadline': time.time() + 290}

    def test_current_login_needs_no_consumer_publication(self):
        first = self.reader.lookup(self.cookie)
        self.install(2)
        self.assertTrue(self.reader.current(first))
        refreshed = self.reader.lookup(self.cookie)
        self.assertEqual(refreshed['_revision'], first['_revision'])
        self.assertEqual(refreshed['node_revision'], 2)
        self.assertFalse(hasattr(self.reader, 'sessions'))

    def test_example_destination_does_not_remove_desktop_access(self):
        # docs/editions.md: the check supports only the destinations of its providers part; an open tree none.
        from .test_node_authority import supported_destinations
        self.policy = replace(self.policy, destinations=('connector:example',))
        self.install(2)
        with supported_destinations('connector:example'):
            self.assertEqual(self.reader.lookup(self.cookie)['owner'], self.owner)
        with supported_destinations('connector:example', open_tree=True), self.assertRaises(ProviderDenied):
            self.reader.lookup(self.cookie)
        self.policy = replace(self.policy, operations=())
        self.install(3)
        with supported_destinations('connector:example'), self.assertRaises(ProviderDenied):
            self.reader.lookup(self.cookie)

    def test_revocation_and_restriction_block_retained_binding(self):
        first = self.reader.lookup(self.cookie)
        self.node.require_revision(2)
        self.assertFalse(self.reader.current(first))
        self.install(2, sessions=())
        self.assertFalse(self.reader.current(first))
        self.install(3)
        self.policy = replace(self.policy, operations=('bot:dispatch',))
        self.install(4)
        self.assertFalse(self.reader.current(first))

    def test_node_logout_publication_requires_revision_and_confirms_node_receipt(self):
        digest = self.session.session_digest
        gateway = SimpleNamespace(registry=self.reader, retire_stale=AsyncMock(return_value=True))

        async def check():
            server = await publication_server(Path(self.tmp.name) / 'publication.sock', gateway, os.getuid())
            try:
                with self.assertRaises(ProviderDenied):
                    await asyncio.to_thread(rpc, Path(self.tmp.name) / 'publication.sock',
                                            {'action': 'revoke', 'session_digest': digest})
                with self.assertRaises(ProviderDenied):
                    await asyncio.to_thread(rpc, Path(self.tmp.name) / 'publication.sock',
                                            {'action': 'revoke', 'session_digest': digest,
                                             'restriction_revision': 1})
                gateway.retire_stale.assert_not_called()
                self.node.require_revision(2)
                self.install(2, sessions=())
                result = await asyncio.to_thread(rpc, Path(self.tmp.name) / 'publication.sock',
                                                 {'action': 'revoke', 'session_digest': digest,
                                                  'restriction_revision': 2})
                self.assertEqual(result, {'confirmed': True})
                gateway.retire_stale.assert_awaited_once_with(digest)
            finally:
                server.close()
                await server.wait_closed()

        asyncio.run(check())

    def test_host_logout_routes_foreign_company_and_rejects_conflicting_scope(self):
        from .node_authority_runtime import NodeAuthorityRegistry
        self.install(9)
        root = Path(self.tmp.name) / 'companies'
        root.mkdir(mode=0o700)
        from testing.node_fixture_records import FixtureNodeRecords
        registry = NodeAuthorityRegistry(root, self.node, records_factory=FixtureNodeRecords(self.binding))
        other_binding = NodeAuthorityBinding(self.binding.node, str(uuid4()), str(uuid4()))
        other = registry.add(other_binding)
        self.addCleanup(other.close)
        cookie = 'another-company-cookie'
        digest = hashlib.sha256(cookie.encode()).hexdigest()
        owner = {'tenant': other_binding.tenant, 'subject': str(uuid4()), 'workspace': str(uuid4())}
        session = SessionEligibility(digest, owner['subject'], owner['workspace'], 1, 0,
            int(time.time() * 1000) + 30000, csrf='y' * 32)
        policy = SubjectAuthority(owner['subject'], ('bot:dispatch', 'desktop:window'), (), (), ())

        def install_other(revision, sessions):
            now = int(time.time() * 1000)
            other.install(NodeAuthorityDocument(other_binding, revision, revision, now, now + 30000,
                (policy,), sessions).encode(), Enforcer())

        install_other(1, (session,))
        path = Path(self.tmp.name) / 'companies.sock'
        service = NodeAuthorityReadService(registry, reader_uids=frozenset({os.getuid()}))
        with serve(path, service, os.getgid()) as node_server:
            node_thread = threading.Thread(target=node_server.serve_forever, kwargs={'poll_interval': .01})
            node_thread.start()
            try:
                reader = NodeDesktopAuthority({**self.config, 'socket': str(path)})
                self.assertEqual(reader.lookup(cookie)['owner'], owner)
                gateway = SimpleNamespace(registry=reader, retire_stale=AsyncMock(return_value=True),
                    attachments={digest: SimpleNamespace(binding={'owner': owner})}, release_receipts={})

                async def check():
                    publication = Path(self.tmp.name) / 'company-publication.sock'
                    server = await publication_server(publication, gateway, os.getuid())
                    try:
                        # Launch company 9 already exceeds foreign restriction 2.
                        # It cannot confirm or close the foreign company's login.
                        for storage in ('attachments', 'release_receipts'):
                            gateway.attachments = ({digest: SimpleNamespace(binding={'owner': owner})}
                                if storage == 'attachments' else {})
                            gateway.release_receipts = ({digest: {'binding': {'owner': owner}}}
                                if storage == 'release_receipts' else {})
                            for extra in ({}, {'tenant': self.binding.tenant}, {'tenant': None}):
                                with self.assertRaises(ProviderDenied):
                                    await asyncio.to_thread(rpc, publication, dict(action='revoke',
                                        session_digest=digest, restriction_revision=2, **extra))
                        gateway.retire_stale.assert_not_called()
                        install_other(2, ())
                        confirm = reader.confirm_revoke

                        def change_channel(*args, **kwargs):
                            confirm(*args, **kwargs)
                            gateway.attachments[digest] = SimpleNamespace(binding={'owner': self.owner})

                        with patch.object(reader, 'confirm_revoke', side_effect=change_channel):
                            with self.assertRaises(ProviderDenied):
                                await asyncio.to_thread(rpc, publication, dict(action='revoke',
                                    session_digest=digest, restriction_revision=2, tenant=other_binding.tenant))
                        gateway.retire_stale.assert_not_called()
                        gateway.attachments[digest] = SimpleNamespace(binding={'owner': owner})
                        gateway.release_receipts = {}
                        result = await asyncio.to_thread(rpc, publication, dict(action='revoke',
                            session_digest=digest, restriction_revision=2, tenant=other_binding.tenant))
                        self.assertEqual(result, {'confirmed': True})
                        gateway.retire_stale.assert_awaited_once_with(digest)
                        self.assertEqual(reader.lookup(self.cookie)['owner'], self.owner)
                        with self.assertRaises(ProviderDenied):
                            reader.lookup(cookie)
                    finally:
                        server.close()
                        await server.wait_closed()

                asyncio.run(check())
            finally:
                node_server.shutdown()
                node_thread.join(timeout=2)

    def test_node_logout_waits_for_the_applied_restriction(self):
        self.node.require_revision(2)
        result = []
        worker = threading.Thread(target=lambda: result.append(
            self.reader.confirm_revoke(self.session.session_digest, 2)))
        worker.start()
        time.sleep(.15)
        self.assertTrue(worker.is_alive())
        self.install(2, sessions=())
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result, [None])

    def test_logout_accepts_current_restriction_within_approved_target(self):
        # Exercise the real node socket; advance only the caller's wait clock.
        # The node's source, expiry and restriction checks keep their real clock.
        from .desktop_node_authority import read_node_revocation
        clock = [0.0]
        self.node.require_revision(2)

        def read(*args, **kwargs):
            if clock[0] >= 6.5:
                self.install(2, sessions=())
            return read_node_revocation(*args, **kwargs)

        def sleep(seconds):
            clock[0] += seconds

        wait_clock = SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)
        with patch('workspaces.desktop_node_authority.time', wait_clock), patch(
                'workspaces.desktop_node_authority.read_node_revocation', side_effect=read):
            self.assertIsNone(self.reader.confirm_revoke(self.session.session_digest, 2))
        self.assertGreaterEqual(clock[0], 6.5)
        self.assertLess(clock[0], 10)
        with self.assertRaises(ProviderDenied):
            self.reader.lookup(self.cookie)

    def test_unconfirmed_logout_stays_bounded_and_does_not_install_authority(self):
        clock = [0.0]
        original = self.node._candidate
        self.node.require_revision(2)

        def sleep(seconds):
            clock[0] += seconds

        wait_clock = SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)
        with patch('workspaces.desktop_node_authority.time', wait_clock):
            with self.assertRaises(ProviderDenied):
                self.reader.confirm_revoke(self.session.session_digest, 2)
        self.assertLessEqual(clock[0], 10)
        self.assertIs(self.node._candidate, original)
        with self.assertRaises(ProviderDenied):
            self.node.applied()

    def test_legacy_logout_publication_keeps_its_existing_shape(self):
        registry = AuthorityRegistry()
        gateway = SimpleNamespace(registry=registry, retire_stale=AsyncMock(return_value=True))

        async def check():
            path = Path(self.tmp.name) / 'legacy-publication.sock'
            server = await publication_server(path, gateway, os.getuid())
            try:
                result = await asyncio.to_thread(rpc, path,
                                                 {'action': 'revoke', 'session_digest': self.session.session_digest})
                self.assertEqual(result, {'confirmed': True})
                self.assertIn(self.session.session_digest, registry.revoked)
                gateway.retire_stale.assert_awaited_once_with(self.session.session_digest)
                with self.assertRaises(ProviderDenied):
                    await asyncio.to_thread(rpc, path,
                                            {'action': 'revoke', 'session_digest': self.session.session_digest,
                                             'restriction_revision': 2})
            finally:
                server.close()
                await server.wait_closed()

        asyncio.run(check())

    def test_identity_changes_invalidate_attachment(self):
        first = self.reader.lookup(self.cookie)
        for revision, changes in enumerate(({'session_epoch': 2}, {'permission_revision': 1},
                {'csrf': 'y' * 32}, {'workspace': str(uuid4())}), 2):
            self.session = replace(self.session, **changes)
            self.install(revision)
            self.assertFalse(self.reader.current(first))

    def test_missing_csrf_and_unsupported_obligations_deny(self):
        self.session = replace(self.session, csrf=None)
        self.install(2)
        with self.assertRaises(ProviderDenied):
            self.reader.lookup(self.cookie)
        self.session = replace(self.session, csrf='x' * 32)
        self.policy = replace(self.policy, obligations=('approval:required',))
        self.install(3)
        with self.assertRaises(ProviderDenied):
            self.reader.lookup(self.cookie)

    def test_binding_expiry_is_not_renewed_by_read(self):
        first = self.reader.lookup(self.cookie)
        first['deadline'] = time.time() - 1
        self.assertFalse(self.reader.current(first))

    def test_owner_lookup_rejects_foreign_workspace_and_tenant(self):
        read = lambda owner: read_node_owner(self.path, binding=self.binding,
            server_uid=os.getuid(), owner=owner)
        self.assertEqual(read(self.owner)['session']['workspace'], self.owner['workspace'])
        for field in ('tenant', 'subject', 'workspace'):
            with self.assertRaises(ProviderDenied):
                read({**self.owner, field: str(uuid4())})

    def test_bot_watch_uses_current_node_without_a_session_cache(self):
        from .bot_watch import BotWatch
        watch = BotWatch(self.reader, 'https://localhost', 'sessionid',
            inspect=lambda _: None, endpoint=lambda _: None)
        original = self.reader.lookup(self.cookie)
        self.install(2)
        self.assertTrue(watch.same_login(original))
        self.session = replace(self.session, permission_revision=1)
        self.install(3)
        self.assertFalse(watch.same_login(original))
        self.install(4, sessions=())
        self.assertFalse(watch.same_login(original))

    def test_installation_gap_holds_deadline_but_denies_new_authority(self):
        guardian = self.guardian()
        before = guardian.deadline
        self.node._installing = True
        with patch('workspaces.browser_network.teardown') as teardown:
            guardian.watchdog()
            self.assertEqual(guardian.deadline, before)
            self.assertFalse(guardian.fenced)
            with self.assertRaises(ProviderDenied):
                guardian.handle({'action': 'open', 'mode': 'user-interactive'}, 0)
            teardown.assert_not_called()
            guardian._node_generation_deadline = time.monotonic() - 1
            guardian.watchdog()
            teardown.assert_called_once()

    def test_clock_discontinuity_requires_guardian_replacement(self):
        guardian = self.guardian()
        wall, mono, boot = guardian.authority.anchor
        guardian.authority.anchor = wall - 2, mono, boot
        for _ in range(2):
            with self.assertRaises(ProviderDenied):
                guardian.authority.authority(self.owner['tenant'])

    def test_wrong_peer_and_node_loss_deny(self):
        reader = NodeDesktopAuthority({**self.config, 'server_uid': os.getuid() + 1})
        with self.assertRaises(ProviderDenied):
            reader.lookup(self.cookie)
        self.node.invalidate()
        with self.assertRaises(ProviderDenied):
            self.reader.lookup(self.cookie)

    @patch('workspaces.desktop_node_guardian.rpc', return_value='audit-event')
    def test_renewal_has_one_audited_install_and_exact_retry(self, audit):
        guardian = self.guardian()
        request = self.renewal(guardian)
        first = guardian.handle(request, 0)
        second = guardian.handle(deepcopy(request), 0)
        self.assertEqual(first, second)
        self.assertEqual(audit.call_count, 3)
        self.assertEqual(guardian.node_viewer['sequence'], 1)
        self.assertGreater(first['deadline'], time.monotonic())
        with self.assertRaises(ProviderDenied):
            guardian.handle({**request, 'attachment': str(uuid4())}, 0)
        # Each renewal is one audit event, so a node lease that keeps the expiry
        # under 20 seconds renews once in 10 seconds, not at each 0.25-second tick.
        from .desktop_node_gateway import renewal_due
        now = 1000.0
        self.assertTrue(renewal_due(SimpleNamespace(sequence=0, expires=now + 30), now))
        self.assertFalse(renewal_due(SimpleNamespace(sequence=3, expires=now + 25), now))
        leased = SimpleNamespace(sequence=3, expires=now + 15, renewed_at=now - 1)
        self.assertFalse(renewal_due(leased, now))
        self.assertTrue(renewal_due(leased, now + 9.5))
        self.assertTrue(renewal_due(SimpleNamespace(sequence=3, expires=now + 15, renewed_at=now - 10), now))
        self.assertTrue(renewal_due(SimpleNamespace(sequence=3, expires=now + 15), now))

    @patch('workspaces.desktop_node_guardian.rpc', return_value='audit-event')
    def test_renewal_cannot_change_owner_or_revive_expired_viewer(self, audit):
        guardian = self.guardian()
        request = self.renewal(guardian)
        with self.assertRaises(ProviderDenied):
            guardian.renew_node_desktop({**request, 'owner': {**self.owner, 'subject': str(uuid4())}})
        guardian.deadline = time.monotonic() - 1
        with self.assertRaises(ProviderDenied):
            guardian.renew_node_desktop(request)
        audit.assert_not_called()

    @patch('workspaces.desktop_node_guardian.rpc', return_value='audit-event')
    def test_viewer_expiry_closes_channel_without_fencing_generation(self, audit):
        guardian = self.guardian()
        request = self.renewal(guardian)
        guardian.handle(request, 0)
        guardian.deadline = time.monotonic() - 1
        with patch('workspaces.browser_network.teardown') as teardown:
            guardian.watchdog()
        teardown.assert_not_called()
        self.assertFalse(guardian.fenced)
        self.assertIsNone(guardian.window)
        self.assertEqual(guardian.closed_channel['slot'], request['slot'])

    @patch('workspaces.desktop_node_guardian.rpc', return_value='audit-event')
    def test_desktop_permission_loss_closes_only_viewer_when_bot_authority_remains(self, audit):
        guardian = self.guardian()
        guardian.handle(self.renewal(guardian), 0)
        self.policy = replace(self.policy, operations=('bot:dispatch',))
        self.install(2)
        with patch('workspaces.browser_network.teardown') as teardown:
            guardian.watchdog()
        teardown.assert_not_called()
        self.assertIsNone(guardian.window)
        self.assertFalse(guardian.fenced)

    def test_node_loss_fences_and_browser_cannot_publish_authority(self):
        guardian = self.guardian()
        renewal = self.renewal(guardian)
        deadline = guardian._node_generation_deadline
        for action in ('apply_snapshot', 'apply_lease', 'bind_renewable'):
            with self.assertRaises(ProviderDenied):
                guardian.handle({'action': action}, 0)
        with self.assertRaises(ProviderDenied):
            guardian.handle({'action': 'ping'}, 12345)
        # Requests run the watchdog while authority is still current. Its
        # wall-to-monotonic conversion may shorten the cap, never extend it.
        self.assertLessEqual(guardian._node_generation_deadline, deadline)
        deadline = guardian._node_generation_deadline
        self.node.invalidate()
        with patch('workspaces.browser_network.teardown') as teardown:
            guardian.watchdog()
            teardown.assert_not_called()
            self.assertEqual(guardian._node_generation_deadline, deadline)
            with self.assertRaises(ProviderDenied):
                guardian.renew_node_desktop(renewal)
            self.assertEqual(guardian._node_generation_deadline, deadline)
            with patch('workspaces.desktop_node_guardian.time.monotonic', return_value=deadline):
                guardian.watchdog()
        teardown.assert_called_once()
        self.assertTrue(guardian.fenced)

    @patch('workspaces.desktop_node_guardian.rpc', side_effect=ProviderDenied('audit unavailable'))
    def test_audit_reservation_failure_never_extends_deadline(self, audit):
        guardian = self.guardian()
        old = guardian.deadline
        with self.assertRaises(ProviderDenied):
            guardian.renew_node_desktop(self.renewal(guardian))
        self.assertEqual(guardian.deadline, old)
        self.assertIsNone(guardian.node_viewer)


class NodeGenerationClockTests(TestCase):
    """The guardian reader's clock guard keeps its construction anchor."""

    def authority_at(self, generation, wall, mono, boot):
        with patch('workspaces.desktop_node_authority.time') as clock:
            clock.time.return_value, clock.monotonic.return_value = wall, mono
            clock.clock_gettime.return_value = boot
            return generation.authority('another-tenant')

    def test_small_clock_steps_cannot_accumulate_past_the_anchor(self):
        generation = NodeGenerationAuthority.__new__(NodeGenerationAuthority)
        generation.owner, generation.anchor, generation.clock_failed = {'tenant': 'tenant'}, (1000.0, 0.0, 0.0), False
        with self.assertRaisesRegex(ProviderDenied, 'owner conflicts'):
            self.authority_at(generation, 1000.3, 0.0, 0.0)
        with self.assertRaisesRegex(ProviderDenied, 'clock uncertainty'):
            self.authority_at(generation, 1000.6, 0.0, 0.0)
        # The failure latches: a clock that steps back is still refused.
        with self.assertRaisesRegex(ProviderDenied, 'clock uncertainty'):
            self.authority_at(generation, 1000.0, 0.0, 0.0)

    def test_a_non_finite_clock_sample_is_refused(self):
        generation = NodeGenerationAuthority.__new__(NodeGenerationAuthority)
        generation.owner, generation.anchor, generation.clock_failed = {'tenant': 'tenant'}, (1000.0, 0.0, 0.0), False
        with self.assertRaisesRegex(ProviderDenied, 'clock uncertainty'):
            self.authority_at(generation, float('nan'), 0.0, 0.0)


class NodeGatewayRaceTests(IsolatedAsyncioTestCase):
    async def test_normal_close_keeps_its_reason_during_validity_check(self):
        from .desktop_node_gateway import NodeDesktopGateway
        gateway = NodeDesktopGateway(Mock(), Mock(), 'https://localhost', 'sessionid')
        item = gateway.new_attachment({'session_digest': 'a' * 64})
        item.placement = {'generation': 1}
        async def closing(_):
            item.closed = True
            return False
        with patch('workspaces.desktop_gateway.Gateway.valid', side_effect=closing):
            self.assertFalse(await gateway.valid(item))
        self.assertIsNone(item.end_reason)

    async def test_expiry_retires_only_channel_but_explicit_release_keeps_shutdown_policy(self):
        from .desktop_node_gateway import NodeDesktopGateway
        admission = Mock()
        admission.retirement_scope.return_value = 'generation'
        node_id, launch_tenant, launch_epoch = str(uuid4()), str(uuid4()), str(uuid4())
        launch_binding = NodeAuthorityBinding(node_id, launch_tenant, launch_epoch)
        registry = Mock(binding=launch_binding, path='/node.sock', server_uid=0)
        gateway = NodeDesktopGateway(registry, Mock(), 'https://localhost', 'sessionid', admission=admission)
        item = gateway.new_attachment({'owner': {'tenant': launch_tenant}})
        item.admission_claim = {'slot': 'slot'}
        policy = {'operations': ['bot:dispatch'], 'destinations': ['connector:example'], 'obligations': [], 'resource_ceilings': {}}
        from .test_node_authority import supported_destinations
        with patch('workspaces.node_authority_runtime.read_node_owner', return_value={'policy': policy}) as read_owner:
            self.assertEqual(await gateway.retirement_scope(item), 'generation')
            item.end_reason = 'idle'
            with supported_destinations('connector:example'):
                self.assertEqual(await gateway.retirement_scope(item), 'channel')
                read_owner.assert_called_with('/node.sock', binding=launch_binding, server_uid=0,
                                              owner={'tenant': launch_tenant})
            # docs/editions.md: an open tree supports no destination, so the generation retires.
            with supported_destinations('connector:example', open_tree=True):
                self.assertEqual(await gateway.retirement_scope(item), 'generation')
            # Multi-tenant node: a viewer from another company reads its own company binding, not the launch binding.
            foreign_owner = {'tenant': str(uuid4()), 'subject': str(uuid4()), 'workspace': str(uuid4())}
            foreign_binding = NodeAuthorityBinding(node_id, foreign_owner['tenant'], str(uuid4()))
            foreign_item = gateway.new_attachment({'owner': foreign_owner})
            foreign_item.admission_claim = {'slot': 'slot'}
            foreign_item.end_reason = 'idle'
            with patch('workspaces.node_authority_runtime.read_node_binding',
                       return_value=foreign_binding) as read_binding, \
                    supported_destinations('connector:example'):
                self.assertEqual(await gateway.retirement_scope(foreign_item), 'channel')
            read_binding.assert_called_once_with('/node.sock', server_uid=0, tenant=foreign_owner['tenant'])
            read_owner.assert_called_with('/node.sock', binding=foreign_binding, server_uid=0, owner=foreign_owner)
        with patch('workspaces.node_authority_runtime.read_node_owner', side_effect=ProviderDenied('revoked')):
            self.assertEqual(await gateway.retirement_scope(item), 'generation')
        temporary = ProviderDenied('installing')
        temporary.retryable = True
        with patch('workspaces.node_authority_runtime.read_node_owner', side_effect=temporary):
            self.assertEqual(await gateway.retirement_scope(item), 'channel')
        # A ticket that never reaches its first viewer renewal has no
        # guardian channel receipt. Retire its generation, with sibling protection.
        owner = {'tenant': launch_tenant, 'subject': str(uuid4()), 'workspace': str(uuid4())}
        unopened = gateway.new_attachment({'owner': owner, 'session_digest': 'a' * 64})
        unopened.admission_claim = {'owner': owner, 'generation': 1, 'slot': str(uuid4()), 'kind': 'desktop'}
        unopened.placement = {'owner': owner, 'generation': 1, 'window': str(uuid4())}
        unopened.end_reason = 'authority-unavailable'
        with patch('workspaces.node_authority_runtime.read_node_owner', return_value={'policy': policy}), \
                supported_destinations('connector:example'):
            admission.retirement_scope.return_value = 'channel'
            self.assertEqual(await gateway.retirement_scope(unopened), 'channel')
            admission.retirement_scope.return_value = 'generation'
            self.assertEqual(await gateway.retirement_scope(unopened), 'generation')
            unopened.sequence = 1
            self.assertEqual(await gateway.retirement_scope(unopened), 'channel')
            unopened.sequence = 0
            gateway.backend.close.return_value = True
            admission.retire.return_value = True
            gateway.attachments['a' * 64] = unopened
            gateway.owners[tuple(owner[k] for k in ('tenant', 'subject', 'workspace'))] = unopened
            self.assertTrue(await gateway.close(unopened))
        gateway.backend.close.assert_called_once_with(unopened.placement)
        gateway.backend.close_channel.assert_not_called()
        self.assertNotIn('a' * 64, gateway.attachments)

    async def test_cleanup_binding_survives_freshness_refresh_but_not_identity_change(self):
        from .desktop_node_gateway import NodeDesktopGateway
        gateway = NodeDesktopGateway(Mock(), Mock(), 'https://localhost', 'sessionid')
        first = {'owner': {'subject': 'subject'}, 'session_digest': 'a' * 64, 'epoch': 1,
                 'policy_revisions': {'workspace': 1}, 'csrf': 'x' * 32,
                 '_revision': [1, 1, 'x' * 32], 'node_revision': 1, 'deadline': 100}
        fresh = {**deepcopy(first), 'node_revision': 2, 'deadline': 110}
        self.assertTrue(gateway.binding_matches(first, fresh))
        for field, value in (('owner', {'subject': 'foreign'}), ('epoch', 2),
                ('policy_revisions', {'workspace': 2}), ('csrf', 'y' * 32)):
            self.assertFalse(gateway.binding_matches(first, {**fresh, field: value}))
        first['deadline'] = time.time()-1
        fresh['deadline'] = time.time()+30
        gateway.registry.blocking = False
        gateway.registry.session.return_value = fresh
        item = gateway.new_attachment(deepcopy(first))
        preparation_deadline = item.expires
        self.assertTrue(await gateway.valid(item))
        self.assertEqual(item.binding, fresh)
        self.assertEqual(item.expires, preparation_deadline)
        for changed in ({**fresh,'owner':{'subject':'foreign'}}, {**fresh,'epoch':2},
                {**fresh,'csrf':'y'*32}, {**fresh,'policy_revisions':{'workspace':2}}):
            gateway.registry.session.return_value = changed
            self.assertFalse(await gateway.valid(item))
        for deadline in (time.time()-1, float('inf'), float('nan'), True):
            gateway.registry.session.return_value = {**fresh,'deadline':deadline}
            self.assertFalse(await gateway.valid(item))
        gateway.registry.session.return_value = fresh
        item.closed = True
        self.assertFalse(await gateway.valid(item))
        item.closed = False
        item.expires = time.monotonic()-1
        self.assertFalse(await gateway.valid(item))
        with self.assertRaises(ProviderDenied):gateway.placement_ready(item)
        item.expires = time.monotonic()+10
        item.placement = {'generation':3,'window':str(uuid4())}
        previous = item.expires
        gateway.placement_ready(item)
        self.assertGreater(item.expires, previous)
        # A viewer never refreshes from a snapshot-only read. It must pass the
        # unchanged validity and verified host-renewal path.
        gateway.registry.session.reset_mock()
        with patch('workspaces.desktop_gateway.Gateway.valid', return_value=False):
            self.assertFalse(await gateway.valid(item))
        gateway.registry.session.assert_not_called()
