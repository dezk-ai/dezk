"""Application authority checks; these do not qualify kernel packet enforcement."""
import hmac
import json
from pathlib import Path
import re
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from .browser_network import (FIXTURE_ROUTE, FIXTURE_SITE, Guardian,
                              address_interception_rules,
                              RULESET, dns_interception_rules,
                              mandatory_routes_checked, namespace_rules,
                              revoke_network_admission)
from .service_rpc import canonical
from .firecracker import ProviderDenied


class GuardianTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.key = b'k'*32
        (self.root/'manifest.key').write_bytes(self.key)
        self.state = {'owner': {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')},
                      'generation': 1, 'state': 'running'}
        self.save(self.state)
        self.guard = Guardian(self.state, self.root, '/unused')

    def save(self, state):
        (self.root/f"{self.state['owner']['workspace']}.json").write_text(json.dumps({
            'state': state, 'mac': hmac.digest(self.key, canonical(state).encode(), 'sha256').hex()}))

    def test_dns_interception_rule_is_bounded_and_closed(self):
        rules = dns_interception_rules(1234)
        self.assertIn("10.77.0.2 timeout 1234ms", rules)
        self.assertIn("10.77.0.53 . 53 timeout 1234ms", rules)
        for invalid in (None, True, 0, -1, 1.5):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                dns_interception_rules(invalid)

    def test_address_interception_rule_is_bounded_and_closed(self):
        rules = address_interception_rules(1234)
        self.assertIn("10.77.0.2 timeout 1234ms", rules)
        for invalid in (None, True, 0, -1, 1.5):
            with self.subTest(invalid=invalid), self.assertRaises(ProviderDenied):
                address_interception_rules(invalid)

    def test_initial_rules_share_the_direct_proxy_boundary(self):
        rules = RULESET
        self.assertIn("set address_clients", rules)
        self.assertIn("meta l4proto tcp redirect to :15001", rules)
        self.assertIn("ip daddr 10.77.0.0/24 return", rules)
        self.assertIn("ip daddr 198.18.0.0/15 return", rules)
        # Note: without a route part the namespace loads the deny-default ruleset unchanged. A
        # route part gives lines by anchor; each must have the closed form of its anchor, and any other answer
        # refuses, so no added line can accept all, flush or delete the ruleset, or change a policy.
        from types import SimpleNamespace
        from testing.edition_test_support import no_extensions
        with no_extensions('tools'):
            self.assertEqual(namespace_rules(), rules)
        self.assertEqual(sorted(set(re.findall(r'redirect to :(\d+)', rules))), ['15001', '15003', '15004'])
        good = {'sets': (' set extra { type ipv4_addr . inet_service; flags timeout; }',),
                'input': (' iifname "tap0" ip saddr 10.77.0.2 ip daddr 10.77.0.1 tcp dport 15009 accept',),
                'prerouting': ('  iifname "tap0" ip saddr 10.77.0.2 ip daddr . tcp dport @extra redirect to :15009',)}

        def composed(answer):
            routes = SimpleNamespace(network_rules=lambda: answer)
            with patch('workspaces.extensions.part', lambda *_: lambda: routes):
                return namespace_rules()
        lines = composed(good).split('\n')
        self.assertEqual([line for line in lines if '15009' not in line and 'extra' not in line], rules.split('\n'))
        self.assertEqual(lines.index(good['input'][0]) + 1,
                         lines.index(' iifname "tap0" ip saddr 10.77.0.2 ip daddr 10.77.0.1 tcp dport 15003 accept'))
        bypasses = [{'input': (' iifname "tap0" accept',)}, {'output': (' flush ruleset',)},
                    {'prerouting': (' delete table inet browser',)},
                    {'input': (good['input'][0] + '\n iifname "tap0" accept',)},
                    {'input': (good['input'][0].replace('15009', '0'),)}, {'input': list(good['input'])},
                    {'sets': (' set sites { type ipv4_addr; flags timeout; }',)},
                    {'prerouting': good['prerouting']}, {'forward': ()}, None]
        for case, answer in enumerate(bypasses):
            with self.subTest(case=case), self.assertRaises(ProviderDenied):
                composed(answer)
        with patch('workspaces.extensions.part', lambda *_: lambda: SimpleNamespace()), \
                self.assertRaises(ProviderDenied):
            namespace_rules()
        # Plain http to synthetic addresses goes to its own listener; port 80 is never bound.
        self.assertIn("ip daddr 198.18.0.0/15 tcp dport 80 redirect to :15003", rules)
        self.assertLess(rules.index("tcp dport 80 redirect"), rules.index("ip daddr 198.18.0.0/15 return"))
        # ADR 0230: the guest reaches the connector route proxy only on its gateway address.
        self.assertIn('ip saddr 10.77.0.2 ip daddr 10.77.0.1 tcp dport 15005 accept', rules)
        self.assertIn('ip daddr 10.77.0.2 ip saddr 10.77.0.1 tcp sport 15005 accept', rules)
        self.assertEqual(rules.count('15005'), 2)
        # A guest without a live DNS lease gets a refusal of each lookup, after the accept rule of a live lease.
        refusal = 'ip daddr 10.77.0.53 udp dport 53 reject with icmp port-unreachable'
        self.assertLess(rules.index('udp dport @dns accept'), rules.index(refusal))
        self.assertIn('ip saddr 10.77.0.53 icmp type destination-unreachable icmp code port-unreachable accept', rules)
        self.assertEqual(rules.count('icmp type'), 1)

    def test_peer_dispatch_stale_window_and_generation_denied(self):
        with self.assertRaises(ProviderDenied):
            self.guard.handle({'action': 'open', 'mode': 'user-interactive'}, 1000)
        with self.assertRaises(ProviderDenied):
            self.guard.handle({'action': 'open', 'mode': 'automated', 'dispatch': 'wrong'}, 0)
        # The private login mode was never reachable and is gone.
        with self.assertRaisesRegex(ProviderDenied, 'Exclusive access window'):
            self.guard.handle({'action': 'open', 'mode': 'private-login'}, 0)
        with patch('workspaces.browser_network.rpc', return_value='event'), patch('workspaces.browser_network.nft'):
            window = self.guard.handle({'action': 'open', 'mode': 'automated', 'dispatch': 'fixture-dispatch'}, 0)
        self.assertTrue(window['active'])
        for request in ({'window': str(uuid4())}, {'generation': 2}):
            with self.assertRaises(ProviderDenied):
                self.guard.handle({'action': 'status', **request}, 0)
        self.save({**self.state, 'generation': 2})
        with self.assertRaises(ProviderDenied):
            self.guard.handle({'action': 'status'}, 0)
        # Note: a journal state that only the lifecycle part names serves as running only with that part;
        # without it, as in the open edition, the guardian refuses it.
        self.save({**self.state, 'state': 'restoring'})
        part = SimpleNamespace(JOURNAL_STATES={'running': ('restoring',), 'asleep': ('hibernated',)})
        for lifecycle in (None, part):
            with self.subTest(part=lifecycle is not None):
                with patch('workspaces.edition.open_tree', return_value=lifecycle is None), \
                        patch('workspaces.firecracker.lifecycle_part', return_value=lifecycle), \
                        patch('workspaces.desktop_node_guardian.channel_records', return_value=None):
                    guard = Guardian(self.state, self.root, '/unused')
                if lifecycle is None:
                    with self.assertRaisesRegex(ProviderDenied, 'Current running authority required'):
                        guard.current()
                else:
                    guard.current()
        # In a commercial tree a missing part (None) or a part that names no tuple of states refuses.
        from .edition import EditionRefused
        from .firecracker import journal_states
        for broken in (None, SimpleNamespace(), SimpleNamespace(JOURNAL_STATES={'running': ['restoring']}),
                       SimpleNamespace(JOURNAL_STATES={'running': ('restoring', 1)})):
            with self.subTest(broken=broken), patch('workspaces.edition.open_tree', return_value=False), \
                    patch('workspaces.firecracker.lifecycle_part', return_value=broken), \
                    self.assertRaisesRegex(EditionRefused, 'names no journal states'):
                journal_states('running')

    def test_watchdog_fences_open_network_when_durable_generation_advances(self):
        with patch('workspaces.browser_network.rpc', return_value='event'), \
                patch('workspaces.browser_network.nft'), patch.object(self.guard, 'fence') as fence:
            self.guard.handle({'action': 'open', 'mode': 'automated',
                               'dispatch': 'fixture-dispatch'}, 0)
            self.save({**self.state, 'generation': 2})
            self.guard.watchdog()
        fence.assert_called_once_with()

    def test_audit_failure_installs_no_packet_grant(self):
        with patch('workspaces.browser_network.rpc', side_effect=ProviderDenied('full')), patch('workspaces.browser_network.nft') as nft:
            with self.assertRaises(ProviderDenied):
                self.guard.handle({'action': 'open', 'mode': 'user-interactive'}, 0)
            nft.assert_not_called()
        self.assertIsNone(self.guard.window)

    def test_mandatory_mediated_destination_has_no_unmediated_window(self):
        guard = Guardian(self.state, self.root, '/unused', mandatory_routes=[FIXTURE_SITE])
        requests = (
            {'action': 'open', 'mode': 'user-interactive'},
            {'action': 'open', 'mode': 'automated', 'dispatch': 'fixture-dispatch'},
            {'action': 'open', 'mode': 'automated', 'dispatch': 'fixture-dispatch',
             'destination': 'allowed.example'},
        )
        with patch('workspaces.browser_network.rpc') as audit, patch('workspaces.browser_network.nft') as nft:
            for request in requests:
                with self.subTest(mode=request['mode']), self.assertRaises(ProviderDenied):
                    guard.handle(request, 0)
        audit.assert_not_called()
        nft.assert_not_called()
        self.assertIsNone(guard.window)

    def test_mandatory_route_denial_is_bound_to_exact_selected_destination(self):
        second = ('tcp', '10.77.0.11', 8080)
        guard = Guardian(self.state, self.root, '/unused',
                         mandatory_routes=[FIXTURE_SITE],
                         route_authority=[FIXTURE_ROUTE, second])
        request = {'action': 'open', 'mode': 'user-interactive',
                   'route': {'protocol': 'tcp', 'address': '10.77.0.11', 'port': 8080}}
        with patch('workspaces.browser_network.rpc', return_value='event'), \
                patch('workspaces.browser_network.nft') as nft:
            window = guard.handle(request, 0)
        self.assertEqual(window['route'], request['route'])
        rules = nft.call_args.args[1]
        self.assertIn('10.77.0.11 . 8080', rules)
        self.assertNotIn('10.77.0.10 . 8080', rules)

    def test_route_selection_requires_exact_host_authority(self):
        second = ('tcp', '10.77.0.11', 8080)
        requests = (
            {'protocol': 'tcp', 'address': '10.77.0.11', 'port': 8081},
            {'protocol': 'tcp', 'address': '10.77.0.12', 'port': 8080},
            {'protocol': 'udp', 'address': '10.77.0.11', 'port': 8080},
            {'protocol': 'tcp', 'address': '10.77.0.11', 'port': 8080, 'host': 'denied.test'},
        )
        with patch('workspaces.browser_network.rpc') as audit, \
                patch('workspaces.browser_network.nft') as nft:
            for route in requests:
                guard = Guardian(self.state, self.root, '/unused',
                                 route_authority=[FIXTURE_ROUTE, second])
                with self.subTest(route=route), self.assertRaises(ProviderDenied):
                    guard.handle({'action': 'open', 'mode': 'user-interactive',
                                  'route': route}, 0)
        audit.assert_not_called()
        nft.assert_not_called()

    def test_second_mandatory_route_does_not_deny_fixture_route(self):
        second = ('tcp', '10.77.0.11', 8080)
        guard = Guardian(self.state, self.root, '/unused',
                         mandatory_routes=[second],
                         route_authority=[FIXTURE_ROUTE, second])
        selected = {'protocol': second[0], 'address': second[1], 'port': second[2]}
        with patch('workspaces.browser_network.rpc') as denied_audit, \
                patch('workspaces.browser_network.nft') as denied_nft:
            with self.assertRaisesRegex(ProviderDenied, 'qualified mediation'):
                guard.handle({'action': 'open', 'mode': 'user-interactive',
                              'route': selected}, 0)
        denied_audit.assert_not_called()
        denied_nft.assert_not_called()
        with patch('workspaces.browser_network.rpc', return_value='event'), \
                patch('workspaces.browser_network.nft') as nft:
            window = guard.handle({'action': 'open', 'mode': 'user-interactive'}, 0)
        self.assertEqual(window['route'],
                         {'protocol': 'tcp', 'address': FIXTURE_SITE[0],
                          'port': FIXTURE_SITE[1]})
        self.assertIn('10.77.0.10 . 8080', nft.call_args.args[1])

    def test_mandatory_route_policy_fails_closed(self):
        for value in ([('10.77.0.10', True)], [('10.77.0.11', 8080)],
                      [('udp', '10.77.0.10', 8080)],
                      [('010.077.0.10', 8080)],
                      [('10.77.0.10', 8080), ('10.77.0.10', 8080)], ['10.77.0.10:8080']):
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                mandatory_routes_checked(value)
        self.assertEqual(mandatory_routes_checked([FIXTURE_SITE]), {FIXTURE_ROUTE})

    def test_revocation_flushes_site_and_dns_authority_atomically(self):
        with patch('workspaces.browser_network.nft') as apply_rules:
            revoke_network_admission(self.state)
        apply_rules.assert_called_once_with(
            self.state,
            'flush set inet browser sites\nflush set inet browser dns\n'
            'flush set inet browser address_clients\n'
            'flush set inet browser hostname_clients\n'
            'flush set ip hostname_dns clients\n',
            timeout=1,
        )

    def test_close_user_window_returns_specific_receipt_without_fencing_generation(self):
        with patch('workspaces.browser_network.rpc', return_value='event'), \
                patch('workspaces.browser_network.nft') as apply_rules:
            opened = self.guard.handle(
                {'action': 'open', 'mode': 'user-interactive'}, 0)
            result = self.guard.handle({
                'action': 'close_window', 'window': opened['window'],
                'generation': self.state['generation'], 'slot': str(uuid4()),
                'kind': 'desktop'}, 0)
        self.assertEqual(result, {
            'scope': 'channel', 'fenced': True, 'owner': self.state['owner'],
            'generation': self.state['generation'], 'slot': result['slot'],
            'kind': 'desktop'})
        self.assertFalse(self.guard.fenced)
        self.assertIsNone(self.guard.window)
        self.assertIn('flush set inet browser sites', apply_rules.call_args_list[-1].args[1])

    def test_close_window_rejects_wrong_peer_mode_window_and_generation(self):
        requests = []
        with patch('workspaces.browser_network.rpc', return_value='event'), \
                patch('workspaces.browser_network.nft'):
            opened = self.guard.handle(
                {'action': 'open', 'mode': 'user-interactive'}, 0)
            requests.extend((
                ({'action': 'close_window', 'window': opened['window'], 'generation': 1,
                  'slot': str(uuid4()), 'kind': 'desktop'}, 1000),
                ({'action': 'close_window', 'window': str(uuid4()), 'generation': 1,
                  'slot': str(uuid4()), 'kind': 'desktop'}, 0),
                ({'action': 'close_window', 'window': opened['window'], 'generation': 2,
                  'slot': str(uuid4()), 'kind': 'desktop'}, 0),
            ))
            for request, uid in requests:
                with self.subTest(request=request, uid=uid), self.assertRaises(ProviderDenied):
                    self.guard.handle(request, uid)
        self.assertEqual(self.guard.window, opened['window'])

    def test_bound_bot_blocks_automated_control_but_allows_desktop_reopen(self):
        slot = str(uuid4())
        with patch('workspaces.browser_network.rpc', return_value='event'), \
                patch('workspaces.browser_network.nft'):
            desktop = self.guard.handle(
                {'action': 'open', 'mode': 'user-interactive'}, 0)
            plain = self.guard.handle({'action': 'status'}, 0)
            bound = self.guard.handle({
                'action': 'bind_bot_channel', 'slot': slot,
                'generation': 1, 'kind': 'bot'}, 0)
            # ADR 0110 (2026-11-14): the bound run shares the member's window and names its dispatch.
            self.assertEqual(bound['window'], desktop['window'])
            shared = self.guard.handle({'action': 'status'}, 0)
            self.assertEqual((plain['dispatch'], 'shared' in plain), (None, False))
            self.assertEqual((shared['shared'], shared['dispatch'], shared['mode']),
                             (True, self.guard.dispatch, 'user-interactive'))
            self.guard.handle({
                'action': 'close_window', 'window': desktop['window'],
                'generation': 1, 'slot': str(uuid4()), 'kind': 'desktop'}, 0)
            for request in (
                    {'action': 'open', 'mode': 'automated',
                     'dispatch': 'fixture-dispatch'},):
                with self.subTest(mode=request['mode']), self.assertRaisesRegex(
                        ProviderDenied, 'Exclusive access window'):
                    self.guard.handle(request, 0)
            reopened = self.guard.handle(
                {'action': 'open', 'mode': 'user-interactive'}, 0)
        self.assertTrue(reopened['active'])

    def test_retirement_requires_root_and_confirmed_fencing(self):
        with patch.object(self.guard, 'fence', side_effect=ProviderDenied('unconfirmed')):
            with self.assertRaises(ProviderDenied):
                self.guard.handle({'action': 'retire'}, 0)
        with patch.object(self.guard, 'fence') as fence:
            for request, uid in (({'action': 'retire'}, 1000), ({'action': 'retire', 'owner': self.state['owner']}, 0)):
                with self.assertRaises(ProviderDenied):
                    self.guard.handle(request, uid)
            fence.assert_not_called()
            self.assertEqual(self.guard.handle({'action': 'retire'}, 0), {'retired': True})
            fence.assert_called_once()

    def test_expiry_and_fence_confirmation(self):
        self.guard.window, self.guard.deadline = str(uuid4()), time.monotonic()-1
        with self.assertRaises(ProviderDenied):
            self.guard.handle({'action': 'status'}, 0)
        with patch('workspaces.browser_network.rpc', return_value='event'), patch('workspaces.browser_network.teardown', side_effect=ProviderDenied('busy')):
            with self.assertRaises(ProviderDenied):
                self.guard.handle({'action': 'revoke'}, 0)
        self.assertFalse(self.guard.fenced)
        with patch('workspaces.browser_network.rpc', side_effect=ProviderDenied('down')), patch('workspaces.browser_network.teardown'):
            self.assertEqual(self.guard.handle({'action': 'revoke'}, 0), {'fenced': True})

    def test_confirmed_revoke_closes_active_route_and_denies_reopen(self):
        with patch('workspaces.browser_network.rpc', return_value='event'), \
                patch('workspaces.browser_network.nft') as nft, \
                patch('workspaces.browser_network.teardown') as teardown:
            opened = self.guard.handle({
                'action': 'open', 'mode': 'automated',
                'dispatch': 'fixture-dispatch'}, 0)
            self.assertEqual(opened['owner'], self.state['owner'])
            self.assertEqual(opened['generation'], self.state['generation'])
            self.assertEqual(self.guard.handle({'action': 'revoke'}, 0),
                             {'fenced': True})
            teardown.assert_called_once_with(self.state)
            with self.assertRaisesRegex(ProviderDenied, 'Generation fenced'):
                self.guard.handle({
                    'action': 'open', 'mode': 'automated',
                    'dispatch': 'fixture-dispatch'}, 0)
            self.assertEqual(nft.call_count, 1)

    def test_expiry_tears_down_before_audit_completion(self):
        observed = []
        self.guard.fence_event = 'pre-reserved-fence'
        with patch('workspaces.browser_network.teardown', side_effect=lambda state: observed.append('fenced')), patch('workspaces.browser_network.rpc', side_effect=lambda *args: observed.append('audit')):
            self.guard.fence()
        self.assertEqual(observed[0], 'fenced')
        self.assertTrue(self.guard.fenced)

    def test_failed_packet_flush_still_kills_compute_and_removes_namespace(self):
        from .browser_network import namespace, teardown
        name = namespace(self.state)
        group = self.root / name.removeprefix('apb-')
        group.mkdir()
        (group / 'cgroup.events').write_text('populated 0')
        calls = []

        def command(*args):
            calls.append(args)
            return name+'\n' if args == ('ip', 'netns', 'list') else ''

        def path(value):
            return self.root if value == '/sys/fs/cgroup/agent-platform-m1' else Path(value)

        with patch('workspaces.browser_network.Path', side_effect=path), patch('workspaces.browser_network.command', side_effect=command), patch('workspaces.browser_network.nft', side_effect=ProviderDenied('missing table')):
            with self.assertRaises(ProviderDenied):
                teardown(self.state)
        self.assertEqual((group / 'cgroup.kill').read_text(), '1')
        self.assertIn(('ip', 'netns', 'del', name), calls)

    def test_desktop_deadline_rejects_invalid_and_bounds_kernel_admission(self):
        for deadline in (None, True, float('nan'), float('inf'), time.monotonic()-1):
            with self.assertRaises(ProviderDenied):
                self.guard.handle({'action': 'open', 'mode': 'user-interactive', 'deadline': deadline}, 0)
        deadline = time.monotonic()+10
        with patch('workspaces.browser_network.rpc', return_value='event'), patch('workspaces.browser_network.nft') as nft:
            window = self.guard.handle({'action': 'open', 'mode': 'user-interactive', 'deadline': deadline}, 0)
        self.assertEqual(window['deadline'], deadline)
        duration = int(nft.call_args.args[1].split('timeout ')[1].split('ms')[0])
        self.assertLessEqual(duration, 9000)
        self.assertEqual(nft.call_args.kwargs['timeout'], 1)

    def test_desktop_cannot_extend_thirty_second_window(self):
        before = time.monotonic()
        with patch('workspaces.browser_network.rpc', return_value='event'), patch('workspaces.browser_network.nft'):
            window = self.guard.handle({'action': 'open', 'mode': 'user-interactive', 'deadline': before+1000}, 0)
        self.assertLessEqual(window['deadline'], time.monotonic()+30)

    def test_old_consumer_authority_configuration_is_refused(self):
        """A guardian takes node authority or none; the old consumer copy is refused."""
        with self.assertRaisesRegex(ProviderDenied, 'Node desktop authority is required'):
            Guardian(self.state, self.root, '/unused', authority_config={
                'store': str(self.root / 'consumer.sqlite'), 'public_key': b'x' * 32,
                'consumer_id': 'supervisor', 'incarnation': str(uuid4()), 'initialize': True})
        self.assertFalse((self.root / 'consumer.sqlite').exists())
        # Only the node world's marker configures guardian hostname egress.
        with self.assertRaisesRegex(ProviderDenied, 'Node network ownership is required'):
            Guardian(self.state, self.root, '/unused', hostname_egress_config={
                'schema': 1, 'context': {}, 'window_audit_store': str(self.root / 'windows')})
        # Note: a commercial tree refuses a guardian without the record part, or with a part whose value is None,
        # and a guardian whose composer is missing never sends the bare outcome fields.
        from .edition import EditionRefused
        # The registry without only the record part, and with that part's loader giving None.
        from . import extensions
        name, real = 'launch_event_records', extensions.registry
        def others(kind, environment):
            # The commercial registry without the record part; an open tree has no commercial registry.
            try:
                return [entry for entry in real(kind, environment).entries() if entry['id'] != name]
            except EditionRefused:
                return []
        def without(kind, environment=None):
            return extensions.Registry(kind, others(kind, environment))
        def giving_none(kind, environment=None):
            return extensions.Registry(kind, [*others(kind, environment), {'id': name, 'value': lambda: None}])
        for registry, refusal in ((without, 'registers no ' + name), (giving_none, name + ' part is malformed')):
            with self.subTest(refusal=refusal), patch('workspaces.edition.open_tree', return_value=False), \
                    patch('workspaces.extensions.registry', registry), self.assertRaisesRegex(EditionRefused, refusal):
                Guardian(self.state, self.root, '/unused')
        with patch('workspaces.edition.open_tree', return_value=False), patch.object(self.guard, 'records', None), \
                self.assertRaises(EditionRefused):
            self.guard.fence_record(0)
