"""Accepted gate I/O is not canceled away or confused with provider settlement."""
import asyncio
from contextlib import ExitStack
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, patch

from .test_async_host_gate_contract import RecordingAsyncHostGate
from .model_endpoint_transport import EndpointOllamaTransport
from .test_profiles import ollama_endpoint, ollama_profile
from . import test_local_model as wire
from testing.postgresql_test_support import POSTGRESQL
from testing.edition_test_support import model_audit_support
from testing.model_ledger_test_support import CurrentLedgerSchema, ModelLedgerPostgreSQLFixture, share_ledger_database

# docs/editions.md: the model audit of the tree; the open edition uses NullAudit.
ModelAuditFixture, share_audit_database = model_audit_support()


@skipUnless(POSTGRESQL, 'Requires verified-TLS PostgreSQL.')
class AsyncGateTransportTests(CurrentLedgerSchema, ModelLedgerPostgreSQLFixture, ModelAuditFixture,
                              IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.body = wire.frame(text='synthetic') + wire.DONE
        self.gate = RecordingAsyncHostGate()
        await self.gate.open()
        self.transport = EndpointOllamaTransport(ollama_endpoint(), gate=self.gate, text_batch_seconds=0)
        self.transport.preflight = AsyncMock()
        self.payload = ollama_profile().request(dict(instructions='fixed', tools=[],
            messages=[dict(role='user', content='synthetic')]))[0]
        fixture = self
        class Response:
            status, content_type = 200, 'application/x-ndjson'
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            @property
            def content(self): return self
            async def iter_chunked(self, count): yield fixture.body
        class Session:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            def post(self, *args, **kwargs):
                fixture.calls.append('POST')
                return Response()
        self.stack = ExitStack()
        self.stack.enter_context(patch('workspaces.local_model.aiohttp.ClientSession', return_value=Session()))
        self.addCleanup(self.stack.close)
        self.tasks = []
        self.addAsyncCleanup(self.cleanup_tasks)

    async def cleanup_tasks(self):
        for barrier in self.gate.barriers.values(): barrier.set()
        for task in (*self.tasks, *self.transport._readers):
            if not task.done(): task.cancel()
        await asyncio.gather(*self.tasks, *self.transport._readers, return_exceptions=True)

    async def consume(self):
        return [event async for event in self.transport.events(self.payload, None)]

    def start(self):
        task = asyncio.create_task(self.consume()); self.tasks.append(task); return task

    async def wait_call(self, operation):
        for _ in range(1000):
            if operation in self.gate.calls: return
            await asyncio.sleep(.001)
        self.fail('Expected gate operation did not start: '+operation)

    async def test_late_acquire_cancel_releases_the_original_lock_without_post(self):
        barrier = self.gate.barriers['acquire'] = asyncio.Event()
        task = self.start(); await self.wait_call('acquire')
        task.cancel(); await asyncio.sleep(0)
        self.assertFalse(task.done())
        barrier.set()
        with self.assertRaises(asyncio.CancelledError): await task
        self.assertFalse(self.gate.locked)
        self.assertEqual(self.gate.busy, 0)
        self.assertNotIn('attempted', self.gate.calls)
        self.assertEqual(self.calls, [])

    async def test_busy_acquire_error_with_cancellation_never_retries_or_posts(self):
        from .firecracker import ProviderDenied
        from .model_broker import ModelNotAttempted
        busy = ProviderDenied('Platform model invocation active.')
        self.gate.faults['acquire'] = (False, busy)
        barrier = self.gate.barriers['acquire'] = asyncio.Event()
        task = self.start(); await self.wait_call('acquire')
        task.cancel(); await asyncio.sleep(0)
        self.assertFalse(task.done())
        # The one-shot busy fault now clears. A retry would acquire and POST.
        barrier.set()
        result = (await asyncio.gather(task, return_exceptions=True))[0]
        self.assertEqual(self.calls, [])
        self.assertEqual(self.gate.calls, ['open', 'acquire'])
        self.assertIsInstance(result, ModelNotAttempted)
        self.assertIs(result.__cause__, busy)
        completion = self.gate.completions[-1]
        self.assertIs(completion.error, busy)
        self.assertIsInstance(completion.cancellation, asyncio.CancelledError)
        self.assertFalse(self.gate.locked)
        self.assertEqual(self.gate.busy, 0)

    async def test_known_attempt_ack_after_cancel_clears_only_the_proven_no_post_case(self):
        barrier = self.gate.barriers['attempted'] = asyncio.Event()
        task = self.start(); await self.wait_call('attempted')
        task.cancel(); await asyncio.sleep(0); task.cancel(); await asyncio.sleep(0)
        self.assertFalse(task.done()); self.assertTrue(self.gate.locked)
        self.assertEqual(self.calls, [])
        barrier.set()
        result = await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.calls, [])
        self.assertIsInstance(result[0], asyncio.CancelledError)
        self.assertEqual(self.gate.calls, ['open', 'acquire', 'attempted', 'terminal', 'release'])
        self.assertFalse(self.gate.locked)
        self.assertEqual(self.gate.busy, 0)
        self.assertEqual(self.calls, [])


    async def test_reader_shutdown_waits_for_accepted_terminal_before_gate_close(self):
        barrier = self.gate.barriers['terminal'] = asyncio.Event()
        consumer = self.start(); await self.wait_call('terminal')
        shutdown = asyncio.create_task(self.transport.stop_readers()); self.tasks.append(shutdown)
        await asyncio.sleep(0); shutdown.cancel(); await asyncio.sleep(0)
        self.assertFalse(shutdown.done())
        self.assertTrue(self.gate.locked)
        barrier.set()
        with self.assertRaises(asyncio.CancelledError): await shutdown
        await consumer
        self.assertTrue(all(task.done() for task in self.transport._readers))
        self.assertFalse(self.gate.locked)
        self.assertIsNone((await self.gate.close()).error)
        self.assertTrue(self.gate.closed)


    async def test_existing_broker_reserves_audit_before_gate_and_provider_admission(self):
        fixture = share_audit_database(share_ledger_database(wire.BrokerTests('runTest'), self), self)
        try:
            fixture.setUp()
        finally:
            for cleanup, args, kwargs in fixture._cleanups:
                self.addCleanup(cleanup, *args, **kwargs)
            fixture._cleanups.clear()
        fixture.content['tools'] = []
        original = self.gate.attempted
        async def attempted():
            self.assertTrue(fixture.audit_events)
            self.assertEqual(fixture.audit_events[0]['action'], 'reserve')
            self.assertEqual(self.calls, [])
            return await original()
        self.gate.attempted = attempted
        result = await fixture.broker(profile=ollama_profile(), transport=self.transport).respond(
            'trusted', fixture.request)
        self.assertEqual(result, 'completed')
        self.assertEqual(self.calls, ['POST'])
        self.assertEqual(fixture.audit_events[-1]['action'], 'finish')
        self.assertEqual(fixture.audit_events[-1]['outcome'], 'completed')

    async def test_missing_broker_audit_capacity_refuses_before_any_gate_or_post(self):
        fixture = share_audit_database(share_ledger_database(wire.BrokerTests('runTest'), self), self)
        try:
            fixture.setUp()
        finally:
            for cleanup, args, kwargs in fixture._cleanups:
                self.addCleanup(cleanup, *args, **kwargs)
            fixture._cleanups.clear()
        fixture.content['tools'] = []
        from .firecracker import ProviderDenied
        reservations = []
        def unavailable(request):
            reservations.append(request)
            return None
        with self.assertRaises(ProviderDenied):
            await fixture.broker(profile=ollama_profile(), transport=self.transport,
                audit=unavailable).respond('trusted', fixture.request)
        self.assertEqual([request['action'] for request in reservations], ['reserve'])
        self.assertEqual(self.gate.calls, ['open'])
        self.assertEqual(self.calls, [])
