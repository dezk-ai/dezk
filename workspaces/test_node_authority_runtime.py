"""Process-local node records and real Unix peers; source and OS enforcer are test doubles."""
from dataclasses import asdict, replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from unittest import TestCase, mock
from uuid import uuid4

from .service_rpc import rpc, serve
from .firecracker import FreshnessUnavailable, ProviderDenied
from .node_authority import AtomicNodeAuthority, NodeAuthorityBinding, NodeAuthorityDocument, _canonical
from .node_authority_runtime import DurableNodeAuthority, NodeAuthorityReadService, read_node_authority
from .node_fixture_records import FixtureNodeRecords
from .test_node_authority import Enforcer
from . import test_node_authority as fixtures


class Source:
    def __init__(self, document):
        self.document = document
        self.bindings = []

    def current(self, binding):
        self.bindings.append(binding)
        return self.document.encode()


class NodeAuthorityRuntimeTests(TestCase):
    document = fixtures.NodeAuthorityTests.document

    def setUp(self):
        fixtures.NodeAuthorityTests.setUp(self)
        self.now = time.time_ns() // 1_000_000
        self.session = replace(self.session, expires_at_ms=self.now + 30_000)
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.records = FixtureNodeRecords(self.binding)
        self.stores = []
        self.addCleanup(self.close_stores)

    def close_stores(self):
        for store in self.stores:
            store.close()

    def open(self, initialize=False, binding=None):
        store = DurableNodeAuthority(self.directory, binding or self.binding,
                                     records=self.records.open_backend(), wall_ms=lambda: self.now)
        self.stores.append(store)
        return store

    def assert_unavailable(self, store):
        for operation in (store.applied, lambda: store.resolve(self.digest),
                          lambda: store.policy(self.subject), lambda: store.session(self.digest)):
            with self.assertRaises(ProviderDenied):
                operation()

    def test_decoded_source_cannot_hide_expiry_before_installation(self):
        store = self.open(True)
        document = self.document()
        raw = document.encode()
        def current(binding):
            self.assertEqual(binding, self.binding)
            NodeAuthorityDocument.decode(raw)
            self.now = document.expires_at_ms
            return raw
        enforcer = Enforcer()
        with self.assertRaisesRegex(ProviderDenied, 'expired'):
            store.refresh(mock.Mock(current=current), enforcer)
        self.assertEqual(enforcer.documents, [])
        self.assert_unavailable(store)


    def test_restart_preserves_floor_but_requires_source_and_reenforcement(self):
        store = self.open(True)
        source = Source(self.document())
        store.refresh(source, Enforcer())
        self.assertEqual(source.bindings, [self.binding])
        store.close()
        store = self.open()
        self.assert_unavailable(store)
        with self.assertRaisesRegex(ProviderDenied, 'rollback'):
            store.install(self.document(revision=7).encode(), Enforcer())
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting'):
            store.install(replace(self.document(), expires_at_ms=self.now + 59_000).encode(), Enforcer())
        broken_source = mock.Mock()
        broken_source.current.side_effect = ProviderDenied('Source unavailable')
        with self.assertRaises(ProviderDenied):
            store.refresh(broken_source, Enforcer())
        self.assert_unavailable(store)
        enforcer = Enforcer()
        store.refresh(source, enforcer)
        self.assertEqual(enforcer.documents, [self.document()])
        resolved = store.resolve(self.digest)
        self.assertEqual((resolved.applied.revision, resolved.session, resolved.policy),
                         (8, self.session, self.policy))


    def test_pending_candidate_is_durable_and_failed_install_never_reopens_old_view(self):
        store = self.open(True)
        store.install(self.document().encode(), Enforcer())
        new = self.document(revision=9, restriction=7)
        class PartialEnforcer:
            def apply(inner, document):
                reader = self.records.open_backend()
                with reader.transaction(readonly=True):
                    raw = reader.authority(self.binding.tenant)['candidate']
                self.assertEqual(raw, new.encode())
                raise RuntimeError('Partial OS update')
        with self.assertRaisesRegex(ProviderDenied, 'unknown'):
            store.install(new.encode(), PartialEnforcer())
        self.assert_unavailable(store)
        store.close()
        store = self.open()
        self.assert_unavailable(store)
        with self.assertRaisesRegex(ProviderDenied, 'rollback'):
            store.install(self.document().encode(), Enforcer())
        store.refresh(Source(new), Enforcer())
        self.assertEqual(store.applied().revision, 9)


    def test_restriction_during_apply_and_expiry_prevent_ack(self):
        store = self.open(True)
        store.install(self.document().encode(), Enforcer())
        class Restricting:
            def apply(inner, document):
                store.require_revision(10)
                return True
        with self.assertRaisesRegex(ProviderDenied, 'changed during enforcement'):
            store.install(self.document(revision=9, restriction=7).encode(), Restricting())
        self.assert_unavailable(store)
        class Slow:
            def apply(inner, document):
                self.now = document.expires_at_ms
                return True
        candidate = self.document(revision=10, restriction=10)
        with self.assertRaisesRegex(ProviderDenied, 'expired during enforcement'):
            store.install(candidate.encode(), Slow())
        self.assert_unavailable(store)

    def test_reads_deny_during_apply_then_return_one_complete_revision(self):
        store = self.open(True)
        store.install(self.document().encode(), Enforcer())
        new = replace(self.document(revision=9, restriction=7),
            policies=(replace(self.policy, operations=('browser.read',)),),
            sessions=(replace(self.session, permission_revision=8),))
        entered, release = threading.Event(), threading.Event()
        results = []
        class Blocking:
            def apply(inner, document):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError('test deadline')
                return True
        worker = threading.Thread(target=lambda: results.append(store.install(new.encode(), Blocking())))
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assert_unavailable(store)
            self.assertEqual(results, [])
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        resolved = store.resolve(self.digest, minimum_revision=9)
        self.assertEqual((resolved.applied.revision, resolved.session.permission_revision,
                          resolved.policy.operations), (9, 8, ('browser.read',)))

    def test_storage_failure_blocks_reads_and_does_not_call_enforcer(self):
        store = self.open(True)
        store.install(self.document().encode(), Enforcer())
        enforcer = Enforcer()
        with mock.patch.object(store._records, 'remember', side_effect=ProviderDenied('disk unavailable')), \
                self.assertRaisesRegex(ProviderDenied, 'persistence'):
            store.install(self.document(revision=9, restriction=7).encode(), enforcer)
        self.assertEqual(enforcer.documents, [])
        self.assert_unavailable(store)
        with self.assertRaises(ProviderDenied):
            store.refresh(Source(self.document()), Enforcer())

    def test_store_is_exclusive_private_and_bound(self):
        store = self.open(True)
        store.install(self.document().encode(), Enforcer())
        with self.assertRaises(ProviderDenied):
            self.open()
        store.close()
        with self.assertRaises(ProviderDenied):
            self.open(binding=replace(self.binding, tenant_epoch=str(uuid4())))
        with self.assertRaises(ProviderDenied):
            self.open(binding=replace(self.binding, node=str(uuid4())))
        self.directory.chmod(0o755)
        with self.assertRaises(ProviderDenied):
            self.open()

    def test_corrupt_candidate_and_missing_records_deny(self):
        # No records means no journal; the store never opens a local file.
        with self.assertRaisesRegex(ProviderDenied, 'records required'):
            DurableNodeAuthority(self.directory, self.binding, wall_ms=lambda: self.now)
        self.assertEqual(list(self.directory.iterdir()), [])
        store = self.open(True)
        store.install(self.document().encode(), Enforcer())
        store.close()
        writer = self.records.open_backend()
        with writer.transaction():
            writer.remember(self.binding.tenant, 8, b'{}')
        with self.assertRaises(ProviderDenied):
            self.open()


    def test_tenant_receipt_read_names_no_session_and_holds_the_same_bounds(self):
        from .node_authority_runtime import read_node_applied
        store = self.open(True)
        store.install(self.document().encode(), Enforcer())
        service = NodeAuthorityReadService(store, reader_uids=frozenset({os.getuid()}))
        path = self.directory / 'node.sock'
        with serve(path, service) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01})
            thread.start()
            try:
                applied = read_node_applied(path, binding=self.binding, server_uid=os.getuid(), minimum_revision=8)
                self.assertEqual(applied, asdict(store.applied()))
                self.assertEqual(set(applied), {'binding', 'revision', 'restriction_high_water', 'digest', 'expires_at_ms'})
                with self.assertRaisesRegex(ProviderDenied, 'binding mismatch'):
                    read_node_applied(path, binding=replace(self.binding, tenant=str(uuid4())), server_uid=os.getuid())
                with self.assertRaises(ProviderDenied):
                    read_node_applied(path, binding=self.binding, server_uid=os.getuid(), minimum_revision=9)
                for invalid in ({'action': 'node.applied'},
                                {'action': 'node.applied', 'minimum_revision': 0, 'session_digest': self.digest}):
                    with self.assertRaises(ProviderDenied):
                        rpc(path, invalid, expected_uid=os.getuid())
                store.require_revision(9)
                with self.assertRaises(ProviderDenied):
                    read_node_applied(path, binding=self.binding, server_uid=os.getuid())
            finally:
                server.shutdown()
                thread.join(5)


    def test_closed_store_cannot_ack_an_install_still_in_progress(self):
        store = self.open(True)
        class Closing:
            def apply(inner, document):
                store.close()
                return True
        with self.assertRaisesRegex(ProviderDenied, 'closed'):
            store.install(self.document().encode(), Closing())
        self.assert_unavailable(store)

    def test_large_policy_is_denied_without_truncation(self):
        store = self.open(True)
        operations = tuple(f'op-{index:04d}-' + 'x' * 160 for index in range(4096))
        document = replace(self.document(), policies=(replace(self.policy, operations=operations),))
        store.install(document.encode(), Enforcer())
        service = NodeAuthorityReadService(store, reader_uids=frozenset({os.getuid()}))
        with self.assertRaisesRegex(ProviderDenied, 'transport bound'):
            service.handle({'action': 'node.resolve', 'session_digest': self.digest,
                            'minimum_revision': 0}, os.getuid())
        self.assertEqual(store.policy(self.subject).operations, operations)


    def test_a_lagging_document_is_a_lapse_a_held_read_waits_through(self):
        # Iteration 181 (2026-09-23): a document behind its restriction or lease
        # raised a final denial, so the held read gave up at once.
        from .node_authority_runtime import held
        store = self.open(True)
        store.install(self.document().encode(), Enforcer())
        value = store.resolve(self.digest).value()
        behind = {**value, 'applied': {**value['applied'],
                                       'restriction_high_water': value['applied']['revision'] + 1}}
        replies = [behind, behind, value]
        def reply(*args, **kwargs):
            return replies.pop(0)
        read = lambda: read_node_authority('unused', binding=self.binding, server_uid=os.getuid(),
                                           session_digest=self.digest)
        with mock.patch('workspaces.node_authority_runtime.rpc', side_effect=reply):
            with self.assertRaises(FreshnessUnavailable):
                read()
            self.assertEqual(held(read, interval=0), value)
        self.assertEqual(replies, [])
        ended = {**value, 'session': {**value['session'], 'expires_at_ms': 1}}
        calls = []
        def session_ended(*args, **kwargs):
            calls.append(1)
            return ended
        with mock.patch('workspaces.node_authority_runtime.rpc', side_effect=session_ended):
            with self.assertRaises(ProviderDenied) as caught:
                held(read, interval=0)
        self.assertNotIsInstance(caught.exception, FreshnessUnavailable)
        self.assertEqual(calls, [1])
