"""Admission behavior with fake host generation, fencing, and eligibility."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import contextmanager
from inspect import signature
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import time
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID, uuid4

from .cancellation_audit import CancellationQueue
from testing.controller_admission_test_support import ControllerAdmissionPostgreSQLFixture
from .dispatch_queue import RetirementPending, WorkspaceAdmission, attempt_run, owner_checked
from .firecracker import ProviderDenied


class DispatchQueueTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    def setUp(self):
        self.fresh_controller_admission()
        self.start_queue()

    def start_queue(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'admission.db'
        self.owner = {name: str(uuid4()) for name in ('tenant', 'subject', 'workspace')}
        self.generation = 1
        self.allowed = True
        self.parallel = False
        self.beside_bot = False  # ADR 0300: the host lets a turn run beside the workspace's bot turn.
        self.participation = []
        self.retired = set()
        self.unbooted = {}
        self.queue = self.open()
        self.addCleanup(lambda: self.queue.close())
        self.context = {name: str(uuid4()) for name in ('conversation', 'message', 'bot_version')}
        self.context.update(statement_version=1, session_digest='a' * 64, permission_revision=1)

    def open(self):
        return self.admission_queue(self.path, eligible=lambda *args: self.allowed,
                                    generation=lambda owner: self.generation,
                                    fenced=self.fenced,
                                    coexisting=lambda claim: self.parallel,
                                    coexisting_use=lambda claim: (
                                        self.participation.append(claim.copy()) or True),
                                    parallel=lambda claim: self.beside_bot)

    def turn_row(self, turn):
        """The stored turn as the operator reads it, outside the queue under test."""
        row = self.controller_execute(
            'SELECT state, context, resume, diagnostic FROM controller_execution.turns WHERE store=%s AND id=%s',
            (self.controller_store, turn)).fetchone()
        return {'state': row[0], 'context': row[1], 'resume': row[2], 'diagnostic': row[3]}

    def fenced(self, proof):
        if proof['kind'] == 'generation':
            return all(slot in self.retired for slot in proof['slots'])
        if proof['slot'] in self.unbooted:
            return {**proof, 'scope': 'unbooted', 'fenced': True,
                    'host_generation': self.unbooted[proof['slot']]}
        if proof['slot'] not in self.retired:
            return False
        if proof.get('channel_class') == 'coexisting' or len(
                [key for key in self.queue.channels(self.owner) if not key.startswith('parallel:')]) > 1:
            return {**proof, 'scope': 'channel', 'fenced': True}
        return True

    def enqueue(self):
        turn = str(uuid4())
        self.queue.enqueue(self.owner, turn, self.context)
        return turn

    def asks(self, clock, seconds, *, message=None, job=None, attempt=1, background=True):
        """A turn, new without ``message``, runs and asks its member a question. Return it and whether it waits."""
        if message is None:
            message = str(uuid4())
            self.queue.enqueue(self.owner, message, {**self.context, 'conversation': str(uuid4()), 'message': message},
                               background=background, **({} if job is None else {'job': job}))
        slot, until = self.queue.acquire(self.owner, 'bot')['slot'], clock[0] + seconds
        self.assertEqual(slot, attempt_run(message, attempt))
        self.retired.add(slot)
        allowed = self.queue.provider_wait(self.owner, message, 'member-answer', until)
        waits = self.queue.retire(self.owner, slot, resume=('member-answer', clock[0], until))
        self.assertEqual(allowed is not None, waits)
        self.waits_until = allowed
        return message, waits

    def test_manual_handoff_receipt_stays_on_turn_outside_bot_authority_context(self):
        desktop = self.queue.acquire(self.owner, 'desktop')
        turn = str(uuid4())
        self.assertEqual(self.queue.enqueue(
            self.owner, turn, self.context, manual_handoff=True), 'queued')
        retained = json.loads(self.turn_row(turn)['context'])
        self.assertEqual(retained['manual_handoff'], {
            'generation': desktop['generation'], 'slot': desktop['slot']})
        self.retired.add(desktop['slot'])
        self.queue.retire(self.owner, desktop['slot'])
        self.generation += 1
        bot = self.queue.acquire(self.owner, 'bot')
        self.assertEqual(bot['context'], self.context)
        self.assertEqual(json.loads(self.turn_row(turn)['context']), retained)
        # ADR 0287 rule 6: a background turn queued first still waits behind a member's turn.
        background = str(uuid4())
        self.assertEqual(self.queue.enqueue(self.owner, background, self.context, background=True), 'queued')
        self.assertIs(json.loads(self.turn_row(background)['context'])['background'], True)
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting queued turn'):
            self.queue.enqueue(self.owner, background, self.context)
        # ADR 0260: the read-only flag stays on the turn outside the bot authority context too.
        read_only = str(uuid4())
        self.assertEqual(self.queue.enqueue(self.owner, read_only, self.context, read_only=True), 'queued')
        self.assertIs(json.loads(self.turn_row(read_only)['context'])['read_only'], True)
        self.assertEqual(self.queue.enqueue(self.owner, read_only, self.context, read_only=True), 'queued')
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting queued turn'):
            self.queue.enqueue(self.owner, read_only, self.context)
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting queued turn'):
            self.queue.enqueue(self.owner, turn, self.context, read_only=True)
        for options in ({'read_only': 1}, {'read_only': True, 'manual_handoff': True},
                        {'background': 1}, {'background': True, 'manual_handoff': True}):
            with self.subTest(options=options), self.assertRaises(ProviderDenied):
                self.queue.enqueue(self.owner, str(uuid4()), self.context, **options)
        # The flag is outside the claim, so a read-only turn still activates (2026-11-05).
        self.retired.add(bot['slot'])
        self.queue.retire(self.owner, bot['slot'])
        self.generation += 1
        claim = self.queue.acquire(self.owner, 'bot')
        self.assertEqual((claim['slot'], claim['context']), (read_only, self.context))
        with self.queue.dispatch_activation(claim):
            pass
        self.assertEqual([self.queue.background(owner, turn) for owner, turn in (
            (self.owner, background), (self.owner, read_only), (self.owner, str(uuid4())),
            ({**self.owner, 'subject': str(uuid4())}, background))], [True, False, False, False])

    def test_host_rejection_is_owner_bound_and_only_changes_unadmitted_turns(self):
        first, second = self.enqueue(), self.enqueue()
        other = {**self.owner, 'subject': str(uuid4())}
        with self.assertRaises(ProviderDenied):
            self.queue.reject_queued(other, first, self.context)
        with self.assertRaises(ProviderDenied):
            self.queue.reject_queued(self.owner, first, {**self.context, 'session_digest': 'b' * 64})
        self.allowed = False  # Recovery denies work without borrowing a current login.
        self.assertTrue(self.queue.reject_queued(self.owner, first, self.context))
        self.assertFalse(self.queue.reject_queued(self.owner, first, self.context))
        self.allowed = True
        claim = self.queue.acquire(self.owner, 'bot')
        self.assertEqual(claim['slot'], second)
        self.assertFalse(self.queue.reject_queued(self.owner, second, self.context))
        self.assertEqual(self.queue.workspace(self.owner)['slot'], second)
        self.assertEqual(self.turn_row(second)['state'], 'admitted')

    def test_desktop_blocks_fifo_bot_until_confirmed_retirement(self):
        desktop = self.queue.acquire(self.owner, 'desktop')
        first, second = self.enqueue(), self.enqueue()
        with self.assertRaises(ProviderDenied):
            self.queue.acquire(self.owner, 'bot')
        with self.assertRaises(ProviderDenied):
            self.queue.retire(self.owner, desktop['slot'])
        self.retired.add(desktop['slot'])
        self.generation = 2
        self.queue.retire(self.owner, desktop['slot'])
        bot = self.queue.acquire(self.owner, 'bot')
        self.assertEqual(bot['slot'], first)
        self.assertEqual(bot['generation'], 2)
        with self.assertRaises(ProviderDenied):
            self.queue.acquire(self.owner, 'desktop')
        self.retired.add(first)
        self.queue.retire(self.owner, first)
        self.assertEqual(self.queue.acquire(self.owner, 'bot')['slot'], second)

    def test_desktop_and_one_eligible_bot_hold_separate_same_generation_channels(self):
        desktop = self.queue.acquire(self.owner, 'desktop')
        first, second = self.enqueue(), self.enqueue()
        observed = self.queue.poll_state(self.owner)
        self.assertEqual(set(observed), {'workspace', 'bot_channel', 'turn'})
        self.assertEqual(observed['workspace']['slot'], desktop['slot'])
        self.assertIsNone(observed['bot_channel'])
        self.assertEqual(observed['turn']['id'], first)
        observed['workspace']['kind'] = 'changed detached row'
        self.assertEqual(self.queue.workspace(self.owner)['kind'], 'desktop')
        with self.assertRaises(ProviderDenied):
            self.queue.poll_state({**self.owner, 'subject': str(uuid4())})
        self.parallel = True
        bot = self.queue.acquire(self.owner, 'bot')
        occupied = self.queue.poll_state(self.owner)
        self.assertEqual(occupied['bot_channel']['slot'], first)
        self.assertIsNone(occupied['turn'])
        self.assertEqual(bot['channel_class'], 'coexisting')
        self.assertEqual(bot['generation'], desktop['generation'])
        self.assertEqual(self.queue.channel(self.owner, 'desktop')['slot'], desktop['slot'])
        self.assertEqual(self.queue.channel(self.owner, 'bot')['slot'], first)
        self.assertEqual(self.participation[0], bot)
        with self.assertRaisesRegex(ProviderDenied, 'bot channel'):
            self.queue.acquire(self.owner, 'bot')
        with self.assertRaisesRegex(ProviderDenied, 'busy'):
            self.queue.acquire(self.owner, 'desktop')
        self.retired.add(first)
        self.queue.retire(self.owner, first)
        self.assertEqual(self.queue.channel(self.owner, 'desktop')['slot'], desktop['slot'])
        self.assertIsNone(self.queue.channel(self.owner, 'bot'))
        self.assertEqual(self.queue.acquire(self.owner, 'bot')['slot'], second)

    def test_coexisting_bot_denies_before_admission_when_its_use_is_not_retained(self):
        desktop = self.queue.acquire(self.owner, 'desktop')
        turn = self.enqueue()
        self.parallel = True
        denied = self.admission_queue(
            self.path, eligible=lambda *args: True,
            generation=lambda owner: self.generation,
            fenced=self.fenced, coexisting=lambda claim: True,
            coexisting_use=lambda claim: False)
        self.addCleanup(denied.close)
        with self.assertRaisesRegex(ProviderDenied, 'coexisting use was not retained'):
            denied.acquire(self.owner, 'bot')
        self.assertEqual(denied.channel(self.owner, 'desktop')['slot'], desktop['slot'])
        self.assertIsNone(denied.channel(self.owner, 'bot'))
        self.assertEqual(self.turn_row(turn)['state'], 'queued')

    def test_participation_is_retained_before_coexisting_admission_commit(self):
        self.queue.acquire(self.owner, 'desktop')
        turn = self.enqueue()
        self.parallel = True
        observed = []

        def retain(claim):
            observed.append((
                self.queue.channel(self.owner, 'bot'),
                self.turn_row(turn)['state'],
                claim.copy(),
            ))
            return True

        self.queue.coexisting_use = retain
        claim = self.queue.acquire(self.owner, 'bot')
        self.assertEqual(observed, [(None, 'queued', claim)])

    def test_desktop_still_blocks_a_noneligible_bot_before_channel_admission(self):
        desktop = self.queue.acquire(self.owner, 'desktop')
        turn = self.enqueue()
        with self.assertRaisesRegex(ProviderDenied, 'busy'):
            self.queue.acquire(self.owner, 'bot')
        self.assertEqual(self.queue.channel(self.owner, 'desktop')['slot'], desktop['slot'])
        self.assertIsNone(self.queue.channel(self.owner, 'bot'))
        self.assertEqual(self.turn_row(turn)['state'], 'queued')

    def test_desktop_retirement_preserves_bot_and_reopen_rechecks_eligibility(self):
        desktop = self.queue.acquire(self.owner, 'desktop')
        turn = self.enqueue()
        self.parallel = True
        bot = self.queue.acquire(self.owner, 'bot')
        self.retired.add(desktop['slot'])
        self.queue.retire(self.owner, desktop['slot'])
        self.assertIsNone(self.queue.channel(self.owner, 'desktop'))
        self.assertEqual(self.queue.channel(self.owner, 'bot')['slot'], turn)
        self.parallel = False
        with self.assertRaisesRegex(ProviderDenied, 'not eligible'):
            self.queue.acquire(self.owner, 'desktop')
        self.parallel = True
        reopened = self.queue.acquire(self.owner, 'desktop')
        self.assertEqual(reopened['generation'], bot['generation'])

    def test_generation_fence_retires_both_channels_atomically(self):
        desktop = self.queue.acquire(self.owner, 'desktop')
        turn = self.enqueue()
        self.parallel = True
        bot = self.queue.acquire(self.owner, 'bot')
        with self.assertRaisesRegex(ProviderDenied, 'busy'):
            self.queue.reserve_repair(self.owner, str(uuid4()), 1)
        self.retired.update((desktop['slot'], bot['slot']))
        self.queue.retire_generation(self.owner, desktop['generation'])
        self.assertEqual(self.queue.channels(self.owner), {})
        # ADR 0243: a deferred claim above the host retires on the host's exact
        # receipt, and the next acquire finds the row at the host's generation.
        fenced_generation = self.generation
        deferred = fenced_generation + 2
        turn = self.enqueue()
        claim = self.queue.acquire(self.owner, 'bot')
        self.generation = deferred
        self.queue.prepare(claim, lambda current: deferred, previous_fenced=lambda proof: True)
        self.generation = fenced_generation
        for receipt in (deferred, 0, str(fenced_generation)):
            self.unbooted[turn] = receipt
            with self.assertRaises(RetirementPending):
                self.queue.retire(self.owner, turn)
        self.unbooted[turn] = fenced_generation
        self.queue.retire(self.owner, turn)
        self.assertEqual(self.queue.workspace(self.owner)['generation'], fenced_generation)
        # ADR 0316: a resumed turn's later attempt holds a slot of its own run. Its unbooted receipt returns the
        # row to the host's generation too, and the turn goes back to the queue (2026-12-20: the database
        # read the turn by the slot, refused, and the slot stayed held).
        resumed = self.enqueue()
        first = self.queue.acquire(self.owner, 'bot')
        self.retired.add(first['slot'])
        self.assertTrue(self.queue.retire(self.owner, resumed, resume=('host-restart', 1_800_000_000.0)))
        later = self.queue.acquire(self.owner, 'bot')
        self.assertNotEqual(later['slot'], resumed)
        self.generation = deferred
        self.queue.prepare(later, lambda current: deferred, previous_fenced=lambda proof: True)
        self.generation = fenced_generation
        self.unbooted[later['slot']] = fenced_generation
        self.queue.retire(self.owner, later['slot'], requeue=True)
        self.assertEqual(self.queue.workspace(self.owner)['generation'], fenced_generation)
        self.assertEqual(self.turn_row(resumed)['state'], 'queued')
        self.queue.reject_queued(self.owner, resumed, self.context)
        self.enqueue()
        primary = self.queue.acquire(self.owner, 'bot')
        self.assertEqual(primary['generation'], fenced_generation)
        # ADR 0300 step 4: beside the bot slot, the oldest turn of another conversation runs in a parallel
        # slot when the host allows it. A turn of the busy conversation waits, and so does every turn
        # while the host does not allow it.
        same = self.enqueue()

        def other():
            turn = str(uuid4())
            self.queue.enqueue(self.owner, turn, {**self.context, 'conversation': str(uuid4()), 'message': turn})
            return turn
        beside = other()
        with self.assertRaisesRegex(ProviderDenied, 'bot channel is busy'):
            self.queue.acquire(self.owner, 'bot')
        self.beside_bot = True
        claim = self.queue.acquire(self.owner, 'bot')
        self.assertEqual((claim['slot'], claim['channel_class'], claim['generation']),
                         (beside, 'parallel', fenced_generation))
        self.assertEqual(self.queue.bot_channel(self.owner, beside)['channel_class'], 'parallel')
        self.assertEqual(set(self.queue.channels(self.owner)), {'bot', 'parallel:' + beside})
        self.assertEqual(self.turn_row(same)['state'], 'queued')
        with self.assertRaisesRegex(ProviderDenied, 'bot channel is busy'):
            self.queue.acquire(self.owner, 'bot')  # only the busy conversation is queued
        with self.assertRaisesRegex(ProviderDenied, 'busy'):
            self.queue.acquire(self.owner, 'desktop')
        with self.assertRaisesRegex(ProviderDenied, 'busy'):
            self.queue.reserve_repair(self.owner, str(uuid4()), fenced_generation)
        # Its retirement needs the bot slot's proof, and leaves the workspace's bot slot.
        with self.assertRaises(RetirementPending):
            self.queue.retire(self.owner, beside)
        self.retired.add(beside)
        self.queue.retire(self.owner, beside)
        self.assertEqual((self.turn_row(beside)['state'], set(self.queue.channels(self.owner))),
                         ('retired', {'bot'}))
        third = other()
        self.assertEqual(self.queue.acquire(self.owner, 'bot')['slot'], third)
        # When the workspace's bot slot ends first, the next turn takes it; a fence ends every slot.
        self.retired.add(primary['slot'])
        self.queue.retire(self.owner, primary['slot'])
        self.assertEqual(self.queue.acquire(self.owner, 'bot')['slot'], same)
        self.retired.update((same, third))
        self.queue.retire_generation(self.owner, fenced_generation)
        self.assertEqual(self.queue.channels(self.owner), {})

    def test_conversation_turns_are_an_exact_owner_match(self):
        """changes() found a conversation's turns with a LIKE scan of every
        turn's context on each poll."""
        first = self.enqueue()
        other = dict(self.context, conversation=str(uuid4()))
        stranger = str(uuid4())
        self.queue.enqueue(self.owner, stranger, other)
        self.assertEqual([row['id'] for row in self.queue.conversation_turns(
            self.owner, self.context['conversation'])], [first])
        # Another owner never sees this owner's turns.
        foreign = {name: str(uuid4()) for name in ('tenant', 'subject', 'workspace')}
        self.assertEqual(self.queue.conversation_turns(foreign, self.context['conversation']), [])

    def test_pending_cancel_does_not_query_host_or_free_active_slot(self):
        desktop = self.queue.acquire(self.owner, 'desktop')
        turn = self.enqueue()
        self.queue.generation = lambda owner: self.fail('Queued cancellation queried host generation.')
        self.assertEqual(self.queue.cancel(self.owner, turn), 'canceled')
        with self.assertRaises(ProviderDenied):
            self.queue.acquire(self.owner, 'desktop')
        self.assertNotIn(desktop['slot'], self.retired)

    def test_active_cancel_keeps_slot_across_restart_and_revocation(self):
        turn = self.enqueue()
        self.queue.acquire(self.owner, 'bot')
        self.assertEqual(self.queue.cancel(self.owner, turn), 'canceling')
        self.queue.close()
        self.queue = self.open()
        with self.assertRaises(ProviderDenied):
            self.queue.acquire(self.owner, 'desktop')
        self.allowed = False
        self.retired.add(turn)
        self.queue.retire(self.owner, turn)  # Fencing never needs live user authority.
        with self.assertRaises(ProviderDenied):
            self.queue.acquire(self.owner, 'desktop')

        # ADR 0316 amendment of 2026-12-28: a turn that waits for its member's answer holds no slot.
        self.allowed = True
        clock, agent, limited = [time.time()], str(uuid4()), 'provider-rate-limit'
        with patch.object(self.queue, 'wall', side_effect=lambda: clock[0]):
            # A job's run time stops while it waits: 20 hours later it has the time that it had. All its questions share
            # one day, and an answer that comes early gives back the rest of the wait.
            job = str(uuid4())
            self.queue.create_job(self.owner, job, agent=agent, origin_conversation=str(uuid4()), kind='background',
                                  limits={'run_seconds': 1800, 'spend_micros': 1_000_000, 'rounds': 50}, created=clock[0])
            clock[0] += 600
            message, waits = self.asks(clock, 86400, job=job)
            self.assertEqual((waits, self.queue.settle_jobs(self.owner)), (True, [(job, 'resume_pending', None)]))
            shown = lambda: {row['id']: (row['waits_for'], row['waits_until']) for row in self.queue.agent_jobs(
                self.owner, agent)}[job]
            self.assertEqual(shown(), ('member-answer', clock[0] + 86400))
            clock[0] += 72000
            self.assertEqual(self.queue.settle_jobs(self.owner), [])
            self.assertTrue(self.queue.member_answered(self.owner, message))
            self.assertEqual(shown()[1], None)
            # The answer gives no authority: the next attempt starts only under one that still stands.
            self.allowed = False
            with self.assertRaises(ProviderDenied):
                self.queue.acquire(self.owner, 'bot')
            self.allowed = True
            self.assertEqual(self.asks(clock, 86400, message=message, attempt=2), (message, True))
            self.assertEqual((shown(), self.waits_until), (('member-answer', clock[0] + 14400), clock[0] + 14400))
            clock[0] += 14400
            slot = self.queue.acquire(self.owner, 'bot')['slot']
            self.assertEqual((slot, self.queue.turn_job(self.owner, message)['paused']), (attempt_run(message, 3), 86400))
            self.assertIsNone(self.queue.provider_wait(self.owner, message, 'member-answer', clock[0] + 600))
            self.assertIsNotNone(self.queue.provider_wait(self.owner, message, limited, clock[0] + 1100))
            self.assertIsNone(self.queue.provider_wait(self.owner, message, limited, clock[0] + 1200 - 59))
            # The host was away after the wait: the run time that was left passed, and the job says so.
            self.retired.add(slot)
            self.assertTrue(self.queue.retire(self.owner, slot, resume=('host-restart', clock[0])))
            clock[0] += 1200
            self.assertEqual(self.queue.settle_jobs(self.owner), [(job, 'expired', 'job-time-limit')])
            # The member's Stop ends a turn that waits, and no answer brings it back.
            message, waits = self.asks(clock, 9000)
            self.assertTrue(waits and self.queue.cancel(self.owner, message))
            self.assertEqual((self.queue.member_answered(self.owner, message), self.queue.acquire(self.owner, 'bot')),
                             (False, None))

    def test_member_cancel_names_the_end_and_outranks_the_hosts_later_report(self):
        # GUI sweep 2026-10-11: a member's Cancel showed the host's
        # outcome-unconfirmed report of the run it stopped.
        from .denials import diagnostic
        for code in ('outcome-unconfirmed', 'model-credential-unavailable', 'operation-denied'):
            for earlier in (False, True):
                with self.subTest(code=code, failure_before_stop=earlier):
                    turn = self.enqueue()
                    self.queue.acquire(self.owner, 'bot')
                    if earlier:
                        self.queue.record_failure(self.owner, turn, diagnostic(code))
                    self.assertEqual(self.queue.cancel(self.owner, turn, participant=True), 'canceling')
                    if not earlier:
                        self.queue.record_failure(self.owner, turn, diagnostic(code))
                    # A pending Stop cannot claim that the host stopped the run.
                    self.assertEqual(self.queue.failure(self.owner, turn)['code'], code)
                    expected = code if earlier else 'canceled-by-member'
                    self.assertEqual(self.queue.confirm_cancellation(self.owner, turn), expected)
                    self.assertEqual(self.queue.failure(self.owner, turn)['code'], expected)
                    if not earlier:
                        self.queue.record_failure(self.owner, turn, diagnostic('turn-interrupted'))
                        self.assertEqual(self.queue.failure(self.owner, turn)['code'], expected)
                    self.retired.add(turn)
                    self.queue.retire(self.owner, turn)
        # A host's cancellation (take control) is not the member's.
        other = self.enqueue()
        self.queue.cancel(self.owner, other)
        self.queue.record_failure(self.owner, other, diagnostic('outcome-unconfirmed'))
        self.assertEqual(self.queue.failure(self.owner, other)['code'], 'outcome-unconfirmed')

    def test_a_company_failure_read_counts_only_the_named_owner_of_that_company(self):
        # ADR 0178: the activity view reads closed failures by turn, checked against the owner record.
        from .denials import diagnostic
        turn = self.enqueue()
        self.queue.record_failure(self.owner, turn, diagnostic('turn-failed'))
        self.assertEqual(self.queue.tenant_failures(self.owner['tenant'], [(self.owner['subject'], turn)])[turn]['code'],
                         'turn-failed')
        self.assertEqual(self.queue.tenant_failures(str(uuid4()), [(self.owner['subject'], turn)]), {})
        self.assertEqual(self.queue.tenant_failures(self.owner['tenant'], [(str(uuid4()), turn)]), {})
        self.assertEqual(self.queue.tenant_failures(self.owner['tenant'], []), {})

    def test_an_unconfirmed_member_cancel_does_not_mask_the_runs_failure(self):
        # The run's own failure stands when the cancellation never
        # stopped it; a retired run that recorded nothing was stopped by it.
        from .denials import diagnostic
        failed = self.enqueue()
        self.queue.acquire(self.owner, 'bot')
        self.assertEqual(self.queue.cancel(self.owner, failed, participant=True), 'canceling')
        self.assertIsNone(self.queue.failure(self.owner, failed))
        self.queue.record_failure(self.owner, failed, diagnostic('turn-failed'))
        self.retired.add(failed)
        self.queue.retire(self.owner, failed)
        self.assertEqual(self.queue.failure(self.owner, failed)['code'], 'turn-failed')
        self.assertEqual(self.queue.confirm_cancellation(self.owner, failed), 'turn-failed')
        self.assertEqual(self.queue.failure(self.owner, failed)['code'], 'turn-failed')
        stopped = self.enqueue()
        self.queue.acquire(self.owner, 'bot')
        self.queue.cancel(self.owner, stopped, participant=True)
        self.retired.add(stopped)
        self.queue.retire(self.owner, stopped)
        self.assertEqual(self.queue.failure(self.owner, stopped)['code'], 'canceled-by-member')

    def test_cancel_attempt_marker_precedes_lock_transaction_and_first_target_write(self):
        turn = self.enqueue()
        events = []
        lock, transaction, mutate = self.queue.workspace_lock, self.queue.transaction, self.queue._cancel_in_transaction
        @contextmanager
        def locked(owner):
            events.append('lock')
            with lock(owner):
                yield
            events.append('unlock')
        @contextmanager
        def transacted(owner=None):
            events.append('transaction')
            with transaction(owner):
                yield
            events.append('commit-returned')
        def mutation(*args):
            events.append('first-target-write-path')
            return mutate(*args)
        def report(*values):
            # A separate connection sees the commit while the workspace lock is still held.
            self.assertEqual(self.turn_row(turn)['state'], 'canceled')
            events.append(('reported', values))
        with patch.object(self.queue, 'workspace_lock', locked), patch.object(self.queue, 'transaction', transacted), \
                patch.object(self.queue, '_cancel_in_transaction', mutation):
            # The annotation documents the seam; runtime proof comes from binding and the real call.
            queue: CancellationQueue = self.queue
            reports = {'participant': False, 'administrator': True,
                       'attempting': lambda: events.append('attempting'), 'committed': report}
            # Bind the closed call against the declared contract, then exercise the real producer.
            # Drift on either side fails without a mirrored snapshot of implementation signatures.
            signature(CancellationQueue.cancel).bind(queue, self.owner, turn, **reports)
            self.assertEqual(queue.cancel(self.owner, turn, **reports), 'canceled')
        self.assertEqual(events, ['attempting', 'lock', 'transaction', 'first-target-write-path',
                                  'commit-returned', ('reported', ('canceled', True, True)), 'unlock'])

    def test_real_eligibility_and_argument_refusals_precede_attempt_and_lock(self):
        turn = self.enqueue()
        for allowed, kwargs, message in (
                (True, {'participant': True, 'administrator': True}, 'Invalid cancellation attribution.'),
                (True, {'committed': False}, 'Invalid cancellation report.'),
                (True, {'attempting': False}, 'Invalid cancellation report.'),
                (False, {}, 'Admission authority denied.')):
            with self.subTest(kwargs=kwargs):
                self.allowed = allowed
                events = []
                values = {'attempting': lambda *, _events=events: _events.append('attempt'), **kwargs}
                with patch.object(self.queue, 'workspace_lock', side_effect=AssertionError('lock entered')):
                    with self.assertRaises(ProviderDenied) as raised:
                        self.queue.cancel(self.owner, turn, **values)
                self.assertEqual(str(raised.exception), message)
                self.assertEqual(events, [])
                self.assertEqual(self.turn_row(turn)['state'], 'queued')

    def test_cancel_reports_its_commit_and_whether_an_administrator_stop_names_the_end(self):
        # ADR 0195: ``committed`` gets (state, changed, names) after the commit; only a
        # queued turn's end is named in that transaction.
        from .denials import diagnostic
        reports = []
        report = lambda *values: reports.append(values)
        def admitted():
            turn = self.enqueue()
            self.assertEqual(self.queue.acquire(self.owner, 'bot')['slot'], turn)
            return turn
        queued = self.enqueue()
        self.queue.cancel(self.owner, queued, administrator=True, committed=report)
        reported = self.enqueue()
        self.queue.record_failure(self.owner, reported, diagnostic('session-unavailable'))
        self.queue.cancel(self.owner, reported, administrator=True, committed=report)
        self.queue.cancel(self.owner, reported, administrator=True, committed=report)
        member = self.enqueue()
        self.queue.cancel(self.owner, member, participant=True, committed=report)
        self.assertEqual(reports, [('canceled', True, True), ('canceled', True, False),
                                   ('canceled', False, False), ('canceled', True, False)])
        reports.clear()
        running = admitted()
        self.queue.cancel(self.owner, running, administrator=True, committed=report)
        self.queue.cancel(self.owner, running, administrator=True, committed=report)
        self.retired.add(running)
        self.queue.retire(self.owner, running)
        failed = admitted()
        self.queue.record_failure(self.owner, failed, diagnostic('turn-failed'))
        self.queue.cancel(self.owner, failed, administrator=True, committed=report)
        self.assertEqual(reports, [('canceling', True, False), ('canceling', False, False),
                                   ('canceling', True, False)])

    def test_a_confirmation_whose_end_read_fails_settles_nothing(self):
        # ADR 0195: the stored end is read and checked inside the settlement's transaction.
        turn = self.enqueue()
        self.queue.acquire(self.owner, 'bot')
        self.controller_execute('UPDATE controller_execution.turns SET diagnostic=%s WHERE store=%s AND id=%s',
                                ('not json', self.controller_store, turn))
        self.queue.cancel(self.owner, turn, administrator=True)
        with self.assertRaises(json.JSONDecodeError):
            self.queue.confirm_cancellation(self.owner, turn)
        self.assertIsNotNone(self.controller_execute(
            'SELECT administrator_cancellation_prior FROM controller_execution.turns WHERE store=%s AND id=%s',
            (self.controller_store, turn)).fetchone()[0])

    def test_member_cancel_keeps_a_reason_the_host_recorded_first(self):
        from .denials import diagnostic
        turn = self.enqueue()
        self.queue.record_failure(self.owner, turn, diagnostic('session-unavailable'))
        self.assertEqual(self.queue.cancel(self.owner, turn, participant=True), 'canceled')
        self.assertEqual(self.queue.failure(self.owner, turn)['code'], 'session-unavailable')

    def test_queue_capacity_retry_and_conflict(self):
        turns = [self.enqueue() for _ in range(8)]
        self.assertEqual(self.queue.enqueue(self.owner, turns[0], self.context), 'queued')
        with self.assertRaises(ProviderDenied):
            self.enqueue()
        with self.assertRaises(ProviderDenied):
            self.queue.enqueue(self.owner, turns[0], {**self.context, 'message': str(uuid4())})
        self.queue.cancel(self.owner, turns[0])
        turns.append(self.enqueue())
        # ADR 0316 phase 2: a job record retries and conflicts the same way, and only its owner sees it.
        job, agent, origin = (str(uuid4()) for _ in range(3))
        limits = {'run_seconds': 1800, 'spend_micros': 1_000_000, 'rounds': 50}
        create = lambda owner=self.owner, **changes: self.queue.create_job(owner, job, **{
            'agent': agent, 'origin_conversation': origin, 'kind': 'background', 'limits': limits, **changes})
        self.assertEqual((create(), create()), ('queued', 'queued'))
        foreign = {name: str(uuid4()) for name in ('tenant', 'subject', 'workspace')}
        for changes in ({'limits': {**limits, 'rounds': 49}}, {'kind': 'goal'}, {'owner': foreign},
                        {'limits': {**limits, 'run_seconds': 7201}}, {'limits': {**limits, 'spend_micros': 0}},
                        {'kind': 'chat'}, {'agent': '../agent'}):
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                create(**changes)
        self.assertIsNone(self.queue.job(foreign, job))
        self.assertEqual(self.queue.job(self.owner, job)['limits'], limits)
        with self.assertRaises(ProviderDenied):
            self.queue.move_job(self.owner, job, 'queued', 'finished')
        self.assertEqual(self.queue.move_job(self.owner, job, 'queued', 'running'), 'running')
        with self.assertRaises(ProviderDenied):
            self.queue.move_job(self.owner, job, 'queued', 'running')
        with self.assertRaises(ProviderDenied):
            self.queue.move_job(foreign, job, 'running', 'queued')
        self.assertEqual((self.queue.count_job_attempt(self.owner, job), self.queue.active_jobs(self.owner, agent),
                          self.queue.active_jobs(foreign, agent)), (1, 1, 0))
        conversation = str(uuid4())
        self.queue.bind_job_conversation(self.owner, job, conversation)
        self.queue.bind_job_conversation(self.owner, job, conversation)
        with self.assertRaises(ProviderDenied):
            self.queue.bind_job_conversation(self.owner, job, str(uuid4()))
        # A job that runs keeps its hidden conversation and its first start, also outside the queue.
        for change in ('conversation=NULL', 'started=NULL'):
            with self.subTest(change=change), self.assertRaisesRegex(Exception, 'Controller job binding changed'):
                self.controller_execute('UPDATE controller_execution.jobs SET ' + change + ' WHERE store=%s AND id=%s',
                                        (self.controller_store, job))
        self.assertEqual(create(), 'running')
        first_start = self.queue.job(self.owner, job)['started']
        self.queue.move_job(self.owner, job, 'running', 'queued')
        self.queue.move_job(self.owner, job, 'queued', 'running')
        self.assertEqual(self.queue.job(self.owner, job)['started'], first_start)
        self.queue.move_job(self.owner, job, 'running', 'stopped', outcome='canceled-by-member')
        ended = self.queue.job(self.owner, job)
        self.assertEqual((ended['state'], ended['outcome'], ended['conversation'], ended['attempts']),
                         ('stopped', 'canceled-by-member', conversation, 1))
        self.assertTrue(ended['started'] <= ended['ended'])
        self.assertEqual([row['id'] for row in self.queue.agent_jobs(self.owner, agent)], [job])
        self.assertEqual(self.queue.agent_jobs(foreign, agent), [])
        with self.assertRaises(ProviderDenied):
            self.queue.count_job_attempt(self.owner, job)
        # An ended job never changes, also outside the queue's closed transitions.
        with self.assertRaisesRegex(Exception, 'Controller ended job changed'):
            self.controller_execute("UPDATE controller_execution.jobs SET state='running',ended=NULL "
                                    'WHERE store=%s AND id=%s', (self.controller_store, job))
        self.assertEqual(self.queue.delete_ended_jobs(ended['ended'] - 1), 0)
        self.assertEqual(self.queue.delete_ended_jobs(ended['ended'] + 1), 1)
        self.assertIsNone(self.queue.job(self.owner, job))
        # ADR 0316 section 3: a job's turn is background. Its admission runs the job and counts the attempt; the
        # settlement copies the end of its turn to the job, and a queued job past its run time expires.
        for turn in turns[1:]:
            self.queue.cancel(self.owner, turn)
        # A stop of a suspended or deleted agent cancels the job's turn, queued or admitted, and ends the job at once.
        for job, end in ((str(uuid4()), 'finished'), (str(uuid4()), 'turn-failed'), (str(uuid4()), 'expired'),
                         (str(uuid4()), 'expired-queued'), (str(uuid4()), 'chain'), (str(uuid4()), 'chain-time'),
                         (str(uuid4()), 'stopped-queued'), (str(uuid4()), 'stopped')):
            create()
            message = str(uuid4())
            context = {**self.context, 'conversation': str(uuid4()), 'message': message}
            for flags in ({}, {'background': True, 'read_only': True}):
                with self.subTest(flags=flags), self.assertRaises(ProviderDenied):
                    self.queue.enqueue(self.owner, message, context, job=job, **flags)
            self.assertEqual(self.queue.enqueue(self.owner, message, context, background=True, job=job), 'queued')
            with self.assertRaises(ProviderDenied):
                self.queue.enqueue(self.owner, message, context, background=True, job=str(uuid4()))
            if end == 'expired-queued':
                # A first attempt past the job's run time: admission skips it, and the settlement expires the job.
                with patch.object(self.queue, 'wall', lambda: time.time() + 1801):
                    self.assertIsNone(self.queue.acquire(self.owner, 'bot'))
                    self.assertEqual(self.queue.settle_jobs(self.owner), [(job, 'expired', 'job-time-limit')])
                self.assertEqual(self.turn_row(message)['state'], 'canceled')
                continue
            stop = lambda job=job: self.queue.stop_job(self.owner, job, 'agent-unavailable')
            if end == 'stopped-queued':
                self.assertEqual((stop(), stop(), self.turn_row(message)['state']),
                                 (('stopped', 'agent-unavailable'),) * 2 + ('canceled',))
                self.assertIsNone(self.queue.stop_job(foreign, job, 'agent-unavailable'))
                self.assertEqual(self.queue.settle_jobs(self.owner), [])
                continue
            self.assertEqual(self.queue.settle_jobs(self.owner), [])
            claim = self.queue.acquire(self.owner, 'bot')
            self.assertEqual((claim['slot'], self.queue.job(self.owner, job)['state'],
                              self.queue.job(self.owner, job)['attempts']), (message, 'running', 1))
            if end == 'chain':
                # ADR 0316 amendment of 2026-12-20: an attempt that paused at its run deadline goes back to the
                # queue, past the three attempts of a crash; crash resumes in the chain stay within two. At the end
                # of the job's run time the turn ends with the job's time limit, and the job fails with it.
                for attempt, reason in ((2, 'run-deadline'), (3, 'host-restart'), (4, 'run-deadline'),
                                        (5, 'host-restart')):
                    self.retired.add(claim['slot'])
                    self.assertTrue(self.queue.retire(self.owner, claim['slot'], resume=(reason, time.time())))
                    claim = self.queue.acquire(self.owner, 'bot')
                    self.assertEqual((claim['slot'], self.queue.job(self.owner, job)['attempts']),
                                     (attempt_run(message, attempt), attempt))
                self.assertEqual(json.loads(self.turn_row(message)['resume'])['crashes'], 2)
                self.retired.add(claim['slot'])
                self.assertFalse(self.queue.retire(self.owner, claim['slot'], resume=('host-restart', time.time())))
                self.assertEqual((self.turn_row(message)['state'], self.turn_row(message)['diagnostic']),
                                 ('retired', None))
                self.queue.record_failure(self.owner, message, {'code': 'turn-interrupted', 'stage': 'admission'})
                self.assertEqual(self.queue.settle_jobs(self.owner), [(job, 'failed', 'turn-interrupted')])
                continue
            if end == 'chain-time':
                self.retired.add(claim['slot'])
                self.assertFalse(self.queue.retire(self.owner, claim['slot'],
                                                   resume=('run-deadline', time.time() + 1800 - 59)))
                self.assertEqual((self.turn_row(message)['state'],
                                  json.loads(self.turn_row(message)['diagnostic'])['code']), ('retired', 'job-time-limit'))
                self.assertEqual(self.queue.settle_jobs(self.owner), [(job, 'failed', 'job-time-limit')])
                continue
            if end == 'expired':
                # A restart requeues the attempt. Past the job's run time, with no settlement since a host outage
                # (the job is still running), admission never starts it; the settlement expires the job and
                # cancels the turn.
                self.retired.add(claim['slot'])
                self.queue.retire(self.owner, claim['slot'], resume=('host-restart', time.time()))
                self.assertEqual(self.queue.job(self.owner, job)['state'], 'running')
                with patch.object(self.queue, 'wall', lambda: time.time() + 1801):
                    self.assertIsNone(self.queue.acquire(self.owner, 'bot'))
                    self.assertEqual(self.turn_row(message)['state'], 'queued')
                    self.assertEqual(self.queue.settle_jobs(self.owner), [(job, 'expired', 'job-time-limit')])
                self.assertEqual(self.turn_row(message)['state'], 'canceled')
                continue
            if end == 'stopped':
                self.assertEqual((stop(), self.turn_row(message)['state']), (('stopped', 'agent-unavailable'), 'canceling'))
                self.assertEqual((self.queue.job(self.owner, job)['state'], self.queue.job(self.owner, job)['outcome']),
                                 ('stopped', 'agent-unavailable'))
            elif end != 'finished':
                self.queue.record_failure(self.owner, message, {'code': end})
            self.retired.add(claim['slot'])
            self.queue.retire(self.owner, claim['slot'])
            if end == 'finished':
                # A stop that arrives before the settlement keeps the job's own end.
                self.assertEqual((stop(), self.queue.settle_jobs(self.owner)), (('finished', None), []))
                continue
            self.assertEqual(self.queue.settle_jobs(self.owner), [] if end == 'stopped' else [(job, 'failed', end)])
            self.assertEqual(stop(), ('stopped', 'agent-unavailable') if end == 'stopped' else ('failed', end))
            self.assertEqual(self.queue.settle_jobs(self.owner), [])

    def test_a_turn_waits_for_a_model_provider_that_refuses_for_a_time(self):
        """ADR 0316 amendment of 2026-12-28: a job's or a routine's turn waits in the queue with no slot, also past a
        restart, within its bounds. A member's own turn never waits."""
        agent, foreign = str(uuid4()), {name: str(uuid4()) for name in ('tenant', 'subject', 'workspace')}
        for end in ('wait', 'wait-stopped', 'wait-expired'):
            job, message = str(uuid4()), str(uuid4())
            stop = lambda job=job: self.queue.stop_job(self.owner, job, 'agent-unavailable')
            self.queue.create_job(self.owner, job, agent=agent, origin_conversation=str(uuid4()), kind='background',
                                  limits={'run_seconds': 1800, 'spend_micros': 1_000_000, 'rounds': 50})
            self.queue.enqueue(self.owner, message, {**self.context, 'conversation': str(uuid4()), 'message': message},
                               background=True, job=job)
            self.assertEqual(self.queue.settle_jobs(self.owner), [])
            claim = self.queue.acquire(self.owner, 'bot')
            limited, now = 'provider-rate-limit', time.time()
            wait = lambda until=None, turn=message: self.queue.provider_wait(self.owner, turn, 'provider-rate-limit', until)
            # The provider's reset time counts; without one, or with one that the round's own retries covered, the
            # wait grows and has jitter. A wait past the end of the job's run time is refused.
            self.assertTrue(now + 300 <= wait(now + 300) <= now + 330)
            for until in (wait(), wait(now + 1)):
                self.assertTrue(now + 30 <= until <= now + 75)
            self.assertIsNone(wait(now + 1800 - 59))
            self.assertIsNone(self.queue.provider_wait(foreign, message, limited))
            due = now + 300
            self.retired.add(claim['slot'])
            self.assertTrue(self.queue.retire(self.owner, claim['slot'], resume=(limited, now, due)))
            self.assertEqual(self.queue.settle_jobs(self.owner), [(job, 'resume_pending', None)])
            self.assertIsNone(self.queue.workspace(self.owner)['slot'])
            binding, waiting = owner_checked(self.owner), {}
            self.assertEqual((self.queue.states(self.owner, [message], waiting=waiting), waiting),
                             ({message: 'queued'}, {message: due}))
            self.assertEqual({row['id']: row['waits_until'] for row in self.queue.agent_jobs(self.owner, agent)}[job], due)
            # Nothing sees the turn before its time, and Stop ends it.
            seen = lambda binding=binding: (binding in self.queue.active_owners(), self.queue.has_queued_turn(self.owner),
                                            self.queue.poll_state(self.owner)['turn'] is not None,
                                            self.queue.first_free_turn(self.owner) is not None)
            self.assertEqual((seen(), self.queue.acquire(self.owner, 'bot')), ((False,) * 4, None))
            if end == 'wait-stopped':
                self.assertEqual((stop(), self.turn_row(message)['state']), (('stopped', 'agent-unavailable'), 'canceled'))
                continue
            if end == 'wait-expired':
                # The host was away until the run time ended: the job names the provider, not only its limit.
                with patch.object(self.queue, 'wall', lambda: time.time() + 1801):
                    self.assertEqual(self.queue.settle_jobs(self.owner), [(job, 'expired', limited)])
                continue
            with patch.object(self.queue, 'wall', return_value=due + 1):
                self.assertEqual(seen(), (True,) * 4)
                # The page shows no time that passed.
                self.queue.states(self.owner, [message], waiting=(waiting := {}))
                self.assertEqual((waiting, [row['waits_until'] for row in self.queue.agent_jobs(self.owner, agent)
                                            if row['id'] == job]), ({}, [None]))
                claim = self.queue.acquire(self.owner, 'bot')
                self.assertEqual((claim['slot'], self.queue.job(self.owner, job)['state']),
                                 (attempt_run(message, 2), 'running'))
                self.assertTrue(due + 60 <= wait() <= due + 140)
                # At its bounds the turn ends with the provider's own code.
                self.retired.add(claim['slot'])
                self.assertFalse(self.queue.retire(self.owner, claim['slot'], resume=(limited, due + 1, now + 1800 - 59)))
                self.assertEqual(self.queue.settle_jobs(self.owner), [(job, 'failed', limited)])
        # A routine waits the same way, within the time that its authority stands; a member's own turn never waits.
        for flags, waits in (({'background': True}, True), ({}, False)):
            with self.subTest(flags=flags):
                message, now = str(uuid4()), time.time()
                self.queue.enqueue(self.owner, message, {**self.context, 'conversation': str(uuid4()), 'message': message}, **flags)
                claim = self.queue.acquire(self.owner, 'bot')
                self.assertEqual([self.queue.provider_wait(self.owner, claim['slot'], 'model-service-error', until) is not None
                                  for until in (now + 1200, now + 1500)], [waits, False])
                self.retired.add(claim['slot'])
                self.assertEqual(self.queue.retire(self.owner, message, resume=('model-service-error', now, now + 1200)), waits)
                resumed = set()
                self.queue.states(self.owner, [message], resumed=resumed)
                self.assertEqual(resumed, set())  # The page's restart note is not for a wait.
                if not waits:
                    self.assertEqual(self.queue.failure(self.owner, message)['code'], 'model-service-error')
                    continue
                # A restart while the turn runs again keeps what it waited, and the crash limits stay.
                with patch.object(self.queue, 'wall', return_value=now + 1201):
                    claim = self.queue.acquire(self.owner, 'bot')
                    self.retired.add(claim['slot'])
                    self.assertTrue(self.queue.retire(self.owner, claim['slot'], resume=('host-restart', now + 1202)))
                record = json.loads(self.turn_row(message)['resume'])
                self.assertEqual((record['attempt'], record['crashes'], record['waits'], 'until' in record), (3, 1, 1, False))
                self.queue.cancel(self.owner, message)

    def test_two_connections_cannot_claim_same_workspace(self):
        self.enqueue()
        ready = Barrier(2)
        def acquire(kind):
            queue = self.open()
            try:
                ready.wait(timeout=5)
                try:
                    return queue.acquire(self.owner, kind)
                except ProviderDenied:
                    return None
            finally:
                queue.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(acquire, ('desktop', 'bot')))
        self.assertEqual(sum(value is not None for value in results), 1)

    def test_slow_prepare_blocks_same_workspace_but_not_another_workspace(self):
        other = {name: str(uuid4()) for name in ('tenant', 'subject', 'workspace')}
        first = self.enqueue()
        claim = self.queue.acquire(self.owner, 'bot')
        started, release = Event(), Event()

        def prepare():
            queue = self.open()
            try:
                return queue.prepare(claim, lambda actual: (
                    started.set(), release.wait(timeout=5), actual['generation'])[2])
            finally:
                queue.close()

        def cancel():
            queue = self.open()
            try:
                return queue.cancel(self.owner, first)
            finally:
                queue.close()

        def acquire_other():
            queue = self.open()
            try:
                return queue.acquire(other, 'desktop')
            finally:
                queue.close()

        with ThreadPoolExecutor(max_workers=3) as pool:
            preparing = pool.submit(prepare)
            self.assertTrue(started.wait(timeout=1))
            same_workspace = pool.submit(cancel)
            with self.assertRaises(FutureTimeout):
                same_workspace.result(timeout=.1)
            unrelated = pool.submit(acquire_other)
            self.assertEqual(unrelated.result(timeout=1)['owner'], other)
            release.set()
            self.assertEqual(preparing.result(timeout=1), claim)
            self.assertEqual(same_workspace.result(timeout=1), 'canceling')

    def test_stale_dispatch_authority_and_generation_change_deny_admission(self):
        # No local admission file exists to fall back to.
        with self.assertRaisesRegex(ProviderDenied, 'Selected controller database'):
            WorkspaceAdmission(Path(self.directory.name) / 'legacy.db', eligible=lambda *args: True,
                               generation=lambda owner: 1, fenced=lambda proof: True)
        self.assertFalse((Path(self.directory.name) / 'legacy.db').exists())
        self.enqueue()
        self.queue.eligible = lambda owner, action, context: action != 'dispatch'
        with self.assertRaises(ProviderDenied):
            self.queue.acquire(self.owner, 'bot')
        self.queue.eligible = lambda *args: True
        values = iter((1, 2))
        self.queue.generation = lambda owner: next(values)
        with self.assertRaises(ProviderDenied):
            self.queue.acquire(self.owner, 'bot')
        self.queue.generation = lambda owner: 2
        claim = self.queue.acquire(self.owner, 'bot')
        self.assertIsNotNone(claim)
        # 2026-11-30: admission admitted generation 2; the computer is then made again in another
        # store at generation 0 and runs generation 1 there. The admitted generation never goes back, so each
        # later turn is refused. Made with the admitted generation as its floor, the computer is admitted again;
        # the check itself is unchanged.
        from .firecracker import LocalWorkspaceStore, Owner
        self.retired.add(claim['slot'])
        self.queue.retire(self.owner, claim['slot'])
        backend = type('Backend', (), {'image_revision': 'img-1', 'allocate_uid': lambda self: 42000,
                                       'create_disk': lambda self, state: {'handle': str(uuid4())}})()
        store = LocalWorkspaceStore(Path(self.directory.name) / 'other-host', backend)
        computer = Owner(*(UUID(self.owner[name]) for name in ('tenant', 'subject', 'workspace')))
        made = store.provision(computer, uuid4())
        store._write_state(computer, {**made, 'generation': 2, 'last_fenced_generation': 1})
        self.queue.generation = lambda owner: store.inspect(computer).get('last_fenced_generation', 0)
        self.enqueue()
        with self.assertRaisesRegex(ProviderDenied, 'Host generation regressed'):
            self.queue.acquire(self.owner, 'bot')
        floor_store = LocalWorkspaceStore(Path(self.directory.name) / 'floor-host', backend)
        floored = floor_store.provision(computer, uuid4(),
                                        generation_floor=self.queue.workspace(self.owner)['generation'])
        self.assertEqual((floored['state'], floored['generation'], floored['last_fenced_generation']),
                         ('stopped', 3, 2))
        self.queue.generation = lambda owner: floor_store.inspect(computer)['last_fenced_generation']
        self.assertEqual(self.queue.acquire(self.owner, 'bot')['generation'], 2)

    def test_foreign_owner_and_wrong_slot_cannot_retire(self):
        desktop = self.queue.acquire(self.owner, 'desktop')
        self.retired.add(desktop['slot'])
        for name in ('tenant', 'subject'):
            foreign = {**self.owner, name: str(uuid4())}
            with self.assertRaises(ProviderDenied):
                self.queue.retire(foreign, desktop['slot'])
        with self.assertRaises(ProviderDenied):
            self.queue.retire(self.owner, str(uuid4()))
        with self.assertRaises(ProviderDenied):
            self.queue.acquire(self.owner, 'bot')
        self.queue.retire(self.owner, desktop['slot'])
        foreign = {name: str(uuid4()) for name in ('tenant', 'subject', 'workspace')}
        # Waiting routines leave places in the queue for the member's own messages.
        ends, routines = [], []
        for _ in range(5):
            message, now = str(uuid4()), time.time()
            routines.append(message)
            self.queue.enqueue(self.owner, message, {**self.context, 'conversation': str(uuid4()), 'message': message}, background=True)
            claim = self.queue.acquire(self.owner, 'bot')
            self.retired.add(claim['slot'])
            ends.append(self.queue.retire(self.owner, message, resume=('model-service-error', now, now + 600)))
        self.assertEqual(ends, [True] * 4 + [False])

        # A question to the member waits the same way, exactly until its end. Its limit counts both kinds of wait.
        clock = [now]
        with patch.object(self.queue, 'wall', side_effect=lambda: clock[0]):
            refused = [self.asks(clock, 9000)]
            self.queue.cancel(self.owner, routines[0])
            refused += [self.asks(clock, 9000, background=False)]  # A member's own turn never waits.
            asked, waits = self.asks(clock, 9000)
            self.assertTrue(waits)
            refused += [self.asks(clock, 9000)]
            self.assertEqual([(waits, self.queue.failure(self.owner, turn)['code']) for turn, waits in refused],
                             [(False, 'question-limit')] * 3)
            for turn in routines[1:4]:
                self.queue.cancel(self.owner, turn)
            # The page tells this wait from a provider's. Only the answer ends it early, and only once.
            asking, waiting = {}, {}
            self.queue.states(self.owner, [asked], asking=asking, waiting=waiting)
            self.assertEqual((asking, waiting, self.queue.acquire(self.owner, 'bot')), ({asked: now + 9000}, {}, None))
            self.assertEqual((self.queue.answer_awaited(foreign, asked), self.queue.member_answered(foreign, asked)),
                             (False, False))
            clock[0] += 7200
            self.assertEqual([self.queue.answer_awaited(self.owner, asked), self.queue.member_answered(self.owner, asked),
                              self.queue.member_answered(self.owner, asked), self.queue.answer_awaited(self.owner, asked)],
                             [True, True, False, False])
            # The two hours do not count in the time in which the turn can resume after a crash.
            slot = self.queue.acquire(self.owner, 'bot')['slot']
            self.retired.add(slot)
            self.assertTrue(self.queue.retire(self.owner, slot, resume=('host-restart', clock[0] + 60)))
            self.queue.cancel(self.owner, asked)

    def test_prepare_binds_new_generation_only_after_claim_and_old_fencing(self):
        turn = self.enqueue()
        claim = self.queue.acquire(self.owner, 'bot')
        def prepare(actual):
            self.assertEqual(actual['slot'], turn)
            self.generation = 3
            return 3
        with self.assertRaises(ProviderDenied):
            self.queue.prepare(claim, prepare)
        self.assertEqual(self.queue.workspace(self.owner)['generation'], 1)
        self.retired.add(turn)
        prepared = self.queue.prepare(claim, prepare)
        self.assertEqual(prepared['generation'], 3)
        self.assertEqual(self.queue.workspace(self.owner)['slot'], turn)
        self.queue.cancel(self.owner, turn)
        with self.assertRaises(ProviderDenied):
            self.queue.prepare(prepared, lambda claim: self.fail('Canceled turn prepared a guest.'))

    def test_repair_slot_excludes_desktop_and_bot_and_ordinary_retire_cannot_clear_it(self):
        command = str(uuid4())
        from .stream_wake import owner_key
        with patch.object(self.queue.records, 'notify', wraps=self.queue.records.notify) as notify:
            repair = self.queue.reserve_repair(self.owner, command, 1)
        notify.assert_called_once_with(owner_key(self.owner))
        self.assertEqual(repair['kind'], 'repair')
        with self.assertRaises(ProviderDenied):
            self.queue.acquire(self.owner, 'desktop')
        self.enqueue()
        with self.assertRaises(ProviderDenied):
            self.queue.acquire(self.owner, 'bot')
        self.retired.add(command)
        with self.assertRaisesRegex(ProviderDenied, 'release_repair'):
            self.queue.retire(self.owner, command)
        self.assertEqual(self.queue.workspace(self.owner)['slot'], command)
        with patch.object(self.queue.records, 'notify', wraps=self.queue.records.notify) as notify:
            self.queue.release_repair(self.owner, command)
        notify.assert_called_once_with(owner_key(self.owner))
        self.assertIsNone(self.queue.workspace(self.owner)['slot'])

    def test_repair_reservation_is_generation_bound_and_idempotent(self):
        command = str(uuid4())
        first = self.queue.reserve_repair(self.owner, command, 1)
        self.assertEqual(self.queue.reserve_repair(self.owner, command, 1), first)
        with self.assertRaises(ProviderDenied):
            self.queue.reserve_repair(self.owner, str(uuid4()), 1)
        with self.assertRaises(ProviderDenied):
            self.queue.reserve_repair(self.owner, str(uuid4()), 2)
        with self.assertRaises(ProviderDenied):
            self.queue.release_repair(self.owner, command)
        self.retired.add(command)
        released = self.queue.release_repair(self.owner, command)
        self.assertEqual(self.queue.release_repair(self.owner, command), released)

    def test_repair_and_desktop_race_claims_one_workspace_slot(self):
        ready = Barrier(2)

        def claim(kind):
            queue = self.open()
            try:
                ready.wait(timeout=5)
                if kind == 'repair':
                    return queue.reserve_repair(self.owner, str(uuid4()), 1)
                return queue.acquire(self.owner, 'desktop')
            except ProviderDenied:
                return None
            finally:
                queue.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, ('repair', 'desktop')))
        self.assertEqual(sum(value is not None for value in results), 1)
