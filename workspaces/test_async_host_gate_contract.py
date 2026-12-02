"""The pre-code port fake retains accepted writes and their exact uncertainty."""
import asyncio
from unittest import IsolatedAsyncioTestCase

from .async_host_gate_contract import GateCompletion
from .firecracker import ProviderDenied


class RecordingAsyncHostGate:
    """Executable port fake, not evidence of threading or PostgreSQL enforcement.

    Test-only barriers hold an accepted operation before its effect.
    A fault tuple selects whether its effect occurs before the original error.
    Cancellation never removes the accepted operation from the record.
    """
    def __init__(self, *, busy=0, barriers=None, faults=None):
        if type(busy) is not int or busy not in (0, 1):
            raise ValueError('Binary synthetic gate flag required.')
        self.busy, self.locked, self.opened, self.closed = busy, False, False, False
        self.barriers, self.faults = dict(barriers or {}), dict(faults or {})
        self.calls, self.completions, self.active = [], [], False

    async def _call(self, operation):
        if self.active or self.closed:
            raise ProviderDenied('Selected host gate operation unavailable.')
        self.active = True
        sequence = len(self.calls) + 1
        self.calls.append(operation)
        cancellation = error = value = None
        try:
            barrier = self.barriers.get(operation)
            while barrier is not None and not barrier.is_set():
                try:
                    await barrier.wait()
                except asyncio.CancelledError as exc:
                    if cancellation is None:
                        cancellation = exc
            fault = self.faults.pop(operation, None)
            if fault is not None and not fault[0]:
                raise fault[1]
            if operation == 'open':
                if self.opened:
                    raise ProviderDenied('Selected host gate already open.')
                self.opened = True
            elif not self.opened:
                raise ProviderDenied('Selected host gate is not open.')
            elif operation == 'acquire':
                if self.locked:
                    raise ProviderDenied('Platform model invocation active.')
                if self.busy:
                    raise ProviderDenied('Previous model computation requires reconciliation.')
                self.locked = True
            elif operation in ('attempted', 'terminal'):
                if not self.locked:
                    raise ProviderDenied('Model host gate not held.')
                self.busy = int(operation == 'attempted')
            elif operation == 'idle':
                value = self.busy == 0
            elif operation == 'release':
                self.locked = False
            elif operation == 'close':
                self.locked, self.closed = False, True
            if fault is not None:
                raise fault[1]
        except BaseException as exc:
            error, value = exc, None
        finally:
            self.active = False
        result = GateCompletion(operation, sequence, value, error, cancellation)
        self.completions.append(result)
        return result

    async def open(self): return await self._call('open')
    async def acquire(self): return await self._call('acquire')
    async def attempted(self): return await self._call('attempted')
    async def terminal(self): return await self._call('terminal')
    async def release(self): return await self._call('release')
    async def idle(self): return await self._call('idle')
    async def close(self): return await self._call('close')


class GateOwnerContractTests(IsolatedAsyncioTestCase):
    async def test_cancel_does_not_drop_an_accepted_attempted_write(self):
        barrier = asyncio.Event()
        gate = RecordingAsyncHostGate(barriers={'attempted': barrier})
        await gate.open(); await gate.acquire()
        task = asyncio.create_task(gate.attempted())
        await asyncio.sleep(0)
        task.cancel(); await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.assertTrue(gate.locked)
        self.assertEqual(gate.busy, 0)
        with self.assertRaises(ProviderDenied):
            await gate.close()
        task.cancel(); await asyncio.sleep(0)
        barrier.set()
        result = await task
        self.assertIsNone(result.error)
        self.assertIsInstance(result.cancellation, asyncio.CancelledError)
        self.assertEqual(gate.busy, 1)
        await gate.release()
        self.assertEqual(gate.busy, 1)
        self.assertEqual(gate.calls.count('attempted'), 1)

    async def test_lost_attempt_ack_retains_the_effect_and_original_error(self):
        lost = OSError('synthetic acknowledgement loss')
        gate = RecordingAsyncHostGate(faults={'attempted': (True, lost)})
        await gate.open(); await gate.acquire()
        result = await gate.attempted()
        self.assertIs(result.error, lost)
        self.assertEqual(gate.busy, 1)
        self.assertNotIn('terminal', gate.calls)
        await gate.release()
        self.assertIsInstance((await gate.acquire()).error, ProviderDenied)


    async def test_closed_completion_shapes_refuse_ambiguous_values(self):
        for fields in (dict(operation='sql', sequence=1), dict(operation='idle', sequence=1),
                       dict(operation='terminal', sequence=True),
                       dict(operation='terminal', sequence=1, value=True),
                       dict(operation='idle', sequence=1, value=True, error=OSError())):
            with self.subTest(fields=fields), self.assertRaises(ProviderDenied):
                GateCompletion(**fields)
        self.assertFalse(GateCompletion('idle', 1, False).value)
