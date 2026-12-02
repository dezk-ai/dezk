"""Fixture adapter tests with a synthetic transport and disposable model gate."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from scripts.model_delivery_checkpoint import DeliveryCheckpoint
from .firecracker import ProviderDenied
from .test_local_model import fake_host_gate


class DeliveryCheckpointTests(IsolatedAsyncioTestCase):
    async def test_completion_precedes_prefix_and_checkpoint_contains_no_answer(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            gate = fake_host_gate(root / 'gate.db', create=True)
            self.addCleanup(gate.close)
            finished = []
            async def events(payload, credential):
                gate.acquire()
                gate.attempted()
                try:
                    yield {'type': 'response.output_text.delta', 'delta': 'synthetic private answer'}
                    yield {'type': 'response.completed', 'response': {'usage': {'input_tokens': 12, 'output_tokens': 3}}}
                    gate.terminal()
                finally:
                    gate.release()
                    finished.append(True)
            checkpoint = DeliveryCheckpoint(SimpleNamespace(events=events), gate, root, 'fixture-run')
            stream = checkpoint.events({}, None)
            prefix = await anext(stream)
            self.assertEqual(prefix['delta'], 's')
            self.assertEqual(finished, [True])
            self.assertEqual(gate.records.read_busy(), 0)
            self.assertFalse((root / 'delivery-ready.json').exists())
            pending = asyncio.create_task(anext(stream))
            await asyncio.sleep(0)
            proof = json.loads((root / 'delivery-ready.json').read_text())
            self.assertTrue(proof['provider_stream_drained'])
            self.assertNotIn('synthetic private answer', json.dumps(proof))
            self.assertFalse(pending.done())
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
            await stream.aclose()

    async def test_truncated_response_never_exposes_prefix_or_clears_gate(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            gate = fake_host_gate(root / 'gate.db', create=True)
            self.addCleanup(gate.close)
            async def events(payload, credential):
                gate.acquire()
                gate.attempted()
                try:
                    yield {'type': 'response.output_text.delta', 'delta': 'incomplete private answer'}
                finally:
                    gate.release()
            checkpoint = DeliveryCheckpoint(SimpleNamespace(events=events), gate, root, 'fixture-run')
            with self.assertRaises(ProviderDenied):
                await anext(checkpoint.events({}, None))
            self.assertFalse((root / 'delivery-ready.json').exists())
            with self.assertRaises(ProviderDenied):
                gate.acquire()
