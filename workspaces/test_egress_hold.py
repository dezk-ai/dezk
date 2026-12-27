"""Unit tests for the bounded egress hold-and-ask queue and call token registry."""
import asyncio
from unittest import IsolatedAsyncioTestCase, TestCase

from workspaces.egress_hold import (
    CallTokenRegistry,
    EgressHoldCapacityError,
    EgressHoldQueue,
)


class CallTokenRegistryTest(TestCase):
    def test_mint_verify_and_revoke(self):
        registry = CallTokenRegistry()
        token = registry.mint('call-1')
        self.assertTrue(registry.verify('call-1', token))
        self.assertFalse(registry.verify('call-1', token + 'x'))
        self.assertFalse(registry.verify('call-2', token))
        self.assertTrue(registry.revoke('call-1'))
        self.assertFalse(registry.verify('call-1', token))
        self.assertFalse(registry.revoke('call-1'))


class EgressHoldQueueTest(IsolatedAsyncioTestCase):
    async def test_hold_allow_and_deny(self):
        seen = []
        queue = EgressHoldQueue(on_hold=seen.append)

        task_allow = asyncio.create_task(queue.hold('c1', 'registry.npmjs.org', 443))
        await asyncio.sleep(0)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].host, 'registry.npmjs.org')
        self.assertTrue(queue.resolve(seen[0].hold_id, allow=True))
        self.assertFalse(queue.resolve(seen[0].hold_id, allow=False))
        self.assertTrue(await task_allow)
        self.assertEqual(queue.pending(), ())

        task_deny = asyncio.create_task(queue.hold('c1', 'evil.example', 443))
        await asyncio.sleep(0)
        hold_id = seen[1].hold_id
        self.assertTrue(queue.resolve(hold_id, allow=False))
        self.assertFalse(await task_deny)

    async def test_timeout_returns_false_and_frees_capacity(self):
        queue = EgressHoldQueue(hold_timeout=0.05, max_held=1)
        allowed = await queue.hold('c1', 'slow.example', 443)
        self.assertFalse(allowed)
        self.assertEqual(queue.pending(), ())
        # Capacity must be freed after timeout.
        task = asyncio.create_task(queue.hold('c2', 'ok.example', 443, timeout=1.0))
        await asyncio.sleep(0)
        hold_id = queue.pending('c2')[0].hold_id
        queue.resolve(hold_id, allow=True)
        self.assertTrue(await task)

    async def test_global_and_per_call_capacity_caps(self):
        queue = EgressHoldQueue(max_held=3, max_held_per_call=2)
        t1 = asyncio.create_task(queue.hold('c1', 'a.example', 443))
        t2 = asyncio.create_task(queue.hold('c1', 'b.example', 443))
        await asyncio.sleep(0)
        with self.assertRaises(EgressHoldCapacityError):
            await queue.hold('c1', 'c.example', 443)
        t3 = asyncio.create_task(queue.hold('c2', 'd.example', 443))
        await asyncio.sleep(0)
        with self.assertRaises(EgressHoldCapacityError):
            await queue.hold('c3', 'e.example', 443)
        queue.revoke_call('c1')
        queue.revoke_call('c2')
        self.assertEqual(await asyncio.gather(t1, t2, t3), [False, False, False])

    async def test_revoke_call_only_cancels_matching_call(self):
        queue = EgressHoldQueue()
        t1 = asyncio.create_task(queue.hold('c1', 'a.example', 443))
        t2 = asyncio.create_task(queue.hold('c2', 'b.example', 443))
        await asyncio.sleep(0)
        self.assertEqual(queue.revoke_call('c1'), 1)
        self.assertFalse(await t1)
        pending = queue.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].call_id, 'c2')
        queue.resolve(pending[0].hold_id, allow=True)
        self.assertTrue(await t2)
