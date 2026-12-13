"""HTTP gateway integration with real SQLite and fake host fencing."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from aiohttp.test_utils import TestClient, TestServer
from unittest import IsolatedAsyncioTestCase

from .desktop_admission import DesktopAdmission
from .desktop_gateway import AuthorityRegistry, create_app
from .desktop_window_policy import DesktopWindowPolicyBroker
from testing.controller_admission_test_support import ControllerAdmissionPostgreSQLFixture
from .firecracker import ProviderDenied
from testing.policy_fixture_records import FixturePolicyRecords, fixture_policy_store
from .test_desktop_gateway import FakeBackend, monitor_held


class DesktopAdmissionTests(ControllerAdmissionPostgreSQLFixture, IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fresh_controller_admission()
        self.reuse_controller_connections()
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'admission.db'
        self.fenced = False
        self.generation = 1
        self.registry, self.backend = AuthorityRegistry(), FakeBackend()
        self.cookie = 'synthetic-admission'
        self.record = {'session_digest': hashlib.sha256(self.cookie.encode()).hexdigest(),
                       'csrf': 'synthetic-csrf-at-least-16',
                       'owner': {k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')},
                       'epoch': 1, 'policy_revisions': {'workspace': 1}, 'deadline': time.time() + 60}
        self.registry.publish(self.record)
        self.policy_records = FixturePolicyRecords(32)
        self.current_policy_revisions = dict(self.record['policy_revisions'])
        self.policy_effect = 'allow'

        self.policy_factory = self.window_policy_factory(self.policy_records)
        self.admission = DesktopAdmission(self.path, self.registry, lambda owner: self.generation,
                                           self.fence,
                                           window_policy=self.policy_factory,
                                           controller=self.controller_source(self.path))
        self.headers = {'Origin': 'https://localhost:8443', 'Cookie': 'sessionid=' + self.cookie,
                        'X-CSRFToken': self.record['csrf']}
        await self.start()

    def window_policy_factory(self, records):
        def policy_factory():
            # Each call opens the same decisions again, as a gateway worker thread does.
            store = fixture_policy_store(capacity=records.capacity, records=records.reopen())
            def context(binding, claim, metadata):
                now = time.time()
                return {
                    'ceiling': ['desktop:window'],
                    'required_capability': 'desktop:window',
                    'restriction_revision': max(binding['policy_revisions'].values()),
                    'current_restriction_revision': max(self.current_policy_revisions.values()),
                    'current_policy_revisions': self.current_policy_revisions,
                    'policy_effect': self.policy_effect,
                    'evaluated_at': now,
                    'expires_at': now + 30,
                    'reevaluate_at': now + 20,
                }
            return DesktopWindowPolicyBroker(store, context, wall=time.time)
        return policy_factory

    def queue(self):
        return self.admission_queue(self.path, eligible=lambda *args: True,
                                    generation=lambda owner: self.generation, fenced=self.fence)

    def fence(self, proof):
        return self.fenced(proof) if callable(self.fenced) else self.fenced

    @staticmethod
    def channel_receipt(proof):
        """The guardian's exact receipt for one closed channel of a running guest."""
        return {**proof, 'scope': 'channel', 'fenced': True}

    async def start(self):
        self.app = create_app(self.registry, self.backend, 'https://localhost:8443', admission=self.admission)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        self.fenced = True
        await self.client.close()

    async def ticket(self):
        return await self.client.post('/desktop/api/ticket', json={}, headers=self.headers)

    async def test_first_open_boots_a_never_used_workspace(self):
        self.generation = 0
        calls = []
        def first_boot(binding):
            calls.append(binding['owner'])
            self.generation = 1
        self.admission.first_boot = first_boot
        self.assertEqual((await self.ticket()).status, 200)
        self.assertEqual(calls, [self.record['owner']])

    async def test_stale_session_cannot_boot_a_never_used_workspace(self):
        self.generation = 0
        calls = []
        self.admission.first_boot = lambda binding: calls.append(binding)
        self.registry.revoke(self.record['session_digest'])
        self.assertNotEqual((await self.ticket()).status, 200)
        self.assertEqual(calls, [])

    def enqueue(self):
        queue = self.queue()
        try:
            turn = str(uuid4())
            context = {k: str(uuid4()) for k in ('conversation', 'message', 'bot_version')}
            context.update(statement_version=1,
                           session_digest=self.record['session_digest'], permission_revision=1)
            queue.enqueue(self.record['owner'], turn, context)
            return turn
        finally:
            queue.close()

    async def test_bot_waits_for_http_release_and_host_proof(self):
        self.assertEqual((await self.ticket()).status, 200)
        turn = self.enqueue()
        queue = self.queue()
        try:
            with self.assertRaises(ProviderDenied):
                queue.acquire(self.record['owner'], 'bot')
            self.fenced = True
            response = await self.client.post('/desktop/api/release', json={}, headers=self.headers)
            self.assertEqual(await response.json(), {'released': True})
            bot = queue.acquire(self.record['owner'], 'bot')
            self.assertEqual(bot['slot'], turn)
            self.assertEqual((await self.ticket()).status, 503)
            self.assertEqual(len(self.backend.opened), 1)
        finally:
            queue.close()

    async def test_gateway_retires_only_desktop_channel_while_bot_remains(self):
        self.admission.coexisting = lambda claim: True
        self.assertEqual((await self.ticket()).status, 200)
        queue = self.admission.queue()
        try:
            desktop = queue.channel(self.record['owner'], 'desktop')
        finally:
            queue.close()
        self.enqueue()
        queue = self.admission_queue(self.path, eligible=lambda *args: True,
            generation=lambda owner: self.generation,
            fenced=lambda proof: False, coexisting=lambda claim: True,
            coexisting_use=lambda claim: True)
        try:
            bot = queue.acquire(self.record['owner'], 'bot')
        finally:
            queue.close()
        response = await self.client.post(
            '/desktop/api/release', json={}, headers=self.headers)
        self.assertEqual(response.status, 200)
        queue = self.admission.queue()
        try:
            self.assertIsNone(queue.channel(self.record['owner'], 'desktop'))
            self.assertEqual(queue.channel(self.record['owner'], 'bot')['slot'], bot['slot'])
        finally:
            queue.close()
        self.assertEqual(self.backend.closed[0][0], 'channel')
        self.assertEqual((await self.ticket()).status, 200)
        queue = self.admission.queue()
        try:
            reopened = queue.channel(self.record['owner'], 'desktop')
        finally:
            queue.close()
        self.assertNotEqual(reopened['slot'], desktop['slot'])

    async def test_close_success_without_host_proof_keeps_durable_slot(self):
        self.assertEqual((await self.ticket()).status, 200)
        await self.client.post('/desktop/api/release', json={}, headers=self.headers)
        await self.client.close()
        await self.start()
        self.assertEqual((await self.ticket()).status, 503)
        self.assertEqual(len(self.backend.opened), 1)
        self.fenced = True
        self.assertEqual((await self.ticket()).status, 200)

    async def test_late_host_fence_reconciles_without_gateway_restart(self):
        self.assertEqual((await self.ticket()).status, 200)
        attachment = self.app['gateway'].attachments[self.record['session_digest']]
        self.assertFalse(await self.app['gateway'].close(attachment))
        self.fenced = True
        self.assertTrue(await self.app['gateway'].close(attachment))
        self.assertEqual((await self.ticket()).status, 200)

    async def test_lost_open_reply_survives_gateway_replacement(self):
        original = self.backend.open
        async def lose_reply(binding):
            await original(binding)
            raise ProviderDenied('Lost admission reply.')
        self.backend.open = lose_reply
        self.assertEqual((await self.ticket()).status, 503)
        row, = self.policy_records.rows.values()
        self.assertEqual(json.loads(row['outcome'])['state'], 'unknown')
        await self.client.close()
        self.backend.open = original
        await self.start()
        self.assertEqual((await self.ticket()).status, 503)
        self.fenced = True
        self.assertEqual((await self.ticket()).status, 200)
        self.assertEqual(len(self.backend.opened), 2)

    async def test_window_policy_is_required_and_current_before_host_effects(self):
        self.admission.window_policy = None
        self.fenced = True
        self.assertEqual((await self.ticket()).status, 503)
        self.assertEqual(self.backend.opened, [])
        self.admission.window_policy = self.policy_factory
        self.current_policy_revisions = {'workspace': 2}
        self.assertEqual((await self.ticket()).status, 503)
        self.assertEqual(self.backend.opened, [])
        rows = list(self.policy_records.rows.values())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['state'], 'finished')
        self.assertEqual(json.loads(rows[0]['outcome'])['state'], 'denied')

    async def test_admission_guard_denies_desktop_before_slot_or_window_effect(self):
        calls = []

        def denied(owner):
            calls.append(owner)
            raise ValueError('Ceiling capability is unavailable.')

        self.admission.guard = denied
        response = await self.ticket()
        self.assertEqual(response.status, 503)
        self.assertEqual(calls, [self.record['owner']])
        self.assertEqual(self.backend.opened, [])
        self.assertEqual(self.backend.events, [
            'reserve-admission-and-termination',
            ('admission', False),
            ('termination', True),
        ])
        self.assertEqual(self.app['gateway'].attachments, {})
        self.assertEqual(self.app['gateway'].owners, {})
        queue = self.queue()
        try:
            self.assertIsNone(queue.channel(self.record['owner'], 'desktop'))
        finally:
            queue.close()
        self.assertEqual(self.policy_records.rows, {})

    def test_admission_guard_must_be_callable(self):
        arguments = (self.path, self.registry, lambda owner: self.generation,
                     lambda proof: self.fenced)
        for guard in (object(), 'guard', 300_008):
            with self.subTest(guard=guard), self.assertRaisesRegex(ProviderDenied, 'guard is invalid'):
                DesktopAdmission(*arguments, guard=guard)
        # A start with a launch ceiling needs both guards from its world; without a ceiling none is needed.
        import sys
        from pathlib import Path
        from types import SimpleNamespace
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
        self.addCleanup(sys.path.remove, sys.path[0])
        from chat_runtime import launch_admissions
        guard = {'guard': lambda *values: None}
        for given in (({}, {}), (guard, {}), ({}, guard)):
            world = SimpleNamespace(admissions=lambda model, given=given: given)
            with self.subTest(given=given), self.assertRaisesRegex(ProviderDenied, 'needs its admission guards'):
                launch_admissions(world, SimpleNamespace(profile=object()))
            self.assertEqual(launch_admissions(world, SimpleNamespace(profile=None)), given)
        world = SimpleNamespace(admissions=lambda model: (guard, guard))
        self.assertEqual(launch_admissions(world, SimpleNamespace(profile=object())), (guard, guard))

    async def test_confirmed_window_records_bound_terminal_result(self):
        self.assertEqual((await self.ticket()).status, 200)
        attachment = self.app['gateway'].attachments[self.record['session_digest']]
        request = attachment.window_policy['request']
        self.assertEqual(request, self.admission.policy_request(
            attachment.admission_claim))
        policy = fixture_policy_store(capacity=32, records=self.policy_records.reopen())
        try:
            record = policy.inspect(request)
        finally:
            policy.close()
        self.assertEqual(record['state'], 'finished')
        self.assertEqual(record['outcome']['state'], 'confirmed')
        self.assertIsNotNone(record['outcome']['result_digest'])

    async def test_policy_capacity_exhaustion_precedes_second_window_effect(self):
        limited = FixturePolicyRecords(1)
        self.admission.window_policy = self.window_policy_factory(limited)
        self.assertEqual((await self.ticket()).status, 200)
        self.fenced = True
        response = await self.client.post(
            '/desktop/api/release', json={}, headers=self.headers)
        self.assertEqual(response.status, 200)
        self.assertEqual((await self.ticket()).status, 503)
        self.assertEqual(len(self.backend.opened), 1)
        rows = list(limited.rows.values())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['state'], 'finished')
        self.assertEqual(json.loads(rows[0]['outcome'])['state'], 'confirmed')

    async def test_foreign_owner_and_stale_generation_cannot_rebind_window_policy(self):
        binding = self.registry.lookup(self.cookie)
        claim = self.admission.acquire(binding)
        foreign = {**binding, 'owner': {
            **binding['owner'], 'subject': str(uuid4())}}
        with self.assertRaisesRegex(ProviderDenied, 'window no longer admitted'):
            self.admission.admit_window(foreign, claim)
        self.generation += 1
        with self.assertRaisesRegex(ProviderDenied, 'window no longer admitted'):
            self.admission.admit_window(binding, claim)
        self.assertEqual(self.policy_records.rows, {})
        self.generation -= 1
        self.fenced = True
        self.admission.retire(claim)

    async def test_generation_mismatch_is_not_delivered(self):
        self.generation = 2  # Fake backend still returns generation 1.
        self.assertEqual((await self.ticket()).status, 503)
        self.assertTrue(self.backend.closed)
        queue = self.queue()
        try:
            with self.assertRaises(ProviderDenied):
                queue.acquire(self.record['owner'], 'desktop')
        finally:
            queue.close()

    def preparation(self, callback, abort=None):
        self.admission.prepare_host = callback
        self.admission.abort_host = abort or (lambda claim: setattr(self, 'fenced', True))
        self.admission.previous_fenced = lambda proof: True

    async def test_preparation_follows_durable_admission_and_reserved_audit(self):
        def prepare(claim):
            self.assertEqual(self.backend.events, ['reserve-admission-and-termination'])
            queue = self.queue()
            try:
                self.assertEqual(queue.workspace(claim['owner'])['slot'], claim['slot'])
            finally:
                queue.close()
            self.generation = 3
            return 3
        self.preparation(prepare)
        original = self.backend.open
        async def open_prepared(binding):
            return {**await original(binding), 'generation': self.generation}
        self.backend.open = open_prepared
        self.assertEqual((await self.ticket()).status, 200)
        queue = self.queue()
        try:
            self.assertEqual(queue.workspace(self.record['owner'])['generation'], 3)
        finally:
            queue.close()

    async def test_revocation_during_preparation_fences_before_releasing_slot(self):
        def prepare(claim):
            self.generation = 3
            self.registry.revoke(self.record['session_digest'])
            return 3
        self.preparation(prepare)
        self.assertEqual((await self.ticket()).status, 503)
        self.assertEqual(self.backend.opened, [])
        self.assertTrue(self.fenced)
        queue = self.queue()
        try:
            self.assertIsNone(queue.workspace(self.record['owner'])['slot'])
        finally:
            queue.close()

    async def test_uncertain_preparation_keeps_admission_until_cleanup_succeeds(self):
        def prepare(claim):
            self.generation = 3
            raise ProviderDenied('Lost boot reply.')
        def failed_abort(claim):
            raise ProviderDenied('Fencing unavailable.')
        self.preparation(prepare, failed_abort)
        self.assertEqual((await self.ticket()).status, 503)
        queue = self.queue()
        try:
            self.assertIsNotNone(queue.workspace(self.record['owner'])['slot'])
        finally:
            queue.close()
        self.assertEqual(self.backend.opened, [])
        attachment = self.app['gateway'].attachments[self.record['session_digest']]
        self.admission.abort_host = lambda claim: setattr(self, 'fenced', True)
        self.assertTrue(await self.app['gateway'].close(attachment))

    async def test_active_bot_and_missing_audit_never_prepare_desktop(self):
        self.preparation(lambda claim: self.fail('Desktop boot was not authorized.'))
        self.admission.recover_host = lambda claim: self.fail('Desktop recovery cannot fence a bot.')
        self.backend.audit_available = False
        self.assertEqual((await self.ticket()).status, 503)
        self.backend.audit_available = True
        self.enqueue()
        queue = self.queue()
        try:
            bot = queue.acquire(self.record['owner'], 'bot')
            self.assertEqual((await self.ticket()).status, 503)
            self.assertEqual(queue.workspace(self.record['owner'])['slot'], bot['slot'])
            self.assertEqual(self.backend.opened, [])
        finally:
            queue.close()

    async def failed_open(self, *, monitor=False):
        """Leave one attachment whose open reply was lost. Unless ``monitor``
        is true, the gateway monitor's own retirement is held for the rest of
        the test, so that each recovery call the test counts comes from the
        close that the test makes."""
        original = self.backend.open
        async def uncertain(binding):
            raise ProviderDenied('Synthetic open reply unavailable.')
        self.backend.open = uncertain
        if not monitor:
            await self.enterAsyncContext(monitor_held(self.app['gateway']))
        response = await self.ticket()
        self.assertEqual(response.status, 503)
        self.backend.open = original
        return self.app['gateway'].attachments[self.record['session_digest']]

    async def test_failed_open_recovers_fenced_host_journal_and_releases_busy_reservation(self):
        attachment = await self.failed_open()
        self.assertIsNone(attachment.placement)
        self.assertTrue(attachment.open_attempted)
        recovered = []
        def recover(claim):
            recovered.append(claim)
            self.fenced = True
        self.admission.recover_host = recover
        self.assertTrue(await self.app['gateway'].close(attachment))
        self.assertEqual(recovered, [{key: attachment.admission_claim[key]
            for key in ('owner', 'generation', 'slot', 'kind')}])
        self.assertIsNone(self.queue_slot())
        self.assertFalse(self.app['gateway'].attachments)
        self.assertEqual((await self.ticket()).status, 200)

    async def test_uncertain_open_keeps_live_generation_and_needs_independent_proof(self):
        attachment = await self.failed_open()
        calls = []
        def live(claim):
            calls.append(claim)
            raise ProviderDenied('Original desktop generation is still active or conflicts.')
        self.admission.recover_host = live
        self.assertFalse(await self.app['gateway'].close(attachment))
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.queue_slot(), attachment.admission_claim['slot'])
        self.admission.recover_host = lambda claim: None
        self.assertFalse(await self.app['gateway'].close(attachment))
        self.assertEqual(self.queue_slot(), attachment.admission_claim['slot'])
        self.assertEqual((await self.ticket()).status, 409)

    async def test_failed_open_monitor_recovers_after_delayed_fence(self):
        await self.failed_open(monitor=True)
        self.fenced = True
        import asyncio
        for _ in range(30):
            if not self.app['gateway'].attachments:
                break
            await asyncio.sleep(.05)
        self.assertFalse(self.app['gateway'].attachments)
        self.assertIsNone(self.queue_slot())
        self.assertEqual((await self.ticket()).status, 200)

    async def test_unplaced_recovery_rejects_changed_claim_and_generation(self):
        attachment = await self.failed_open()
        original = attachment.admission_claim
        calls = []
        self.admission.recover_host = calls.append
        for claim in ({**original, 'slot': str(uuid4())},
                      {**original, 'generation': original['generation'] + 1},
                      {**original, 'kind': 'bot'},
                      {**original, 'owner': {**original['owner'], 'subject': str(uuid4())}}):
            with self.assertRaises(ProviderDenied):
                self.admission.recover_unplaced(claim)
        self.generation += 1
        with self.assertRaises(ProviderDenied):
            self.admission.recover_unplaced(original)
        self.assertEqual(calls, [])
        self.assertEqual(self.queue_slot(), original['slot'])

    async def test_unplaced_recovery_does_not_touch_a_sibling_bot(self):
        attachment = await self.failed_open()
        self.admission.coexisting = lambda claim: True
        self.enqueue()
        queue = self.admission_queue(self.path, eligible=lambda *args: True,
            generation=lambda owner: self.generation, fenced=lambda proof: False,
            coexisting=lambda claim: True, coexisting_use=lambda claim: True)
        try:
            bot = queue.acquire(self.record['owner'], 'bot')
        finally:
            queue.close()
        calls = []
        self.admission.recover_host = calls.append
        with self.assertRaises(ProviderDenied):
            self.admission.recover_unplaced(attachment.admission_claim)
        self.assertEqual(calls, [])
        queue = self.admission.queue()
        try:
            self.assertEqual(queue.channel(self.record['owner'], 'bot')['slot'], bot['slot'])
            self.assertEqual(queue.channel(self.record['owner'], 'desktop')['slot'],
                attachment.admission_claim['slot'])
        finally:
            queue.close()

    async def test_unplaced_recovery_rejects_inexact_fence_receipt(self):
        attachment = await self.failed_open()
        for change in ({'generation': 2}, {'slot': str(uuid4())}, {'scope': 'generation'},
                       {'fenced': False}, {'extra': True}):
            self.fenced = lambda proof, *, _change=change: {**self.channel_receipt(proof), **_change}
            self.assertFalse(self.admission.recover_unplaced(attachment.admission_claim))
            self.assertEqual(self.queue_slot(), attachment.admission_claim['slot'])

    async def test_recovery_keeps_live_desktop_and_requires_independent_retirement_proof(self):
        self.assertEqual((await self.ticket()).status, 200)
        await self.client.close()
        await self.start()
        recovered = []
        def recover(claim):
            recovered.append(claim)
            if not self.fenced:
                raise ProviderDenied('Original guest still running.')
        self.admission.recover_host = recover
        self.assertEqual((await self.ticket()).status, 503)
        self.assertEqual(len(self.backend.opened), 1)
        self.assertEqual(recovered[0]['owner'], self.record['owner'])
        self.assertEqual(recovered[0]['kind'], 'desktop')
        self.admission.recover_host = lambda claim: None
        self.assertEqual((await self.ticket()).status, 503)
        self.assertEqual(len(self.backend.opened), 1)
        self.fenced = True
        self.assertEqual((await self.ticket()).status, 200)
        self.assertEqual(len(self.backend.opened), 2)

    async def test_channel_receipt_retires_closed_desktop_without_a_bot(self):
        self.assertEqual((await self.ticket()).status, 200)
        self.fenced = self.channel_receipt
        response = await self.client.post('/desktop/api/release', json={}, headers=self.headers)
        self.assertEqual(await response.json(), {'released': True})
        turn = self.enqueue()
        queue = self.queue()
        try:
            self.assertEqual(queue.acquire(self.record['owner'], 'bot')['slot'], turn)
        finally:
            queue.close()

    async def test_stuck_desktop_reopens_on_channel_receipt_while_guest_runs(self):
        self.assertEqual((await self.ticket()).status, 200)
        await self.client.close()
        await self.start()
        recovered = []
        def recover(claim):
            recovered.append(claim)
            raise ProviderDenied('Original guest still running.')
        self.admission.recover_host = recover
        self.fenced = self.channel_receipt
        self.assertEqual((await self.ticket()).status, 200)
        self.assertEqual(recovered, [])
        self.assertEqual(len(self.backend.opened), 2)

    async def test_inexact_channel_receipt_keeps_desktop_slot(self):
        self.assertEqual((await self.ticket()).status, 200)
        slot = self.queue_slot()
        for receipt in (
                lambda proof: {**self.channel_receipt(proof), 'generation': proof['generation'] + 1},
                lambda proof: {**self.channel_receipt(proof), 'slot': str(uuid4())},
                lambda proof: {**self.channel_receipt(proof), 'fenced': False},
                lambda proof: {**self.channel_receipt(proof), 'scope': 'generation'},
                lambda proof: {**self.channel_receipt(proof), 'extra': True}):
            self.fenced = receipt
            queue = self.queue()
            try:
                with self.assertRaises(ProviderDenied):
                    queue.retire(self.record['owner'], slot)
                self.assertEqual(queue.workspace(self.record['owner'])['slot'], slot)
            finally:
                queue.close()

    async def test_bot_slot_without_desktop_still_needs_whole_generation_proof(self):
        turn = self.enqueue()
        queue = self.queue()
        try:
            self.assertEqual(queue.acquire(self.record['owner'], 'bot')['slot'], turn)
            self.fenced = self.channel_receipt
            with self.assertRaises(ProviderDenied):
                queue.retire(self.record['owner'], turn)
            self.assertEqual(queue.workspace(self.record['owner'])['slot'], turn)
            self.fenced = True
            queue.retire(self.record['owner'], turn)
            self.assertIsNone(queue.workspace(self.record['owner'])['slot'])
        finally:
            queue.close()

    def queue_slot(self):
        queue = self.queue()
        try:
            return queue.workspace(self.record['owner'])['slot']
        finally:
            queue.close()

    async def test_withdrawn_publication_retires_once_the_host_close_recovers(self):
        # Iteration 177 (2026-09-23): renewals stopped while node publication was
        # unavailable. The monitor retries the close; each reason is logged once.
        import asyncio
        self.assertEqual((await self.ticket()).status, 200)
        failures = []
        original = self.backend.close
        async def close(placement):
            if len(failures) < 3:
                failures.append(placement)
                from .firecracker import FreshnessUnavailable
                raise FreshnessUnavailable('Current node authority is unavailable.')
            self.fenced = True
            return await original(placement)
        self.backend.close = close
        self.registry.sessions[self.record['session_digest']]['deadline'] = time.time() - 1
        with self.assertLogs('workspaces.desktop_gateway', level='WARNING') as logs:
            for _ in range(100):
                queue = self.queue()
                try:
                    workspace = queue.workspace(self.record['owner'])
                finally:
                    queue.close()
                if workspace is not None and workspace['slot'] is None:
                    break
                await asyncio.sleep(.05)
        self.assertIsNone(workspace['slot'])
        self.assertEqual(len(failures), 3)
        incomplete = [line for line in logs.output if 'Desktop close incomplete' in line]
        self.assertEqual(incomplete, [
            'WARNING:workspaces.desktop_gateway:Desktop close incomplete: '
            'host-close:FreshnessUnavailable:freshness-unavailable',
            'WARNING:workspaces.desktop_gateway:Desktop close incomplete: '
            'retire:RetirementPending:operation-denied'])
        turn = self.enqueue()
        queue = self.queue()
        try:
            self.assertEqual(queue.acquire(self.record['owner'], 'bot')['slot'], turn)
        finally:
            queue.close()
