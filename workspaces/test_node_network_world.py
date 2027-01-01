"""World orchestration and guardian ownership; OS drivers are explicit fakes."""
from dataclasses import replace
import threading
import time
from unittest import TestCase, skipUnless, mock
from uuid import uuid4

from .firecracker import ProviderDenied
from .node_network_world import NodeNetworkWorld
from . import test_hostname_node_application as fixtures
from testing.hostname_postgresql_test_support import POSTGRES, HostnameParentFixture


@skipUnless(POSTGRES, 'Requires private verified-TLS PostgreSQL.')
class NodeWorldTests(HostnameParentFixture, TestCase):
    reuse_hostname_connections = True

    document = fixtures.NodeHostnameApplicationTests.document
    apply = fixtures.NodeHostnameApplicationTests.apply
    def setUp(self):
        fixtures.NodeHostnameApplicationTests.setUp(self)
        self.source = mock.Mock()
        self.source.current.return_value = self.document().encode()
        self.world = NodeNetworkWorld(self.node, self.lifecycle, self.source)
        self.world.network = self.network

    def stop_loop(self):
        self.world.stop_event.set()
        self.world.wake.request()
        self.world.thread.join(1)
        self.assertFalse(self.world.thread.is_alive())

    def test_closed_window_does_not_block_a_fresh_window_for_the_same_generation(self):
        from .hostname_policy_binding import HostnamePolicyBindingDenied
        self.world.refresh()
        self.world.start(self.state)
        store = self.lifecycle.binding_store
        current = store.current(self.compiled, owner=self.owner, generation=1, now=self.now)
        old_window = current['window']
        store.close_window(owner=self.owner, generation=1, window=old_window)
        self.lifecycle.window_audit_store.finish(owner=self.owner, generation=1,
            window=old_window, outcome='closed')
        self.assertEqual(self.world.start(self.state)['state'], 'ready')
        replacement = store.current(self.compiled, owner=self.owner, generation=1, now=self.now)
        self.assertNotEqual(replacement['window'], old_window)
        with self.assertRaises(HostnamePolicyBindingDenied):
            store.require(self.compiled, owner=self.owner, generation=1, window=old_window, now=self.now)

    def test_closed_window_allows_offline_start_without_opening_network(self):
        from .hostname_policy_binding import HostnamePolicyBindingDenied
        store = self.lifecycle.binding_store
        window = str(uuid4())
        store.install(self.compiled, owner=self.owner, generation=1, window=window,
            window_expires_at=self.now+10, now=self.now)
        store.close_window(owner=self.owner, generation=1, window=window)
        document = self.document()
        document = replace(document, policies=(replace(document.policies[0], hostname_policy=None),))
        self.source.current.return_value = document.encode()
        self.world.refresh()
        self.assertEqual(self.world.start(self.state)['state'], 'ready')
        self.assertIn((self.owner['workspace'], 1), self.world.offline)
        self.open_dns.assert_not_called()
        self.open_address.assert_not_called()
        with self.assertRaises(HostnamePolicyBindingDenied):
            store.require(self.compiled, owner=self.owner, generation=1, window=window, now=self.now)
        # A closed window is not a retired generation.
        store.require_generation_open(owner=self.owner, generation=1)

    def test_wake_installs_a_checked_document_before_the_recovery_poll(self):
        installed = threading.Event()
        original = self.world.refresh
        def refresh():
            original()
            if self.node.applied().revision == 2:
                installed.set()
        self.world.refresh = refresh
        self.world.run()
        self.addCleanup(self.stop_loop)
        self.source.current.return_value = self.document(revision=2).encode()
        self.world.wake.request()
        self.assertTrue(installed.wait(1))
        self.assertEqual(self.world.interval, 2)

    def test_a_signal_during_refresh_causes_another_checked_fetch(self):
        entered, release, installed = threading.Event(), threading.Event(), threading.Event()
        self.world.run()
        self.addCleanup(self.stop_loop)
        calls = []
        def fetch(binding):
            calls.append(binding)
            if len(calls) == 1:
                raw = self.document(revision=2).encode()
                entered.set()
                if not release.wait(2):
                    raise RuntimeError('Test fetch was not released.')
                return raw
            return self.document(revision=3).encode()
        self.source.current.side_effect = fetch
        original = self.world.refresh
        def refresh():
            original()
            if self.node.applied().revision == 3:
                installed.set()
        self.world.refresh = refresh
        try:
            self.world.wake.request()
            self.assertTrue(entered.wait(1))
            self.world.wake.request()
            release.set()
            self.assertTrue(installed.wait(1))
            self.assertEqual(len(calls), 2)
        finally:
            release.set()

    def test_a_lost_signal_is_recovered_by_the_unchanged_poll(self):
        installed = threading.Event()
        self.world.run()
        self.addCleanup(self.stop_loop)
        original = self.world.refresh
        def refresh():
            original()
            if self.node.applied().revision == 2:
                installed.set()
        self.world.refresh = refresh
        self.source.current.return_value = self.document(revision=2).encode()
        self.assertTrue(installed.wait(3))
        self.assertEqual(self.world.interval, 2)

    def test_refresh_preserves_generation_and_renews_without_source_reads_at_start(self):
        # The world never calls its lifecycle's policy source, so the launcher gives it the
        # Django-free node source, which refuses any call.
        from .node_network_world import NodeDocumentPolicySource
        self.lifecycle.source = NodeDocumentPolicySource(self.lifecycle.runtime.mode)
        self.world.refresh()
        self.source.current.reset_mock()
        self.world.start(self.state)
        self.source.current.assert_not_called()
        self.events.clear()
        self.now += 5
        self.source.current.return_value = self.document(revision=2).encode()
        self.world.refresh()
        self.assertEqual(self.events, [])
        self.assertIn((self.owner['workspace'], 1), self.world.states)
        self.assertEqual(self.world.guardian_configuration(self.state), {'network_owner': 'node'})
        # One renewal per applied document; the next document renews again.
        with mock.patch.object(self.network, 'renew', wraps=self.network.renew) as renew:
            self.world.refresh()
            renew.assert_not_called()
            self.source.current.return_value = self.document(revision=3).encode()
            self.world.refresh()
            renew.assert_called_once_with(self.state)
        # A slow generation start waits outside both locks, lets refresh renew
        # running generations, and opens using the renewed document deadline.
        slow = {**self.state, 'generation': 2}
        slow_context = fixtures.generation_context_for(self, 2)
        entered, release = threading.Event(), threading.Event()
        errors = []
        results = []
        services = self.lifecycle.runtime.adapter.services
        original_ready = services.ready
        def blocking_ready(context):
            if context['context_digest'] == slow_context['context_digest']:
                entered.set()
                if not release.wait(2):
                    raise RuntimeError('Test services.ready was not released.')
            return original_ready(context)
        def run_slow_start():
            try:
                results.append(self.world.start(slow))
            except Exception as exc:
                errors.append(exc)
        self.open_dns.reset_mock()
        with mock.patch.object(services, 'ready', side_effect=blocking_ready):
            thread = threading.Thread(target=run_slow_start)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                self.open_dns.assert_not_called()
                self.now += 5
                self.source.current.return_value = self.document(revision=4, ttl=30).encode()
                self.world.refresh()
                self.assertEqual(self.node.applied().revision, 4)
                gen1 = self.lifecycle.binding_store.current(
                    self.compiled, owner=self.owner, generation=1, now=self.now)
                self.assertEqual(gen1['window_expires_at'], self.now + 30)
            finally:
                release.set()
                thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results[0]['state'], 'ready')
        self.assertIn((self.owner['workspace'], 2), self.world.states)
        gen2 = self.lifecycle.binding_store.current(
            self.compiled, owner=self.owner, generation=2, now=self.now)
        self.assertEqual(gen2['window_expires_at'], self.now + 30)
        self.assertIn(mock.call(slow, 30_000), self.open_dns.call_args_list)

    def test_trusted_compiled_wildcard_survives_node_transport_validation(self):
        from .hostname_policy import compile_policy
        from .node_authority import NodeAuthorityDocument
        from .test_hostname_egress_generation_policy import source
        value = source()
        value['teams'][0]['grants'][0]['hostname'] = '*.example.com'
        self.compiled = compile_policy(value, public_suffixes=('com',))
        document = self.document()
        self.assertEqual(NodeAuthorityDocument.decode(document.encode()), document)
        self.source.current.return_value = document.encode()
        self.world.refresh()
        self.world.start(self.state)
        self.open_dns.assert_called_once()

    def test_source_loss_closes_generations_only_once_the_applied_document_expires(self):
        """Iteration 38 (2026-09-19): node.current refuses the old document
        for the length of every restriction barrier, and closing the
        generations on that one failed fetch cost every running bot its
        network. The applied document stands until its own expiry; bindings
        and kernel timeouts end with it, so a failed fetch inside that
        window keeps the generations and a later fetch renews them."""
        self.world.refresh()
        self.world.start(self.state)
        self.source.current.side_effect = ProviderDenied('publisher unavailable')
        self.now += 5
        with self.assertRaises(ProviderDenied):
            self.world.refresh()
        self.node.applied()  # still standing
        self.assertIn((self.owner['workspace'], 1), self.world.states)
        self.assertTrue(self.world.ready)
        self.source.current.side_effect = None
        self.source.current.return_value = self.document(revision=2).encode()
        self.world.refresh()  # renewed on the next successful fetch
        self.assertIn((self.owner['workspace'], 1), self.world.states)
        self.source.current.side_effect = ProviderDenied('publisher unavailable')
        self.now += 60  # past the document's thirty-second expiry, inside the policy's
        with self.assertRaises(ProviderDenied):
            self.world.refresh()
        with self.assertRaises(ProviderDenied):
            self.node.applied()
        self.assertFalse(self.world.states)
        with self.assertRaises(ProviderDenied):
            self.world.start({**self.state, 'generation': 2})
        self.source.current.side_effect = None
        self.source.current.return_value = self.document(revision=3).encode()
        self.world.refresh()  # recovery still needs a fresh generation
        self.world.start({**self.state, 'generation': 2})
        # Closing the world while a generation is starting aborts and fences it
        # without opening packets or tracking it.
        closing = {**self.state, 'generation': 3}
        closing_context = fixtures.generation_context_for(self, 3)
        entered, release = threading.Event(), threading.Event()
        errors = []
        close_errors = []
        services = self.lifecycle.runtime.adapter.services
        original_ready = services.ready
        def blocking_ready(context):
            if context['context_digest'] == closing_context['context_digest']:
                entered.set()
                if not release.wait(2):
                    raise RuntimeError('Test services.ready was not released.')
            return original_ready(context)
        def run_closing_start():
            try:
                self.world.start(closing)
            except Exception as exc:
                errors.append(exc)
        def run_close():
            try:
                self.world.close()
            except Exception as exc:
                close_errors.append(exc)
        self.events.clear()
        self.open_dns.reset_mock()
        with mock.patch.object(services, 'ready', side_effect=blocking_ready):
            thread = threading.Thread(target=run_closing_start)
            close_thread = threading.Thread(target=run_close)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                close_thread.start()
                self.assertTrue(self.world.stop_event.wait(2))
            finally:
                release.set()
                thread.join(2)
                if close_thread.ident is not None:
                    close_thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertFalse(close_thread.is_alive())
        self.assertEqual(close_errors, [])
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], ProviderDenied)
        self.assertEqual(str(errors[0]), 'World node network unavailable.')
        self.assertIn('services-stopped', self.events)
        self.open_dns.assert_not_called()
        self.assertNotIn((self.owner['workspace'], 3), self.world.states)

    def test_subject_policy_removal_preserves_other_subject_generation(self):
        document = self.document()
        other_owner = {**self.owner, 'subject': str(uuid4()), 'workspace': str(uuid4())}
        other = {'owner': other_owner, 'generation': 1}
        other_policy = replace(document.policies[0], subject=other_owner['subject'])
        policies = tuple(sorted((document.policies[0], other_policy), key=lambda item: item.subject))
        self.source.current.return_value = replace(document, policies=policies).encode()
        self.world.refresh()
        self.world.start(self.state)
        self.world.start(other)
        self.now += 5
        self.source.current.return_value = replace(
            self.document(revision=2), policies=(other_policy,)).encode()
        with mock.patch.object(self.network, '_fence', wraps=self.network._fence) as fence:
            self.world.refresh()
        self.assertEqual({call.args[0]['owner']['subject'] for call in fence.call_args_list},
                         {self.owner['subject']})
        self.assertNotIn((self.owner['workspace'], 1), self.world.states)
        self.assertIn((other_owner['workspace'], 1), self.world.states)
        self.network.renew(other)
        with self.assertRaises(ProviderDenied):
            self.network.renew(self.state)

    def test_a_renewal_failing_with_any_error_fences_that_generation_only(self):
        """2026-09-19: a kernel command failed for a generation whose guest had
        just died (CalledProcessError); the refresh loop caught only denials,
        so the error escaped mid-loop and the remaining generations were not
        renewed that cycle. Any renewal error fences its generation and the
        loop goes on."""
        self.world.refresh()
        self.world.start(self.state)
        other = {**self.state, 'generation': 2}
        self.world.start(other)
        self.assertEqual(len(self.world.states), 2)
        renewed = []
        original_renew = self.network.renew
        def renew(state):
            if state['generation'] == 1:
                raise RuntimeError('nft failed')
            renewed.append(state['generation'])
            return original_renew(state)
        self.world.network.renew = renew
        self.now += 5
        self.source.current.return_value = self.document(revision=2).encode()
        self.world.refresh()
        self.assertEqual(sorted(key[1] for key in self.world.states), [2])
        self.assertEqual(renewed, [2])
        self.assertTrue(self.world.ready)
        # Stops that wait for the lock do not delay a new document: on a busy server seven stops of
        # seconds each held it until the applied document had expired, and every running turn ended.
        order, holding, release = [], threading.Event(), threading.Event()
        def slow_fence(state):
            order.append(state['generation'])
            holding.set()
            release.wait(5)
        install = self.node.install
        def recorded_install(raw, network):
            order.append('document')
            return install(raw, network)
        self.now += 5
        self.source.current.return_value = self.document(revision=3).encode()
        stops = [threading.Thread(target=self.world.fence, args=({**self.state, 'generation': number},))
                 for number in (2, 3, 4)]
        self.world.states.update({(self.owner['workspace'], number): {**self.state, 'generation': number}
                                  for number in (3, 4)})
        refresh = threading.Thread(target=self.world.refresh)
        with (mock.patch.object(self.network, 'fence', side_effect=slow_fence),
              mock.patch.object(self.node, 'install', side_effect=recorded_install)):
            for thread in (*stops, refresh):
                thread.start()
                self.assertTrue(holding.wait(2))
                time.sleep(.05)  # each thread reaches the lock before the next one starts
            release.set()
            for thread in (*stops, refresh):
                thread.join(5)
        self.assertEqual(order[:2], [2, 'document'])
        self.assertEqual(self.node.applied().revision, 3)
        # An unchanged document needs no lock, so a check never waits for a stop.
        with self.world.lock:
            unchanged = threading.Thread(target=self.world.refresh)
            unchanged.start()
            unchanged.join(2)
            self.assertFalse(unchanged.is_alive())
            # Callers with a deadline get a refusal from a held lock, and the holder can enter again.
            tried = []
            other = threading.Thread(target=lambda: tried.extend((
                self.world.lock.acquire(blocking=False), self.world.lock.acquire(timeout=.02))))
            other.start()
            other.join(2)
            self.assertEqual(tried, [False, False])
            self.assertTrue(self.world.lock.acquire(timeout=.02))
            self.world.lock.release()
            # A wait inside a nested hold frees the lock, so the last start can end.
            def last_start():
                with self.world.lock:
                    self.world._starts_done.notify_all()
            with self.world.lock, self.world._starts_done:
                ending = threading.Thread(target=last_start)
                ending.start()
                self.assertTrue(self.world._starts_done.wait(timeout=2))
            ending.join(2)

    def test_offline_policy_does_not_prevent_guest_boot_or_open_network(self):
        from dataclasses import replace
        document = self.document()
        document = replace(document, policies=(replace(document.policies[0], hostname_policy=None),))
        self.source.current.return_value = document.encode()
        self.world.refresh()
        self.assertEqual(self.world.start(self.state)['state'], 'ready')
        self.open_dns.assert_not_called()
        self.world.refresh()
        self.assertIsNone(self.world.policy_expiry(self.state, now=self.now))
        self.assertEqual(self.world.fence(self.state)['state'], 'absent')

        # A later generation must also fail before packet setup if its
        # trusted-parent preparation cannot be confirmed.
        fresh=dict(self.state,generation=self.state['generation']+1)
        adapter=self.lifecycle.runtime.adapter
        with mock.patch.object(adapter,'prepare_generation',side_effect=ProviderDenied('Unconfirmed enrollment')) as prepare, \
                mock.patch.object(adapter.packets,'deny') as deny:
            with self.assertRaises(ProviderDenied):self.world.start(fresh)
        self.assertEqual(prepare.call_args.args[0]['mode'],'none')
        deny.assert_not_called()
        self.assertEqual(self.world.states,{})
        self.assertEqual(self.world.offline,set())
