"""One selected worker gate, with all existing I/O on its single owner thread."""
import asyncio
from concurrent.futures import Future
from pathlib import Path
from queue import Queue
import re
from threading import Thread

from .async_host_gate_contract import AsyncHostGate, GateCompletion
from .conversations import identifier
from .firecracker import ProviderDenied

REFUSAL = 'Selected host gate owner unavailable or conflicting.'


def _open_selected(path, configuration):
    from .host_model_gate_launch import open_host_model_gate
    return open_host_model_gate(path, configuration)


def gate_completion(completion, operation):
    """Check the fixed call before any lifecycle decision uses its result."""
    if type(completion) is not GateCompletion or completion.operation != operation:
        raise ProviderDenied(REFUSAL)
    return completion


def gate_value(completion, operation):
    """Preserve the original operation exception and deferred cancellation."""
    completion = gate_completion(completion, operation)
    if completion.error is not None:
        raise completion.error
    if completion.cancellation is not None:
        raise completion.cancellation
    return completion.value


class InlineAsyncHostGate:
    """Existing SQLite fixture and NoGate objects keep their creator thread."""
    def __init__(self, gate):
        self.gate, self.sequence = gate, 0

    async def _call(self, operation):
        self.sequence += 1
        value = error = None
        try:
            if operation != 'open':
                returned = getattr(self.gate, operation)()
                value = returned if operation == 'idle' else None
        except BaseException as exc:
            error = exc
        return GateCompletion(operation, self.sequence, value, error)

    async def open(self): return await self._call('open')
    async def acquire(self): return await self._call('acquire')
    async def attempted(self): return await self._call('attempted')
    async def terminal(self): return await self._call('terminal')
    async def release(self): return await self._call('release')
    async def idle(self): return await self._call('idle')
    async def close(self): return await self._call('close')


def async_gate(gate):
    return gate if isinstance(gate, AsyncHostGate) else InlineAsyncHostGate(gate)


async def _drain(future):
    """Cancellation is an observation; it cannot discard accepted owner work."""
    cancellation = None
    while True:
        try:
            return await asyncio.shield(future), cancellation
        except asyncio.CancelledError as exc:
            if cancellation is None:
                cancellation = exc


class SelectedAsyncHostGate:
    """The private queue accepts at most one fixed operation at a time.

    The loop never receives the factory, records, connection or gate object.
    The existing selected opener and record thread checks remain authoritative.
    """
    def __init__(self, path, configuration, *, owner, run):
        from .admission_owner import owner_checked
        self._owner = owner_checked(owner)
        identifier(run)
        if (type(configuration) is not dict or set(configuration) != {'profile_fd', 'profile_sha256'}
                or type(configuration['profile_fd']) is not int or configuration['profile_fd'] < 3
                or type(configuration['profile_sha256']) is not str
                or re.fullmatch('[a-f0-9]{64}', configuration['profile_sha256']) is None):
            raise ProviderDenied(REFUSAL)
        self._run, self._path, self._configuration = run, Path(path), dict(configuration)
        self._queue = Queue(maxsize=1)
        self._thread = self._loop = self._active = None
        self._sequence, self._closed = 0, False

    def _serve(self):
        gate = None
        while True:
            operation, future = self._queue.get()
            value = error = None
            try:
                if operation == 'open':
                    gate = _open_selected(self._path, self._configuration)
                elif operation == 'close':
                    if gate is not None:
                        closing, gate = gate, None
                        closing.close()
                elif gate is None:
                    raise ProviderDenied(REFUSAL)
                elif operation == 'acquire': gate.acquire()
                elif operation == 'attempted': gate.attempted()
                elif operation == 'terminal': gate.terminal()
                elif operation == 'release': gate.release()
                elif operation == 'idle': value = gate.idle()
                else: raise ProviderDenied(REFUSAL)
            except BaseException as exc:
                error = exc
            finally:
                self._queue.task_done()
            future.set_result((value, error))
            if operation == 'close':
                return

    async def _call(self, operation):
        loop = asyncio.get_running_loop()
        if (self._closed or self._active is not None
                or self._loop is not None and self._loop is not loop
                or operation == 'open' and self._thread is not None
                or operation not in ('open', 'close') and self._thread is None):
            raise ProviderDenied(REFUSAL)
        self._loop = loop
        self._sequence += 1
        sequence = self._sequence
        if operation == 'close' and self._thread is None:
            self._closed = True
            return GateCompletion(operation, sequence)
        future = Future()
        self._queue.put_nowait((operation, future))
        if operation == 'open':
            self._thread = Thread(target=self._serve, name='selected-host-gate', daemon=False)
            try:
                self._thread.start()
            except BaseException as exc:
                self._queue.get_nowait(); self._queue.task_done()
                self._thread = None
                return GateCompletion(operation, sequence, error=exc)
        self._active = asyncio.wrap_future(future, loop=loop)
        try:
            (value, error), cancellation = await _drain(self._active)
            if operation == 'close':
                self._closed = True
                # The database and descriptor are already closed on their owner.
                # Join off the event loop as well, including repeated cancellation.
                _, joining_cancel = await _drain(loop.run_in_executor(None, self._thread.join))
                cancellation = cancellation or joining_cancel
            return GateCompletion(operation, sequence, value, error, cancellation)
        finally:
            self._active = None

    async def open(self): return await self._call('open')
    async def acquire(self): return await self._call('acquire')
    async def attempted(self): return await self._call('attempted')
    async def terminal(self): return await self._call('terminal')
    async def release(self): return await self._call('release')
    async def idle(self): return await self._call('idle')
    async def close(self): return await self._call('close')
