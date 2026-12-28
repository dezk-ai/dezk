"""ADR 0120: the egress.propose and egress.list host tools and their closed content-effect contract.

These tests check the tool-to-content call shape with a fake; they qualify no boundary.
"""
import json
from unittest import TestCase
from uuid import uuid4

from .egress_tools import (DECLARATIONS, DESTINATION_LIMIT, REASON_LIMIT, RESULT_LIMIT, EgressToolExecutor,
                           egress_host_tools)
from .firecracker import ProviderDenied


PENDING = {'id': str(uuid4()), 'state': 'pending', 'destination': 'example.org'}


class FakeEgressEffect:
    def __init__(self, answer=PENDING, listing=()):
        self.calls = []
        self.answer, self.listing = answer, list(listing) if isinstance(listing, tuple) else listing

    def __call__(self, grant, action, **fields):
        self.calls.append((grant, action, fields))
        return self.answer if action == 'egress.propose' else self.listing


class EgressToolTests(TestCase):
    def setUp(self):
        self.grant = {'run': str(uuid4()), 'owner': {'tenant': str(uuid4()), 'subject': str(uuid4())}}

    def table(self, content):
        return egress_host_tools(EgressToolExecutor(content))

    def call(self, table, name, arguments):
        return table[name]['execute'](self.grant, {}, {'name': name, 'id': str(uuid4()), 'arguments': arguments})

    def test_table_is_reviewed_automation_called_by_the_guest(self):
        table = self.table(FakeEgressEffect())
        self.assertEqual(set(table), {'egress.propose', 'egress.list'})
        self.assertEqual(set(table), set(DECLARATIONS))
        for name, entry in table.items():
            self.assertEqual((entry['action_class'], entry['execution']), ('automation', 'guest-called'))
            parameters = entry['declaration']['function']['parameters']
            self.assertFalse(parameters['additionalProperties'])
            self.assertEqual(entry['declaration']['function']['name'], name)
        propose = table['egress.propose']['declaration']['function']
        self.assertEqual(set(propose['parameters']['properties']), {'destination', 'reason'})
        self.assertEqual(sorted(propose['parameters']['required']), ['destination', 'reason'])
        for phrase in ('one public hostname', ':443', 'IPv4 CIDR', 'tcp', 'port', 'administrator reviews',
                       'grants nothing now', 'pending', 'refused', 'do not retry'):
            self.assertIn(phrase, propose['description'])
        self.assertEqual(table['egress.list']['declaration']['function']['parameters']['properties'], {})
        with self.assertRaises(ProviderDenied):
            egress_host_tools(object())
        with self.assertRaises(ProviderDenied):
            EgressToolExecutor('not callable')


    def test_bad_arguments_are_a_refusal_the_model_reads_and_bad_bindings_are_denied(self):
        content = FakeEgressEffect()
        table = self.table(content)
        for arguments in ({'destination': 'example.org'}, {'reason': 'docs'},
                          {'destination': 'example.org', 'reason': 'docs', 'tenant': str(uuid4())}):
            with self.subTest(arguments=arguments):
                result = json.loads(self.call(table, 'egress.propose', arguments))
                self.assertEqual(result, {'refused': 'invalid-arguments'})
        result = json.loads(self.call(table, 'egress.list', {'subject': str(uuid4())}))
        self.assertEqual(result, {'refused': 'invalid-arguments'})
        with self.assertRaises(ProviderDenied):
            self.call(table, 'egress.propose', 'not a dict')
        for bad in ({'name': 'egress.approve', 'arguments': {}}, {'arguments': {}}, 'egress.propose', None):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                table['egress.propose']['execute'](self.grant, {}, bad)
        for destination, reason in (('x' * (DESTINATION_LIMIT + 1), 'docs'), ('example.org', 'r' * (REASON_LIMIT + 1)),
                                    ('example\x00.org', 'docs'), ('example.org', 'line\nbreak'), ('', 'docs'),
                                    ('example.org', '   '), (7, 'docs'), ('example.org', None)):
            with self.subTest(destination=destination, reason=reason):
                result = json.loads(self.call(table, 'egress.propose', {'destination': destination, 'reason': reason}))
                self.assertEqual(result, {'refused': 'invalid-arguments'})
        self.assertEqual(content.calls, [])  # no effect ran for any of them

    def test_a_closed_refusal_passes_through_and_other_results_are_denied(self):
        for code in ('wildcard', 'no-group', 'unavailable', 'invalid-arguments'):
            table = self.table(FakeEgressEffect(answer={'refused': code}))
            self.assertEqual(json.loads(self.call(table, 'egress.propose', {'destination': '*.example.org',
                                                                            'reason': 'docs'})),
                             {'refused': code})
        listing = [{'id': str(uuid4()), 'state': 'approved', 'destination': 'example.org', 'note': 'ok'}]
        self.assertEqual(json.loads(self.call(self.table(FakeEgressEffect(listing=listing)), 'egress.list', {})),
                         listing)
        for answer in ({'id': 'x', 'state': 'approved', 'destination': 'example.org'}, {'state': 'pending'},
                       {'refused': ''}, {'refused': 7}, [], None, 'pending',
                       {'id': 'x', 'state': 'pending', 'destination': 'example.org', 'tenant': 'y'}):
            with self.subTest(answer=answer), self.assertRaises(ProviderDenied):
                self.call(self.table(FakeEgressEffect(answer=answer)), 'egress.propose',
                          {'destination': 'example.org', 'reason': 'docs'})
        for listing in ({}, [{'id': 'x', 'state': 'pending'}], [None], 'x',
                        [{'id': 'x', 'state': 'pending', 'destination': 'example.org', 'note': 1}],
                        [{'id': str(index), 'state': 'pending', 'destination': 'example.org', 'note': ''}
                         for index in range(33)]):
            with self.subTest(listing=listing), self.assertRaises(ProviderDenied):
                self.call(self.table(FakeEgressEffect(listing=listing)), 'egress.list', {})

    def test_the_result_is_bounded(self):
        big = [{'id': str(uuid4()), 'state': 'pending', 'destination': 'd' * 300, 'note': 'n' * 200}
               for _ in range(32)]
        self.assertGreater(len(json.dumps(big).encode()), RESULT_LIMIT)
        with self.assertRaisesRegex(ProviderDenied, 'too large'):
            self.call(self.table(FakeEgressEffect(listing=big)), 'egress.list', {})
        small = big[:8]
        self.assertLessEqual(len(self.call(self.table(FakeEgressEffect(listing=small)), 'egress.list', {}).encode()),
                             RESULT_LIMIT)
        self._check_egress_hold()

    def _check_egress_hold(self):
        import threading
        from .egress_hold import CallTokenRegistry, EgressHoldCapacityError, EgressHoldQueue
        from .address_egress import GenerationAddressGateway

        registry = CallTokenRegistry()
        token = registry.mint('call-1')
        self.assertTrue(registry.verify('call-1', token))
        self.assertFalse(registry.verify('call-1', token + 'x'))
        self.assertFalse(registry.verify('call-1', 'tökén-non-ascii'))
        self.assertFalse(registry.verify('call-2', token))
        self.assertTrue(registry.revoke('call-1'))
        self.assertFalse(registry.verify('call-1', token))

        for kwargs in ({'hold_timeout': 0}, {'hold_timeout': float('nan')}, {'hold_timeout': -1},
                       {'max_held': 0}, {'max_held_per_call': 0}):
            with self.assertRaises(ValueError):
                EgressHoldQueue(**kwargs)

        # Thread-safe hold/resolve, timeout, capacity limits, and revoke_call.
        seen = []
        ready = threading.Event()
        def record_hold(req):
            seen.append(req)
            ready.set()
        queue = EgressHoldQueue(on_hold=record_hold)
        results = {}
        t_allow = threading.Thread(target=lambda: results.setdefault('allow', queue.hold('c1', 'registry.npmjs.org', 443)))
        t_allow.start()
        self.assertTrue(ready.wait(timeout=2.0))
        self.assertEqual(seen[0].host, 'registry.npmjs.org')
        self.assertTrue(queue.resolve(seen[0].hold_id, allow=True))
        self.assertFalse(queue.resolve(seen[0].hold_id, allow=False))
        t_allow.join(timeout=2.0)
        self.assertTrue(results['allow'])

        ready.clear()
        t_deny = threading.Thread(target=lambda: results.setdefault('deny', queue.hold('c1', 'evil.example', 443)))
        t_deny.start()
        self.assertTrue(ready.wait(timeout=2.0))
        self.assertTrue(queue.resolve(seen[1].hold_id, allow=False))
        t_deny.join(timeout=2.0)
        self.assertFalse(results['deny'])

        timeout_q = EgressHoldQueue(hold_timeout=0.05, max_held=1)
        self.assertFalse(timeout_q.hold('c1', 'slow.example', 443))
        for bad_timeout in (0, -1, float('nan'), float('inf'), True):
            with self.assertRaises(ValueError):
                timeout_q.hold('c1', 'bad.example', 443, timeout=bad_timeout)
        self.assertEqual(timeout_q.pending(), ())
        timeout_q.revoke_call('revoked-before-hold')
        self.assertFalse(timeout_q.hold('revoked-before-hold', 'late.example', 443))

        cap_q = EgressHoldQueue(max_held=3, max_held_per_call=2)
        ev1, ev2, ev3 = threading.Event(), threading.Event(), threading.Event()
        def hold_and_store(key, cid, host, ev):
            cap_q.on_hold = lambda _r: ev.set()
            results[key] = cap_q.hold(cid, host, 443)
        th1 = threading.Thread(target=hold_and_store, args=('t1', 'c1', 'a.example', ev1))
        th1.start(); self.assertTrue(ev1.wait(timeout=2.0))
        th2 = threading.Thread(target=hold_and_store, args=('t2', 'c1', 'b.example', ev2))
        th2.start(); self.assertTrue(ev2.wait(timeout=2.0))
        with self.assertRaises(EgressHoldCapacityError):
            cap_q.hold('c1', 'c.example', 443)
        th3 = threading.Thread(target=hold_and_store, args=('t3', 'c2', 'd.example', ev3))
        th3.start(); self.assertTrue(ev3.wait(timeout=2.0))
        with self.assertRaises(EgressHoldCapacityError):
            cap_q.hold('c3', 'e.example', 443)
        self.assertEqual(cap_q.revoke_call('c1'), 2)
        th1.join(timeout=2.0); th2.join(timeout=2.0)
        self.assertEqual([results['t1'], results['t2']], [False, False])
        cap_q.resolve(cap_q.pending('c2')[0].hold_id, allow=True)
        th3.join(timeout=2.0)
        self.assertTrue(results['t3'])

        # GenerationAddressGateway.handle() consults token_registry & hold_queue only on
        # holdable 'not-granted' denials, requires token_registry, finishes audit on on_hold
        # errors, and re-validates policy/binding after approval.
        reserved_decisions = []
        finished_outcomes = []
        gw = object.__new__(GenerationAddressGateway)
        gw.context = {'owner': {'tenant': 't', 'subject': 's'}, 'generation': 1}
        gw._now = lambda: 100
        gw.policies = type('P', (), {'require': lambda self, ctx, now: {'p': 1}})()
        gw.bindings = type('B', (), {'current': lambda self, p, **kw: {'window': 'w', 'expires_at': 200}})()
        gw.host_addresses = lambda: {'127.0.0.1'}
        gw.audit = type('A', (), {
            'reserve': lambda self, ctx, dec, now: reserved_decisions.append((dec['decision'], dec['reason'])) or len(reserved_decisions),
            'finish': lambda self, att, outcome, bytes_relayed: finished_outcomes.append(outcome),
        })()
        gw.observations = None
        gw.observed = None
        gw.windows = type('W', (), {'consume': lambda self, *a, **kw: None})()
        gw.connection_factory = lambda addr, timeout: (_ for _ in ()).throw(OSError('dial reached'))
        gw.token_registry = CallTokenRegistry()
        valid_tok = gw.token_registry.mint('call-gw')
        held_seen = []
        def auto_allow(req):
            held_seen.append(req)
            gw.hold_queue.resolve(req.hold_id, allow=True)
        gw.hold_queue = EgressHoldQueue(on_hold=auto_allow)
        from unittest import mock
        # Non-holdable deny reasons ('policy-expired', 'platform-denied') never invoke hold_queue.
        with mock.patch('workspaces.address_egress.decide_address', return_value={'decision': 'deny', 'reason': 'policy-expired'}):
            self.assertEqual(gw.handle(None, address='93.184.216.34', port=443, call_id='call-gw', call_token=valid_tok),
                             {'outcome': 'denied', 'bytes': 0})
            self.assertEqual(held_seen, [])
        with mock.patch('workspaces.address_egress.decide_address', return_value={'decision': 'deny', 'reason': 'not-granted'}):
            # Invalid token -> denied without calling hold_queue.
            self.assertEqual(gw.handle(None, address='93.184.216.34', port=443, call_id='call-gw', call_token='bad'),
                             {'outcome': 'denied', 'bytes': 0})
            self.assertEqual(held_seen, [])
            # Valid token -> hold_queue approves, post-wait recheck passes, audited as approved-by-hold.
            self.assertEqual(gw.handle(None, address='93.184.216.34', port=443, call_id='call-gw', call_token=valid_tok),
                             {'outcome': 'connect-failed', 'bytes': 0})
            self.assertEqual(len(held_seen), 1)
            self.assertEqual(reserved_decisions[-1], ('allow', 'approved-by-hold'))
            # platform-denied bypasses hold_queue even with a valid token.
            self.assertEqual(gw.handle(None, address='127.0.0.1', port=443, call_id='call-gw', call_token=valid_tok),
                             {'outcome': 'denied', 'bytes': 0})
            self.assertEqual(len(held_seen), 1)
        # on_hold raising fails closed AND finishes the audit attempt.
        def boom(_req):
            raise RuntimeError('notify down')
        gw.hold_queue = EgressHoldQueue(on_hold=boom)
        before_audit = len(finished_outcomes)
        with mock.patch('workspaces.address_egress.decide_address', return_value={'decision': 'deny', 'reason': 'not-granted'}):
            self.assertEqual(gw.handle(None, address='93.184.216.34', port=443, call_id='call-gw', call_token=valid_tok),
                             {'outcome': 'denied', 'bytes': 0})
        self.assertEqual(finished_outcomes[before_audit:], ['denied'])
        # Post-approval recheck denies if policy became 'policy-expired' while waiting.
        gw.hold_queue = EgressHoldQueue(on_hold=auto_allow)
        with mock.patch('workspaces.address_egress.decide_address', side_effect=[
            {'decision': 'deny', 'reason': 'not-granted'},
            {'decision': 'deny', 'reason': 'policy-expired'},
        ]):
            self.assertEqual(gw.handle(None, address='93.184.216.34', port=443, call_id='call-gw', call_token=valid_tok),
                             {'outcome': 'denied', 'bytes': 0})
        # revoke_call clears token and blocks future holds for that call_id.
        gw.revoke_call('call-gw')
        self.assertFalse(gw.token_registry.verify('call-gw', valid_tok))
        self.assertFalse(gw.hold_queue.hold('call-gw', '93.184.216.34', 443))
        # hold_queue without token_registry is rejected in __init__.
        from .address_egress import AddressEgressError
        valid_cfg = {
            'schema': 1, 'context': {}, 'generation_policy_store': '/p',
            'binding_store': '/b', 'window_audit_store': '/w', 'state_root': '/s',
        }
        with self.assertRaisesRegex(AddressEgressError, 'requires a token registry'):
            GenerationAddressGateway(valid_cfg, hold_queue=EgressHoldQueue())
