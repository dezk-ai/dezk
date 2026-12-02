"""Readiness application-guard tests; no guest or OS retirement qualification."""
import multiprocessing
import signal
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
import threading
import time
from unittest import TestCase
from unittest.mock import Mock, patch

from .browser_network import (FIXTURE_ROUTE, GUARDIAN_READINESS_DEADLINE_SECONDS,
                              GUARDIAN_READINESS_TARGET_SECONDS,
                              GuardianReadinessUnavailable, guardian_main,
                              start_guardian)
from .firecracker import ProviderDenied


def term_resistant_child(ready):
    """Disposable spawned child; alarm bounds survival if the parent test fails."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.alarm(20)
    ready.set()
    while True:
        signal.pause()


# The synthetic guardian binds just after this target, as a real one would after the service target.
SYNTHETIC_READINESS_TARGET = .5


def delayed_synthetic_guardian(_state, _providerroot, _auditsocket, socketpath,
                               _dispatch, _authority_config, _mandatory_routes,
                               _route_authority, *, window_seconds):
    """Bind after the service target and before its bounded operational deadline."""
    del window_seconds
    signal.alarm(20)
    time.sleep(SYNTHETIC_READINESS_TARGET + .15)
    path = Path(socketpath)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        server.listen(4)
        while True:
            connection, _ = server.accept()
            with connection:
                connection.recv(65537)
                connection.sendall(b'{"ok":true,"result":{"ready":true}}\n')


class GuardianReadinessTests(TestCase):


    def test_successful_reply_after_readiness_deadline_is_not_accepted(self):
        clock = [0.0]
        child = Mock(exitcode=None)
        child.is_alive.return_value = True
        def terminated():
            child.is_alive.return_value = False
            child.exitcode = -15
        child.terminate.side_effect = terminated
        def late_reply(*args, **kwargs):
            clock[0] = GUARDIAN_READINESS_DEADLINE_SECONDS + 1
            return {'ready': True}
        with patch('workspaces.browser_network.multiprocessing.get_context') as context, patch('workspaces.browser_network.teardown') as cleanup, patch('workspaces.browser_network.time.monotonic', side_effect=lambda: clock[0]), patch('workspaces.browser_network.rpc', side_effect=late_reply):
            context.return_value.Process.return_value = child
            with self.assertLogs('workspaces.browser_network', level='WARNING') as logs, self.assertRaises(ProviderDenied):
                start_guardian({}, '/unused', '/unused-audit', '/unused-socket')
            self.assertIn('probe=late-reply', logs.output[0])
            child.terminate.assert_called_once()
            cleanup.assert_called_once_with({})


    def test_concurrent_spawn_can_miss_target_without_false_failure(self):
        """Synthetic child contention exercises process and Unix-socket readiness only."""
        with TemporaryDirectory() as directory:
            paths = [Path(directory) / f'guardian-{index}.sock' for index in range(3)]
            processes = []
            process_lock = threading.Lock()
            def start(path):
                began = time.monotonic()
                process = start_guardian({}, directory, 'unused-audit', path,
                                         readiness_target=SYNTHETIC_READINESS_TARGET)
                with process_lock:
                    processes.append(process)
                return time.monotonic() - began
            try:
                with patch('workspaces.browser_network.guardian_main',
                           delayed_synthetic_guardian), \
                        self.assertLogs('workspaces.browser_network', level='WARNING') as logs, \
                        ThreadPoolExecutor(max_workers=len(paths)) as workers:
                    elapsed = list(workers.map(start, paths))
                self.assertTrue(all(SYNTHETIC_READINESS_TARGET < value
                                    < GUARDIAN_READINESS_DEADLINE_SECONDS
                                    for value in elapsed))
                self.assertEqual(sum('Guardian readiness target missed:' in line
                                     for line in logs.output), len(paths))
            finally:
                for process in processes:
                    process.terminate()
                for process in processes:
                    process.join(5)
                    if not process.is_alive():
                        process.close()


    def test_unreaped_child_blocks_readiness_retry_even_after_resource_cleanup(self):
        child = Mock(exitcode=None)
        child.is_alive.return_value = True
        clock = [0.0]
        def unready(*args, **kwargs):
            clock[0] = GUARDIAN_READINESS_DEADLINE_SECONDS + 1
            raise ProviderDenied('Unready')
        with patch('workspaces.browser_network.multiprocessing.get_context') as context, \
                patch('workspaces.browser_network.time.monotonic', side_effect=lambda: clock[0]), \
                patch('workspaces.browser_network.rpc', side_effect=unready), \
                patch('workspaces.browser_network.teardown') as cleanup:
            context.return_value.Process.return_value = child
            with self.assertRaisesRegex(ProviderDenied, 'cleanup remains unconfirmed') as caught:
                start_guardian({}, '/unused', '/unused', '/absent-guardian')
        self.assertNotIsInstance(caught.exception, GuardianReadinessUnavailable)
        child.kill.assert_called_once()
        cleanup.assert_called_once_with({})

    def test_real_spawned_term_resistant_child_is_reaped_before_teardown(self):
        context = multiprocessing.get_context('spawn')
        ready = context.Event()
        child = context.Process(target=term_resistant_child, args=(ready,))
        clock = [0.0]
        def unready(*args, **kwargs):
            clock[0] = GUARDIAN_READINESS_DEADLINE_SECONDS + 1
            raise ProviderDenied('Synthetic pre-bind timeout')
        def started(process):
            self.assertIs(process, child)
            self.assertTrue(ready.wait(5), 'Child did not install its signal handler.')
        def cleanup(state):
            self.assertFalse(child.is_alive())
            self.assertEqual(child.exitcode, -signal.SIGKILL)
            self.assertNotIn(child, multiprocessing.active_children())
        began = time.perf_counter()
        try:
            with patch('workspaces.browser_network.multiprocessing.get_context') as factory, \
                    patch('workspaces.browser_network.time', SimpleNamespace(
                        monotonic=lambda: clock[0], sleep=time.sleep)), \
                    patch('workspaces.browser_network.rpc', side_effect=unready), \
                    patch('workspaces.browser_network.teardown', side_effect=cleanup) as teardown, \
                    patch('workspaces.browser_network.GUARDIAN_TERM_GRACE_SECONDS', .2):
                factory.return_value.Process.return_value = child
                with self.assertRaises(GuardianReadinessUnavailable):
                    start_guardian({}, '/unused', '/unused', '/absent-guardian', on_started=started)
                teardown.assert_called_once_with({})
            self.assertLess(time.perf_counter() - began, 12)
        finally:
            if child.pid is not None:
                if child.is_alive():
                    child.kill()
                child.join(5)
                if not child.is_alive():
                    child.close()
