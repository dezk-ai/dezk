"""Synthetic launcher lifetime checks; no PostgreSQL or OS isolation qualification."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

# LiveModelFixture retains script-level imports such as fixture_helpers.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from scripts import host_model_gate_launcher as host
from workspaces.firecracker import ProviderDenied


class HostGateQuiescenceTests(TestCase):
    @contextmanager
    def configured(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            root.chmod(0o700)
            profile = root / 'profile'
            profile.write_bytes(b'synthetic checked gate profile')
            profile.chmod(0o600)
            gate = root / 'gate.lock'
            gate.touch(mode=0o600)
            worker = root / 'worker.lock'
            uid = os.geteuid()
            identity = (gate.stat().st_dev, gate.stat().st_ino)
            state = SimpleNamespace(busy=0, setup_error=None, read_error=None,
                                    close_error=None, factory_close_error=None, factories=[], descriptors=[], events=[])
            testcase = self

            class Records:
                def __init__(self, factory):
                    self.factory, self.closed, self.reads = factory, False, 0

                def check_lock(self, descriptor):
                    testcase.assertFalse(self.closed)
                    info = os.fstat(descriptor)
                    if (info.st_dev, info.st_ino) != identity:
                        raise ProviderDenied('Synthetic selected inode mismatch.')
                    state.events.append('check-lock')

                def read_busy(self):
                    testcase.assertFalse(self.closed)
                    self.reads += 1
                    state.events.append('read-busy')
                    if state.read_error is not None:
                        raise state.read_error
                    return state.busy

                def close(self):
                    testcase.assertFalse(self.factory.closed)
                    self.closed = True
                    state.events.append('backend-close')
                    if state.close_error is not None and self.reads:
                        raise state.close_error

            class Factory:
                def __init__(self, descriptor, *, expected_uid):
                    testcase.assertEqual(expected_uid, uid)
                    self.descriptor, self.closed, self.backends = descriptor, False, []
                    self.profile = SimpleNamespace(schema_version=2)
                    state.factories.append(self)

                def open_backend(self):
                    state.events.append('backend-open')
                    if state.setup_error is not None:
                        raise state.setup_error
                    result = Records(self)
                    self.backends.append(result)
                    return result

                def close(self):
                    testcase.assertTrue(all(record.closed for record in self.backends))
                    self.closed = True
                    state.events.append('factory-close')
                    if state.factory_close_error is not None and any(record.reads for record in self.backends):
                        raise state.factory_close_error

            open_profiles = set()
            original_close = os.close

            def close(descriptor):
                if descriptor in open_profiles:
                    state.events.append('profile-close')
                    open_profiles.remove(descriptor)
                original_close(descriptor)

            def descriptor(path, *, expected_uid, expected_gid, supplementary_groups):
                self.assertEqual(expected_uid, uid)
                self.assertEqual((expected_gid, supplementary_groups), (uid, ()))
                result = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
                state.descriptors.append(result)
                open_profiles.add(result)
                return result

            launcher = host.HostGateLauncher(runtime_profile=profile,
                profile_sha256=hashlib.sha256(profile.read_bytes()).hexdigest(),
                binding={'synthetic': True}, service_uid=uid)
            with mock.patch.object(host.os, 'geteuid', return_value=0), \
                    mock.patch.object(host.os, 'close', side_effect=close), \
                    mock.patch.object(host, 'host_gate_descriptor_for_service', side_effect=descriptor), \
                    mock.patch.object(host, 'HostGateConnectionFactory', Factory), \
                    mock.patch.object(host, 'profile_binding', return_value={'synthetic': True}):
                yield launcher, state, profile, worker, gate
            for factory in state.factories:
                self.assertTrue(factory.closed)
            for opened in state.descriptors:
                with self.assertRaises(OSError):
                    os.fstat(opened)

    def test_one_backend_per_observation_and_fresh_busy_result(self):
        with self.configured() as (launcher, state, _, worker, gate):
            self.assertTrue(launcher.quiescent(worker, gate))
            self.assertEqual(len(state.factories), 1)
            self.assertEqual(state.events, ['backend-open', 'check-lock', 'read-busy',
                                            'profile-close', 'backend-close', 'factory-close'])
            self.assertEqual(state.factories[0].backends[0].reads, 1)
            state.busy = 1
            self.assertFalse(launcher.quiescent(worker, gate))
            self.assertEqual(len(state.factories), 2)
            self.assertEqual([len(factory.backends) for factory in state.factories], [1, 1])
            self.assertEqual([factory.backends[0].reads for factory in state.factories], [1, 1])

        # A failed remote turn settles independently of unrelated local work.
        from scripts.published_bot_model_fixture import LiveModelFixture
        from workspaces.denials import DiagnosticDenied, diagnostic, from_exception
        from workspaces.model_worker_state import worker_lease
        with self.configured() as (launcher, state, _, worker, gate):
            state.busy = 1
            fixture = object.__new__(LiveModelFixture)
            fixture.root = worker.parent
            fixture.account = SimpleNamespace(pw_uid=worker.parent.stat().st_uid, pw_gid=worker.parent.stat().st_gid)
            fixture.owners = [object()]
            fixture.host_gate_launcher = launcher
            # ADR 0300 decision 4: the proof and the lease are each turn's own.
            run, other = 'run-a', 'run-b'
            lease = fixture.turn_folder(fixture.root) / f'{run}.lock'
            fixture.remote_workers = {(fixture.root, run): True}
            with mock.patch('scripts.published_bot_model_fixture.HOST_MODEL_GATE', gate):
                self.assertTrue(fixture.quiescent(run=run))
                fixture.remote_workers[(fixture.root, run)] = False  # A new turn has no prior proof.
                self.assertFalse(fixture.quiescent(run=run))
                report = {'completed': False, 'diagnostic': diagnostic('model-context-limit'),
                          'host_gate_required': False, 'stream_settled': True, 'audit_stopped': True}
                with self.assertRaises(DiagnosticDenied) as refused:
                    fixture.worker_result(fixture.root, json.dumps(report), 1, run)
                self.assertEqual(from_exception(refused.exception)['code'], 'model-context-limit')
                self.assertTrue(fixture.quiescent(run=run))
                with mock.patch.object(os, 'geteuid', return_value=fixture.account.pw_uid), worker_lease(lease):
                    self.assertFalse(fixture.quiescent(run=run))
                    self.assertFalse(fixture.quiescent())  # every worker of the root
                # While another turn's worker runs, the shared gate cannot say whose work it is busy with:
                # a turn's own check is its lease, and the root's check stays busy.
                fixture.remote_workers[(fixture.root, run)] = False
                with mock.patch.object(os, 'geteuid', return_value=fixture.account.pw_uid), \
                        worker_lease(lease.with_name(f'{other}.lock')):
                    self.assertTrue(fixture.quiescent(run=run))
                    self.assertFalse(fixture.quiescent())
                fixture.remote_workers[(fixture.root, run)] = True
                for change in ({'stream_settled': False}, {'host_gate_required': True},
                               {'host_gate_required': None}, {'audit_stopped': False}):
                    with self.subTest(change=change), self.assertRaises(DiagnosticDenied):
                        fixture.worker_result(fixture.root, json.dumps({**report, **change}), 1, run)
                    self.assertFalse(fixture.quiescent(run=run))
                    state.busy = 0
                    self.assertTrue(fixture.quiescent(run=run))  # Early refusal/crash can still retire.
                    fixture.owners.append(object())
                    state.busy = 1
                    self.assertTrue(fixture.quiescent(run=run))  # Other owners retain their lease check.
                    with mock.patch.object(os, 'geteuid', return_value=fixture.account.pw_uid), worker_lease(lease):
                        self.assertFalse(fixture.quiescent(run=run))
                    fixture.owners.pop()
                for malformed in ('not-json', '[]'):
                    with self.subTest(malformed=malformed), self.assertRaises(DiagnosticDenied):
                        fixture.worker_result(fixture.root, malformed, 1, run)
                    self.assertFalse(fixture.quiescent(run=run))
                    state.busy = 0
                    self.assertTrue(fixture.quiescent(run=run))
                    fixture.owners.append(object())
                    self.assertTrue(fixture.quiescent())
                    fixture.owners.pop()
                    state.busy = 1
                # A completed remote turn and an audit that stopped use the same proof.
                self.assertEqual(fixture.worker_result(fixture.root, json.dumps({
                    **report, 'completed': True}), 0, run)['completed'], True)
                self.assertTrue(fixture.quiescent(run=run))
                fixture.root_of = lambda key: worker.parent / 'other'
                fixture.root_key = lambda fields: 'other'
                self.assertFalse(fixture.quiescent(SimpleNamespace(fields=lambda: {})))
                fixture.remote_workers.clear()  # Local turns still check the gate.
                self.assertFalse(fixture.quiescent())
                state.busy = 0
                self.assertTrue(fixture.quiescent())

    def test_file_locks_and_selected_inode_still_refuse_before_busy_read(self):
        with self.configured() as (launcher, state, _, worker, gate):
            worker.touch(mode=0o600)
            for path in (worker, gate):
                with self.subTest(path=path):
                    held = os.open(path, os.O_RDWR)
                    try:
                        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        self.assertFalse(launcher.quiescent(worker, gate))
                        self.assertEqual(state.factories[-1].backends[0].reads, 0)
                    finally:
                        os.close(held)
            gate.rename(gate.with_suffix('.old'))
            gate.touch(mode=0o600)
            self.assertFalse(launcher.quiescent(worker, gate))
            self.assertEqual(state.factories[-1].backends[0].reads, 0)

    def test_nonroot_and_wrong_service_binding_refuse_before_backend_use(self):
        with self.configured() as (launcher, state, _, worker, gate):
            with mock.patch.object(host.os, 'geteuid', return_value=1):
                self.assertFalse(launcher.quiescent(worker, gate))
            self.assertEqual(state.factories, [])
            with mock.patch.object(host, 'profile_binding', return_value={'other': True}):
                self.assertFalse(launcher.quiescent(worker, gate))
            self.assertEqual(len(state.factories), 1)
            self.assertEqual(state.factories[0].backends, [])

    def test_each_call_rechecks_profile_and_closes_after_failures(self):
        with self.configured() as (launcher, state, profile, worker, gate):
            state.setup_error = ProviderDenied('Synthetic backend setup refusal.')
            self.assertFalse(launcher.quiescent(worker, gate))
            state.setup_error = None
            state.read_error = ProviderDenied('Synthetic busy read refusal.')
            self.assertFalse(launcher.quiescent(worker, gate))
            state.read_error = None
            factories = len(state.factories)
            profile.write_bytes(b'changed synthetic profile')
            self.assertFalse(launcher.quiescent(worker, gate))
            self.assertEqual(len(state.factories), factories)

    def test_backend_and_factory_cleanup_errors_keep_their_precedence(self):
        with self.configured() as (launcher, state, _, worker, gate):
            backend_error = OSError('Synthetic backend close failure.')
            state.close_error = backend_error
            with self.assertRaises(OSError) as raised:
                launcher.quiescent(worker, gate)
            self.assertIs(raised.exception, backend_error)
            self.assertEqual(state.events[-2:], ['profile-close', 'backend-close'])
            self.assertFalse(state.factories[-1].closed)
            state.close_error = None
            state.factories[-1].close()  # Fixture cleanup after the pinned short-circuit.
            factory_error = OSError('Synthetic factory close failure.')
            state.factory_close_error = factory_error
            with self.assertRaises(OSError) as raised:
                launcher.quiescent(worker, gate)
            self.assertIs(raised.exception, factory_error)
            self.assertEqual(state.events[-3:], ['profile-close', 'backend-close', 'factory-close'])
