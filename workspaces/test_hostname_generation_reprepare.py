"""A held bot generation whose network the node fenced is not joined again.

Iterations 452 and 455 (2026-10-01): a hostname policy change fenced the
running generation's network, the next turns joined the same guest, and every
fetch timed out resolving until the install restarted. The node world and its
stores are the real ones; the OS drivers, the guest, and the model are fakes.
"""
from dataclasses import replace
import sys
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest import TestCase, mock, skipUnless
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from scripts.chat_host import ChatHost
from testing.controller_admission_test_support import ControllerAdmissionPostgreSQLFixture
from .firecracker import ProviderDenied
from .hostname_node_network import NodeHostnameNetwork
from .hostname_policy import compile_policy, decide
from .node_network_world import NodeNetworkWorld
from . import test_hostname_node_application as fixtures
from testing.hostname_postgresql_test_support import POSTGRES, HostnameParentFixture
from .test_hostname_egress_generation_policy import source
from .test_hostname_egress_supervisor import Component


@skipUnless(POSTGRES, 'Requires private verified-TLS PostgreSQL.')
class HeldGenerationNetworkFenceTests(HostnameParentFixture, ControllerAdmissionPostgreSQLFixture, TestCase):
    document = fixtures.NodeHostnameApplicationTests.document

    def setUp(self):
        self.fresh_controller_admission()
        fixtures.NodeHostnameApplicationTests.setUp(self)
        # The deployment launches its network root in the company's saved
        # mode (demo_runtime require_saved_policy_mode), so a provider fence
        # of a generation the node already pruned names the same mode.
        self.lifecycle = self.selected_world(self.root / 'launched', mode=self.compiled['mode'],
                                             policy_source=lambda c: {}, mapping_capacity=64)
        for store in (self.lifecycle.store, self.lifecycle.binding_store, self.lifecycle.window_audit_store):
            self.addCleanup(store.close)
        self.lifecycle.runtime.adapter.packets = Component(self.events, 'packets')
        self.lifecycle.runtime.adapter.services = Component(self.events, 'services')
        self.network = NodeHostnameNetwork(self.node, self.lifecycle, clock=lambda: self.now,
                                           open_dns=self.open_dns, open_address=self.open_address)
        self.publication = mock.Mock()
        self.publication.current.return_value = self.document().encode()
        self.world = NodeNetworkWorld(self.node, self.lifecycle, self.publication)
        self.world.network = self.network
        self.world.refresh()
        # The guest booted earlier; its provider started the generation's network.
        self.workspace = {'state': 'running', 'generation': 1, 'boot_mode': 'automated', 'owner': self.owner}
        self.world.start(self.trusted(self.workspace))
        self.booted, self.fenced = [], set()
        self.path = self.root / 'admission.db'
        self.queue = self.admission_queue(self.path, eligible=lambda *args: True, generation=lambda owner: 1,
                                          fenced=lambda claim: False)
        self.addCleanup(self.queue.close)
        context = {key: str(uuid4()) for key in ('conversation', 'message', 'bot_version')}
        context.update(statement_version=1, session_digest='a' * 64, permission_revision=1)
        self.queue.enqueue(self.owner, str(uuid4()), context)
        self.claim = self.queue.acquire(self.owner, 'bot')
        host = ChatHost.__new__(ChatHost)
        host.owner = SimpleNamespace(fields=lambda: self.owner)
        host.lock = threading.RLock()
        host.turns = {}
        host.qualify_network = False
        host.model = SimpleNamespace(guest_tools=True, quiescent=mock.Mock(return_value=True))
        host.session, host.released = None, {}
        host.generations = []
        host.queue = lambda: self.admission_queue(self.path, eligible=lambda *args: False,
                                                  generation=lambda owner: 1, fenced=lambda claim: False)
        host.backend = SimpleNamespace(
            hostname_egress=self.world, wait_console=mock.Mock(),
            retirement_confirmed=lambda state, generation: generation in self.fenced)
        host.store = SimpleNamespace(inspect=lambda owner: dict(self.workspace), stop=self.stop, boot=self.boot)
        host.adapter = SimpleNamespace(wait_prepared=mock.Mock())
        self.host = host

    @staticmethod
    def trusted(state):
        return {'owner': state['owner'], 'generation': state['generation']}

    def stop(self, owner, generation):
        # The provider's generation fence includes the world's network fence.
        self.world.fence(self.trusted({**self.workspace, 'generation': generation}))
        self.fenced.add(generation)
        self.workspace.update(state='stopped', last_fenced_generation=generation)

    def boot(self, owner, command, generation, boot_mode):
        # DesktopBackend.start asks the network owner to start the new
        # generation before the guest runs; a refusal fails the boot.
        state = {**self.workspace, 'state': 'running', 'generation': generation + 1, 'boot_mode': boot_mode}
        self.world.start(self.trusted(state))
        self.booted.append(generation)
        self.workspace = state
        return dict(state)

    def turn(self):
        with mock.patch('workspaces.computer_host.guest_console_python'):
            return self.host.prepare({**self.claim, 'slot': str(uuid4())})

    def publish(self, compiled, revision, **kwargs):
        self.compiled = compiled
        self.now += 5
        self.publication.current.return_value = self.document(revision=revision, **kwargs).encode()
        self.world.refresh()

    def installed(self, generation):
        return self.lifecycle.store.require(
            fixtures.generation_context_for(self, generation), now=self.now)

    def wider(self, revision=2):
        value = source(revision=revision)
        value['teams'][0]['grants'].append({'hostname': 'added.example.com', 'protocol': 'https',
                                            'ports': [443], 'starts_at': None, 'expires_at': None})
        return compile_policy(value, public_suffixes=())

    def test_a_pure_widening_is_adopted_by_the_next_turn_in_the_same_generation(self):
        """ADR 0120 test 9 on the dispatch path, as amended by ADR 0121: the
        admitted generation is not fenced and not widened while its run is
        admitted; the next turn adopts the wider policy in the same
        generation, and no fresh workspace generation boots."""
        self.assertEqual(self.turn(), 1)
        self.assertEqual(self.host.session['generation'], 1)
        narrow = self.installed(1)
        self.events.clear()
        self.publish(self.wider(), 2)
        self.assertEqual(self.events, [])
        self.assertIn((self.owner['workspace'], 1), self.world.states)
        self.assertEqual(self.installed(1), narrow)
        with self.assertLogs('scripts.chat_host', level='WARNING') as logs:
            generation = self.turn()
        self.assertIn('Bot network widened in place: generation=1', '\n'.join(logs.output))
        self.assertNotIn('network-fenced', '\n'.join(logs.output))
        self.assertEqual((generation, self.booted, self.fenced), (1, [], set()))
        self.assertEqual(self.events, [])
        wider = self.installed(1)
        self.assertEqual(wider['digest'], self.compiled['digest'])
        self.assertEqual(decide(wider, hostname='added.example.com', protocol='https', port=443,
                                at=self.now)['decision'], 'allow')
        self.window_checks(self.lifecycle.window_audit_store, 'active', digests=[narrow['digest'], wider['digest']])
        # The adopted generation keeps renewing, and the turn after joins it.
        self.publication.current.return_value = self.document(revision=3).encode()
        self.world.refresh()
        self.assertEqual(self.turn(), 1)
        self.assertEqual(self.booted, [])

    def test_a_mixed_change_fences_the_held_generation_and_the_next_turn_boots_a_fresh_one(self):
        """A change that adds one hostname and removes another is not a pure
        widening: the fence and the re-prepare are unchanged."""
        self.assertEqual(self.turn(), 1)
        narrow = self.installed(1)
        value = source(revision=2)
        value['teams'][0]['grants'] = [{'hostname': 'added.example.com', 'protocol': 'https',
                                        'ports': [443], 'starts_at': None, 'expires_at': None}]
        self.events.clear()
        self.publish(compile_policy(value, public_suffixes=()), 2)
        self.assertIn('services-stopped', self.events)
        self.assertNotIn((self.owner['workspace'], 1), self.world.states)
        with self.assertRaises(ProviderDenied):
            self.installed(1)
        with self.assertLogs('scripts.chat_host', level='WARNING') as logs:
            generation = self.turn()
        self.assertIn('generation=1 reason=network-fenced', '\n'.join(logs.output))
        self.assertEqual((generation, self.booted, self.fenced), (2, [1], {1}))
        self.assertEqual(self.host.session['generation'], 2)
        changed = self.installed(2)
        self.assertEqual(changed['digest'], self.compiled['digest'])
        self.assertEqual(decide(changed, hostname='portal.example.com', protocol='https', port=443,
                                at=self.now)['decision'], 'deny')
        self.window_checks(self.lifecycle.window_audit_store, 'fenced then active', digests=[narrow['digest'], changed['digest']])

    def test_a_failed_adoption_fences_and_the_turn_boots_a_fresh_generation(self):
        self.turn()
        self.publish(self.wider(), 2)
        with mock.patch.object(self.lifecycle.window_audit_store, 'succeed',
                               side_effect=ProviderDenied('unavailable')):
            with self.assertLogs('scripts.chat_host', level='WARNING') as logs:
                generation = self.turn()
        output = '\n'.join(logs.output)
        self.assertIn('Bot network adoption refused: generation=1', output)
        self.assertIn('generation=1 reason=network-fenced', output)
        self.assertEqual((generation, self.booted), (2, [1]))
        self.assertEqual(self.installed(2)['digest'], self.compiled['digest'])


    def test_a_missing_policy_boots_an_offline_generation_once(self):
        """A missing hostname policy permits an offline guest without packet
        grants (ADR 0067); the offline generation is joined, not rebooted."""
        self.turn()
        document = self.document(revision=2)
        self.now += 5
        self.publication.current.return_value = replace(
            document, policies=(replace(document.policies[0], hostname_policy=None),)).encode()
        self.world.refresh()
        self.open_dns.reset_mock()
        self.assertEqual(self.turn(), 2)
        self.open_dns.assert_not_called()
        self.assertIn((self.owner['workspace'], 2), self.world.offline)
        self.assertEqual((self.turn(), self.booted), (2, [1]))

    def test_a_coexisting_or_legacy_network_owner_never_reports_a_fence(self):
        for owner in (None, SimpleNamespace(), SimpleNamespace(policy_expiry=mock.Mock(
                side_effect=ProviderDenied('unavailable'))),
                SimpleNamespace(policy_expiry=lambda state, now: None)):
            self.host.backend.hostname_egress = owner
            self.assertFalse(self.host.network_fenced(dict(self.workspace)))
        self.host.backend.hostname_egress = self.world
        self.assertFalse(self.host.network_fenced(dict(self.workspace)))
