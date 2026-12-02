"""A real private lock file and an in-process busy flag prove owner affinity and accepted-operation lifetime."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from uuid import uuid4

from .async_host_gate import SelectedAsyncHostGate
from .firecracker import ProviderDenied
from .local_model import HostModelGate
from .test_local_model import FakeHostGateRecords, fake_host_gate


class AsyncGateOwnerTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = TemporaryDirectory(); self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'gate.db'
        self.owner = {name: str(uuid4()) for name in ('tenant', 'subject', 'workspace')}
        self.calls, self.barriers, self.entered, self.faults = [], {}, {}, {}
        self.tasks = []
        fixture = self
        class Gate(HostModelGate):
            def __init__(self):
                self.thread = threading.get_ident()
                fixture.calls.append(('open', self.thread))
                if not fixture.path.exists():
                    fake_host_gate(fixture.path, create=True).close()
                super().__init__(fixture.path, records=FakeHostGateRecords(fixture.path))
            def call(self, operation, body):
                if threading.get_ident() != self.thread:
                    raise AssertionError('Gate crossed its creator thread.')
                fixture.calls.append((operation, threading.get_ident()))
                if operation in fixture.barriers:
                    fixture.entered[operation].set()
                    if not fixture.barriers[operation].wait(5):
                        raise TimeoutError('Synthetic owner barrier expired.')
                result = body()
                if operation in fixture.faults:
                    raise fixture.faults[operation]
                return result
            def acquire(self): return self.call('acquire', super().acquire)
            def attempted(self): return self.call('attempted', super().attempted)
            def terminal(self): return self.call('terminal', super().terminal)
            def release(self): return self.call('release', super().release)
            def idle(self): return self.call('idle', super().idle)
            def close(self): return self.call('close', super().close)
        self.opener = patch('workspaces.async_host_gate._open_selected', side_effect=lambda *_: Gate())
        self.opener.start(); self.addCleanup(self.opener.stop)
        self.gate = SelectedAsyncHostGate(self.path, dict(profile_fd=100, profile_sha256='a'*64),
                                         owner=self.owner, run=str(uuid4()))
        self.addAsyncCleanup(self.cleanup_owner)
        self.assertIsNone((await self.gate.open()).error)

    async def cleanup_owner(self):
        for barrier in self.barriers.values(): barrier.set()
        for task in self.tasks:
            if not task.done(): task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if not self.gate._closed:
            self.assertIsNone((await self.gate.close()).error)

    def start(self, coroutine):
        task = asyncio.create_task(coroutine); self.tasks.append(task); return task

    async def wait_entered(self, operation):
        for _ in range(1000):
            if self.entered[operation].is_set(): return
            await asyncio.sleep(.001)
        self.fail('Owner did not enter the synthetic barrier.')

    def block(self, operation):
        self.barriers[operation] = threading.Event()
        self.entered[operation] = threading.Event()

    async def test_construction_all_operations_and_close_keep_the_same_owner_thread(self):
        await self.gate.acquire(); await self.gate.attempted(); await self.gate.terminal()
        await self.gate.release()
        self.assertTrue((await self.gate.idle()).value)
        await self.gate.close()
        threads = {thread for _, thread in self.calls}
        self.assertEqual(len(threads), 1)
        self.assertNotIn(threading.get_ident(), threads)
        self.assertFalse(self.gate._thread.is_alive())


    async def test_repeated_cancel_cannot_drop_an_accepted_attempted_write(self):
        await self.gate.acquire(); self.block('attempted')
        task = self.start(self.gate.attempted())
        await self.wait_entered('attempted')
        task.cancel(); await asyncio.sleep(0); task.cancel(); await asyncio.sleep(0)
        self.assertFalse(task.done())
        with self.assertRaises(ProviderDenied): await self.gate.release()
        self.barriers['attempted'].set(); result = await task
        self.assertIsNone(result.error)
        self.assertIsInstance(result.cancellation, asyncio.CancelledError)
        self.assertFalse((await self.gate.idle()).value)
        await self.gate.release(); await self.gate.close()
        self.assertEqual(FakeHostGateRecords(self.path).read_busy(), 1)
        self.assertEqual([op for op, _ in self.calls].count('attempted'), 1)


    async def test_cancelled_terminal_returns_its_actual_ack_before_release(self):
        await self.gate.acquire(); await self.gate.attempted(); self.block('terminal')
        task = self.start(self.gate.terminal())
        await self.wait_entered('terminal'); task.cancel(); await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.barriers['terminal'].set(); result = await task
        self.assertIsNone(result.error)
        self.assertIsInstance(result.cancellation, asyncio.CancelledError)
        self.assertTrue((await self.gate.idle()).value)
        self.assertEqual([op for op, _ in self.calls].count('terminal'), 1)

    async def test_invalid_owner_or_capability_refuses_before_owner_thread_creation(self):
        for changed in ({}, {**self.owner, 'tenant': ''}, {**self.owner, 'extra': 'x'}):
            with self.subTest(owner=changed), self.assertRaises(ProviderDenied):
                SelectedAsyncHostGate(self.path, dict(profile_fd=100, profile_sha256='a'*64),
                                      owner=changed, run=str(uuid4()))
        with self.assertRaises(ProviderDenied):
            SelectedAsyncHostGate(self.path, dict(profile_fd=2, profile_sha256='a'*64),
                                  owner=self.owner, run=str(uuid4()))

    async def test_close_error_still_joins_the_owner_without_replaying_close(self):
        lost = OSError('Synthetic close acknowledgement loss')
        self.faults['close'] = lost
        result = await self.gate.close()
        self.assertIs(result.error, lost)
        self.assertFalse(self.gate._thread.is_alive())
        self.assertEqual([op for op, _ in self.calls].count('close'), 1)

    async def test_unexpected_partial_open_error_closes_resources_on_the_same_owner(self):
        import hashlib
        from unittest.mock import Mock
        from . import host_model_gate_launch as selected
        class Unexpected(BaseException): pass
        failure = Unexpected('Synthetic setup interruption')
        threads = []
        records, factory = Mock(), Mock()
        factory.open_backend.return_value = records
        records.close.side_effect = lambda: threads.append(threading.get_ident())
        factory.close.side_effect = lambda: threads.append(threading.get_ident())
        owner = SelectedAsyncHostGate(self.path, dict(profile_fd=100,
            profile_sha256=hashlib.sha256(b'{}').hexdigest()), owner=self.owner, run=str(uuid4()))
        with patch('workspaces.async_host_gate._open_selected', wraps=selected.open_host_model_gate), patch.object(
                selected, 'protect_host_gate_profile'), patch.object(selected.os, 'pread', return_value=b'{}'), patch.object(
                selected, 'HostGateConnectionFactory', return_value=factory), patch.object(
                selected, 'HostModelGate', side_effect=failure):
            try:
                result = await owner.open()
                self.assertIs(result.error, failure)
            finally:
                self.assertIsNone((await owner.close()).error)
        records.close.assert_called_once(); factory.close.assert_called_once()
        self.assertEqual(len(set(threads)), 1)
        self.assertNotEqual(threads[0], threading.get_ident())
        self.assertFalse(owner._thread.is_alive())
