"""Recovery guards with real durable state and explicit fake host adapters."""
import asyncio
from contextlib import closing
import json
import logging
import os
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from uuid import UUID, uuid4, uuid5

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from scripts.chat_host import ChatHost, HostTurn
from testing.controller_admission_test_support import ControllerAdmissionPostgreSQLFixture
from testing.edition_test_support import open_edition
from .desktop_provider import DesktopBackend
from .firecracker import ProviderDenied
from .denials import DiagnosticDenied, RecoverableProviderTimeout
from .dispatch_queue import WorkspaceAdmission
from .test_local_model import fake_host_gate
from .model_worker_state import model_quiescent, worker_lease


class WorkerStateTests(TestCase):
    def test_active_worker_and_uncertain_compute_prevent_quiescence(self):
        with TemporaryDirectory() as root:
            worker, path = Path(root) / 'worker.lock', Path(root) / 'host.db'
            gate = fake_host_gate(path, create=True)
            self.addCleanup(gate.close)
            self.assertTrue(model_quiescent(worker, path, os.getuid(), gate_records=gate.records))
            with worker_lease(worker):
                self.assertFalse(model_quiescent(worker, path, os.getuid(), gate_records=gate.records))
            self.assertTrue(model_quiescent(worker, path, os.getuid(), gate_records=gate.records))
            gate.acquire()
            gate.attempted()
            gate.release()
            self.assertFalse(model_quiescent(worker, path, os.getuid(), gate_records=gate.records))
            self.assertEqual(gate.records.read_busy(), 1)
            path.unlink()
            self.assertFalse(model_quiescent(worker, path, os.getuid(), gate_records=gate.records))

    def test_foreign_and_symlinked_worker_state_deny(self):
        with TemporaryDirectory() as root:
            worker, path = Path(root) / 'worker.lock', Path(root) / 'host.db'
            gate = fake_host_gate(path, create=True)
            self.addCleanup(gate.close)
            worker.symlink_to(path)
            self.assertFalse(model_quiescent(worker, path, os.getuid(), gate_records=gate.records))
            self.assertFalse(model_quiescent(worker, path, os.getuid() + 1, gate_records=gate.records))


class ChatRecoveryTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    def setUp(self):
        self.fresh_controller_admission()
        self.reuse_controller_connections()
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'admission.db'
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.run = str(uuid4())
        context = {key: str(uuid4()) for key in ('conversation', 'message', 'bot_version')}
        context.update(statement_version=1, session_digest='a' * 64, permission_revision=1)
        self.fenced = False
        self.queue = self.admission_queue(self.path, eligible=lambda *args: True, generation=lambda owner: 1,
            fenced=lambda claim: self.fenced)
        self.addCleanup(self.queue.close)
        self.queue.enqueue(self.owner, self.run, context)
        self.claim = self.queue.acquire(self.owner, 'bot')
        self.host = ChatHost.__new__(ChatHost)
        self.host.controller = self.controller_source(self.path)
        self.host.owner = SimpleNamespace(fields=lambda: self.owner)
        self.host.path = self.path
        self.host.lock = threading.RLock()
        self.host.turns = {}  # Fresh process has no in-memory turn state.
        self.host.qualify_network = True
        self.host.targets = {role: {'socket': role, 'uid': 0} for role in ('dispatcher', 'broker', 'content', 'custody')}
        # The host retires a run at the one shared node dispatch service.
        self.host.node_dispatch = SimpleNamespace(path='dispatcher', server_uid=0)
        self.host.queue = lambda: self.admission_queue(self.path, eligible=lambda *args: False,
            generation=lambda owner: 1, fenced=lambda claim: self.fenced)
        self.host.model = SimpleNamespace(quiescent=Mock(return_value=True))
        self.host.session, self.host.released = None, {}
        self.host.wake_checked = 0.0
        self.host.generations = []
        def stop(*args):
            self.fenced = True
        self.host.store = SimpleNamespace(inspect=lambda owner: {'generation': 1}, stop=Mock(side_effect=stop))


    def test_partial_boot_requires_recovery_before_guest_operations(self):
        self.host.store.inspect = lambda owner: {'state': 'starting', 'generation': 5}
        with self.assertRaisesRegex(ProviderDenied, 'recovery is required'):
            self.host.prepare(self.claim)

    def test_coexisting_bot_prepares_inside_active_desktop_generation(self):
        state = {
            'state': 'running', 'generation': 1, 'boot_mode': 'desktop',
            'owner': self.owner,
        }
        self.host.store = SimpleNamespace(
            inspect=Mock(return_value=state), stop=Mock(), boot=Mock())
        self.host.backend = SimpleNamespace(
            guard_socket=Mock(return_value='/guard.sock'), wait_console=Mock())
        self.host.model = SimpleNamespace(guest_tools=False)
        self.host.qualify_network = False
        claim = {**self.claim, 'channel_class': 'coexisting'}
        status = {
            'active': True, 'mode': 'user-interactive',
            'owner': self.owner, 'generation': 1,
        }
        with patch('scripts.chat_host.rpc', return_value=status), patch(
                'workspaces.computer_host.guest_console_python') as guest_python:
            self.assertEqual(self.host.prepare(claim), 1)
        self.host.store.stop.assert_not_called()
        self.host.store.boot.assert_not_called()
        self.assertEqual(guest_python.call_count, 2)
        self.host.backend.wait_console.assert_called_once()

    def test_a_window_that_is_not_the_members_desktop_cannot_prepare_coexisting_bot(self):
        state = {
            'state': 'running', 'generation': 1, 'boot_mode': 'desktop',
            'owner': self.owner,
        }
        self.host.store = SimpleNamespace(
            inspect=Mock(return_value=state), stop=Mock(), boot=Mock())
        self.host.backend = SimpleNamespace(guard_socket=Mock(return_value='/guard.sock'))
        claim = {**self.claim, 'channel_class': 'coexisting'}
        status = {
            'active': True, 'mode': 'automated',
            'owner': self.owner, 'generation': 1,
        }
        with patch('scripts.chat_host.rpc', return_value=status), self.assertRaisesRegex(
                ProviderDenied, 'unavailable'):
            self.host.prepare(claim)
        self.host.store.stop.assert_not_called()
        self.host.store.boot.assert_not_called()

    def test_coexisting_bot_cleanup_retires_only_its_channel(self):
        path = Path(self.directory.name) / 'coexisting.db'
        self.fresh_controller_admission()
        queue = self.admission_queue(
            path, eligible=lambda *args: True, generation=lambda owner: 1,
            fenced=self.host.fenced, coexisting=lambda claim: True,
            coexisting_use=lambda claim: True)
        context = {
            key: str(uuid4()) for key in ('conversation', 'message', 'bot_version')
        }
        context.update(
            statement_version=1, session_digest='b' * 64,
            permission_revision=1)
        turn = str(uuid4())
        queue.enqueue(self.owner, turn, context)
        desktop = queue.acquire(self.owner, 'desktop')
        claim = queue.acquire(self.owner, 'bot')
        queue.close()
        self.host.path = path
        self.host.store = SimpleNamespace(
            stop=Mock(), inspect=Mock(return_value={
                'state': 'running', 'owner': self.owner, 'generation': 1}))
        self.host.backend = SimpleNamespace(guard_socket=Mock(return_value='/guard.sock'))
        self.host.queue = lambda: self.admission_queue(
            path, eligible=lambda *args: False, generation=lambda owner: 1,
            fenced=self.host.fenced)
        order = []
        self.host.model.quiescent = Mock(side_effect=lambda owner, run: (
            order.append('model-quiescent'), True)[1])
        def response(target, request, **kwargs):
            if request['action'] == 'close_bot_channel':
                order.append('guardian-receipt')
                return {'slot': claim['slot'], 'generation': 1,
                        'kind': 'bot', 'fenced': True}
            order.append('broker-retired')
            return True
        with patch('scripts.chat_host.rpc', side_effect=response):
            self.host.stop(claim)
        queue = self.host.queue()
        try:
            queue.retire(self.owner, claim['slot'])
            self.assertEqual(queue.channel(self.owner, 'desktop')['slot'], desktop['slot'])
            self.assertIsNone(queue.channel(self.owner, 'bot'))
        finally:
            queue.close()
        self.host.store.stop.assert_not_called()
        self.assertEqual(order[-1], 'guardian-receipt')
        self.assertEqual(order.count('broker-retired'), 1)  # the one node dispatch target
        self.assertLess(order.index('model-quiescent'), order.index('guardian-receipt'))

    def initial_desktop(self):
        from .firecracker import LocalWorkspaceStore, Owner
        from .test_firecracker import SimulatedHost
        backend = SimulatedHost()
        backend.retirement_confirmed = lambda state, generation: (
            generation <= state.get('last_fenced_generation', 0)
            and not backend.running({**state, 'generation': generation}))
        backend.wait_console = Mock()
        owner = Owner(*(UUID(self.owner[key]) for key in ('tenant', 'subject', 'workspace')))
        store = LocalWorkspaceStore(Path(self.directory.name) / 'provider', backend)
        store.provision(owner, uuid4())
        store.boot(owner, uuid4(), 0)
        self.host.owner, self.host.store, self.host.backend = owner, store, backend
        self.host.adapter = SimpleNamespace(wait_prepared=Mock())
        self.host.generations = []
        self.host.qualify_network = False
        return store, backend, owner

    def test_admitted_bot_retires_initial_desktop_before_fresh_automated_boot(self):
        store, backend, owner = self.initial_desktop()
        self.queue.current_generation = lambda unused: store.inspect(owner)['generation']
        self.host.adapter.wait_prepared.side_effect = lambda unused, state, **kw: (
            self.assertEqual(state['state'], 'stopped'),
            self.assertTrue(backend.retirement_confirmed(state, 1)))
        with patch('workspaces.computer_host.guest_console_python'):
            prepared = self.queue.prepare(
                self.claim, self.host.prepare, previous_fenced=self.host.previous_fenced)
        state = store.inspect(owner)
        self.assertEqual(prepared['generation'], 3)
        self.assertEqual(state['boot_mode'], 'automated')
        self.assertEqual(state['last_command'], str(self.host.preparation_command(self.claim)))
        self.assertEqual(backend.live, {(self.owner['workspace'], 3)})
        self.host.adapter.wait_prepared.assert_called_once()


    def test_canceled_initial_bot_cannot_retire_desktop(self):
        store, backend, owner = self.initial_desktop()
        self.queue.cancel(self.owner, self.run)
        with self.assertRaisesRegex(ProviderDenied, 'not owned by this bot admission'):
            self.host.prepare(self.claim)
        self.assertTrue(backend.running(store.inspect(owner)))
        self.host.adapter.wait_prepared.assert_not_called()


    def test_initial_desktop_unconfirmed_retirement_never_boots_bot(self):
        store, backend, owner = self.initial_desktop()
        backend.retirement_confirmed = lambda *args: False
        with patch('workspaces.computer_host.guest_console_python') as guest:
            with self.assertRaisesRegex(ProviderDenied, 'retirement remains unconfirmed'):
                self.host.prepare(self.claim)
            guest.assert_not_called()
        self.assertEqual(store.inspect(owner)['generation'], 2)
        self.assertEqual(store.inspect(owner)['state'], 'stopped')
        self.host.adapter.wait_prepared.assert_not_called()
        self.assertFalse(backend.live)


    def test_settled_provider_timeout_releases_only_the_matching_held_generation(self):
        self.host.model.guest_tools = True
        self.host.session = {'generation': 1, 'idle_since': 0.0}
        self.host.host_turn(self.claim).channel = Mock()
        self.host.retain_provider_timeout(self.claim, DiagnosticDenied('provider-unreachable'))
        self.assertFalse(self.host.turn_of(self.claim).completed)
        self.host.retain_provider_timeout({**self.claim, 'generation': 2}, RecoverableProviderTimeout())
        self.assertFalse(self.host.turn_of(self.claim).completed)
        self.host.retain_provider_timeout(self.claim, RecoverableProviderTimeout())
        self.assertTrue(self.host.turn_of(self.claim).completed)
        with patch('scripts.chat_host.rpc', return_value=True):
            self.host.stop(self.claim)
        self.host.store.stop.assert_not_called()
        self.assertFalse(self.fenced)
        self.assertEqual(self.host.released[self.run], 1)
        # ADR 0300: while another turn runs, a turn that ended without completing is released, not fenced,
        # and the computer is not idle until the last turn ends.
        self.host.released.clear()
        idle = self.host.session['idle_since']
        self.host.turn_threads = {str(uuid4()): Mock()}
        self.assertFalse(self.host.host_turn(self.claim).completed)
        with patch('scripts.chat_host.rpc', return_value=True):
            self.host.stop(self.claim)
        self.host.store.stop.assert_not_called()
        self.assertEqual((self.host.released[self.run], self.host.session['idle_since'], self.fenced), (1, idle, False))
        # ADR 0316: a later attempt's slot is its own run. While its turn runs, the tick does not reconcile
        # the slot under it, and the turn is not another turn of its own slot (2026-12-20).
        own, dispatcher = str(uuid4()), Mock()
        held = Mock(channels=Mock(return_value={'bot': {'kind': 'bot', 'slot': self.claim['slot']}}))
        self.host.host_turn(self.claim).turn = own
        for threads, calls in (({own: Mock()}, 0), ({}, 1)):
            self.host.turn_threads = threads
            self.host.reconcile_others(Mock(return_value=dispatcher), held)
            self.assertEqual((dispatcher.reconcile.call_count, self.host.other_turns(self.claim['slot'])), (calls, []))
        self.host.host_turn(self.claim).turn = None
        self.host.model.quiescent.return_value = True
        with patch('scripts.chat_host.rpc', side_effect=ProviderDenied('lost consumer')), self.assertRaises(ProviderDenied):
            self.host.stop(self.claim)
        self.assertEqual(self.queue.workspace(self.owner)['slot'], self.run)


    def test_this_runs_start_boot_above_a_fenced_target_is_the_recovered_workspace(self):
        # ADR 0043: the start fenced the crashed run's bot generation (1) and
        # booted its own desktop (2) before this host's recovery ran. The slot
        # is reconciled: every grant retired, the fenced target left as it is,
        # and the successor untouched. Only this run's own start boot counts,
        # and only above a target that was in fact fenced.
        self.fenced = True
        self.host.generations = [{'generation': 2, 'state': 'running'}]
        self.host.store.inspect = lambda owner: {'state': 'running', 'generation': 2, 'last_fenced_generation': 0}
        with patch('scripts.chat_host.rpc', return_value=True), self.assertRaises(ProviderDenied) as denied:
            self.host.stop(self.claim)
        self.assertEqual(str(denied.exception.__cause__), 'Unbound successor requires workspace recovery.')
        self.host.generations = [{'generation': 3, 'state': 'running'}]
        self.host.store.inspect = lambda owner: {'state': 'running', 'generation': 2, 'last_fenced_generation': 1}
        with patch('scripts.chat_host.rpc', return_value=True), self.assertRaises(ProviderDenied) as denied:
            self.host.stop(self.claim)
        self.assertEqual(str(denied.exception.__cause__), 'Unbound successor requires workspace recovery.')
        self.host.generations = [{'generation': 2, 'state': 'running'}]
        with patch('scripts.chat_host.rpc', return_value=True) as rpc:
            self.host.stop(self.claim)
        self.host.store.stop.assert_not_called()
        self.assertEqual(rpc.call_count, 1)  # the one node dispatch target
        self.queue.retire(self.owner, self.run)
        self.assertIsNone(self.queue.workspace(self.owner)['slot'])


    def test_stale_or_conflicting_same_slot_generation_cannot_fence_replacement(self):
        self.controller_execute(
            'UPDATE controller_execution.workspaces SET generation=2 WHERE store=%s AND workspace=%s',
            (self.controller_store, self.owner['workspace']))
        for generation in (1, 3):
            with self.subTest(generation=generation):
                with patch('scripts.chat_host.rpc') as rpc, self.assertRaises(ProviderDenied):
                    self.host.stop({**self.claim, 'generation': generation})
                rpc.assert_not_called()
        self.host.store.stop.assert_not_called()
        self.assertEqual(self.queue.workspace(self.owner)['slot'], self.run)
        self.assertEqual(self.queue.workspace(self.owner)['generation'], 2)
        # ADR 0243: a deferred claim one above a stopped journal has no guest.
        # The host retires it with no stop and names the generation to restore.
        self.host.backend = SimpleNamespace(retirement_confirmed=Mock(return_value=True))
        stopped = {'state': 'stopped', 'generation': 2, 'last_fenced_generation': 1}
        self.host.store.inspect = lambda owner: stopped
        claim = {**self.claim, 'generation': 3}
        self.controller_execute(
            'UPDATE controller_execution.workspaces SET generation=3 WHERE store=%s AND workspace=%s',
            (self.controller_store, self.owner['workspace']))
        # The host defers only when the model agrees and the computer is free.
        # A room turn defers as any other turn; its fresh workspace was fenced unstarted.
        self.host.turns = {}
        self.host.room_turn = True
        self.host.model.defers = Mock(side_effect=KeyError('message'))
        self.assertIsNone(self.host.defer({**self.claim, 'generation': 1}))  # an ordinary turn
        self.host.model.defers = lambda value: True
        self.host.backend.ROOT_SHA = DesktopBackend.ROOT_SHA
        # A deferred turn takes its guest features from the pinned image. A computer whose next boot selects
        # a different image starts with its computer; a size label does not make a different image.
        from .desktop_provider import desktop_image_revision
        pinned = desktop_image_revision(DesktopBackend.ROOT_SHA, DesktopBackend.KERNEL_SHA)
        self.host.backend.image_revision = pinned
        self.host.backend.boot_image_for = lambda state: desktop_image_revision('a' * 64, DesktopBackend.KERNEL_SHA)
        self.assertIsNone(self.host.defer({**self.claim, 'generation': 1}))
        self.assertEqual(self.host.turns, {})
        self.host.backend.boot_image_for = lambda state: pinned + ':resource-large-adr0139'
        # A turn that already waited for its computer does not begin with none.
        waited = {**self.claim, 'generation': 1, 'context': {'message': 'm'}}
        self.host.turn_waits = {'m': {'boots': True}}
        self.assertIsNone(self.host.defer(waited))
        self.host.turn_waits = {}
        self.assertEqual(self.host.defer({**self.claim, 'generation': 1}), 3)
        self.assertEqual(self.host.generation(self.owner), 3)
        self.assertIsNone(self.host.defer(claim))  # one deferred turn at a time
        deferred = self.host.turns[claim['slot']]  # ADR 0300: the host state of the turn that deferred
        deferred.window = {'window': None, 'deadline': 1, 'window_deadline': 1}
        self.assertTrue(self.host.current(claim))
        deferred.deferred['attaching'] = True
        # The boot of this turn holds the journal's lock, so a grant renewal does not wait for it.
        with patch.object(self.host.computer, 'inspect', side_effect=AssertionError('waits for the boot')):
            self.assertTrue(self.host.current(claim))
        with self.assertRaisesRegex(ProviderDenied, 'still in progress'):
            self.host.stop(claim)
        self.assertFalse(self.host.unbooted(claim, stopped))
        self.host.store.stop.assert_not_called()
        deferred.deferred['attaching'] = False
        # One byte from the worker boots through attach, and the channel moves as a descriptor.
        guest, peer = socket.socketpair()
        self.addCleanup(peer.close)

        def attach(value):
            self.assertTrue(deferred.deferred['attaching'])
            deferred.channel = guest
        deferred.run = SimpleNamespace(retired=False, authorize=Mock())
        self.host.dispatch_broker = Mock(return_value=SimpleNamespace(attach=attach))
        self.host.close_dispatcher = Mock()
        worker, control = socket.socketpair()
        self.addCleanup(worker.close)
        worker.sendall(b'A')
        # The boot waits for startup capacity before it is admitted.
        from .firecracker import StartupCapacityUnavailable
        capacity = self.host.store.check_startup_capacity = Mock(side_effect=[StartupCapacityUnavailable('busy'), None])
        with patch('scripts.chat_host.time.sleep') as slept:
            self.host.serve_attach(claim, control)
        self.assertEqual((capacity.call_count, slept.call_count), (2, 1))
        answer, descriptors, _flags, _address = socket.recv_fds(worker, 1, 1)
        self.assertEqual((answer, len(descriptors)), (b'K', 1))
        os.close(descriptors[0])
        self.assertFalse(deferred.deferred['attaching'])
        # Staging 2026-11-17: a refused browser binding leaves the run without browser tools, and the
        # deferred turn still reaches its guest.
        kept = (deferred.deferred, deferred.run)
        deferred.run = SimpleNamespace(bind_browser=Mock(side_effect=ProviderDenied(
            'Completed selected hostname enrollment required.')))
        # A grant renewal while the window opens: the guardian has no window yet, and the turn is still current.
        renewed = []
        with patch.object(self.host.computer, 'inspect',
                          return_value={'generation': claim['generation'], 'state': 'running'}), \
                patch.object(self.host.computer, 'window', side_effect=ProviderDenied('No window.')), \
                patch.object(self.host, 'open_turn_window',
                             side_effect=lambda *args: renewed.append(self.host.current(claim))), \
                patch.object(self.host, 'turn_run_seconds', return_value=60), \
                patch.object(self.host, 'browser_turn', return_value={'browser': {}}), \
                patch.object(self.host, 'connect_guest') as connected, \
                self.assertLogs('scripts.chat_host', level='WARNING') as refused_browser:
            self.host.connect_deferred(claim)
        connected.assert_called_once()
        self.assertEqual((renewed, deferred.deferred), ([True], None))
        self.assertIn('Deferred browser tools refused', refused_browser.output[0])
        deferred.deferred, deferred.run = kept
        worker, control = socket.socketpair()
        self.addCleanup(worker.close)
        deferred.run.retired = True  # A retired run starts no computer.
        # The worker reads the refusal as its own code, not the general refusal.
        server = threading.Thread(target=self.host.serve_attach, args=(claim, control))
        server.start()
        from workspaces.bot_channel import guest_attach
        from workspaces.denials import DiagnosticDenied
        with self.assertRaises(DiagnosticDenied) as refused:
            asyncio.run(guest_attach(worker, timeout=5))
        server.join(5)
        self.assertEqual(refused.exception.diagnostic, {'code': 'computer-not-started', 'stage': 'host'})
        self.host.dispatch_broker.assert_called_once()
        # A boot that a member's cancel refused names the turn's end with that cancel.
        self.assertFalse(deferred.attach_canceled)
        deferred.run.retired = False
        self.host.dispatch_broker = Mock(side_effect=ProviderDenied('Workspace preparation no longer admitted.'))
        self.queue.cancel(self.owner, self.run, participant=True)
        worker, control = socket.socketpair()
        self.addCleanup(worker.close)
        worker.sendall(b'A')
        capacity.side_effect = StartupCapacityUnavailable('busy')  # The cancel also ends the wait for capacity.
        self.host.serve_attach(claim, control)
        self.assertEqual(capacity.call_count, 3)
        self.assertEqual(worker.recv(1), b'N')
        self.assertTrue(deferred.attach_canceled)
        # A cancel during a model round ends as that cancel, with or without a computer.
        self.assertTrue(self.host.canceled_by_member(self.queue, claim))
        self.assertFalse(self.host.canceled_by_member(self.queue, {**claim, 'slot': str(uuid4())}))
        # The worker that the Stop ended is settled as the cancel, with no failure line, traceback,
        # stored failure or failure count; any other failure is recorded and logged as before.
        from workspaces.denials import DiagnosticDenied
        ended_by_stop = DiagnosticDenied('outcome-unconfirmed')
        ended_by_stop.worker_failure = 'Model worker failed: code=outcome-unconfirmed stage=model-rounds'
        self.host.failures, settled_state = [], (deferred.completed, deferred.attach_canceled)
        with self.assertLogs('scripts.chat_host', 'INFO') as logged:
            self.assertEqual(self.host.settle_failed_turn(claim, self.run, {'code': 'outcome-unconfirmed', 'stage': 'host'},
                                                          ended_by_stop), 'canceled-by-member')
        self.assertEqual(logged.output, [f'INFO:scripts.chat_host:Agent turn stopped: turn={self.run} end=canceled-by-member'])
        self.assertEqual((self.host.failures, self.queue.failure(self.owner, self.run)['code']), ([], 'canceled-by-member'))
        failing = Mock(turn_record=Mock(return_value={'state': 'running'}))
        with patch.object(self.host, 'queue', return_value=failing), self.assertLogs('scripts.chat_host', 'INFO') as logged:
            self.assertIsNone(self.host.settle_failed_turn(claim, self.run, {'code': 'outcome-unconfirmed'}, ended_by_stop))
        failing.record_failure.assert_called_once_with(self.owner, self.run, {'code': 'outcome-unconfirmed'})
        self.assertEqual([line.split('\n')[0] for line in logged.output],
                         ['WARNING:scripts.chat_host:Model worker failed: code=outcome-unconfirmed stage=model-rounds',
                          'ERROR:scripts.chat_host:Agent dispatch failed.'])
        self.assertEqual(len(self.host.failures), 1)
        # ADR 0316: a turn that fails while the service stops (its cleanup stopped the computer) stays
        # admitted with no stored end, so that the next start resumes it; any other failure settles as before.
        # A job attempt that paused at its run deadline (amendment of 2026-12-20) stores no end: its turn goes back
        # to the queue with the reason run-deadline. So does a turn that waits for its model provider (amendment of
        # 2026-12-28), with the provider's code and the time that the queue gives; when it can wait no longer, or a
        # desktop holds the computer beside it, the turn fails as before.
        kept_state = dict(self.host.__dict__), dict(self.host.turns)
        refused = DiagnosticDenied('provider-rate-limit')
        refused.provider_wait = {'until': 5.0}
        # A turn that asked its member a question waits the same way, and says so when the queue takes no other one.
        asked = DiagnosticDenied('member-answer')
        asked.provider_wait = {'until': 5.0}
        lost = ProviderDenied('Guest disconnected before the next request.')
        for stopping, failure, until, channel_class, resume, refused_at_reconcile in (
                (True, lost, None, 'exclusive', None, False), (False, lost, None, 'exclusive', None, False),
                (False, DiagnosticDenied('run-deadline'), None, 'exclusive', 'run-deadline', False),
                (False, refused, 1300.0, 'exclusive', 'provider-rate-limit', False),
                (False, refused, 1300.0, 'exclusive', 'provider-rate-limit', True),
                (False, refused, None, 'exclusive', None, False), (False, refused, 1300.0, 'coexisting', None, False),
                (False, asked, 1300.0, 'exclusive', 'member-answer', False),
                (False, asked, None, 'exclusive', None, False)):
            paused, queue_wait = resume is not None, Mock(return_value=until)
            reconcile = Mock(side_effect=(
                lambda *_a, **_k: self.controller_execute(
                    "UPDATE controller_execution.turns SET state='retired', diagnostic=%s WHERE store=%s AND id=%s",
                    (json.dumps({'code': 'provider-rate-limit', 'stage': 'provider-response'}),
                     self.controller_store, self.run))) if refused_at_reconcile else None)
            dispatcher = SimpleNamespace(reconcile=reconcile, dispatch=Mock(return_value={
                **self.claim, 'channel_class': channel_class}))
            sent_rpcs = []
            running = self.host.turns[self.claim['slot']] = HostTurn(self.claim['slot'])
            running.channel, running.turn = Mock(), self.run
            self.host.stopping = False
            if stopping:
                self.host.stop_serving()
                # Then the cleanup ends each model worker, each under its own run, and starts no more; another
                # tracked process stays.
                from published_bot_model_fixture import LiveModelFixture
                model = LiveModelFixture.__new__(LiveModelFixture)
                model.root, reviewer = Path('/synthetic/owner'), subprocess.Popen(['sleep', '60'])
                self.addCleanup(reviewer.kill)
                model.experiment = SimpleNamespace(processes={'reviewer-x': reviewer})
                started = [model.start_worker(root, {'owner': self.owner, 'run': str(uuid4())}, ['sleep', '60'])
                           for root in (model.root, model.root, Path('/synthetic/room'))]
                self.assertEqual(len({name for name, _ in started}), 3)
                model.stop_workers()
                self.assertEqual([child.poll() for _, child in started] + [reviewer.poll()], [-15, -15, -15, None])
                with self.assertRaisesRegex(DiagnosticDenied, 'could not start'):
                    model.start_worker(model.root, {'owner': self.owner, 'run': str(uuid4())}, ['true'])
            conv_id = str(uuid4())
            with patch.multiple(self.host, create=True, admitting=None, room_turn=False,
                                targets={'content': {'socket': '/synthetic/content.sock', 'uid': 300}},
                                dispatch_broker=Mock(return_value=dispatcher), close_dispatcher=Mock(),
                                dispatcher_holds_session=Mock(return_value=True), turn_admitted=Mock(return_value=True),
                                log_turn_wait=Mock(), browser_turn=Mock(return_value={}), wakes=dict,
                                retain_provider_timeout=Mock(), continue_schedule=Mock(), release_wake=Mock(),
                                settle_failed_turn=Mock(return_value=None),
                                model=SimpleNamespace(model=Mock(side_effect=failure)),
                                ), patch.object(WorkspaceAdmission, 'provider_wait', queue_wait), \
                    patch('scripts.chat_host.rpc', side_effect=lambda sock, req, _log=sent_rpcs, **kw: _log.append(req) or {}), \
                    self.assertLogs('scripts.chat_host', 'INFO') as logged:
                logging.getLogger('scripts.chat_host').info('mark')
                self.host.admit_turn({'id': self.run}, {'session_digest': 'a' * 64, 'conversation': conv_id},
                                     desktop_held=False, beside=True, lease=None, warmup_deadline=None)
                for each in (self.host.settle_failed_turn, self.host.continue_schedule):
                    self.assertEqual(each.call_count, 0 if stopping or paused else 1)
                for each in (self.host.release_wake, dispatcher.reconcile):
                    self.assertEqual(each.call_count, 0 if stopping else 1)
                if not stopping:
                    self.assertEqual(dispatcher.reconcile.call_args.kwargs, {
                        'slot': self.claim['slot'], 'resume': resume,
                        'until': None if resume in (None, 'run-deadline') else until})
                    self.assertEqual(vars(self.host).get('paused_slots', {}), {})  # The cleanup took it.
                    self.assertEqual(vars(self.host).get('paused_contexts', {}), {})
                    self.assertEqual([call.args[1:] for call in queue_wait.call_args_list],
                                     [(self.run, failure.diagnostic['code'], 5.0)]
                                     if failure in (refused, asked) and channel_class == 'exclusive' else [])
                    actions = [req['action'] for req in sent_rpcs]
                    if paused and until is not None:
                        self.assertEqual(actions, ['run.paused', 'run.failed'] if refused_at_reconcile else ['run.paused'])
                    elif failure in (refused, asked):
                        self.assertEqual(actions, ['run.failed'])
                    else:
                        self.assertEqual(actions, [])
                    if 'run.paused' in actions:
                        self.assertEqual(next(r for r in sent_rpcs if r['action'] == 'run.paused')['session_digest'],
                                         'a' * 64)
                    if 'run.failed' in actions:
                        self.assertEqual(next(r for r in sent_rpcs if r['action'] == 'run.failed')['failure'],
                                         'question-limit' if failure is asked else 'provider-rate-limit')
                    if failure is asked and until is None:
                        self.assertEqual(self.host.settle_failed_turn.call_args.args[2]['code'], 'question-limit')
                self.host.log_turn_wait.assert_called_once()  # each dispatched claim, while admitting or not
                self.assertEqual(f"INFO:scripts.chat_host:Agent turn left for the next start: slot={self.claim['slot']}"
                                 in logged.output, stopping)
            if refused_at_reconcile:
                self.controller_execute(
                    "UPDATE controller_execution.turns SET state='admitted', diagnostic=NULL WHERE store=%s AND id=%s",
                    (self.controller_store, self.run))
            self.assertIsNone(running.channel)
        self.host.__dict__.clear()
        self.host.__dict__.update(kept_state[0])
        self.host.turns.clear()
        self.host.turns.update(kept_state[1])
        deferred.completed, deferred.attach_canceled = settled_state
        # ADR 0243: a Cancel retires the run and keeps the computer once the slot is free,
        # and falls back to the fence when the turn does not end, or no worker runs.
        running, deferred.run = deferred.run, Mock(grant={}, retired=False)
        deferred.running = True
        consumers, self.host.retire_consumers = self.host.retire_consumers, Mock(return_value=True)
        waiting = Mock()
        with patch.object(type(self.host), 'persistent', True):
            waiting.bot_channel.return_value = None
            self.assertTrue(self.host.canceled_in_place(waiting, self.owner, self.run))
            self.assertTrue(deferred.run.retired)
            self.host.retire_consumers.assert_called_once_with(self.run)
            waiting.bot_channel.return_value = {'slot': self.run}
            with patch('scripts.chat_host.CANCEL_IN_PLACE_SECONDS', 0):
                self.assertFalse(self.host.canceled_in_place(waiting, self.owner, self.run))
            deferred.running = False
            self.assertFalse(self.host.canceled_in_place(waiting, self.owner, self.run))
        deferred.run = running
        self.host.retire_consumers = consumers
        deferred.run = None
        self.host.room_turn = False  # A member's unbooted turn does not end a workspace
        with patch('scripts.chat_host.rpc', return_value=True) as rpc:
            self.host.cancel(self.owner, self.run)  # A Cancel before the first guest tool
        self.host.store.stop.assert_not_called()
        self.assertEqual(rpc.call_count, 1)  # the one node dispatch target
        self.assertNotIn(self.run, self.host.turns)  # the stop forgot the turn
        self.assertFalse(getattr(self.host, 'room_turn_ended', False))
        self.host.room_turn = True
        with patch('scripts.chat_host.rpc', return_value=True):
            self.host.cancel(self.owner, self.run)
        self.host.store.stop.assert_not_called()
        self.assertTrue(self.host.room_turn_ended)  # So the room workspace can go
        self.assertNotIn(claim['slot'], self.host.released)
        self.assertEqual(self.host.generation(self.owner), 1)
        proof = {name: claim[name] for name in ('owner', 'generation', 'slot', 'kind')}
        self.assertEqual(self.host.fenced(proof), {
            **proof, 'scope': 'unbooted', 'fenced': True, 'host_generation': 1})
        for state in ({**stopped, 'generation': 3}, {**stopped, 'state': 'running'}):
            self.assertFalse(self.host.unbooted(proof, state))
        self.host.backend.retirement_confirmed.return_value = False
        self.assertFalse(self.host.unbooted(proof, stopped))


    def partial_boot(self):
        from .firecracker import LocalWorkspaceStore, Owner
        from .test_firecracker import SimulatedHost
        backend = SimulatedHost()
        backend.retirement_confirmed = lambda state, generation: (
            generation <= state.get('last_fenced_generation', 0)
            and not backend.running({**state, 'generation': generation}))
        owner = Owner(*(UUID(self.owner[key]) for key in ('tenant', 'subject', 'workspace')))
        store = LocalWorkspaceStore(Path(self.directory.name) / 'provider', backend)
        store.provision(owner, uuid4())
        store.boot(owner, uuid4(), 0)
        store.stop(owner, 1)
        backend.fail_start = True
        self.host.owner, self.host.store, self.host.backend = owner, store, backend
        self.host.adapter = SimpleNamespace(wait_prepared=Mock())
        self.host.generations = []
        self.queue.fenced = self.host.fenced
        with self.assertRaisesRegex(RuntimeError, 'crash after process launch'):
            self.queue.prepare(self.claim, self.host.prepare)
        self.assertEqual(self.queue.workspace(self.owner)['generation'], 1)
        self.assertEqual(store.inspect(owner)['state'], 'starting')
        self.assertEqual(store.inspect(owner)['generation'], 3)
        self.assertTrue(backend.running(store.inspect(owner)))
        return store, backend, owner


    def test_failed_boot_fence_failure_keeps_claim_for_replacement_cleanup(self):
        store, backend, owner = self.partial_boot()
        backend.fail_fence = True
        with patch('scripts.chat_host.rpc', return_value=True), self.assertRaises(ProviderDenied):
            self.host.stop(self.claim)
        self.assertEqual(store.inspect(owner)['state'], 'stopping')
        self.assertFalse(self.host.fenced(self.claim))
        with self.assertRaises(ProviderDenied):
            self.queue.retire(self.owner, self.run)
        self.assertEqual(self.queue.workspace(self.owner)['slot'], self.run)
        # Reopen the signed journal as a replacement controller, without a run object.
        from .firecracker import LocalWorkspaceStore
        self.host.store = LocalWorkspaceStore(store.root, backend)
        backend.fail_fence = False
        with patch('scripts.chat_host.rpc', return_value=True):
            self.host.stop(self.claim)
        self.queue.retire(self.owner, self.run)
        self.assertFalse(backend.live)

    def test_failed_boot_cleanup_requires_independent_resource_retirement(self):
        store, backend, owner = self.partial_boot()
        real_proof = backend.retirement_confirmed
        backend.retirement_confirmed = lambda *args: False
        with patch('scripts.chat_host.rpc', return_value=True), self.assertRaises(ProviderDenied):
            self.host.stop(self.claim)
        self.assertEqual(store.inspect(owner)['state'], 'stopped')
        self.assertEqual(self.queue.workspace(self.owner)['slot'], self.run)
        self.assertFalse(self.host.fenced(self.claim))
        backend.retirement_confirmed = real_proof
        with patch('scripts.chat_host.rpc', return_value=True):
            self.host.stop(self.claim)
        self.queue.retire(self.owner, self.run)


class DrainTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    """A drain waits for bot turns and maintenance; cleanup fences idle desktops."""

    def setUp(self):
        self.fresh_controller_admission()
        self.reuse_controller_connections()
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.path = self.root / 'admission.db'
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        queue = self.admission_queue(self.path, eligible=lambda *args: True, generation=lambda owner: 1,
                                   fenced=lambda claim: False)
        queue.close()
        self.host = ChatHost.__new__(ChatHost)
        self.host.owner = SimpleNamespace(fields=lambda: self.owner)
        self.host.path = self.path
        self.host.lock = threading.RLock()
        self.host.turns = {}
        self.held = []
        self.host.drain = lambda: bool(self.held)
        self.host.queue = lambda: self.admission_queue(self.path, eligible=lambda *args: True,
            generation=lambda owner: 1, fenced=lambda claim: False)


    def test_repair_reset_and_restart_reservations_prevent_idle_until_released(self):
        for mode in ('repair', 'reset', 'restart'):
            with self.subTest(mode=mode):
                command = str(uuid4())
                with closing(self.host.queue()) as queue:
                    queue.reserve_repair(self.owner, command, 1, {'mode': mode})
                self.held.append(True)
                try:
                    self.assertFalse(self.host.idle())
                finally:
                    with closing(self.host.queue()) as queue:
                        # No provider intent ran in this admission-only fixture.
                        queue.cancel_repair(self.owner, command)
                self.assertTrue(self.host.idle())


    def test_a_draining_host_dispatches_no_queued_turn(self):
        context = {key: str(uuid4()) for key in ('conversation', 'message', 'bot_version')}
        context.update(statement_version=1, session_digest='a' * 64, permission_revision=1)
        turn = str(uuid4())
        with closing(self.host.queue()) as queue:
            queue.enqueue(self.owner, turn, context)
        self.host.dispatch_broker = lambda: Mock()
        self.host.wake_due = Mock(side_effect=AssertionError('no wake while draining'))
        self.host.dispatcher_holds_session = Mock(side_effect=AssertionError('no dispatch while draining'))
        # A turn whose thread is still booting the first generation has no workspace row yet and
        # reads as queued; the tick admits it once, never again on a second thread.
        self.host.max_agent_turns, self.host.admitting = None, turn
        admitting = threading.Thread(target=lambda: None)
        self.host.turn_threads = {turn: admitting}
        self.host.clear_lost_session = lambda: True
        self.host.tick()
        self.assertEqual((self.host.turn_threads, self.host.admitting), ({turn: admitting}, turn))
        # ADR 0316: a persistent host that runs several turns offers background jobs on an image that serves several
        # turns, unless its operator turned them off; a host of one turn or another image offers none.
        offered, able, kind = [], {'image': 'able'}, type(self.host)  # An extension's host is a subclass.
        for setting, turns, state in ((None, None, able), ('1', None, able), ('0', None, able), (None, 1, able),
                                      (None, None, {'image': 'old'}), (None, None, {})):
            with patch.object(kind, 'persistent', True), patch.object(self.host, 'max_agent_turns', turns), \
                    patch.object(kind, 'computer', Mock(inspect=Mock(return_value=state))), \
                    patch('workspaces.worker_assembly.parallel_turns_image', lambda image: image == 'able'), \
                    patch('scripts.chat_host.dezk_env.get', return_value=setting):
                offered.append(self.host.background_jobs_offered())
        self.assertEqual(offered, [True, True, False, False, False, False])
        self.host.max_agent_turns, self.host.admitting, self.host.turn_threads = 1, None, {}
        self.assertFalse(self.host.draining())
        self.held.append(True)
        self.assertTrue(self.host.draining())
        self.host.tick()  # returns before any wake or dispatch
        self.assertEqual(self.turn_state(), 'queued')  # kept for the successor


    def queued_turn(self):
        context = {key: str(uuid4()) for key in ('conversation', 'message', 'bot_version')}
        context.update(statement_version=1, session_digest='a' * 64, permission_revision=1)
        with closing(self.host.queue()) as queue:
            queue.enqueue(self.owner, str(uuid4()), context)
            queue.acquire(self.owner, 'desktop')
        return context

    def turn_state(self):
        return self.controller_execute(
            'SELECT state FROM controller_execution.turns WHERE store=%s AND owner=%s',
            (self.controller_store, json.dumps(self.owner, sort_keys=True, separators=(',', ':')))).fetchone()[0]


    def test_a_turn_not_eligible_beside_the_desktop_waits_without_failing(self):
        self.queued_turn()
        dispatcher = Mock()
        dispatcher.dispatch.side_effect = ProviderDenied('Workspace busy; retirement required.')
        self.host.dispatch_broker = lambda: dispatcher
        self.host.close_dispatcher = lambda dispatcher: None
        self.host.dispatcher_holds_session = lambda dispatcher, context: True
        self.host.first_boot = lambda **options: None
        self.host.failures = []
        self.host.tick()
        self.assertEqual(self.turn_state(), 'queued')
        self.assertEqual(self.host.failures, [])

    def test_an_idle_tick_opens_no_policy_store_and_marks_the_host_idle(self):
        # A policy store per idle tick was a tenth of idle runtime CPU.
        self.host.dispatch_broker = Mock(side_effect=AssertionError('no store on an idle tick'))
        factory = self.host.queue
        opened = []
        def open_queue():
            queue = factory()
            opened.append(queue)
            return queue
        self.host.queue = open_queue
        self.host.retire_room_workspace = lambda: False
        self.host.expire_session = lambda: None
        # Without the coordinator's due flag an idle tick asks content nothing.
        self.host.wake_due = Mock(side_effect=AssertionError('no due flag'))
        self.host.tick()
        self.assertTrue(self.host.tick_idle)
        self.host.due_pending = True
        def wake():
            self.assertFalse(opened[-1].records.active)
        self.host.wake_due = wake
        self.host.tick()
        self.assertTrue(self.host.tick_idle)
        self.assertEqual(len(opened), 2)
        # While a turn runs, with its slot held or just released, a due flag still asks once: a background job is
        # such a turn, and its stop does not wait for its end. A draining host or a room's host does not ask.
        with patch.multiple(self.host, create=True, max_agent_turns=None, turn_threads={str(uuid4()): Mock()},
                            reconcile_others=Mock(), beside_candidate=Mock(return_value=None), wake_due=Mock()):
            for slot, due, blocked, asked in ((None, True, None, 1), (str(uuid4()), True, None, 1),
                                              (str(uuid4()), False, None, 0), (str(uuid4()), True, 'draining', 0),
                                              (str(uuid4()), True, 'room_turn', 0)):
                state = {'workspace': {'slot': slot, 'kind': 'bot'}, 'bot_channel': None, 'turn': None}
                self.host.due_pending = due
                self.host.wake_due.reset_mock()
                with self.subTest(slot=slot, due=due, blocked=blocked), \
                        patch.object(self.host, 'draining', return_value=blocked == 'draining'), \
                        patch.object(self.host, 'room_turn', blocked == 'room_turn', create=True), \
                        patch('workspaces.dispatch_queue.WorkspaceAdmission.poll_state', return_value=state):
                    self.host.tick()
                    self.assertEqual(self.host.wake_due.call_count, asked)
        opened.clear()
        opened.extend([None, None])
        self.host.due_pending = True
        command = str(uuid4())
        def wake_into_repair():
            wake()
            with closing(factory()) as queue:
                queue.reserve_repair(self.owner, command, 1, {'mode': 'repair'})
        self.host.wake_due = wake_into_repair
        self.host.tick()
        self.assertFalse(self.host.tick_idle)
        self.assertEqual(len(opened), 3)
        with closing(factory()) as queue:
            queue.cancel_repair(self.owner, command)
        self.host.wake_due = wake
        # A queued turn is work: one store, closed after the tick.
        from .admission_owner import owner_checked
        with closing(factory()) as queue:
            self.assertEqual(queue.active_owners(), set())
        self.queued_turn()
        with closing(factory()) as queue:
            self.assertEqual(queue.active_owners(), {owner_checked(self.owner)})
        dispatcher = Mock()
        dispatcher.dispatch.return_value = None
        self.host.dispatch_broker = Mock(return_value=dispatcher)
        closed = []
        self.host.close_dispatcher = closed.append
        self.host.dispatcher_holds_session = lambda dispatcher, context: True
        self.host.first_boot = lambda **options: None
        self.host.tick()
        self.assertFalse(self.host.tick_idle)
        self.assertEqual((self.host.dispatch_broker.call_count, closed), (1, [dispatcher]))

class IdleHostPauseTests(TestCase):
    """Idle hosts wake at once when nudged. They have no timer of their own."""

    def test_an_idle_host_waits_until_nudged_and_a_busy_one_ticks_again_soon(self):
        import asyncio
        from scripts import chat_runtime
        from scripts.chat_host import ChatHost
        host = ChatHost.__new__(ChatHost)

        async def run():
            loop, wake = asyncio.get_running_loop(), asyncio.Event()
            host.attach_wake(loop, wake)
            host.tick_idle = True
            started = loop.time()
            loop.call_later(.05, host.nudge)
            await chat_runtime.host_pause(host, wake)
            nudged = loop.time() - started
            wake.clear()
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(chat_runtime.host_pause(host, wake), .1)
            host.tick_idle = False
            with patch.object(chat_runtime, 'BUSY_TICK_SECONDS', .01):
                await asyncio.wait_for(chat_runtime.host_pause(host, wake), 1)
            from workspaces.stream_wake import WakeHub, owner_key
            owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
            host.owner = SimpleNamespace(fields=lambda: owner)
            hub = WakeHub()
            with chat_runtime.host_wake(host, hub) as notice:
                self.assertIs(host.wake_event, notice)
                hub.wake((owner_key({**owner, 'tenant': str(uuid4())}),))
                self.assertFalse(notice.is_set())
                hub.wake((owner_key(owner),))
                await asyncio.wait_for(notice.wait(), .1)
                notice.clear()
                hub.set_health(True)  # Reconnect catches notices lost while down.
                self.assertTrue(notice.is_set())
                notice.clear()
                hub.set_health(False)
                self.assertTrue(notice.is_set())
            self.assertEqual(hub.streams, {})
            with self.assertRaises(RuntimeError):
                with chat_runtime.host_wake(host, hub):
                    raise RuntimeError('host stopped')
            self.assertEqual(hub.streams, {})
            with chat_runtime.host_wake(host, None) as legacy:
                host.nudge()
                await asyncio.wait_for(legacy.wait(), .1)
            import inspect
            from django.db import OperationalError
            self.assertIn('dispatch_host(', inspect.getsource(chat_runtime))

            def make_host(recover_fn, tick_fn, join_fn=None, *, idle=False):
                h = ChatHost.__new__(ChatHost)
                h_owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
                h.owner = SimpleNamespace(fields=lambda: h_owner)
                h.tick_idle = idle
                h.retired = False
                h.recover = recover_fn
                h.tick = tick_fn
                h.join_turns = join_fn or (lambda: None)
                return h, h_owner

            stopped = asyncio.Event()
            wakes, router = [], SimpleNamespace(hosts={})
            owners, principal_owners, admission_lock = [], [], threading.Lock()
            state = {'flaky_recovers': 0, 'flaky_recovered': False, 'flaky_ticks': 0,
                     'flaky_ticks_before_recover': 0, 'flaky_joined': 0,
                     'healthy_ticks_while_failing': 0}

            def flaky_recover():
                state['flaky_recovers'] += 1
                if state['flaky_recovers'] == 1:
                    raise OperationalError('db down')
                if state['flaky_recovers'] == 2:
                    raise ProviderDenied('Capacity host unavailable.')
                state['flaky_recovered'] = True

            def flaky_tick():
                if not state['flaky_recovered']:
                    state['flaky_ticks_before_recover'] += 1
                state['flaky_ticks'] += 1
                loop.call_soon_threadsafe(stopped.set)

            def flaky_join():
                state['flaky_joined'] += 1

            def healthy_tick():
                if not state['flaky_recovered']:
                    state['healthy_ticks_while_failing'] += 1

            flaky, _ = make_host(flaky_recover, flaky_tick, flaky_join)
            healthy, _ = make_host(lambda: None, healthy_tick)
            dispatch_opts = dict(stopped=stopped, wake_hub=hub, wakes=wakes, router=router,
                                 owners=owners, principal_owners=principal_owners,
                                 admission_lock=admission_lock)
            with patch.object(chat_runtime, 'BUSY_TICK_SECONDS', .005), \
                    self.assertLogs('scripts.chat_runtime', 'WARNING') as logged:
                await asyncio.wait_for(asyncio.gather(
                    chat_runtime.dispatch_host(flaky, retry_seconds=.01, **dispatch_opts),
                    chat_runtime.dispatch_host(healthy, retry_seconds=.01, **dispatch_opts),
                ), 2)
            self.assertEqual(state['flaky_recovers'], 3)
            self.assertEqual(state['flaky_ticks_before_recover'], 0)
            self.assertGreaterEqual(state['flaky_ticks'], 1)
            self.assertEqual(state['flaky_joined'], 1)
            self.assertGreaterEqual(state['healthy_ticks_while_failing'], 1)
            self.assertEqual(wakes, [])
            self.assertEqual(hub.streams, {})
            self.assertTrue(any('OperationalError' in r.getMessage() for r in logged.records))
            self.assertTrue(any('ProviderDenied' in r.getMessage() for r in logged.records))

            # Retirement during a failing recover() breaks immediately and cleans up registry state.
            retiring_state = {'recovers': 0, 'ticks': 0, 'joined': 0}

            def retiring_recover():
                retiring_state['recovers'] += 1
                retiring.retired = True
                raise OperationalError('retired during recover')

            retiring, retiring_owner = make_host(
                retiring_recover,
                lambda: retiring_state.__setitem__('ticks', retiring_state['ticks'] + 1),
                lambda: retiring_state.__setitem__('joined', retiring_state['joined'] + 1),
            )
            router.hosts[retiring_owner['workspace']] = retiring
            owners.append(retiring.owner)
            principal_owners.append(retiring.owner)
            with self.assertLogs('scripts.chat_runtime', 'WARNING'):
                await asyncio.wait_for(chat_runtime.dispatch_host(
                    retiring, stopped=asyncio.Event(), wake_hub=hub, wakes=wakes, router=router,
                    owners=owners, principal_owners=principal_owners,
                    admission_lock=admission_lock, retry_seconds=5.0,
                ), 1)
            self.assertEqual(retiring_state, {'recovers': 1, 'ticks': 0, 'joined': 1})
            self.assertNotIn(retiring_owner['workspace'], router.hosts)
            self.assertNotIn(retiring.owner, owners)
            self.assertNotIn(retiring.owner, principal_owners)
            self.assertEqual(wakes, [])
            self.assertEqual(hub.streams, {})

            # Cancellation propagates and cleans up wakes and hub subscriptions.
            failed_once = asyncio.Event()

            def cancel_recover():
                loop.call_soon_threadsafe(failed_once.set)
                raise OperationalError('transient')

            canceling, _ = make_host(cancel_recover, lambda: None)
            with self.assertLogs('scripts.chat_runtime', 'WARNING'):
                task = asyncio.create_task(chat_runtime.dispatch_host(
                    canceling, stopped=asyncio.Event(), wake_hub=hub, wakes=wakes, router=router,
                    owners=owners, principal_owners=principal_owners,
                    admission_lock=admission_lock, retry_seconds=5.0,
                ))
                await asyncio.wait_for(failed_once.wait(), 1)
                await asyncio.sleep(.01)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 1)
            self.assertEqual(wakes, [])
            self.assertEqual(hub.streams, {})
            return nudged
        nudged = asyncio.run(run())
        self.assertLess(nudged, .5)

    def test_the_router_nudges_only_the_owners_host(self):
        from scripts.chat_runtime import HostRouter
        owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        host = SimpleNamespace(owner=SimpleNamespace(fields=lambda: owner), nudge=Mock())
        router = HostRouter([])
        router.hosts[owner['workspace']] = host
        router.nudge({**owner, 'tenant': str(uuid4())})
        router.nudge(None)
        host.nudge.assert_not_called()
        router.nudge(owner)
        host.nudge.assert_called_once_with()
        # A due item flags and nudges only its owner's host.
        router.due({**owner, 'tenant': str(uuid4())})
        self.assertFalse(getattr(host, 'due_pending', False))
        router.due(owner)
        self.assertTrue(host.due_pending)
        self.assertEqual(host.nudge.call_count, 2)
        # One scan nudges hosts with durable work or in-process work; a failed scan nudges all.
        from scripts.chat_runtime import scan_hosts
        from workspaces.admission_owner import owner_checked
        other = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        idle = SimpleNamespace(owner=SimpleNamespace(fields=lambda: other), nudge=Mock(), wants_tick=lambda: False)
        queue = Mock(active_owners=Mock(return_value={owner_checked(owner)}))
        host.wants_tick, host.queue = (lambda: False), Mock(return_value=queue)
        idle.queue = host.queue
        router.hosts[other['workspace']] = idle
        scan_hosts(router)
        scan_hosts(router)  # A current view is kept across scans.
        self.assertEqual((host.nudge.call_count, idle.nudge.call_count, host.queue.call_count), (4, 0, 1))
        queue.close.assert_not_called()
        queue.active_owners.side_effect = ProviderDenied('down')
        with self.assertLogs('scripts.chat_runtime', 'WARNING'):
            scan_hosts(router)
        self.assertEqual((host.nudge.call_count, idle.nudge.call_count), (5, 1))
        self.assertIsNone(router.scan_queue)
        queue.close.assert_called_once_with()
        # A legacy SQLite view lasts one scan.
        legacy = Mock(records=None, active_owners=Mock(return_value=set()))
        host.queue.return_value = legacy
        scan_hosts(router)
        legacy.close.assert_called_once_with()
        self.assertIsNone(router.scan_queue)
        # Healthy notices replace 30 database scans with one global safety scan.
        from workspaces.stream_wake import WakeHub
        hub = WakeHub()
        hub.set_health(True)
        queue.active_owners.side_effect = None
        queue.active_owners.reset_mock()
        host.queue.return_value = queue
        router.scanned_at = None
        for now in range(0, 60, 2):
            scan_hosts(router, hub, now=now)
        self.assertEqual(queue.active_owners.call_count, 1)
        host.wants_tick = lambda: True
        before = host.nudge.call_count
        scan_hosts(router, hub, now=58)
        self.assertEqual(host.nudge.call_count, before + 1)
        self.assertEqual(queue.active_owners.call_count, 1)
        host.wants_tick = lambda: False
        scan_hosts(router, hub, now=60)
        self.assertEqual(queue.active_owners.call_count, 2)
        hub.set_health(False)
        for now in (62, 64):
            scan_hosts(router, hub, now=now)
        self.assertEqual(queue.active_owners.call_count, 4)
        hub.set_health(True)
        queue.active_owners.side_effect = ProviderDenied('down')
        with self.assertLogs('scripts.chat_runtime', 'WARNING'):
            scan_hosts(router, hub, now=124)
            scan_hosts(router, hub, now=126)
        self.assertEqual(queue.active_owners.call_count, 6)
        self.assertIsNone(router.scanned_at)
        # A chat host's failed ticks log one line for each outage, and a traceback only for an
        # unexpected type, once; the first tick that succeeds logs one line.
        from scripts.chat_runtime import TickFailures
        clock = iter(range(0, 1000, 2))
        failures = TickFailures(clock=lambda: next(clock))
        with self.assertLogs('scripts.chat_runtime', 'WARNING') as logged:
            for _ in range(30):
                failures.failed(ProviderDenied('Capacity host unavailable.'))
            failures.failed(ConnectionRefusedError())
            for _ in range(5):
                try:
                    raise KeyError('unexpected')
                except KeyError as exc:
                    failures.failed(exc)
            failures.succeeded()
            failures.succeeded()
        self.assertEqual([record.getMessage() for record in logged.records], [
            'Chat host tick failed; retrying every 2 s until it succeeds: ProviderDenied',
            'Chat host tick failed; retrying every 2 s until it succeeds: ConnectionRefusedError',
            'Chat host tick failed; retrying every 2 s until it succeeds: KeyError',
            'Chat host ticks succeed again after 36 failed ticks in 2 s.'])
        self.assertEqual([record.exc_info is not None for record in logged.records], [False, False, True, False])
        with self.assertLogs('scripts.chat_runtime', 'WARNING') as logged:
            failures.failed(ProviderDenied('Capacity host unavailable.'))
        self.assertEqual(len(logged.records), 1)


class CoexistingNodeLaunchTests(TestCase):
    def test_the_node_run_gets_the_closed_claim_without_the_channel_class(self):
        """Iteration 501: a coexisting claim reached NodeBotRun with its
        channel class and the node refused it as an unsupported shape."""
        owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        claim = {'owner': owner, 'generation': 4, 'slot': str(uuid4()), 'kind': 'bot',
                 'context': {'conversation': str(uuid4())}, 'channel_class': 'coexisting'}
        host = ChatHost.__new__(ChatHost)
        host.owner = SimpleNamespace(fields=lambda: owner)
        host.store = SimpleNamespace(inspect=lambda owner: {'generation': 4, 'uid': 7})
        host.backend = SimpleNamespace(guard_socket=lambda state: Path('/run/guard.sock'))
        host.desktop_coexistence = lambda claim: True
        host.model = SimpleNamespace(guest_tools=False)
        host.node_dispatch = object()
        host.current = lambda: None
        seen = []

        class Captured(Exception):
            pass

        def node_run(value, **options):
            seen.append(value)
            checked.append(options['current'](value))
            raise Captured()
        checked = []
        host.current = lambda value: value.get('channel_class') == 'coexisting'
        bound = {'bound': True, 'slot': claim['slot'], 'generation': 4, 'kind': 'bot', 'window': str(uuid4())}
        with patch('scripts.chat_host.rpc', return_value=bound), \
                patch('workspaces.node_bot_runtime.NodeBotRun', side_effect=node_run), \
                self.assertRaises(Captured):
            host.launch(dict(claim))
        self.assertEqual(seen, [{key: claim[key] for key in ('owner', 'generation', 'slot', 'kind', 'context')}])
        # The run's placement check is judged as the coexisting channel (iteration 502).
        self.assertEqual(checked, [True])

@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class BotSessionTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    """ADR 0041: a guest-tools bot keeps its generation between turns."""

    def setUp(self):
        ChatRecoveryTests.setUp(self)
        self.host.model.guest_tools = True
        self.host.model.guest_network_probe = Mock(return_value='probe')
        self.host.backend = Mock()
        self.host.backend.retirement_confirmed = lambda state, generation: self.fenced
        self.state = {'state': 'running', 'generation': 1, 'boot_mode': 'automated'}
        def stop(owner, generation):
            self.fenced = True
            self.state.update(state='stopped', last_fenced_generation=generation)
        self.host.store = SimpleNamespace(inspect=lambda owner: dict(self.state), stop=Mock(side_effect=stop))
        self.host.key = Mock()
        # ADR 0287 rule 9: the host's memory pressure level comes from the test, not from this machine.
        from workspaces.computer_density import YELLOW
        self.pressure = YELLOW
        self.host.level_reader = SimpleNamespace(current=lambda: self.pressure)

    def retire_slot(self):
        # The live queue proves retirement through the host, not a test flag.
        with closing(self.admission_queue(self.path, eligible=lambda *args: False,
                                        generation=lambda owner: 1, fenced=self.host.fenced)) as queue:
            queue.retire(self.owner, self.run)
            self.assertIsNone(queue.workspace(self.owner)['slot'])

    def prepare(self):
        with patch('workspaces.computer_host.guest_console_python'):
            return self.host.prepare(self.claim)

    def density_reader_checks(self):
        """The open edition has no density provider, so it has no memory pressure reader."""
        from workspaces.extensions import provider
        self.assertIsNone(provider('density'))

    def idle_rest_checks(self, held):
        self.host.session['idle_since'] -= 195
        with patch('scripts.chat_host.rpc', return_value=held), \
                patch('workspaces.computer_host.guest_console_python') as typed:
            self.host.expire_session()
            self.host.expire_session()
        typed.assert_not_called()
        self.host.backend.flush_browser.assert_not_called()
        self.assertNotIn('rested', self.host.session)
        self.host.session['idle_since'] += 195

    def test_unused_typing_session_expires_but_a_real_turn_adopts_it(self):
        self.host.wakes()[self.claim['slot']] = {'purpose': 'typing-warmup', 'deadline': 1e12}
        self.prepare()
        self.assertIn('warmup_deadline', self.host.session)
        self.host.wakes().clear()
        self.prepare()
        self.assertNotIn('warmup_deadline', self.host.session)
        self.host.session['warmup_deadline'] = 0
        self.host.touch_session(1)
        self.assertNotIn('warmup_deadline', self.host.session)
        self.host.session['warmup_deadline'] = 0
        self.host.host_turn(self.claim).completed = True
        with patch('scripts.chat_host.rpc', return_value=True):
            self.host.stop(self.claim)
        self.retire_slot()
        self.host.expire_session()
        self.assertIsNone(self.host.session)
        self.assertTrue(self.fenced)

    def test_a_files_start_never_restarts_a_running_desktop_and_sets_no_unused_limit(self):
        self.state.update(boot_mode='desktop')
        self.host.wakes()[self.claim['slot']] = {'purpose': 'files-start', 'deadline': 1e12}
        with self.assertRaises(ProviderDenied):
            self.prepare()
        self.host.store.stop.assert_not_called()
        self.state.update(boot_mode='automated')
        self.prepare()
        self.assertNotIn('warmup_deadline', self.host.session)
        self.host.store.stop.assert_not_called()
        # docs/editions.md: the open host has no start lease; an extension's host class adds it (host_class).
        from scripts.chat_host import ChatHost
        self.assertEqual([name for name in ('hold_start_lease', 'end_start_lease', 'start_lease_live',
                                            'start_lease_held', 'start_lease_deadline') if hasattr(ChatHost, name)], [])

    def test_a_room_turns_workspace_is_deleted_once_its_turn_is_released(self):
        """ADR 0133: the fresh workspace ends with its turn; an ordinary host and
        a room host with a turn in flight keep theirs."""
        deleted = []
        self.host.store.delete = Mock(side_effect=lambda owner, command, generation: deleted.append((owner, generation)))
        self.host.released = {self.run: 1}
        self.host.room_turn = True
        self.assertFalse(self.host.retire_room_workspace())  # the turn is still in flight
        self.retire_slot()
        self.host.room_turn = False
        self.assertFalse(self.host.retire_room_workspace())  # not a room host
        self.host.room_turn = True
        self.assertTrue(self.host.retire_room_workspace())
        self.assertEqual(deleted, [(self.host.owner, 1)])
        self.assertEqual(self.state['state'], 'stopped')
        self.assertTrue(self.host.retired)
        self.assertFalse(self.host.retire_room_workspace())  # once
        # An unbooted room turn releases nothing; its end lets the stopped workspace go, with no stop.
        self.host.retired, self.host.released, deleted[:] = False, {}, []
        self.assertFalse(self.host.retire_room_workspace())
        self.host.room_turn_ended = True
        self.host.store.stop.reset_mock()
        self.assertTrue(self.host.retire_room_workspace())
        self.host.store.stop.assert_not_called()
        self.assertEqual(deleted, [(self.host.owner, self.state['generation'])])
        # A room turn that fails also ends its workspace: the running generation is stopped, then deleted.
        self.host.retired, self.host.room_turn_ended, deleted[:] = False, False, []
        self.state.update(state='running', generation=3, boot_mode='automated')
        with patch('scripts.chat_host.rpc', return_value={'closed': True}) as closed:
            self.host.end_room_turn(str(uuid4()), 'model-failed')
        self.assertEqual(closed.call_args.args[1]['action'], 'room.ended')
        self.assertTrue(self.host.retire_room_workspace())
        self.host.store.stop.assert_called_once()
        self.assertEqual(deleted, [(self.host.owner, 3)])

    def test_a_held_session_ends_before_its_policy_expires_and_a_late_turn_starts_fresh(self):
        # 2026-09-18: four held generations died exactly ten minutes after
        # their session started, fenced by the egress supervisor at their
        # pinned policy's expiry. The session now ends first, between turns,
        # and a turn with less than a run's worth of policy life starts fresh.
        import time as clock
        from chat_host import POLICY_HOLD_MARGIN_SECONDS
        from workspaces.model_protocol import MAX_RUN_SECONDS, MIN_RUN_SECONDS
        self.host.backend.hostname_egress = SimpleNamespace(
            policy_expiry=lambda state, now: int(clock.time()) + 600)
        self.assertEqual(self.prepare(), 1)
        deadline = self.host.session['policy_deadline']
        self.assertAlmostEqual(deadline - clock.monotonic(), 600, delta=2)
        # Idle past the bound (the turn released): the session ends with its own reason.
        self.host.host_turn(self.claim).completed = True
        with patch('scripts.chat_host.rpc', return_value=True):
            self.host.stop(self.claim)
        self.retire_slot()
        self.host.session['policy_deadline'] = clock.monotonic() + POLICY_HOLD_MARGIN_SECONDS - 1
        with self.assertLogs('scripts.chat_host', level='WARNING') as logs:
            self.host.expire_session()
        self.assertIsNone(self.host.session)
        self.assertIn('reason=policy-expiry', '\n'.join(logs.output))
        # A turn joining with less than a run's policy life left boots afresh.
        self.fenced = False
        self.state.update(state='running', generation=1)
        booted = []
        def boot(owner, command, generation, boot_mode):
            booted.append(generation)
            self.state.update(state='running', generation=generation + 1, boot_mode=boot_mode)
            return dict(self.state)
        self.host.store = SimpleNamespace(inspect=lambda owner: dict(self.state), stop=self.host.store.stop, boot=boot)
        self.host.adapter = SimpleNamespace(wait_prepared=Mock())
        self.assertEqual(self.prepare(), 1)
        self.host.session['policy_deadline'] = clock.monotonic() + MIN_RUN_SECONDS
        with self.assertLogs('scripts.chat_host', level='WARNING') as logs, patch('workspaces.computer_host.guest_console_python'):
            generation = self.host.prepare({**self.claim, 'slot': str(uuid4())})
        self.assertIn('reason=policy-expiry', '\n'.join(logs.output))
        self.assertEqual((generation, booted), (2, [1]))
        self.assertEqual(self.host.session['generation'], 2)
        # A turn joining where the 4-hour session bound leaves less than the longest run starts a fresh generation too;
        # a parallel turn or a session with other active turns still refuses instead of ending it.
        from workspaces.bot_dispatch import BOT_SESSION_SECONDS
        self.host.session['policy_deadline'] = None
        self.host.session['started'] = clock.monotonic() - BOT_SESSION_SECONDS + MAX_RUN_SECONDS
        with self.assertRaisesRegex(ProviderDenied, 'other agents'):
            self.host.prepare({**self.claim, 'slot': str(uuid4()), 'channel_class': 'parallel'})
        self.assertEqual(self.host.session['generation'], 2)
        with self.assertLogs('scripts.chat_host', level='WARNING') as logs, patch('workspaces.computer_host.guest_console_python'):
            generation = self.host.prepare({**self.claim, 'slot': str(uuid4())})
        self.assertIn('reason=session-bound', '\n'.join(logs.output))
        self.assertEqual((generation, booted), (3, [1, 2]))
        self.assertEqual(self.host.session['generation'], 3)
        # With enough session time left, a turn joins without rebooting.
        self.host.session['started'] = clock.monotonic() - BOT_SESSION_SECONDS + MAX_RUN_SECONDS + POLICY_HOLD_MARGIN_SECONDS + 30
        with patch('workspaces.computer_host.guest_console_python'):
            self.assertEqual(self.host.prepare({**self.claim, 'slot': str(uuid4())}), 3)
        self.assertEqual(booted, [1, 2])


    def test_a_held_session_whose_tool_table_changed_is_ended_before_the_turn(self):
        """Row 8: a connector grant revoked between turns changes what the held
        guest was declared with; the host ends the session and boots fresh for
        the turn instead of dispatching into it."""
        signature = {'guest_tools': True, 'local_tools': False, 'connector': {'handle': str(uuid4()), 'grant_version': 1}}
        self.host.model.session_signature = Mock(return_value=dict(signature))
        booted = []
        def boot(owner, command, generation, boot_mode):
            self.state.update(state='running', generation=generation + 1, boot_mode=boot_mode)
            booted.append(generation + 1)
            return dict(self.state)
        self.host.store.boot = boot
        self.host.adapter = Mock()
        self.host.preparation_command = lambda claim: 'boot'
        self.assertEqual(self.prepare(), 1)
        self.assertEqual(self.host.session['tools'], signature)
        # Same signature: the next turn joins the held session.
        with patch('workspaces.computer_host.guest_console_python'):
            self.assertEqual(self.host.prepare({**self.claim, 'slot': str(uuid4())}), 1)
        self.assertEqual(booted, [])
        # The grant is gone: the session ends and a fresh generation serves the turn.
        self.host.model.session_signature.return_value = {**signature, 'connector': None}
        self.assertEqual(self.prepare(), 2)
        self.host.store.stop.assert_called_once_with(self.host.owner, 1)
        self.assertEqual(booted, [2])
        self.assertEqual(self.host.session['generation'], 2)
        self.assertIsNone(self.host.session['tools']['connector'])

    def test_unconfirmed_release_fences_compute(self):
        self.prepare()
        self.host.host_turn(self.claim).completed = True
        self.host.model.quiescent.return_value = False
        with patch('scripts.chat_host.rpc', return_value=True), self.assertRaises(ProviderDenied):
            self.host.stop(self.claim)
        self.host.store.stop.assert_called_once()
        self.assertTrue(self.fenced)
        self.assertIsNone(self.host.session)
        self.assertNotIn(self.run, self.host.released)


    def launched_run_seconds(self):
        """Launch into a held window with no cap of its own; the published run time."""
        import time
        def rpc(socket, request, **kwargs):
            return {'active': True, 'window': None, 'mode': 'held', 'deadline': 1e9, 'window_deadline': 1e9}
        self.host.backend.guard_socket = lambda state: 'guard'
        self.host.backend.jail = lambda state: '/nonexistent'
        with patch('scripts.chat_host.rpc', side_effect=rpc), patch('workspaces.node_bot_runtime.NodeBotRun') as run_class, \
                patch('scripts.chat_host.socket'), patch('scripts.chat_host.os.open', side_effect=OSError('no jail')), \
                self.assertRaises(OSError):
            run_class.return_value.wait_fresh.return_value = 0.0
            self.host.launch(self.claim)
        return self.host.turn_of(self.claim).run.publish.call_args.kwargs['run_deadline'] - time.time()


    def test_launch_falls_back_to_the_default_run_time(self):
        self.prepare()
        # No reader: a model fixture that resolves no family.
        self.assertAlmostEqual(self.launched_run_seconds(), 900, delta=2)
        for answer in (ProviderDenied('Model selection unavailable.'), DiagnosticDenied('model-unavailable'),
                       OSError('registry socket'), 901, 299, True, 600.0):
            with self.subTest(answer=answer):
                self.host.model.turn_run_seconds = Mock(side_effect=[answer] if isinstance(answer, Exception)
                                                        else None, return_value=answer)
                with self.assertLogs('scripts.chat_host', level='WARNING') as logs:
                    self.assertAlmostEqual(self.launched_run_seconds(), 900, delta=2)
                self.assertIn('Bot run seconds default: generation=1', '\n'.join(logs.output))

    def test_a_longer_run_is_bounded_by_the_joined_generations_policy_life(self):
        import time
        self.prepare()
        self.host.model.turn_run_seconds = Mock(return_value=900)
        from chat_host import POLICY_HOLD_MARGIN_SECONDS
        self.host.session['policy_deadline'] = time.monotonic() + 500
        self.assertAlmostEqual(self.launched_run_seconds(), 500 - POLICY_HOLD_MARGIN_SECONDS, delta=2)
        # Never below the shortest run that prepare() already guaranteed.
        self.host.session['policy_deadline'] = time.monotonic() + 200
        self.assertAlmostEqual(self.launched_run_seconds(), 300, delta=2)

    def test_launch_asks_again_when_the_first_grant_meets_a_lapse(self):
        """Seed 32 on iteration 45 (2026-09-19): the fresh wait passed, a
        barrier began before the first grant reached the last consumer, and
        the launch treated the retryable lapse as final (turn canceled). It
        asks again within the fresh-wait bound; a final denial still ends it."""
        from workspaces.firecracker import ProviderDenied
        self.prepare()
        def rpc(socket, request, **kwargs):
            return {'active': True, 'window': None, 'mode': 'held', 'deadline': 1e9, 'window_deadline': 1e9}
        self.host.backend.guard_socket = lambda state: 'guard'
        self.host.backend.jail = lambda state: '/nonexistent'
        lapse = ProviderDenied('Host service denied the operation.')
        lapse.retryable = True
        slept = []
        with patch('scripts.chat_host.rpc', side_effect=rpc), patch('workspaces.node_bot_runtime.NodeBotRun') as run_class, \
                patch('scripts.chat_host.socket'), patch('scripts.chat_host.os.open', side_effect=OSError('no jail')), \
                patch('scripts.chat_host.time.sleep', side_effect=slept.append), self.assertRaises(OSError):
            run_class.return_value.wait_fresh.return_value = 0.0
            run_class.return_value.publish.side_effect = [lapse, lapse, None]
            self.host.launch(self.claim)
        self.assertEqual((run_class.return_value.publish.call_count, slept), (3, [.5, .5]))
        final = ProviderDenied('Bot binding acknowledgment unavailable.')
        with patch('scripts.chat_host.rpc', side_effect=rpc), patch('workspaces.node_bot_runtime.NodeBotRun') as run_class, \
                patch('scripts.chat_host.socket'), patch('scripts.chat_host.time.sleep', side_effect=slept.append), \
                self.assertRaises(ProviderDenied):
            run_class.return_value.wait_fresh.return_value = 0.0
            run_class.return_value.publish.side_effect = [final]
            self.host.launch(self.claim)
        self.assertEqual(run_class.return_value.publish.call_count, 1)
        # Renewal must not starve while another turn's dispatch holds self.host.lock.
        turn_a = HostTurn(self.claim['slot'])
        renewed, refused, calls = threading.Event(), threading.Event(), []
        unanswered = ProviderDenied('Host service unavailable.')
        unanswered.rpc_phase, unanswered.rpc_error_class = 'receive', 'TimeoutError'
        def publish():
            calls.append(1)
            if len(calls) == 1:
                refused.set()
                raise unanswered  # A slow answer is no denial: the renewal is tried again.
            turn_a.run.grant['expires_at'] += 30
            renewed.set()
        turn_a.run = SimpleNamespace(grant={'expires_at': time.time() + 5}, retired=False, publish=publish)
        in_dispatch, release_dispatch, errors = threading.Event(), threading.Event(), []
        def dispatch(owner, digest):
            in_dispatch.set()
            release_dispatch.wait(5)
            return None
        dispatcher = SimpleNamespace(dispatch=dispatch)
        def run_turn_b():
            try:
                self.host.admit_turn({'id': str(uuid4())}, {'session_digest': 'a' * 64},
                                     desktop_held=False, beside=True, lease=None, warmup_deadline=None)
            except Exception as exc:
                errors.append(exc)
        with patch.multiple(self.host, create=True, dispatch_broker=Mock(return_value=dispatcher),
                            close_dispatcher=Mock(), dispatcher_holds_session=Mock(return_value=True),
                            turn_admitted=Mock(return_value=True)):
            turn_b = threading.Thread(target=run_turn_b, daemon=True)
            turn_b.start()
            try:
                self.assertTrue(in_dispatch.wait(5))
                with self.host.renewing(turn_a, interval=0.01, margin=15):
                    ok = renewed.wait(1)
                    if not ok:
                        release_dispatch.set()
                    self.assertTrue(ok)
                self.assertFalse(release_dispatch.is_set())
                self.assertEqual(len(calls), 2)
                # A retired run stops renewing even when its grant is near expiry.
                turn_a.run.retired = True
                turn_a.run.grant['expires_at'] = time.time() + 5
                renewed.clear()
                with self.host.renewing(turn_a, interval=0.01, margin=15):
                    self.assertFalse(renewed.wait(0.05))
                self.assertEqual(len(calls), 2)
                # A denial that the service returned ends the renewal at once.
                turn_a.run.retired, unanswered.rpc_phase, unanswered.rpc_error_class = False, 'response', 'ProviderDenied'
                calls.clear()
                refused.clear()
                with self.host.renewing(turn_a, interval=0.01, margin=15):
                    self.assertTrue(refused.wait(5))
                    self.assertFalse(renewed.wait(0.05))
                self.assertEqual(len(calls), 1)
            finally:
                release_dispatch.set()
                turn_b.join(timeout=5)
        self.assertFalse(turn_b.is_alive())
        self.assertEqual(errors, [])

    def test_idle_and_absolute_bounds_end_the_session_from_the_tick(self):
        from scripts.chat_host import BOT_IDLE_SECONDS, BOT_SESSION_SECONDS
        self.prepare()
        self.host.host_turn(self.claim).completed = True
        with patch('scripts.chat_host.rpc', return_value=True):
            self.host.stop(self.claim)
        self.retire_slot()
        self.host.backend.guard_socket = lambda state: 'guard'
        held = {'active': True, 'window': None, 'mode': 'held'}
        with patch('scripts.chat_host.rpc', return_value=held):
            self.host.expire_session()
        self.assertIsNotNone(self.host.session)  # fresh and held: nothing expires
        from workspaces.computer_density import GREEN, RED, YELLOW
        # The memory pressure reader and the rest of an idle computer are density (docs/editions.md decision 2e), from the
        # density provider of an extension. The open edition has no reader, and it never rests a computer and never
        # lowers its soft limit, at any level.
        self.density_reader_checks()
        self.idle_rest_checks(held)
        # docs/editions.md decision 2e: the open density rests nothing at any level, and its level from the
        # declared charges stops an idle computer after 60 s when no small computer fits.
        from workspaces.computer_density import DeclaredDensity
        full = DeclaredDensity(SimpleNamespace(guest_memory_budget_mib=8192), demand=lambda: 8192)
        reader, self.host.level_reader = self.host.level_reader, None
        try:
            with patch.object(self.host, 'density', return_value=full):
                self.assertEqual(self.host.idle_bounds(), (None, min(60, BOT_IDLE_SECONDS)))
                self.host.session['background'] = True
                self.assertEqual(self.host.idle_bounds(), (None, 0))
        finally:
            self.host.level_reader, self.host.session['background'] = reader, False
        reader = SimpleNamespace(background=lambda owner, turn: turn == 'routine', close=lambda: None)
        with patch.object(self.host, 'queue', return_value=reader):
            self.assertEqual((self.host.turn_background('routine'), self.host.turn_background('member')),
                             (True, False))
        with patch.object(self.host, 'queue', side_effect=ProviderDenied('Admission unavailable.')):
            self.assertFalse(self.host.turn_background('routine'))
        # Rule 6: above Green a background turn does not start a stopped computer; it waits, and after
        # BACKGROUND_WAIT_SECONDS it fails as computer-busy. A running computer or a member's turn never waits.
        from scripts.chat_host import BACKGROUND_WAIT_SECONDS
        from workspaces.denials import diagnostic
        inspect, queue = self.host.store.inspect, Mock()
        background, member = {'background': True}, {}
        try:
            for level, computer, context, waits in ((GREEN, 'stopped', background, False),
                                                    (YELLOW, 'running', background, False),
                                                    (RED, 'stopped', member, False),
                                                    (YELLOW, 'stopped', background, True)):
                self.pressure = level
                self.host.store.inspect = lambda owner, computer=computer: {'state': computer, 'generation': 1}
                with self.subTest(level=level, computer=computer), patch.object(self.host, 'queue', return_value=queue):
                    self.assertIs(self.host.background_waits('routine', context), waits)
            queue.reject_queued.assert_not_called()
            self.host.background_waiting['routine'] -= BACKGROUND_WAIT_SECONDS
            with patch.object(self.host, 'queue', return_value=queue):
                self.assertTrue(self.host.background_waits('routine', background))
            queue.reject_queued.assert_called_once_with(self.owner, 'routine', background)
            queue.record_failure.assert_called_once_with(self.owner, 'routine', diagnostic('computer-busy'))
            self.assertNotIn('routine', self.host.background_waiting)
        finally:
            self.host.store.inspect = inspect
        # The measurement for slice 4: one line for each dispatched turn, with its class, its queue time
        # and the ticks on which startup capacity was full; a turn the host did not see logs nothing.
        self.host.turn_waits = {'member': {'seen': time.monotonic() - 12, 'startup': 0}}
        self.host.count_startup_wait('member')
        self.host.count_startup_wait('member')
        with self.assertLogs('scripts.chat_host', 'WARNING') as logs:
            self.host.log_turn_wait('member', member)
            self.host.log_turn_wait('unseen', background)
            logging.getLogger('scripts.chat_host').warning('end')
        self.assertRegex(logs.output[0], r'Turn queue wait: turn=member class=interactive waited=1[23]\.\d startup_full=2')
        self.assertEqual(logs.output[1:], ['WARNING:scripts.chat_host:end'])
        self.pressure = YELLOW
        # The guardian fenced the hold itself (the owner's authority ended):
        # the session ends now, with the journal, not at the idle bound.
        # A guardian that cannot be reached says nothing: the session stands.
        unavailable = ProviderDenied('Host service unavailable.')
        unavailable.rpc_error_class = 'TimeoutError'
        with patch('scripts.chat_host.rpc', side_effect=unavailable):
            self.host.expire_session()
        self.assertIsNotNone(self.host.session)
        denied = ProviderDenied('No active window.')
        denied.rpc_error_class = 'ProviderDenied'
        with patch('scripts.chat_host.rpc', side_effect=denied):
            self.host.expire_session()
        self.assertIsNone(self.host.session)
        self.assertTrue(self.fenced)
        self.host.store.stop.assert_called_once_with(self.host.owner, 1)
        self.fenced = False
        self.state.update(state='running')
        self.host.store.stop.reset_mock()
        self.prepare()
        with patch('scripts.chat_host.rpc', return_value=held):
            self.host.expire_session()
        self.assertIsNotNone(self.host.session)
        # Rule 9: at Red an idle computer stops after 60 s; on a host with less pressure it stands.
        self.host.session['idle_since'] -= 61
        with patch('scripts.chat_host.rpc', return_value=held):
            self.host.expire_session()
        self.assertIsNotNone(self.host.session)
        self.pressure = RED
        self.host.expire_session()
        self.assertIsNone(self.host.session)
        self.assertTrue(self.fenced)
        self.fenced = False
        self.state.update(state='running')
        self.host.store.stop.reset_mock()
        self.pressure = YELLOW
        self.prepare()
        self.host.session['idle_since'] -= BOT_IDLE_SECONDS
        self.host.expire_session()
        self.assertIsNone(self.host.session)
        self.assertTrue(self.fenced)
        self.host.store.stop.assert_called_once_with(self.host.owner, 1)
        # A generation fenced elsewhere (authority end) just clears the session.
        self.fenced = False
        self.state.update(state='running', generation=2)
        self.host.store.stop.reset_mock()
        self.prepare()
        self.host.session['started'] -= BOT_SESSION_SECONDS
        self.state.update(state='stopped')
        self.host.expire_session()
        self.assertIsNone(self.host.session)
        self.host.store.stop.assert_not_called()

    def test_session_never_ends_under_a_turn_in_flight_and_desktop_request_ends_an_idle_one(self):
        self.prepare()
        with self.assertRaisesRegex(ProviderDenied, 'in flight'):
            self.host.end_session('desktop-request', generation=1)
        self.host.store.stop.assert_not_called()
        self.host.host_turn(self.claim).completed = True
        with patch('scripts.chat_host.rpc', return_value=True):
            self.host.stop(self.claim)
        self.retire_slot()
        released = threading.Event()
        self.host.model.release_idle_reviewers = Mock(side_effect=lambda workspace: released.set())
        with self.assertLogs('scripts.chat_host', 'WARNING') as logs:
            self.host.end_session('desktop-request', generation=1)
        self.assertTrue(released.wait(5))  # The stopped computer's review processes end too.
        self.host.model.release_idle_reviewers.assert_called_once_with(self.host.owner.fields()['workspace'])
        # The idle timeout replay links this stop to the workspace's next boot, by a digest.
        self.assertRegex(logs.output[-1], r'Computer use: workspace=[0-9a-f]{12} event=stopped reason=desktop-request')
        self.assertTrue(self.fenced)
        self.assertIsNone(self.host.session)
        # A stale request for a generation that is gone is a no-op.
        self.host.end_session('desktop-request', generation=1)
        self.host.store.stop.assert_called_once()


class ScheduledWakeTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    """The host wakes a due schedule as an ordinary queued turn."""

    def setUp(self):
        ChatRecoveryTests.setUp(self)
        self.host.adapter = SimpleNamespace(admission_generation=lambda owner: 1)
        self.host.path = self.path
        self.host.model.bot_version = str(uuid4())
        self.host.model.statement_version = lambda owner: 5
        self.source = {'owner': self.owner, 'session_digest': 'b' * 64, 'permission_revision': 2}
        self.host.source = SimpleNamespace(session=lambda digest: {'payload': self.source} if digest == 'b' * 64 else (_ for _ in ()).throw(ProviderDenied('gone')))
        self.host.wake_checked = 0.0
        self.schedule = {'id': str(uuid4()), 'conversation': str(uuid4()), 'due': 1000.0,
                         'owner': self.owner, 'session_digest': 'b' * 64, 'permission_revision': 2}
        self.message = str(uuid4())
        self.calls = []
        # Free the workspace slot the shared setUp admitted.
        self.fenced = True
        self.queue.retire(self.owner, self.run)

    def content(self, socket, request, expected_uid=None):
        self.calls.append(request)
        if request['action'] == 'schedule.due':
            return [self.schedule]
        if request['action'] == 'schedule.wake':
            return {'message': self.message, 'conversation': self.schedule['conversation'], 'owner': self.owner,
                    'session_digest': 'b' * 64, 'permission_revision': 2}
        if request['action'] == 'message.due':
            return list(getattr(self, 'message_due', []))
        if request['action'] == 'message.wake':
            return {'message': self.message, 'conversation': str(uuid4()), 'owner': self.owner, 'read_only': True,
                    'session_digest': 'b' * 64, 'permission_revision': 2}
        if request['action'] == 'room.due':
            return list(getattr(self, 'room_due', []))
        if request['action'] == 'room.wake':
            return {'message': self.message, 'conversation': str(uuid4()), 'owner': self.owner,
                    'session_digest': 'b' * 64, 'permission_revision': 2}
        if request['action'] == 'room.ended':
            return {'closed': True}
        if request['action'] == 'job.due':
            return list(getattr(self, 'job_due', []))
        if request['action'] == 'job.wake':
            return self.job_wake
        if request['action'] == 'job.state':
            return {}
        if request['action'] == 'job.reports':
            return list(getattr(self, 'report_due', []))
        if request['action'] == 'job.report':
            return self.job_report
        raise AssertionError(request)

    def test_a_room_turn_whose_dispatch_fails_is_closed_as_unanswered(self):
        self.host.room_turn = True
        with patch('scripts.chat_host.rpc', side_effect=self.content):
            self.host.end_room_turn(self.message, 'reviewer-unavailable')
        ended = [call for call in self.calls if call['action'] == 'room.ended']
        self.assertEqual(ended, [{'action': 'room.ended', 'message': self.message, 'failure': 'reviewer-unavailable'}])
        with patch('scripts.chat_host.rpc', side_effect=ProviderDenied('gone')):
            self.host.end_room_turn(self.message, 'x')  # a refusal is logged, never raised

    def test_a_room_turn_bound_to_this_workspace_is_queued_and_makes_the_host_text_only(self):
        """ADR 0133: the fresh workspace's host wakes the room turn under the
        turn's authority; another workspace's turn is left to its own host."""
        self.schedule['owner'] = {**self.owner, 'subject': str(uuid4())}  # no schedule for this owner
        turn = str(uuid4())
        self.room_due = [{'id': str(uuid4()), 'owner': {**self.owner, 'workspace': str(uuid4())},
                          'session_digest': 'b' * 64, 'permission_revision': 2, 'created': 1.0},
                         {'id': turn, 'owner': self.owner, 'session_digest': 'b' * 64, 'permission_revision': 2,
                          'created': 2.0}]
        with patch('scripts.chat_host.rpc', side_effect=self.content):
            self.host.wake_due()
        wakes = [call for call in self.calls if call['action'] == 'room.wake']
        self.assertEqual([call['turn'] for call in wakes], [turn])
        self.assertTrue(self.host.room_turn)
        # ADR 0292: a turn that may run a skill helper is not deferred; its computer boots up front.
        self.assertFalse(self.host.room_turn_helpers)
        self.host.model.defers = Mock(return_value=True)
        self.host.room_turn_helpers = True
        self.assertIsNone(self.host.deferral({'slot': 's', 'channel_class': 'normal', 'context': {}}))
        self.host.model.defers.assert_not_called()
        rows = self.queued()
        self.assertEqual([(row['id'], row['state']) for row in rows], [(self.message, 'queued')])
        self.assertEqual(json.loads(rows[0]['context'])['session_digest'], 'b' * 64)
        # A refused wake is logged with the refusal's own text, not only its type.
        def refused(target, request, **options):
            if request['action'] == 'room.wake':
                raise ProviderDenied('Room not found.')
            return self.content(target, request, **options)
        self.host.wake_checked = 0.0
        with patch('scripts.chat_host.rpc', side_effect=refused), self.assertLogs('scripts.chat_host', 'WARNING') as logs:
            self.host.wake_due()
        self.assertIn(f'Room turn not queued: turn={turn} reason=ProviderDenied detail=Room not found.', logs.output[-1])
        # ADR 0260: a message of this owner is queued read-only, for the route proxy too. A foreign
        # one is left to its own host, and a retry of one state repeats its request.
        self.room_due = []
        delivery = str(uuid4())
        self.message_due = [{'id': str(uuid4()), 'state': 'pending', 'owner': {**self.owner, 'workspace': str(uuid4())}},
                            {'id': delivery, 'state': 'pending', 'owner': self.owner}]
        self.message = str(uuid4())
        self.host.wake_checked = 0.0
        with patch('scripts.chat_host.rpc', side_effect=self.content):
            self.host.wake_due()
        wakes = [call for call in self.calls if call['action'] == 'message.wake']
        self.assertEqual([call['id'] for call in wakes], [delivery])
        self.assertEqual(wakes[0]['request'], str(uuid5(UUID(delivery), 'agent-pending')))
        self.assertIs(json.loads(self.queued()[-1]['context'])['read_only'], True)
        # ADR 0316 section 3: a job of this owner is recorded, bound to its hidden conversation and queued as a
        # background turn, and the host copies its state; a foreign job is left to its own host.
        self.message_due = []
        job, agent = str(uuid4()), str(uuid4())
        self.job_wake = {'job': job, 'message': str(uuid4()), 'conversation': str(uuid4()), 'owner': self.owner,
                         'agent': agent, 'origin_conversation': str(uuid4()), 'session_digest': 'b' * 64,
                         'permission_revision': 2, 'limits': {'run_seconds': 1800, 'spend_micros': 1, 'rounds': 50},
                         'created': time.time() - 1500}
        self.job_due = [{'id': str(uuid4()), 'state': 'pending', 'owner': {**self.owner, 'workspace': str(uuid4())}},
                        {'id': job, 'state': 'pending', 'owner': self.owner}]
        for _ in range(2):  # A lost reply wakes the job again and queues nothing new.
            self.host.wake_checked = 0.0
            with patch('scripts.chat_host.rpc', side_effect=self.content):
                self.host.wake_due()
        self.assertEqual([call['id'] for call in self.calls if call['action'] == 'job.wake'], [job, job])
        self.assertEqual([(row['id'], json.loads(row['context']).get('job')) for row in self.queued()
                          if json.loads(row['context']).get('job')], [(self.job_wake['message'], job)])
        with closing(self.host.queue()) as queue:
            self.assertEqual((queue.job(self.owner, job)['state'], queue.job(self.owner, job)['conversation'],
                              queue.job(self.owner, job)['created']),
                             ('queued', self.job_wake['conversation'], self.job_wake['created']))
        # The job counts its run time from the content service's creation: an attempt runs to the job's end.
        self.assertIn(self.host.turn_run_seconds({'owner': self.owner, 'context': {'message': self.job_wake['message']}}),
                      (299, 300))
        self.assertEqual([call for call in self.calls if call['action'] == 'job.state'][-1:],
                         [{'action': 'job.state', 'id': job, 'state': 'queued'}])
        # The copy of an unchanged state is not sent again; a refused wake queues nothing.
        self.job_due = [{'id': job, 'state': 'queued', 'owner': self.owner}]
        sent = len(self.calls)
        self.host.wake_checked = 0.0
        with patch('scripts.chat_host.rpc', side_effect=self.content):
            self.host.wake_due()
        self.assertNotIn('job.state', [call['action'] for call in self.calls[sent:]])
        # A stop request of a suspended agent cancels the job's queued turn, ends the job and copies the end.
        # A job that runs has its turn ended too, and no other turn; until that works, the stop is not copied.
        self.job_due = [{'id': job, 'state': 'queued', 'owner': self.owner, 'stop': 'agent-unavailable'}]
        self.host.turn_threads = {self.job_wake['message']: Mock(), str(uuid4()): Mock()}
        sent = len(self.calls)
        for failure in (ProviderDenied('Turn still runs.'), None):
            self.host.wake_checked = 0.0
            with patch('scripts.chat_host.rpc', side_effect=self.content), \
                    patch.object(self.host, 'cancel', side_effect=failure) as canceled:
                self.host.wake_due()
            canceled.assert_called_once_with(self.owner, self.job_wake['message'])
            self.assertEqual('job.state' in [call['action'] for call in self.calls[sent:]], failure is None)
        self.host.turn_threads = {}
        with closing(self.host.queue()) as queue:
            self.assertEqual((queue.job(self.owner, job)['state'], queue.job(self.owner, job)['outcome']),
                             ('stopped', 'agent-unavailable'))
        self.assertNotIn(self.job_wake['message'], [row['id'] for row in self.queued()])
        self.assertEqual([call for call in self.calls if call['action'] == 'job.state'][-1],
                         {'action': 'job.state', 'id': job, 'state': 'stopped', 'outcome': 'agent-unavailable'})
        # ADR 0316 section 4: the waiting report of this owner's ended job is queued in its origin conversation as
        # one background turn, and a lost reply queues nothing new; a foreign report is left to its own host, and an
        # undeliverable report queues nothing.
        self.job_due, report = [], str(uuid4())
        self.job_report = {'message': report, 'conversation': self.job_wake['origin_conversation'],
                           'owner': self.owner, 'session_digest': 'b' * 64, 'permission_revision': 2}
        self.report_due = [{'id': str(uuid4()), 'owner': {**self.owner, 'workspace': str(uuid4())}},
                           {'id': job, 'owner': self.owner}]
        for _ in range(2):
            self.host.wake_checked = 0.0
            with patch('scripts.chat_host.rpc', side_effect=self.content):
                self.host.wake_due()
        self.assertEqual([call['id'] for call in self.calls if call['action'] == 'job.report'], [job, job])
        self.assertEqual([(json.loads(row['context'])['conversation'], 'background' in json.loads(row['context']),
                           json.loads(row['context']).get('job')) for row in self.queued() if row['id'] == report],
                         [(self.job_wake['origin_conversation'], True, None)])
        self.job_report, queued = {'undeliverable': 1}, len(self.queued())
        self.host.wake_checked = 0.0
        with patch('scripts.chat_host.rpc', side_effect=self.content):
            self.host.wake_due()
        self.assertEqual(len(self.queued()), queued)
        # ADR 0316 retention: at most once an hour, the host deletes the controller jobs that ended 7 days ago.
        with closing(self.host.queue()) as queue:
            ended = queue.job(self.owner, job)['ended']
        for late, kept in ((7 * 86400 - 60, True), (7 * 86400 + 60, True), (7 * 86400 + 3600, False)):
            with patch('scripts.chat_host.time.time', return_value=ended + late):
                self.host.remove_ended_jobs()
            with closing(self.host.queue()) as queue:
                self.assertEqual(queue.job(self.owner, job) is not None, kept)

    def queued(self):
        rows = self.controller_execute(
            "SELECT id, context, state FROM controller_execution.turns WHERE store=%s AND state='queued' ORDER BY position",
            (self.controller_store,)).fetchall()
        return [dict(zip(('id', 'context', 'state'), row, strict=True)) for row in rows]

    def test_due_schedule_is_queued_under_its_login_once(self):
        # ADR 0287 rule 6: a routine starts at a fixed delay of up to 60 s after its due time, from its
        # identifiers, and the host keeps asking until then.
        from scripts.chat_host import START_SPREAD_SECONDS, start_spread
        delay = start_spread(self.schedule['id'], self.schedule['due'])
        self.assertTrue(0 <= delay < START_SPREAD_SECONDS)
        self.assertEqual(delay, start_spread(self.schedule['id'], self.schedule['due']))
        self.assertNotEqual(delay, start_spread(self.schedule['id'], self.schedule['due'] + 3600))
        with patch('scripts.chat_host.rpc', side_effect=self.content), \
                patch('scripts.chat_host.time.time', return_value=self.schedule['due'] + delay - 0.01):
            self.host.wake_due()
        self.assertEqual((self.queued(), self.host.due_pending), ([], True))
        self.host.wake_checked = 0.0
        with patch('scripts.chat_host.rpc', side_effect=self.content):
            self.host.wake_due()
        rows = self.queued()
        self.assertEqual([(row['id'], row['state']) for row in rows], [(self.message, 'queued')])
        context = json.loads(rows[0]['context'])
        self.assertIs(context['background'], True)  # Rule 6: a routine's turn is a background turn.
        self.assertEqual((context['conversation'], context['session_digest'],
                          context['permission_revision'], context['bot_version'],
                          context['statement_version']),
                         (self.schedule['conversation'], 'b' * 64, 2,
                          self.host.model.bot_version, 5))
        wake = next(call for call in self.calls if call['action'] == 'schedule.wake')
        self.assertEqual(wake['schedule'], self.schedule['id'])
        # The wake's idempotency key is the schedule and its due time: a retry
        # after a lost reply submits nothing new, and the check is throttled.
        again = []
        with patch('scripts.chat_host.rpc', side_effect=lambda *a, **k: again.append(a) or self.content(*a, **k)):
            self.host.wake_due()
        self.assertEqual(again, [])
        self.host.wake_checked = 0.0
        with patch('scripts.chat_host.rpc', side_effect=self.content):
            self.host.wake_due()
        self.assertEqual([call['request'] for call in self.calls if call['action'] == 'schedule.wake'][0],
                         [call['request'] for call in self.calls if call['action'] == 'schedule.wake'][1])
        self.assertEqual(len(self.queued()), 1)

    def test_foreign_owner_ended_login_and_unavailable_service_queue_nothing(self):
        self.schedule['owner'] = {**self.owner, 'subject': str(uuid4())}
        with patch('scripts.chat_host.rpc', side_effect=self.content):
            self.host.wake_due()
        self.assertNotIn('schedule.wake', [call['action'] for call in self.calls])
        self.schedule['owner'] = self.owner
        self.host.wake_checked = 0.0
        self.host.source = SimpleNamespace(session=Mock(side_effect=ProviderDenied('gone')))
        with patch('scripts.chat_host.rpc', side_effect=self.content):
            self.host.wake_due()
        self.assertEqual(self.queued(), [])
        self.host.wake_checked = 0.0
        with patch('scripts.chat_host.rpc', side_effect=ProviderDenied('down')):
            self.host.wake_due()  # logged, never raised into the tick
        self.assertEqual(self.queued(), [])


class AppWakeTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    """ADR 0138: an app request wakes the workspace under the owner's live sign-in."""

    def setUp(self):
        ScheduledWakeTests.setUp(self)
        self.host.app_wakes = {}
        self.login = {'session_digest': 'b' * 64, 'permission_revision': 2}

    def queued(self):
        rows = self.controller_execute(
            "SELECT id, context, state FROM controller_execution.turns WHERE store=%s AND state='queued' ORDER BY position",
            (self.controller_store,)).fetchall()
        return [dict(zip(('id', 'context', 'state'), row, strict=True)) for row in rows]

    def test_a_wake_is_queued_once_under_the_live_sign_in(self):
        self.assertEqual(self.host.request_app_wake(self.login, 'app-1'), 'queued')
        rows = self.queued()
        self.assertEqual(len(rows), 1)
        context = json.loads(rows[0]['context'])
        self.assertEqual((context['session_digest'], context['permission_revision']), ('b' * 64, 2))
        self.assertEqual(self.host.app_wakes, {rows[0]['id']: 'app-1'})
        self.assertEqual(self.host.request_app_wake(self.login, 'app-2'), 'pending')
        self.assertEqual(len(self.queued()), 1)

    def test_an_ended_or_foreign_sign_in_wakes_nothing(self):
        with self.assertRaises(ProviderDenied):
            self.host.request_app_wake({'session_digest': 'c' * 64, 'permission_revision': 2}, 'app-1')
        self.source['owner'] = {**self.owner, 'subject': str(uuid4())}
        with self.assertRaises(ProviderDenied):
            self.host.request_app_wake(self.login, 'app-1')
        self.assertEqual((self.queued(), self.host.app_wakes), ([], {}))

    def test_a_finished_wake_no_longer_blocks_the_next(self):
        self.host.request_app_wake(self.login, 'app-1')
        first = self.queued()[0]['id']
        self.controller_execute("UPDATE controller_execution.turns SET state='retired' WHERE store=%s AND id=%s",
                                (self.controller_store, first))
        self.assertEqual(self.host.request_app_wake(self.login, 'app-1'), 'queued')
        self.assertNotIn(first, self.host.app_wakes)

    def test_a_wake_still_being_enqueued_blocks_a_second(self):
        self.host.app_wakes[str(uuid4())] = 'app-1'
        self.assertTrue(self.host.app_wake_pending())
        self.assertEqual(self.host.request_app_wake(self.login, 'app-1'), 'pending')
        self.assertEqual(self.queued(), [])

    def test_concurrent_requests_queue_one_wake(self):
        import threading
        barrier, answers = threading.Barrier(5), []

        def ask():
            barrier.wait()
            answers.append(self.host.request_app_wake(self.login, 'app-1'))
        threads = [threading.Thread(target=ask) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(answers), ['pending'] * 4 + ['queued'])
        self.assertEqual(len(self.queued()), 1)

    def test_the_answer_waits_for_a_preparation_holding_the_lock(self):
        import threading
        answered = threading.Event()
        with self.host.lock:
            worker = threading.Thread(target=lambda: (self.host.app_wake_pending(), answered.set()))
            worker.start()
            self.assertFalse(answered.wait(0.2))
        self.assertTrue(answered.wait(5))
        worker.join()

    def test_a_long_preparation_holds_no_app_edge_thread_past_its_bound(self):
        # App edge calls share the event loop's thread pool.
        import threading
        answers = {}
        with self.host.lock, patch('scripts.chat_host.APP_WAKE_CHECK_LOCK_SECONDS', 0.05), \
                patch('scripts.chat_host.APP_WAKE_REQUEST_LOCK_SECONDS', 0.05):
            def check():
                answers['pending'] = self.host.app_wake_pending()
                try:
                    answers['request'] = self.host.request_app_wake(self.login, 'app-1')
                except ProviderDenied as exc:
                    answers['request'] = str(exc)
            worker = threading.Thread(target=check)
            worker.start()
            worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(answers, {'pending': True, 'request': 'App wake is busy.'})
        self.assertEqual(self.queued(), [])
        self.assertFalse(self.host.app_wake_pending())

    def test_a_wake_is_pending_until_it_ends(self):
        self.assertFalse(self.host.app_wake_pending())
        self.host.request_app_wake(self.login, 'app-1')
        self.assertTrue(self.host.app_wake_pending())
        self.controller_execute("UPDATE controller_execution.turns SET state='retired' WHERE store=%s AND id=%s",
                                (self.controller_store, self.queued()[0]['id']))
        self.assertFalse(self.host.app_wake_pending())

    def test_a_wake_slot_releases_without_asking_consumers_to_retire_a_run(self):
        self.host.model.guest_tools = True
        self.host.session = {'generation': 1, 'idle_since': 0.0}
        self.host.model.quiescent.return_value = True
        claim = {'owner': self.owner, 'slot': str(uuid4()), 'generation': 1, 'kind': 'bot'}
        self.host.app_wakes[claim['slot']] = 'app-1'
        with patch('scripts.chat_host.rpc', side_effect=AssertionError('no consumer is asked')):
            self.assertTrue(self.host.release(claim))
        self.assertEqual(self.host.released[claim['slot']], 1)


class TypingWarmupTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    queued = AppWakeTests.queued

    def setUp(self):
        AppWakeTests.setUp(self)
        self.host.model.guest_tools = True
        self.state = {'state': 'stopped', 'generation': 1}
        self.host.store.inspect = lambda owner: dict(self.state)

    def test_typing_queues_one_model_free_wake_under_exact_login(self):
        self.assertEqual(self.host.request_typing_warmup(self.source), 'queued')
        self.assertEqual(self.host.request_typing_warmup(self.source), 'pending')
        rows = self.queued()
        self.assertEqual(len(rows), 1)
        wake = self.host.wakes()[rows[0]['id']]
        self.assertEqual(wake['purpose'], 'typing-warmup')
        self.assertEqual(json.loads(rows[0]['context'])['session_digest'], self.source['session_digest'])
        self.assertEqual(self.host.turns, {})

    def test_first_use_boots_automated_and_expired_hint_boots_nothing(self):
        import time
        self.host.owner.workspace = self.owner['workspace']
        self.state.update(generation=0)
        self.host.store.boot = Mock()
        self.host.first_boot(warmup_deadline=time.monotonic() + 60)
        self.assertEqual(self.host.store.boot.call_args.kwargs, {'boot_mode': 'automated'})
        self.host.store.boot.reset_mock()
        with self.assertRaises(ProviderDenied):
            self.host.first_boot(warmup_deadline=0)
        self.host.store.boot.assert_not_called()

    def test_running_busy_uncertain_and_changed_login_are_not_woken(self):
        for state in ('running', 'starting', 'stopping', 'failed'):
            self.state['state'] = state
            self.assertEqual(self.host.request_typing_warmup(self.source), 'skipped')
        self.state['state'] = 'stopped'
        self.queue.acquire(self.owner, 'desktop')
        self.assertEqual(self.host.request_typing_warmup(self.source), 'skipped')
        for source in ({**self.source, 'owner': {**self.owner, 'subject': str(uuid4())}},
                       {**self.source, 'permission_revision': 3}, {**self.source, 'session_digest': 'c' * 64}):
            with self.assertRaises(ProviderDenied):
                self.host.request_typing_warmup(source)
        self.assertEqual(self.queued(), [])

    def test_queued_expiry_and_lost_marker_never_reach_a_model(self):
        for lost in (False, True):
            self.host.__dict__.pop('typing_warmup_at', None)
            self.assertEqual(self.host.request_typing_warmup(self.source), 'queued')
            row = self.queued()[0]
            context = json.loads(row['context'])
            if lost:
                self.host.wakes().clear()
            else:
                self.host.wakes()[row['id']]['deadline'] = 0
            self.assertTrue(self.host.reject_expired_typing_warmup(row['id'], context))
            self.assertEqual(self.queued(), [])
            self.assertEqual(self.host.turns, {})


class FilesStartTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    """ADR 0185 amendment: Files starts a stopped computer with one admitted wake."""
    queued = AppWakeTests.queued

    def setUp(self):
        AppWakeTests.setUp(self)
        self.host.model.guest_tools = True
        self.state = {'state': 'stopped', 'generation': 1}
        self.host.store.inspect = lambda owner: dict(self.state)
        self.files_login = {'owner': self.owner, 'session_digest': 'b' * 64}

    def test_a_start_queues_one_model_free_wake_under_the_exact_login_and_no_desktop_slot(self):
        self.assertEqual(self.host.request_files_start(self.files_login), 'queued')
        self.assertEqual(self.host.request_files_start(self.files_login), 'pending')
        rows = self.queued()
        self.assertEqual(len(rows), 1)
        wake = self.host.wakes()[rows[0]['id']]
        self.assertEqual(wake['purpose'], 'files-start')
        context = json.loads(rows[0]['context'])
        self.assertEqual((context['session_digest'], context['permission_revision']), ('b' * 64, 2))
        self.assertEqual(context['conversation'], str(uuid5(UUID(self.owner['workspace']), 'files-start')))
        self.assertEqual(self.host.turns, {})
        row = self.queue.workspace(self.owner)
        self.assertTrue(row is None or row['slot'] is None)
        self.assertIsNone(self.queue.channel(self.owner, 'desktop'))

    def test_a_running_computer_is_a_no_op_and_held_or_queued_work_is_not_preempted(self):
        self.state['state'] = 'running'
        self.assertEqual(self.host.request_files_start(self.files_login), 'running')
        self.assertEqual(self.queued(), [])
        self.state['state'] = 'starting'
        bot = str(uuid4())
        self.queue.enqueue(self.owner, bot, {'conversation': str(uuid4()), 'message': bot,
                           'bot_version': self.host.model.bot_version, 'statement_version': 5,
                           'session_digest': 'b' * 64, 'permission_revision': 2})
        self.assertEqual(self.host.request_files_start(self.files_login), 'pending')
        self.assertEqual([row['id'] for row in self.queued()], [bot])
        self.assertEqual(self.host.wakes(), {})
        self.controller_execute("UPDATE controller_execution.turns SET state='retired' WHERE store=%s AND id=%s",
                                (self.controller_store, bot))
        self.state['state'] = 'stopped'
        self.queue.acquire(self.owner, 'desktop')
        self.assertEqual(self.host.request_files_start(self.files_login), 'pending')
        self.assertEqual((self.queued(), self.host.wakes()), ([], {}))

    def test_uncertain_states_changed_logins_and_held_sessions_off_wake_nothing(self):
        for state in ('starting', 'stopping', 'failed'):
            self.state['state'] = state
            with self.assertRaises(ProviderDenied):
                self.host.request_files_start(self.files_login)
        self.state['state'] = 'stopped'
        for login in ({**self.files_login, 'owner': {**self.owner, 'subject': str(uuid4())}},
                      {**self.files_login, 'session_digest': 'c' * 64}):
            with self.assertRaises(ProviderDenied):
                self.host.request_files_start(login)
        self.source['owner'] = {**self.owner, 'workspace': str(uuid4())}
        with self.assertRaises(ProviderDenied):
            self.host.request_files_start(self.files_login)
        self.source['owner'] = self.owner
        self.host.model.guest_tools = False
        with self.assertRaises(ProviderDenied):
            self.host.request_files_start(self.files_login)
        self.assertEqual((self.queued(), self.host.wakes()), ([], {}))

    def test_queued_expiry_and_lost_marker_never_reach_a_model(self):
        for lost in (False, True):
            self.assertEqual(self.host.request_files_start(self.files_login), 'queued')
            row = self.queued()[0]
            context = json.loads(row['context'])
            self.assertFalse(self.host.reject_expired_typing_warmup(row['id'], context))
            if lost:
                self.host.wakes().clear()
            else:
                self.host.wakes()[row['id']]['deadline'] = 0
            self.assertTrue(self.host.reject_expired_typing_warmup(row['id'], context))
            self.assertEqual(self.queued(), [])
            self.assertEqual(self.host.turns, {})
            self.host.wakes().clear()


class DesktopSlotRecoveryTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    """A desktop the owner held when the controller died: its admission slot
    is retired at start once the fence proves its generation gone, so the bot
    does not wait forever for a release nobody can give (crash matrix,
    desktop-attached, 2026-09-14)."""

    def setUp(self):
        self.fresh_controller_admission()
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'admission.db'
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.fenced_generation = 0
        queue = self.admission_queue(self.path, eligible=lambda *args: True, generation=lambda owner: 1,
                                   fenced=lambda proof: proof['generation'] <= self.fenced_generation)
        self.addCleanup(queue.close)
        self.slot = queue.acquire(self.owner, 'desktop')['slot']  # the owner attached at generation 1
        self.host = ChatHost.__new__(ChatHost)
        self.host.owner = SimpleNamespace(fields=lambda: self.owner)
        self.host.queue = lambda: self.admission_queue(self.path, eligible=lambda *args: False, generation=lambda owner: 3,
                                                     fenced=lambda proof: proof['generation'] <= self.fenced_generation)
        self.host.dispatch_broker = lambda: SimpleNamespace(reconcile=Mock())
        self.host.close_dispatcher = lambda dispatcher: None
        self.journal = {'state': 'running', 'generation': 3, 'last_fenced_generation': 0}
        self.host.store = SimpleNamespace(inspect=lambda owner: dict(self.journal))
        self.host.session = None

    def slot_row(self):
        queue = self.admission_queue(self.path, eligible=lambda *args: False, generation=lambda owner: 3, fenced=lambda proof: True)
        try:
            return queue.workspace(self.owner)
        finally:
            queue.close()

    def test_a_fenced_generations_desktop_slot_is_retired_at_start(self):
        self.journal['last_fenced_generation'] = 1
        self.fenced_generation = 1
        self.host.recover()
        self.assertIsNone(self.slot_row()['slot'])

    def test_an_unfenced_desktop_slot_is_left_for_the_fence(self):
        self.host.recover()  # journal says nothing is fenced yet
        self.assertEqual(self.slot_row()['slot'], self.slot)
        self.journal['last_fenced_generation'] = 1  # the journal moved, the fence proof has not
        self.host.recover()
        self.assertEqual(self.slot_row()['slot'], self.slot)
        # Staging 2026-11-17: a refused cleanup of a computer of this host still fails closed.
        refused = ProviderDenied('The capacity host refused computer.stop: refused.')
        kept_store = self.host.store
        self.host.store = SimpleNamespace(inspect=Mock(side_effect=refused))
        with self.assertRaises(ProviderDenied):
            self.host.recover()
        self.host.store = kept_store


class StaleQueuedSessionTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    def setUp(self):
        self.fresh_controller_admission()

    def test_missing_content_copy_expires_head_without_boot_then_next_turn_dispatches(self):
        with TemporaryDirectory() as root:
            path = Path(root) / 'queue.db'
            owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
            contexts = []
            with closing(self.admission_queue(path, eligible=lambda *args: True,
                         generation=lambda owner: 1, fenced=lambda claim: False)) as queue:
                for digest in ('a' * 64, 'b' * 64):
                    context = {key: str(uuid4()) for key in ('conversation', 'message', 'bot_version')}
                    context.update(statement_version=1, permission_revision=1, session_digest=digest)
                    queue.enqueue(owner, context['message'], context)
                    contexts.append(context)
            host = ChatHost.__new__(ChatHost)
            host.session = None
            host.owner = SimpleNamespace(fields=lambda: owner)
            host.path = path
            host.queue = lambda: self.admission_queue(path, eligible=lambda *args: False,
                generation=lambda owner: 1, fenced=lambda claim: False)
            host.session_waits = {}
            host.lock = threading.RLock()
            host.failures = []
            host.first_boot = Mock()
            payload = {'owner': owner, 'permission_revision': 1}
            def session(digest):
                if digest == contexts[0]['session_digest']:
                    raise ProviderDenied('Content session unavailable.')
                return {'payload': payload}
            host.source = SimpleNamespace(session=session)
            dispatcher = SimpleNamespace(authority=SimpleNamespace(session=lambda digest: {'payload': payload}),
                                         dispatch=Mock(return_value=None))
            host.dispatch_broker = lambda: dispatcher
            host.close_dispatcher = Mock()
            with patch('scripts.chat_host.time.monotonic', return_value=100):
                host.tick()
            host.first_boot.assert_not_called()
            dispatcher.dispatch.assert_not_called()
            with patch('scripts.chat_host.time.monotonic', return_value=146):
                host.tick()
            with closing(host.queue()) as queue:
                self.assertEqual(self.controller_execute('SELECT state FROM controller_execution.turns WHERE store=%s AND id=%s', (self.controller_store, contexts[0]['message'])).fetchone()[0], 'canceled')
                self.assertEqual(self.controller_execute('SELECT state FROM controller_execution.turns WHERE store=%s AND id=%s', (self.controller_store, contexts[1]['message'])).fetchone()[0], 'queued')
            host.tick()
            dispatcher.dispatch.assert_called_once_with(owner, contexts[1]['session_digest'])
            self.assertEqual(host.failures, [])


class CapacityWaitTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    """A queued turn that waits for capacity keeps its context and rechecks the current authority before a retry."""

    def setUp(self):
        self.fresh_controller_admission()

    def turn_model(self, admitted):
        """Note: the model of the host; the open host reads none of its spend calls, and a test that reruns these
        tests gives its own."""
        return SimpleNamespace()

    def host(self, admitted=None):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        path = Path(root.name) / 'queue.db'
        owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        context = {key: str(uuid4()) for key in ('conversation', 'message', 'bot_version')}
        context.update(statement_version=1, permission_revision=1, session_digest='a' * 64)
        with closing(self.admission_queue(path, eligible=lambda *args: True, generation=lambda owner: 1,
                                        fenced=lambda claim: False)) as queue:
            queue.enqueue(owner, context['message'], context)
        host = ChatHost.__new__(ChatHost)
        host.owner = SimpleNamespace(fields=lambda: owner)
        host.path = path
        host.queue = lambda: self.admission_queue(path, eligible=lambda *args: True,
            generation=lambda owner: 1, fenced=lambda claim: False)
        host.session_waits, host.lock, host.failures = {}, threading.RLock(), []
        host.session = None
        host.first_boot, host.continue_schedule, host.end_room_turn = Mock(), Mock(), Mock()
        host.room_turn = True
        host.model = self.turn_model(admitted)
        payload = {'owner': owner, 'permission_revision': 1}
        host.source = SimpleNamespace(session=lambda digest: {'payload': payload})
        dispatcher = SimpleNamespace(authority=SimpleNamespace(session=lambda digest: {'payload': payload}),
                                     dispatch=Mock(return_value=None))
        host.dispatch_broker = lambda: dispatcher
        host.close_dispatcher = Mock()
        return host, dispatcher, owner, context

    def test_capacity_wait_keeps_room_turn_and_rechecks_current_authority_before_retry(self):
        from .firecracker import StartupCapacityUnavailable
        host, dispatcher, owner, context = self.host()
        host.first_boot.side_effect = StartupCapacityUnavailable('busy')
        host.tick()
        dispatcher.dispatch.assert_not_called()
        host.end_room_turn.assert_not_called()
        self.assertEqual(host.failures, [])
        with closing(host.queue()):
            self.assertEqual(self.controller_execute('SELECT state FROM controller_execution.turns WHERE store=%s AND id=%s', (self.controller_store, context['message'])).fetchone()[0], 'queued')
        # Revocation while waiting must be read before another boot attempt.
        host.source.session = Mock(side_effect=ProviderDenied('Session revoked'))
        host.session_waits = {}
        host.tick()
        self.assertEqual(host.first_boot.call_count, 1)
        dispatcher.dispatch.assert_not_called()

    def test_capacity_wait_retries_personal_turn_without_changing_context(self):
        from .firecracker import StartupCapacityUnavailable
        host, dispatcher, owner, context = self.host()
        host.room_turn = False
        host.first_boot.side_effect = [StartupCapacityUnavailable('busy'), None]
        host.tick()
        host.tick()
        self.assertEqual(host.first_boot.call_count, 2)
        dispatcher.dispatch.assert_called_once_with(owner, context['session_digest'])
        self.assertEqual(host.failures, [])
        # The dispatched turn found no capacity for its second boot: it stays in the queue with no failure. With an
        # unconfirmed cleanup it stays admitted, and the cleanup of a later tick returns it.
        def full(_owner, _digest):
            error = StartupCapacityUnavailable('busy')
            error.waiting_slot = context['message']
            if admitted:
                with closing(self.admission_queue(Path(host.path), eligible=lambda *args: True,
                             generation=lambda owner: 1, fenced=lambda claim: False)) as queue:
                    queue.acquire(owner, 'bot')
            raise error
        dispatcher.dispatch.side_effect = full
        host.first_boot = Mock()
        for admitted in (False, True):
            host.tick()
            with closing(host.queue()) as queue:
                self.assertEqual(queue.turn_record(owner, context['message'])['state'], 'admitted' if admitted else 'queued')
                self.assertIsNone(queue.failure(owner, context['message']))
            self.assertEqual((host.failures, host.__dict__.get('paused_slots', {})),
                             ([], {context['message']: ('startup-capacity', None)} if admitted else {}))
        self.assertEqual(host.later_attempt(context['message']), {'resume': 'startup-capacity', 'until': None})
        # A first_boot startup timeout ends the queued turn with its plain diagnostic instead of
        # leaving it queued to retry into a recovery refusal on the next tick, and the next turn's
        # recovery refusal records its own plain diagnostic.
        from .denials import diagnostic, public
        timed_out = ProviderDenied('Diagnostic guest readiness timed out.')
        timed_out.diagnostic = diagnostic('computer-start-timeout')
        host, dispatcher, owner, context = self.host()
        host.room_turn = False
        host.first_boot.side_effect = timed_out
        with self.assertLogs('scripts.chat_host', 'ERROR'):
            host.tick()
        host.tick()
        self.assertEqual(host.first_boot.call_count, 1)
        dispatcher.dispatch.assert_not_called()
        with closing(host.queue()) as queue:
            self.assertEqual(self.controller_execute(
                'SELECT state FROM controller_execution.turns WHERE store=%s AND id=%s',
                (self.controller_store, context['message'])).fetchone()[0], 'canceled')
            failure = queue.failure(owner, context['message'])
            self.assertEqual(failure, {'code': 'computer-start-timeout', 'stage': 'host'})
            self.assertEqual(public(failure)['message'], 'Your computer took too long to start. Try again.')
        # The next turn hitting prepare() on a starting computer carries the plain recovery diagnostic.
        host.store = SimpleNamespace(inspect=lambda _owner: {'state': 'starting', 'generation': 1})
        with self.assertRaisesRegex(ProviderDenied, 'Workspace recovery is required') as recovery:
            host.prepare({'owner': owner, 'generation': 1, 'slot': context['message'], 'kind': 'bot'})
        self.assertEqual(recovery.exception.diagnostic, {'code': 'computer-recovery-required', 'stage': 'host'})
        next_context = {**context, 'message': str(uuid4())}
        with closing(host.queue()) as queue:
            queue.enqueue(owner, next_context['message'], next_context)
        host.first_boot = Mock()
        dispatcher.dispatch.side_effect = recovery.exception
        with self.assertLogs('scripts.chat_host', 'ERROR'):
            host.tick()
        with closing(host.queue()) as queue:
            self.assertEqual(self.controller_execute(
                'SELECT state FROM controller_execution.turns WHERE store=%s AND id=%s',
                (self.controller_store, next_context['message'])).fetchone()[0], 'canceled')
            failure = queue.failure(owner, next_context['message'])
            self.assertEqual(failure, {'code': 'computer-recovery-required', 'stage': 'host'})
            self.assertIn('Manage computer', public(failure)['message'])
            self.assertNotIn('workspace', public(failure)['message'].lower())
        # Interactive turn hitting StartupCapacityUnavailable below Red asks make_room to evict
        # background-idle first, then longest-idle >= 60 s on the same host; Red, background turns, and
        # held candidate locks do not evict.
        from scripts.chat_host import STOP_AFTER, GREEN, ORANGE, RED, YELLOW
        from scripts.chat_runtime import HostRouter
        self.assertEqual(STOP_AFTER[GREEN], 3600)

        def idle_candidate(host_name, *, idle_since, background=False, busy=False, idle_ok=True, running=()):
            ws = str(uuid4())
            cand = ChatHost.__new__(ChatHost)
            cand.owner = SimpleNamespace(workspace=ws, fields=lambda w=ws: {'workspace': w})
            cand.lock = threading.Lock()
            cand.session = {'generation': 1, 'started': 0.0, 'idle_since': idle_since, 'background': background}
            cand.admitting = 'slot' if busy else None
            cand.dispatched_slots = {'ended-turn'}  # Each candidate served a turn before.
            cand.turn_threads = dict.fromkeys(running)
            cand.wake_holds_start = lambda: False
            cand.idle = lambda: idle_ok
            cand.placement_host = lambda h=host_name: h
            cand.end_session = Mock()
            return cand

        now = time.monotonic()
        too_fresh = idle_candidate('host-0', idle_since=now - 10)
        busy_cand = idle_candidate('host-0', idle_since=now - 600, busy=True)
        not_idle_q = idle_candidate('host-0', idle_since=now - 500, idle_ok=False)
        running_cand = idle_candidate('host-0', idle_since=now - 950, running=('turn',))
        locked_cand = idle_candidate('host-0', idle_since=now - 700)
        locked_ready, locked_release = threading.Event(), threading.Event()
        def hold_lock():
            with locked_cand.lock:
                locked_ready.set()
                locked_release.wait(5)
        lock_thread = threading.Thread(target=hold_lock, daemon=True)
        lock_thread.start()
        self.assertTrue(locked_ready.wait(2))
        other_host = idle_candidate('cap-1', idle_since=now - 900)
        bad_session = idle_candidate('host-0', idle_since=now - 800)
        bad_session.session = {'generation': 1}
        short_idle = idle_candidate('host-0', idle_since=now - 120)
        long_idle = idle_candidate('host-0', idle_since=now - 400)
        bg_idle = idle_candidate('host-0', idle_since=now - 5, background=True)
        router = HostRouter([too_fresh, busy_cand, not_idle_q, running_cand, locked_cand, bad_session,
                             other_host, short_idle, long_idle, bg_idle])
        try:
            self.assertTrue(router.make_room('host-0', exclude=owner['workspace']))
            bg_idle.end_session.assert_called_once_with('make-room')
            long_idle.end_session.assert_not_called()
            bg_idle.session = None
            self.assertTrue(router.make_room('host-0', exclude=owner['workspace']))
            long_idle.end_session.assert_called_once_with('make-room')
            long_idle.session = None
            locked_cand.end_session.assert_not_called()
            bad_session.end_session.assert_not_called()
            too_fresh.end_session.assert_not_called()
            busy_cand.end_session.assert_not_called()
            not_idle_q.end_session.assert_not_called()
            running_cand.end_session.assert_not_called()
            other_host.end_session.assert_not_called()
            self.assertTrue(router.make_room('cap-1', exclude=owner['workspace']))
            other_host.end_session.assert_called_once_with('make-room')
        finally:
            locked_release.set()
            lock_thread.join(timeout=2)
        # Interactive turn retries below Red after make_room; Red and background turns never call make_room.
        for level in (GREEN, YELLOW, ORANGE):
            host, dispatcher, owner, context = self.host()
            host.room_turn = False
            host.pressure = lambda level=level: level
            host.first_boot.side_effect = [StartupCapacityUnavailable('busy'), None]
            host.make_room = Mock(return_value=True)
            host.tick()
            self.assertEqual(host.first_boot.call_count, 2)
            host.make_room.assert_called_once_with('host-0', exclude=owner['workspace'])
        red_host, red_disp, _red_owner, _red_ctx = self.host()
        red_host.room_turn = False
        red_host.pressure = lambda: RED
        red_host.first_boot.side_effect = StartupCapacityUnavailable('busy')
        red_host.make_room = Mock(return_value=True)
        red_host.tick()
        red_host.make_room.assert_not_called()
        red_disp.dispatch.assert_not_called()
        bg_host, bg_disp, _bg_owner, bg_ctx = self.host()
        bg_host.room_turn = False
        bg_host.pressure = lambda: GREEN
        bg_host.first_boot.side_effect = StartupCapacityUnavailable('busy')
        bg_host.make_room = Mock(return_value=True)
        bg_host.turn_admitted = lambda _tid, _ctx: True
        bg_host.admit_turn({'id': bg_ctx['message']}, {**bg_ctx, 'background': True},
                           desktop_held=False, beside=False, lease=None, warmup_deadline=None)
        bg_host.make_room.assert_not_called()
        bg_disp.dispatch.assert_not_called()
        # Evictions are capped per turn across ticks so one waiting turn cannot drain the host.
        cap_host, _cap_disp, _cap_owner, cap_ctx = self.host()
        cap_host.room_turn = False
        cap_host.pressure = lambda: GREEN
        cap_host.first_boot.side_effect = StartupCapacityUnavailable('busy')
        cap_host.make_room = Mock(return_value=True)
        cap_host.tick()
        cap_host.tick()
        self.assertEqual(cap_host.make_room.call_count, 4)
        self.assertEqual(cap_host.make_room_evictions[cap_ctx['message']], 4)
        # boot_prepared_waiting clears capacity_until and retries immediately on interactive eviction.
        bp_host, _bp_disp, bp_owner, _bp_ctx = self.host()
        bp_host.room_turn = False
        bp_host.pressure = lambda: GREEN
        bp_host.make_room = Mock(return_value=True)
        bp_host._computer = SimpleNamespace(
            capacity_until=time.monotonic() + 60,
            boot=Mock(side_effect=[StartupCapacityUnavailable('busy'), {'state': 'running', 'generation': 2}]),
        )
        bp_host.preparation_command = lambda claim: uuid4()
        res = bp_host.boot_prepared_waiting({'owner': bp_owner, 'context': {'background': False}}, {'generation': 1})
        self.assertEqual(res['generation'], 2)
        self.assertEqual(bp_host._computer.capacity_until, 0.0)
        bp_host.make_room.assert_called_once_with('host-0', exclude=bp_owner['workspace'])


    def test_busy_capacity_before_dispatch_keeps_room_turn_queued(self):
        """A room turn whose dispatch boot would not fit waits before
        any dispatch effect is admitted, and runs once capacity is free."""
        from .firecracker import StartupCapacityUnavailable
        host, dispatcher, owner, context = self.host()
        check = Mock(side_effect=[StartupCapacityUnavailable('busy'), None])
        host.store = SimpleNamespace(check_startup_capacity=check,
                                     inspect=lambda owner: {'state': 'running'})
        host.tick()
        dispatcher.dispatch.assert_not_called()
        host.end_room_turn.assert_not_called()
        host.continue_schedule.assert_not_called()
        self.assertEqual(host.failures, [])
        with closing(host.queue()) as queue:
            self.assertEqual(self.controller_execute('SELECT state FROM controller_execution.turns WHERE store=%s AND id=%s', (self.controller_store, context['message'])).fetchone()[0], 'queued')
            self.assertIsNone(queue.failure(owner, context['message']))
        host.session_waits = {}
        host.tick()
        self.assertEqual(check.call_count, 2)
        dispatcher.dispatch.assert_called_once_with(owner, context['session_digest'])
        self.assertEqual(host.failures, [])
        # A turn that defer() starts with no computer does not wait for capacity it may not use.
        check.side_effect = StartupCapacityUnavailable('busy')
        host.store.inspect = lambda owner: {'state': 'stopped', 'generation': 1, 'last_fenced_generation': 1}
        host.turns = {}
        host.backend = SimpleNamespace(ROOT_SHA=DesktopBackend.ROOT_SHA)
        host.model.defers = Mock(return_value=True)
        host.tick()
        self.assertEqual(dispatcher.dispatch.call_count, 2)
        self.assertEqual(host.model.defers.call_args.args[0]['context'], context)
        self.assertEqual(host.turns, {})  # The check records nothing; dispatch makes the deferral.
        host.model.defers.return_value = False  # An ordinary turn still waits.
        host.tick()
        self.assertEqual((check.call_count, dispatcher.dispatch.call_count), (4, 2))
        self.assertEqual(host.failures, [])

    def test_a_running_personal_computer_dispatches_without_the_capacity_check(self):
        host, dispatcher, owner, context = self.host()
        host.room_turn = False
        check = Mock()
        host.store = SimpleNamespace(check_startup_capacity=check,
                                     inspect=lambda owner: {'state': 'running'})
        host.tick()
        check.assert_not_called()
        # ADR 0260: a refused dispatch has no claim, and its turn still ends its agent message.
        refused, denying, _, turn = self.host()
        refused.room_turn = False
        refused.store = host.store
        denying.dispatch.side_effect = ProviderDenied('Bot activation no longer admitted.')
        with self.assertLogs('scripts.chat_host', 'ERROR'):
            refused.tick()
        self.assertEqual(refused.continue_schedule.call_args.args[0], turn['message'])
        dispatcher.dispatch.assert_called_once_with(owner, context['session_digest'])
        # A queued turn does not join a session whose hold ended. It ends
        # before admission; a refused end, or a busy lock, leaves the turn waiting.
        order = []
        dispatcher.dispatch = Mock(side_effect=lambda *args: order.append('dispatch'))
        host.store = SimpleNamespace(check_startup_capacity=check,
                                     inspect=lambda owner: {'state': 'running', 'generation': 1})
        host.session = {'generation': 1}
        host.backend = SimpleNamespace(running=Mock(return_value=True))
        host.held = Mock(return_value=False)
        host.end_session = Mock(side_effect=ProviderDenied('Bot session retirement remains unconfirmed.'))
        with self.assertLogs('scripts.chat_host', level='WARNING'):
            host.tick()
        self.assertEqual(order, [])
        blocked, release = threading.Event(), threading.Event()
        def hold():
            with host.lock:
                blocked.set()
                release.wait(5)
        holder = threading.Thread(target=hold)
        holder.start()
        blocked.wait(5)
        host.end_session.reset_mock()
        host.tick()
        release.set()
        holder.join()
        host.end_session.assert_not_called()
        self.assertEqual(order, [])
        host.held.return_value = True
        host.tick()
        self.assertEqual(order, ['dispatch'])
        host.end_session.assert_not_called()
        del order[:]
        host.held.return_value = False
        host.end_session = lambda reason: order.append(reason)
        host.tick()
        self.assertEqual(order, ['authority-end', 'dispatch'])
        # A dead computer ends the session while the guardian still answers held.
        del order[:]
        host.held.return_value = True
        host.backend.running.return_value = False
        host.tick()
        self.assertEqual(order, ['computer-lost', 'dispatch'])
        # ADR 0287 rule 4: a computer that the kernel killed for memory is recorded as such.
        del order[:]
        host.backend.oom_kills = lambda state: 1
        host.level_reader = SimpleNamespace(current=lambda: 3)
        with self.assertLogs('scripts.chat_host', 'ERROR') as logs:
            host.tick()
        self.assertEqual(order, ['computer-lost', 'dispatch'])
        self.assertIn('Computer killed for memory: generation=', logs.output[0])
        self.assertIn('kills=1 pressure=red', logs.output[0])
        host.backend.oom_kills = lambda state: 0
        # A fence for an ended login also stops the guest; the reason is the login, not a loss.
        del order[:]
        host.held.return_value = False
        host.tick()
        self.assertEqual(order, ['authority-end', 'dispatch'])


class PreparedBootCapacityTests(TestCase):
    """A boot inside an admitted preparation waits for busy capacity, bounded."""

    def host(self, outcomes):
        host = ChatHost.__new__(ChatHost)
        host.boot_prepared = Mock(side_effect=outcomes)
        return host


    def test_the_wait_ends_at_its_bound_and_other_denials_are_not_retried(self):
        from .firecracker import StartupCapacityUnavailable
        from scripts.chat_host import STARTUP_CAPACITY_WAIT_SECONDS
        # At the bound the turn returns to the queue. A wake and a room turn are bound to their first slot and end.
        for room, wakes, waiting in ((False, {}, 's'), (False, {'s': {}}, None), (True, {}, None)):
            host = self.host(StartupCapacityUnavailable('busy'))
            host.room_turn, host.app_wakes = room, wakes
            with patch('scripts.chat_host.time.monotonic', side_effect=[0, 1, STARTUP_CAPACITY_WAIT_SECONDS + 1]), \
                    patch('scripts.chat_host.time.sleep'):
                with self.assertRaises(StartupCapacityUnavailable) as refused:
                    host.boot_prepared_waiting({'slot': 's'}, {'generation': 1})
            self.assertEqual((host.boot_prepared.call_count, refused.exception.waiting_slot), (2, waiting))
        host = self.host(ProviderDenied('Stale generation.'))
        with patch('scripts.chat_host.time.sleep') as sleep, self.assertRaises(ProviderDenied):
            host.boot_prepared_waiting({'slot': 's'}, {'generation': 1})
        self.assertEqual(host.boot_prepared.call_count, 1)
        sleep.assert_not_called()
