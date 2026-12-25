"""Source-loss qualification orchestration with fake effects, not VM qualification."""
from contextlib import contextmanager
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from fixture_helpers import wait_display_cleared
import published_chat_renewal as renewal
from workspaces.firecracker import LocalWorkspaceStore, Owner, ProviderDenied


class NodeSourceLossFixture:
    """Closed driver calls and independently observed placement/fence results."""
    def __init__(self, *, hidden=True, fenced=True, fresh=True):
        self.hidden, self.fenced, self.fresh = hidden, fenced, fresh
        self.paused = False
        self.events = []
        self.state = {'state': 'running', 'generation': 11}
        self.observations = 0
        publisher = SimpleNamespace(pid=12345, poll=lambda: None)
        processes = {'publisher': publisher}
        self.probe = renewal.NodeChatRenewal(SimpleNamespace(processes=processes), Owner(uuid4(), uuid4(), uuid4()),
            SimpleNamespace(retirement_confirmed=lambda state, generation: self.fenced,
                            guard_socket=lambda state: 'guard-' + str(state['generation'])),
            SimpleNamespace(node_sessions={}), None, store=LocalWorkspaceStore.__new__(LocalWorkspaceStore))
        self.probe.observe = self.observe
        self.store = SimpleNamespace(inspect=lambda owner: dict(self.state))

    def observe(self, driver, store, csrf, *, rounds):
        self.observations += 1
        generation = 11 if self.observations == 1 or not self.fresh else 12
        self.state = {'state': 'running', 'generation': generation}
        self.events.append(('observe', generation))
        return {'generation': generation, 'renewal_sequence': rounds}

    def call(self, action):
        self.events.append((action, self.paused))
        if action == 'connect':
            if self.paused:
                raise AssertionError('Reconnect during source loss.')
            return {'csrf': 'fixture-csrf'}
        if action == 'desktop_status':
            if not self.paused:
                raise AssertionError('Display must clear before publication returns.')
            return {'frame_hidden': self.hidden}
        if action in ('logout', 'release'):
            self.state['state'] = 'stopped'
            return {}
        raise AssertionError('Unexpected driver operation.')

    @contextmanager
    def pause(self, pid):
        if pid != 12345:
            raise AssertionError('Foreign publisher.')
        self.paused = True
        self.state['state'] = 'stopped'
        try:
            yield
        finally:
            self.paused = False

    def run(self):
        report = {}
        with patch.object(renewal, 'paused_process', self.pause):
            self.probe.qualify_node_loss(self, self.store, report)
        return report


class Clock:
    def __init__(self): self.now = 0.0
    def monotonic(self): return self.now
    def sleep(self, seconds): self.now += seconds


class DisplayRetirementWaitTests(TestCase):

    def test_timeout_has_specific_diagnostic_last_status_and_real_cause(self):
        clock = Clock()
        driver = Mock()
        driver.call.return_value = {'frame_hidden': True, 'connect_enabled': False}
        with patch.object(time, 'monotonic', clock.monotonic), \
                patch.object(time, 'sleep', clock.sleep):
            with self.assertRaisesRegex(ProviderDenied, 'Reconnect display.*connect_enabled.*False') as failure:
                wait_display_cleared(driver, timeout=.3, require_connect=True, message='Reconnect display failed.')
        self.assertIsInstance(failure.exception.__cause__, RuntimeError)
        self.assertGreaterEqual(driver.call.call_count, 2)

    def test_node_fence_timeout_uses_real_wait_contract_and_never_reconnects(self):
        clock = Clock()
        fixture = NodeSourceLossFixture(fenced=False)
        with patch.object(time, 'monotonic', clock.monotonic), \
                patch.object(time, 'sleep', clock.sleep):
            with self.assertRaisesRegex(RuntimeError, 'Host service readiness timed out'):
                fixture.run()
        self.assertEqual(fixture.observations, 1)
        self.assertFalse(fixture.paused)

    def test_node_old_generation_is_a_direct_denial(self):
        fixture = NodeSourceLossFixture(fresh=False)
        with self.assertRaisesRegex(ProviderDenied, 'reused a fenced generation'):
            fixture.run()
        self.assertFalse(fixture.paused)

    def test_node_factory_starts_no_legacy_publisher_or_consumer(self):
        fixture = NodeSourceLossFixture()
        before = dict(fixture.probe.experiment.processes)
        with patch('subprocess.Popen', side_effect=AssertionError('Legacy publisher started')):
            fixture.probe.start()
            options = fixture.probe.gateway_options()
        from workspaces.desktop_node_gateway import NodeDesktopGateway
        self.assertIs(options['gateway_class'], NodeDesktopGateway)
        self.assertEqual(fixture.probe.experiment.processes, before)
        self.assertNotIn('desktop-publisher', before)
        self.assertEqual(fixture.events, [])
        # Two owners admitted at once both keep their computer's supervisor entry, and no check of the whole
        # provider root (it takes the provider lock alone) can run while either write is in progress.
        import json
        import threading
        from tempfile import TemporaryDirectory
        probe, first, other = fixture.probe, Owner(uuid4(), uuid4(), uuid4()), Owner(uuid4(), uuid4(), uuid4())
        probe.node_sessions = {'socket': '/node.sock', 'binding': {}, 'server_uid': 0}
        written, raced, checked = renewal.durable_json, [], []
        def admitting_other(path, value):
            if not raced:
                raced.append(threading.Thread(target=probe.admit_owner, args=(other,), daemon=True))
                raced[0].start()
                raced[0].join(0.2)
            with self.assertRaisesRegex(ProviderDenied, 'deadline expired'):
                with probe.store.locked(existing=True, deadline=time.monotonic() + .02):
                    self.fail('A provider check ran during the write')
            checked.append(path)
            written(path, value)
        with TemporaryDirectory() as directory:
            probe.backend.root = probe.store.root = Path(directory)
            (probe.backend.root / 'renewal-config.json').write_text(json.dumps({'supervisor_ids': {}}))
            (probe.backend.root / 'provider.lock').touch(mode=0o600)
            with patch('workspaces.node_authority.NodeAuthorityBinding'), \
                    patch('workspaces.node_authority_runtime.current_company_binding'), \
                    patch.object(renewal, 'durable_json', side_effect=admitting_other):
                probe.admit_owner(first)
                raced[0].join(5)
            kept = json.loads((probe.backend.root / 'renewal-config.json').read_text())['supervisor_ids']
        self.assertEqual(set(kept), {str(first.workspace), str(other.workspace)})
        self.assertEqual(len(checked), 2)
