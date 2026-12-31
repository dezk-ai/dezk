"""Integrated node installation and generation lifecycle; OS drivers are fakes."""
from dataclasses import replace
import json
from unittest import TestCase, mock, skipUnless
from uuid import uuid4

from .firecracker import ProviderDenied
from .service_rpc import canonical
from .hostname_node_network import NodeHostnameNetwork
from .hostname_node_network import NodeNetworkRestrictions
from .hostname_policy import compile_policy, decide
from .node_authority import NodeAuthorityBinding, NodeAuthorityDocument, SubjectAuthority
from .node_authority_runtime import DurableNodeAuthority
from testing.node_fixture_records import FixtureNodeRecords
from .test_hostname_egress_generation_policy import source, NOW
from .test_hostname_egress_supervisor import Component
from testing.hostname_postgresql_test_support import POSTGRES, HostnameParentFixture


def generation_context_for(test, generation=1):
    from .hostname_egress_runtime import generation_context
    return generation_context({**test.state, 'generation': generation}, test.compiled['mode'])


@skipUnless(POSTGRES, 'Requires private verified-TLS PostgreSQL.')
class NodeHostnameApplicationTests(HostnameParentFixture, TestCase):
    reuse_hostname_connections = True

    def setUp(self):
        # Other modules borrow this setUp for their own parent fixture classes.
        HostnameParentFixture.setUp(self)
        self.now = NOW
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.state = {'owner': self.owner, 'generation': 1}
        node_root = self.root / 'node'
        node_root.mkdir(mode=0o700)
        self.binding = NodeAuthorityBinding(str(uuid4()), self.owner['tenant'], str(uuid4()))
        self.node = DurableNodeAuthority(node_root, self.binding, records=FixtureNodeRecords(self.binding), wall_ms=lambda: self.now * 1000)
        self.addCleanup(self.node.close)
        self.lifecycle = self.selected_world(self.root / 'network', mode='none', policy_source=lambda c: {}, mapping_capacity=64)
        for store in (self.lifecycle.store, self.lifecycle.binding_store, self.lifecycle.window_audit_store):
            self.addCleanup(store.close)
        self.events = []
        self.lifecycle.runtime.adapter.packets = Component(self.events, 'packets')
        self.lifecycle.runtime.adapter.services = Component(self.events, 'services')
        self.open_dns = mock.Mock()
        self.open_address = mock.Mock()
        self.network = NodeHostnameNetwork(
            self.node,
            self.lifecycle,
            clock=lambda: self.now,
            open_dns=self.open_dns,
            open_address=self.open_address,
        )
        self.compiled = compile_policy(source(), public_suffixes=())

    def document(self, revision=1, restriction=0, ttl=30, observed=None, enforced=None):
        policy = SubjectAuthority(self.owner['subject'], ('model:respond',), (), (), (),
                                  canonical(enforced or self.compiled).encode(), (),
                                  None if observed is None else canonical(observed).encode())
        return NodeAuthorityDocument(self.binding, revision, restriction, self.now * 1000,
            (self.now + ttl) * 1000, (policy,), ())

    def apply(self, **kwargs):
        return self.node.install(self.document(**kwargs).encode(), self.network)

    def generation_root(self, generation=1):
        from .hostname_egress_runtime import generation_context
        context = generation_context({**self.state, 'generation': generation}, self.compiled['mode'])
        root = self.lifecycle.world_root / 'transport' / context['context_digest'][:32]
        return root

    def test_an_observed_candidate_is_written_to_each_live_generation_and_fences_nothing(self):
        """ADR 0120 observe mode: the candidate changes nothing a generation
        enforces, so a candidate change replaces observed-policy.json in place
        and no generation is fenced; the enforced policy is untouched."""
        from .hostname_node_network import OBSERVED_POLICY_FILE
        self.apply()
        self.network.start(self.state)
        root = self.generation_root()
        # The fake services never create the transport state root; the real ones do at start.
        (self.lifecycle.world_root / 'transport').mkdir(mode=0o700, exist_ok=True)
        root.mkdir(mode=0o700)
        self.events.clear()
        value = source()
        value['teams'][0]['grants'] = []
        candidate = compile_policy(value, public_suffixes=())
        self.now += 5
        self.apply(revision=2, observed=candidate)
        self.assertEqual(self.events, [])
        written = root / OBSERVED_POLICY_FILE
        self.assertEqual(written.read_bytes(), canonical(candidate).encode())
        self.assertEqual(json.loads(written.read_bytes())['digest'], candidate['digest'])
        self.assertEqual(written.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.lifecycle.store.require(
            generation_context_for(self), now=self.now), self.compiled)
        self.assertEqual(self.network.renew(self.state)['state'], 'ready')
        # A second generation started during observation gets the file at start.
        second = {**self.state, 'generation': 2}
        self.generation_root(2).mkdir(mode=0o700)
        self.network.start(second)
        self.assertEqual((self.generation_root(2) / OBSERVED_POLICY_FILE).read_bytes(), canonical(candidate).encode())
        self.events.clear()
        # Ending observation removes the file from every generation and fences nothing.
        self.now += 5
        self.apply(revision=3)
        self.assertEqual(self.events, [])
        self.assertFalse(written.exists())
        self.assertFalse((self.generation_root(2) / OBSERVED_POLICY_FILE).exists())

    def observed_files(self):
        from .hostname_node_network import OBSERVED_POLICY_FILE
        return sorted((self.lifecycle.world_root / 'transport').glob('*/' + OBSERVED_POLICY_FILE))

    def narrower(self):
        value = source()
        value['teams'][0]['grants'] = []
        return compile_policy(value, public_suffixes=())

    def test_enforcing_an_observation_fences_the_generation_and_leaves_no_observed_file(self):
        """Found by the iteration 455 live run: the enforce path fenced and
        pruned the generation first, so the removal never reached its root."""
        self.apply()
        self.network.start(self.state)
        (self.lifecycle.world_root / 'transport').mkdir(mode=0o700, exist_ok=True)
        self.generation_root().mkdir(mode=0o700)
        candidate = self.narrower()
        self.now += 5
        self.apply(revision=2, observed=candidate)
        self.assertEqual(len(self.observed_files()), 1)
        self.events.clear()
        # Enforcement: the candidate becomes the enforced policy and observation ends.
        self.now += 5
        self.apply(revision=3, enforced=candidate)
        self.assertNotEqual(self.events, [])
        self.assertEqual(self.lifecycle.store.tenant_contexts(self.owner['tenant']), [])
        self.assertTrue(self.generation_root().is_dir())
        self.assertEqual(self.observed_files(), [])

    def test_a_fenced_generation_root_loses_the_file_and_gets_no_new_candidate(self):
        self.apply()
        self.network.start(self.state)
        second = {**self.state, 'generation': 2}
        self.network.start(second)
        (self.lifecycle.world_root / 'transport').mkdir(mode=0o700, exist_ok=True)
        for generation in (1, 2):
            self.generation_root(generation).mkdir(mode=0o700)
        candidate = self.narrower()
        self.now += 5
        self.apply(revision=2, observed=candidate)
        self.assertEqual(len(self.observed_files()), 2)
        # Fencing one generation removes its file; its row stays, unpruned.
        self.network.fence(self.state)
        self.assertEqual(len(self.lifecycle.store.tenant_contexts(self.owner['tenant'])), 2)
        self.assertEqual(self.observed_files(), [self.generation_root(2) / 'observed-policy.json'])
        # A candidate change fences nothing and skips the fenced root.
        self.events.clear()
        value = source()
        value['teams'][0]['grants'] = []
        value['company_restrictions'] = [{'hostname': 'portal.example.com', 'protocol': 'https',
                                          'ports': [443], 'starts_at': None, 'expires_at': None}]
        changed = compile_policy(value, public_suffixes=())
        self.now += 5
        self.apply(revision=3, observed=changed)
        self.assertEqual(self.events, [])
        self.assertEqual(self.observed_files(), [self.generation_root(2) / 'observed-policy.json'])
        self.assertEqual(self.observed_files()[0].read_bytes(), canonical(changed).encode())
        # A missing file at fence time is fine.
        (self.generation_root(2) / 'observed-policy.json').unlink()
        self.network.fence(second)
        self.assertEqual(self.observed_files(), [])

    def test_an_observed_candidate_that_widens_the_enforced_policy_is_refused(self):
        self.apply()
        self.network.start(self.state)
        self.events.clear()
        value = source()
        value['teams'][0]['grants'].append({'hostname': 'wider.example.com', 'protocol': 'https',
                                            'ports': [443], 'starts_at': None, 'expires_at': None})
        wider = compile_policy(value, public_suffixes=())
        self.now += 5
        with self.assertRaisesRegex(ProviderDenied, 'Observed candidate widens policy.'):
            self.apply(revision=2, observed=wider)
        self.assertEqual(self.events, [])
        self.assertFalse((self.generation_root() / 'observed-policy.json').exists())
        allow_all = compile_policy(source('allow-all'), public_suffixes=())
        with self.assertRaisesRegex(ProviderDenied, 'Observed candidate widens policy.'):
            self.apply(revision=3, observed=allow_all)
        # The next document without the candidate installs and the generation is still live.
        self.apply(revision=4)
        self.assertEqual(self.node.applied().revision, 4)
        self.assertEqual(self.network.renew(self.state)['state'], 'ready')

    def test_complete_policy_roundtrip_preserves_restrictions_and_modes(self):
        for mode in ('none', 'allow-all', 'team-only', 'defaults-plus-team'):
            value = source(mode)
            rule = value['teams'][0]['grants'][0]
            value['company_locks'] = [rule]
            value['mandatory_mediation'] = [rule]
            self.compiled = compile_policy(value, public_suffixes=())
            decoded = NodeAuthorityDocument.decode(self.document().encode())
            self.assertEqual(decoded.policies[0].hostname_policy, canonical(self.compiled).encode())
            self.assertEqual(decide(json.loads(decoded.policies[0].hostname_policy),
                hostname='portal.example.com', protocol='https', port=443, at=self.now)['decision'], 'deny')

    def test_start_caps_window_and_packets_to_node_deadline(self):
        self.apply(ttl=20)
        self.assertEqual(self.network.start(self.state)['state'], 'ready')
        self.open_dns.assert_called_once_with(self.state, 20_000)
        binding = self.lifecycle.binding_store.current(self.compiled, owner=self.owner, generation=1, now=self.now)
        self.assertEqual(binding['window_expires_at'], self.now + 20)
        self.open_address.assert_not_called()

    def test_tcp_address_grant_opens_only_the_generation_proxy(self):
        value = source()
        value['company_address_grants'] = [{
            'cidr': '203.0.113.0/24',
            'protocol': 'tcp',
            'port_start': 443,
            'port_end': 8443,
            'starts_at': None,
            'expires_at': None,
        }]
        self.compiled = compile_policy(value, public_suffixes=())
        self.apply(ttl=20)
        self.network.start(self.state)
        self.open_address.assert_called_once_with(self.state, 20_000)

    def test_restriction_closes_old_generation_then_new_policy_reopens_fresh_generation(self):
        self.apply()
        self.network.start(self.state)
        NodeNetworkRestrictions(self.node, self.lifecycle).require_revision(2)
        with self.assertRaises(ProviderDenied):
            self.network.start({**self.state, 'generation': 2})
        self.compiled = compile_policy(source('allow-all', revision=2), public_suffixes=())
        self.apply(revision=2, restriction=2)
        with self.assertRaises(ProviderDenied):
            self.network.start(self.state)
        self.assertEqual(self.network.start({**self.state, 'generation': 2})['state'], 'ready')
        self.assertIn('services-stopped', self.events)

    def widened(self, revision=2, hostname='added.example.com', **changes):
        value = source(revision=revision)
        value['teams'][0]['grants'].append({'hostname': hostname, 'protocol': 'https',
                                            'ports': [443], 'starts_at': None, 'expires_at': None})
        value.update(changes)
        return compile_policy(value, public_suffixes=())

    def test_a_pure_widening_keeps_the_running_generation_until_its_next_dispatch_adopts_it(self):
        """ADR 0120 test 9 as amended by ADR 0121: an approval widens a
        subject's compiled policy by one hostname. The running generation is
        not fenced and its admitted run is not widened: it keeps enforcing the
        policy it was admitted under until the next dispatch boundary adopts
        the wider policy in the same generation, without a fresh workspace
        generation. The DNS and gateway half of the path is
        test_hostname_widening_in_place; the chat host's is
        test_hostname_generation_reprepare."""
        self.apply()
        self.network.start(self.state)
        narrow = self.compiled
        context = generation_context_for(self)
        self.assertEqual(decide(narrow, hostname='added.example.com', protocol='https', port=443,
                                at=self.now)['decision'], 'deny')
        self.events.clear()
        self.compiled = self.widened()
        self.assertNotEqual(self.compiled['digest'], narrow['digest'])
        self.now += 5
        self.apply(revision=2)
        # No fence: services, packets and the window are untouched.
        self.assertEqual(self.events, [])
        self.window_checks(self.lifecycle.window_audit_store, 'active', digests=[narrow['digest']])
        # Until the next dispatch the generation enforces its admitted policy
        # and keeps renewing under it.
        self.assertEqual(self.lifecycle.store.require(context, now=self.now), narrow)
        self.assertEqual(self.network.renew(self.state)['state'], 'ready')
        self.assertEqual(self.lifecycle.store.require(context, now=self.now), narrow)
        predecessor = self.lifecycle.binding_store.current(narrow, owner=self.owner, generation=1, now=self.now)
        # The dispatch boundary adopts the wider policy in place.
        self.assertEqual(self.network.adopt(self.state), 'adopted')
        self.assertEqual(self.events, [])
        wider = self.lifecycle.store.require(context, now=self.now)
        self.assertEqual(wider['digest'], self.compiled['digest'])
        self.assertEqual(decide(wider, hostname='added.example.com', protocol='https', port=443,
                                at=self.now)['decision'], 'allow')
        successor = self.lifecycle.binding_store.current(wider, owner=self.owner, generation=1, now=self.now)
        self.assertNotEqual(successor['window'], predecessor['window'])
        # The predecessor window still answers for what it admitted, under its own policy.
        self.assertEqual(self.lifecycle.binding_store.require(
            narrow, owner=self.owner, generation=1, window=predecessor['window'], now=self.now), predecessor)
        self.assertEqual(self.lifecycle.store.superseded(context, narrow['digest'], now=self.now), narrow)
        # An extension that keeps window records checks both windows of generation 1 and the succession.
        self.window_checks(self.lifecycle.window_audit_store, 'active', digests=[narrow['digest'], wider['digest']])
        self.window_checks(self.lifecycle.window_audit_store, 'succession', predecessor=predecessor['window'], successor=successor['window'],
                           digests=[narrow['digest'], wider['digest']])
        self.assertEqual(self.network.renew(self.state)['state'], 'ready')
        self.assertEqual(self.network.adopt(self.state), 'unchanged')
        # A later restriction fences the generation, which ends both windows.
        self.now += 5
        self.compiled = self.narrower()
        self.apply(revision=3)
        self.assertIn('services-stopped', self.events)
        self.window_checks(self.lifecycle.window_audit_store, 'fenced', count=2)
        from .hostname_policy_binding import HostnamePolicyBindingDenied
        with self.assertRaises(HostnamePolicyBindingDenied):
            self.lifecycle.binding_store.require(
                narrow, owner=self.owner, generation=1, window=predecessor['window'], now=self.now)

    def assert_fences(self, candidate, **kwargs):
        self.apply()
        self.network.start(self.state)
        self.events.clear()
        self.compiled = candidate
        self.now += 5
        self.apply(revision=2, **kwargs)
        self.assertIn('services-stopped', self.events)
        self.window_checks(self.lifecycle.window_audit_store, 'first fenced')
        with self.assertRaises(ProviderDenied):
            self.network.adopt(self.state)

    def test_a_mixed_change_fences_the_running_generation(self):
        value = source(revision=2)
        value['teams'][0]['grants'] = [{'hostname': 'added.example.com', 'protocol': 'https',
                                        'ports': [443], 'starts_at': None, 'expires_at': None}]
        self.assert_fences(compile_policy(value, public_suffixes=()))

    def test_a_restriction_of_an_unrelated_hostname_alone_still_fences(self):
        """No new hostname: not a pure widening, so the rule is as before."""
        value = source(revision=2)
        value['company_restrictions'] = [{'hostname': 'other.example.com', 'protocol': 'https',
                                          'ports': [443], 'starts_at': None, 'expires_at': None}]
        self.assert_fences(compile_policy(value, public_suffixes=()))

    def test_a_widening_that_also_shortens_expiry_fences(self):
        self.assert_fences(self.widened(expires_at=self.now + 200))

    def test_a_widening_that_changes_platform_denials_or_address_rules_fences(self):
        for changes in ({'platform_denials': [{'hostname': 'metadata.example.com', 'protocol': 'https',
                                               'ports': [443], 'starts_at': None, 'expires_at': None}]},
                        {'company_address_grants': [{'cidr': '203.0.113.0/24', 'protocol': 'tcp',
                                                     'port_start': 443, 'port_end': 443,
                                                     'starts_at': None, 'expires_at': None}]}):
            with self.subTest(changes=sorted(changes)):
                self.setUp()
                self.assert_fences(self.widened(**changes))

    def test_a_mode_widening_fences(self):
        value = source('defaults-plus-team', revision=2)
        self.assert_fences(compile_policy(value, public_suffixes=()))

    def test_an_invalid_comparison_fences(self):
        from .hostname_policy import HostnamePolicyError
        with mock.patch('workspaces.hostname_node_network.delta',
                        side_effect=HostnamePolicyError('invalid')):
            self.assert_fences(self.widened())

    def test_a_restriction_of_the_installed_policy_fences_a_pending_widening(self):
        """A later document is compared with what the generation enforces."""
        self.apply()
        self.network.start(self.state)
        self.events.clear()
        self.compiled = self.widened()
        self.now += 5
        self.apply(revision=2)
        self.assertEqual(self.events, [])
        value = source(revision=3)
        value['teams'][0]['grants'] = [{'hostname': 'added.example.com', 'protocol': 'https',
                                        'ports': [443], 'starts_at': None, 'expires_at': None}]
        self.compiled = compile_policy(value, public_suffixes=())
        self.now += 5
        self.apply(revision=3)
        self.assertIn('services-stopped', self.events)
        with self.assertRaises(ProviderDenied):
            self.network.renew(self.state)

    def test_a_second_pure_widening_before_the_dispatch_is_adopted_once(self):
        self.apply()
        self.network.start(self.state)
        self.events.clear()
        self.compiled = self.widened()
        self.now += 5
        self.apply(revision=2)
        value = source(revision=3)
        value['teams'][0]['grants'] += [{'hostname': name, 'protocol': 'https', 'ports': [443],
                                         'starts_at': None, 'expires_at': None}
                                        for name in ('added.example.com', 'second.example.com')]
        self.compiled = compile_policy(value, public_suffixes=())
        self.now += 5
        self.apply(revision=3)
        self.assertEqual(self.events, [])
        self.assertEqual(self.network.adopt(self.state), 'adopted')
        self.assertEqual(self.lifecycle.store.require(
            generation_context_for(self), now=self.now)['digest'], self.compiled['digest'])
        self.window_checks(self.lifecycle.window_audit_store, 'count', count=2)

    def test_a_failed_adoption_fences_the_generation(self):
        self.apply()
        self.network.start(self.state)
        self.events.clear()
        self.compiled = self.widened()
        self.now += 5
        self.apply(revision=2)
        with mock.patch.object(self.lifecycle.binding_store, 'succeed', side_effect=ProviderDenied('failed')):
            with self.assertRaises(ProviderDenied):
                self.network.adopt(self.state)
        self.assertIn('services-stopped', self.events)
        self.window_checks(self.lifecycle.window_audit_store, 'fenced', count=2)
        with self.assertRaises(ProviderDenied):
            self.lifecycle.store.require(generation_context_for(self), now=self.now)

    def test_a_restart_fences_a_generation_with_a_pending_widening(self):
        """Restart has no prior document to compare with; it fences as before."""
        self.apply()
        self.network.start(self.state)
        self.compiled = self.widened()
        self.now += 5
        restarted = NodeHostnameNetwork(self.node, self.lifecycle, clock=lambda: self.now,
                                        open_dns=self.open_dns, open_address=self.open_address)
        self.events.clear()
        self.node.install(self.document(revision=2).encode(), restarted)
        self.assertIn('services-stopped', self.events)

    def test_unchanged_refresh_keeps_generation_and_renews_deadline(self):
        self.apply(ttl=20)
        self.network.start(self.state)
        self.events.clear()
        self.now += 5
        self.apply(revision=2, ttl=30)
        self.assertEqual(self.events, [])
        self.network.renew(self.state)
        binding = self.lifecycle.binding_store.current(self.compiled, owner=self.owner, generation=1, now=self.now)
        self.assertEqual(binding['window_expires_at'], self.now + 30)
        self.open_dns.assert_called_with(self.state, 30_000)

    def test_a_restart_prunes_generations_it_confirmed_absent_and_keeps_the_replay_guard(self):
        """Every start fenced each stored generation again; 1,867 rows took 58 s
        of a 60 s wait (iteration 346, 2026-09-27)."""
        rows = lambda: self.selected_sql(self.lifecycle.store, # noqa: E731
            'SELECT count(*) FROM generations').fetchone()[0]
        self.apply()
        self.network.start(self.state)
        self.assertEqual(rows(), 1)
        restarted = NodeHostnameNetwork(self.node, self.lifecycle, clock=lambda: self.now,
                                        open_dns=self.open_dns, open_address=self.open_address)
        self.node.install(self.document(revision=2).encode(), restarted)
        self.assertEqual(rows(), 0)
        with self.assertRaises(ProviderDenied):
            restarted.start(self.state)
        self.assertEqual(restarted.start({**self.state, 'generation': 2})['state'], 'ready')

    def test_a_generation_whose_cleanup_failed_is_not_pruned(self):
        self.apply()
        self.network.start(self.state)
        self.lifecycle.runtime.adapter.services.conflict = 'services-stopped'
        restarted = NodeHostnameNetwork(self.node, self.lifecycle, clock=lambda: self.now,
                                        open_dns=self.open_dns, open_address=self.open_address)
        with self.assertRaises(ProviderDenied):
            self.node.install(self.document(revision=2).encode(), restarted)
        self.assertEqual(self.selected_sql(self.lifecycle.store, 'SELECT count(*) FROM generations').fetchone()[0], 1)

    def test_partial_cleanup_cannot_acknowledge_or_clear_denial(self):
        self.apply()
        self.network.start(self.state)
        self.lifecycle.runtime.adapter.services.conflict = 'services-stopped'
        NodeNetworkRestrictions(self.node, self.lifecycle).node.require_revision(2)
        self.lifecycle.store.deny_tenant(self.owner['tenant'], 2)
        with self.assertRaises(ProviderDenied):
            self.apply(revision=2, restriction=2)
        with self.assertRaises(ProviderDenied):
            self.node.applied()
        self.assertIsNotNone(self.selected_sql(self.lifecycle.store, 'SELECT 1 FROM node_network_denials').fetchone())

    def test_packet_open_failure_retires_partial_generation(self):
        self.apply()
        self.open_dns.side_effect = OSError('packet installation failed')
        with self.assertRaises(OSError):
            self.network.start(self.state)
        self.assertIn('services-stopped', self.events)
        self.open_dns.side_effect = None
        with self.assertRaises(ProviderDenied):
            self.network.start(self.state)

    def test_expired_or_missing_node_policy_never_opens_packets(self):
        self.apply(ttl=1)
        self.now += 2
        with self.assertRaises(ProviderDenied):
            self.network.start(self.state)
        self.open_dns.assert_not_called()
        document = self.document(revision=2)
        document = replace(document, policies=(replace(document.policies[0], hostname_policy=None),))
        self.node.install(document.encode(), self.network)
        with self.assertRaises(ProviderDenied):
            self.network.start(self.state)
        # A current document whose subject policy has expired is refused, and the log names that bound.
        lapsed = compile_policy({**source(revision=3), 'expires_at': self.now + 1}, public_suffixes=())
        self.node.install(self.document(revision=3, enforced=lapsed).encode(), self.network)
        self.now += 1
        with self.assertLogs('workspaces.hostname_node_network', 'WARNING') as logged:
            with self.assertRaisesRegex(ProviderDenied, 'policy denies access'):
                self.network.start(self.state)
        self.assertIn('mode=team-only evaluated_in=-3 document_expires_in=29 policy_expires_in=0', logged.output[0])

    def test_legacy_schema_and_corrupt_hostname_payload_are_refused(self):
        value = json.loads(self.document().encode())
        value['document']['schema'] = 1
        with self.assertRaises(ProviderDenied):
            NodeAuthorityDocument.decode(canonical(value).encode())
        with self.assertRaises(ProviderDenied):
            replace(self.document().policies[0], hostname_policy=b'{}')

    def test_restriction_during_packet_open_cleans_up_before_returning(self):
        import threading
        self.apply()
        self.open_dns.side_effect = lambda *_: self.node.require_revision(2)
        with self.assertRaises(ProviderDenied):
            self.network.start(self.state)
        self.assertIn('services-stopped', self.events)
        self.window_checks(self.lifecycle.window_audit_store, 'fenced', count=1)

        def run_blocked_start(state, action):
            target_context = generation_context_for(self, state['generation'])
            entered, release = threading.Event(), threading.Event()
            errors, results = [], []
            services = self.lifecycle.runtime.adapter.services
            original_ready = services.ready
            def blocking_ready(context):
                if context['context_digest'] == target_context['context_digest']:
                    entered.set()
                    if not release.wait(2):
                        raise RuntimeError('Test services.ready was not released.')
                return original_ready(context)
            def worker():
                try:
                    results.append(self.network.start(state))
                except Exception as exc:
                    errors.append(exc)
            with mock.patch.object(services, 'ready', side_effect=blocking_ready):
                thread = threading.Thread(target=worker)
                thread.start()
                try:
                    self.assertTrue(entered.wait(2))
                    action()
                finally:
                    release.set()
                    thread.join(2)
            self.assertFalse(thread.is_alive())
            return results, errors

        # (a) Concurrent require_revision during services.ready fences the running
        # generation immediately without blocking and makes the starting generation fail closed.
        self.setUp()
        self.apply(revision=1)
        self.network.start(self.state)
        gen2 = {**self.state, 'generation': 2}
        self.events.clear()
        self.open_dns.reset_mock()
        results, errors = run_blocked_start(
            gen2,
            lambda: NodeNetworkRestrictions(self.node, self.lifecycle).require_revision(2),
        )
        self.assertEqual(results, [])
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], ProviderDenied)
        self.open_dns.assert_not_called()
        self.assertIn('services-stopped', self.events)
        self.window_checks(self.lifecycle.window_audit_store, 'fenced', count=1)
        from .hostname_policy_binding import HostnamePolicyBindingError
        with self.assertRaises(HostnamePolicyBindingError):
            self.lifecycle.binding_store.require_generation_open(owner=self.owner, generation=2)

        # (b) Restriction plus replacement document applied during services.ready still
        # rejects and fences the starting generation.
        self.setUp()
        self.apply(revision=1)
        gen3 = {**self.state, 'generation': 3}
        self.events.clear()
        self.open_dns.reset_mock()
        def restrict_and_replace():
            NodeNetworkRestrictions(self.node, self.lifecycle).require_revision(3)
            self.apply(revision=3, restriction=3)
        results, errors = run_blocked_start(gen3, restrict_and_replace)
        self.assertEqual(results, [])
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], ProviderDenied)
        self.assertEqual(str(errors[0]), 'Node hostname authority changed during start.')
        self.open_dns.assert_not_called()
        self.assertIn('services-stopped', self.events)

        # (c) Subject policy narrowing or shorter document expiry during services.ready
        # fails closed without opening packets.
        for label, change in (
            ('narrow', lambda: self.apply(revision=2, enforced=self.narrower())),
            ('shorter-expiry', lambda: self.apply(revision=2, ttl=15)),
        ):
            with self.subTest(change=label):
                self.setUp()
                self.apply(revision=1, ttl=30)
                gen = {**self.state, 'generation': 4}
                self.events.clear()
                self.open_dns.reset_mock()
                results, errors = run_blocked_start(gen, change)
                self.assertEqual(results, [])
                self.assertEqual(len(errors), 1)
                self.assertIsInstance(errors[0], ProviderDenied)
                self.open_dns.assert_not_called()
                self.assertIn('services-stopped', self.events)

        # (d) Concurrent second start of the same generation fails immediately without
        # fencing the first start, which finishes cleanly.
        self.setUp()
        self.apply(revision=1)
        gen5 = {**self.state, 'generation': 5}
        self.events.clear()
        self.open_dns.reset_mock()
        def duplicate_start():
            with self.assertRaisesRegex(ProviderDenied, 'Node hostname generation start is already active.'):
                self.network.start(gen5)
        results, errors = run_blocked_start(gen5, duplicate_start)
        self.assertEqual(errors, [])
        self.assertEqual(results[0]['state'], 'ready')
        self.open_dns.assert_called_once()
        self.assertNotIn('services-stopped', self.events)

    def test_failed_service_cleanup_still_finalizes_window_audit(self):
        self.apply()
        self.network.start(self.state)
        self.lifecycle.runtime.adapter.services.conflict = 'services-stopped'
        with self.assertRaises(ProviderDenied):
            self.network.fence(self.state)
        self.window_checks(self.lifecycle.window_audit_store, 'fenced', count=1)

    def test_foreign_owner_cannot_use_or_fence_tenant_network(self):
        self.apply()
        foreign = {**self.state, 'owner': {**self.owner, 'tenant': str(uuid4())}}
        for operation in (self.network.start, self.network.renew, self.network.fence):
            with self.assertRaises(ProviderDenied):
                operation(foreign)
        self.open_dns.assert_not_called()

    def test_fence_reads_one_keyed_generation_and_checks_its_owner(self):
        from unittest.mock import patch
        self.apply()
        self.network.start(self.state)
        other_subject = {**self.state, 'owner': {**self.owner, 'subject': str(uuid4())}}
        for state in (other_subject, {**self.state, 'generation': 9}):
            with self.subTest(state=state), self.assertRaises(ProviderDenied):
                self.network.fence(state)
        with patch.object(self.lifecycle.store, 'tenant_contexts',
                          side_effect=AssertionError('fence scanned every generation')):
            self.network.fence(self.state)
