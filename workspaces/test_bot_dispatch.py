"""Dispatch guards with real queue state, a source double and explicit fake host callbacks."""
from copy import deepcopy
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from .bot_dispatch import BotDispatcher
from .controller_records import AdmissionOperation
from .dispatch_queue import JOB_ATTEMPTS, attempt_run
from .desktop_authority import canonical_bytes
from testing.controller_admission_test_support import ControllerAdmissionPostgreSQLFixture
from .firecracker import ProviderDenied, StartupCapacityUnavailable
from testing.policy_fixture_records import fixture_policy_store


class SessionSource:
    """Test double of the trusted node source: one current login session."""
    def __init__(self, test):
        self.test = test

    def session(self, digest):
        value = self.test.source_session
        if digest != value['session_digest'] or self.test.now >= value['expires_at']:
            raise ProviderDenied('Content session is not current.')
        return {'payload': deepcopy(value)}


class BotDispatchTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    def setUp(self):
        self.fresh_controller_admission()
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.now = 1000.
        self.owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.generation = 1
        self.active = True
        self.cookie_digest = 'a' * 64
        self.context = {key: str(uuid4()) for key in ('conversation', 'message', 'bot_version')}
        self.context.update(statement_version=7, session_digest=self.cookie_digest, permission_revision=0)
        self.claim = {'owner': self.owner, 'generation': 1, 'slot': str(uuid4()), 'kind': 'bot', 'context': self.context}
        # The trusted source double: the login's current session as the node source answers it.
        self.source_session = {'owner': self.owner, 'session_digest': self.cookie_digest, 'session_epoch': 1,
                               'permission_revision': 0, 'eligibility_revision': 1, 'manifest_revision': 0,
                               'restriction_hwm': 0, 'expires_at': self.now + 29}
        self.source = SessionSource(self)
        self.path = self.root / 'queue.db'
        self.policy = fixture_policy_store(capacity=8)
        self.addCleanup(self.policy.close)
        self.retired, self.launches, self.events = set(), [], []
        self.participation = []
        queue = self.queue()
        queue.enqueue(self.owner, self.claim['slot'], self.context)
        queue.close()

    def queue(self):
        return self.admission_queue(self.path, eligible=lambda *args: True, generation=lambda owner: self.generation,
            fenced=lambda proof: proof['slot'] in self.retired)

    def turn_state(self, turn):
        return self.controller_execute('SELECT state FROM controller_execution.turns WHERE store=%s AND id=%s',
                                       (self.controller_store, turn)).fetchone()[0]

    def audit(self, request):
        self.events.append(request)
        return str(uuid4()) if request['action'] == 'reserve' else True

    def launch(self, claim):
        self.launches.append(claim)
        return {'owner': claim['owner'], 'generation': claim['generation'], 'run': claim['slot']}

    def dispatcher(self, **changes):
        values = {'generation': lambda owner: self.generation, 'fenced': lambda proof: proof['slot'] in self.retired,
                  'launch': self.launch, 'stop': lambda claim: self.retired.add(claim['slot']), 'audit': self.audit,
                  'policy_store': self.policy, 'policy_context': self.policy_context,
                  'wall': lambda: self.now,
                  'coexisting_use': lambda claim: (
                      self.participation.append(claim.copy()) or True)}
        values.setdefault('controller', self.controller_source(self.path))
        values.update(changes)
        return BotDispatcher(self.path, self.source, **values)

    def policy_context(self, claim, source):
        return {
            'ceiling': ['bot:dispatch'], 'required_capability': 'bot:dispatch',
            'restriction_revision': source['restriction_hwm'] + 1,
            'current_restriction_revision': source['restriction_hwm'] + 1,
            'policy_revisions': {
                'eligibility': source['eligibility_revision'],
                'permission': source['permission_revision'] + 1,
            },
            'current_policy_revisions': {
                'eligibility': source['eligibility_revision'],
                'permission': source['permission_revision'] + 1,
            },
            'policy_effect': 'allow', 'evaluated_at': self.now,
            'reevaluate_at': self.now + 10, 'expires_at': self.now + 20,
        }

    def test_policy_is_recorded_before_preparation_and_binds_host_dispatch(self):
        observed = []
        dispatcher = self.dispatcher()
        def prepare(claim):
            record = self.policy.inspect(
                dispatcher._policy_request(claim, 'bot.prepare'))
            observed.append(record['state'])
            return claim['generation']
        dispatcher.prepare = prepare
        claim = dispatcher.dispatch(
            self.owner, self.cookie_digest)
        self.assertEqual(observed, ['decided'])
        record = self.policy.inspect(claim['slot'])
        value = self.policy.policy_input(claim['slot'])
        self.assertEqual(record['state'], 'finished')
        self.assertEqual(record['outcome']['state'], 'confirmed')
        self.assertEqual(value['owner'], self.owner)
        self.assertEqual(value['generation'], claim['generation'])
        self.assertEqual(value['run'], claim['slot'])
        self.assertEqual(value['dispatch'], claim['slot'])
        self.assertEqual(value['operation'], 'bot.dispatch')
        self.assertEqual(value['ceiling'], ['bot:dispatch'])
        self.assertEqual(value['required_capability'], 'bot:dispatch')
        self.assertEqual(value['arguments_digest'], hashlib.sha256(canonical_bytes(
            {key: claim['context'][key] for key in ('bot_version', 'statement_version', 'conversation',
             'message', 'session_digest', 'permission_revision')})).hexdigest())
        self.assertEqual(value['destination_digest'], hashlib.sha256(canonical_bytes({
            'kind': 'workspace-guest', 'workspace': self.owner['workspace'],
            'generation': claim['generation']})).hexdigest())
        self.assertEqual(value['audience_digest'], hashlib.sha256(canonical_bytes({
            'kind': 'private', 'tenant': self.owner['tenant'],
            'subject': self.owner['subject']})).hexdigest())

    def test_current_safe_policy_admits_one_bot_beside_desktop(self):
        queue = self.queue()
        desktop = queue.acquire(self.owner, 'desktop')
        queue.close()
        claim = self.dispatcher(
            desktop_coexistence=lambda candidate: True).dispatch(
                self.owner, self.cookie_digest)
        queue = self.queue()
        try:
            self.assertEqual(claim['channel_class'], 'coexisting')
            self.assertEqual(claim['generation'], desktop['generation'])
            self.assertEqual(self.participation, [claim])
            self.assertEqual(queue.channel(self.owner, 'desktop')['slot'], desktop['slot'])
            self.assertEqual(queue.channel(self.owner, 'bot')['slot'], claim['slot'])
        finally:
            queue.close()

    def test_computer_control_or_stale_policy_cannot_claim_beside_desktop(self):
        queue = self.queue()
        desktop = queue.acquire(self.owner, 'desktop')
        queue.close()
        cases = (
            {'ceiling': ['bot:dispatch', 'computer:control']},
            {'current_policy_revisions': {'eligibility': 2, 'permission': 1}},
        )
        for change in cases:
            with self.subTest(change=change):
                def changed(claim, source, change=change):
                    return {**self.policy_context(claim, source), **change}
                with self.assertRaisesRegex(ProviderDenied, 'busy'):
                    self.dispatcher(
                        policy_context=changed,
                        desktop_coexistence=lambda candidate: True,
                    ).dispatch(self.owner, self.cookie_digest)
        queue = self.queue()
        try:
            self.assertEqual(queue.channel(self.owner, 'desktop')['slot'], desktop['slot'])
            self.assertIsNone(queue.channel(self.owner, 'bot'))
        finally:
            queue.close()
        self.assertEqual(self.launches, [])

    def test_preparation_generation_cannot_authorize_final_dispatch(self):
        def current_policy(claim, source):
            policy = self.policy_context(claim, source)
            if claim['generation'] == 3:
                policy['policy_effect'] = 'deny'
            return policy
        dispatcher = self.dispatcher(policy_context=current_policy)
        def prepare(claim):
            self.generation = 3
            self.retired.add(claim['slot'])
            return self.generation
        dispatcher.prepare = prepare
        with self.assertRaisesRegex(ProviderDenied, 'policy denied'):
            dispatcher.dispatch(self.owner, self.cookie_digest)
        claim = {**self.claim, 'generation': 3}
        preparation = self.policy.policy_input(
            dispatcher._policy_request(claim, 'bot.prepare'))
        dispatch = self.policy.policy_input(claim['slot'])
        self.assertEqual(preparation['generation'], 1)
        self.assertEqual(preparation['operation'], 'bot.prepare')
        self.assertEqual(dispatch['generation'], 3)
        self.assertEqual(dispatch['operation'], 'bot.dispatch')
        self.assertEqual(self.policy.inspect(
            preparation['request'])['outcome']['state'], 'confirmed')
        self.assertEqual(self.policy.inspect(
            dispatch['request'])['outcome']['state'], 'denied')
        self.assertNotEqual(
            self.policy.inspect(preparation['request'])['policy_input_digest'],
            self.policy.inspect(dispatch['request'])['policy_input_digest'])
        self.assertEqual(self.launches, [])

    def test_missing_denied_stale_and_expired_policy_never_prepare_or_launch(self):
        with self.assertRaisesRegex(ProviderDenied, 'policy is unavailable'):
            BotDispatcher(self.path, self.source,
                generation=lambda owner: self.generation,
                fenced=lambda proof: proof['slot'] in self.retired,
                launch=self.launch, stop=lambda claim: None, audit=self.audit,
                policy_store=None, policy_context=None, wall=lambda: self.now)
        cases = (
            {'policy_effect': 'deny'},
            {'required_capability': 'bot:admin'},
            {'current_restriction_revision': 2},
            {'current_policy_revisions': {'eligibility': 2, 'permission': 1}},
            {'reevaluate_at': self.now},
        )
        for number, change in enumerate(cases):
            with self.subTest(change=change):
                if number:
                    context = {**self.context, 'message': str(uuid4())}
                    turn = str(uuid4())
                    queue = self.queue()
                    queue.enqueue(self.owner, turn, context)
                    queue.close()
                def denied(claim, source, change=change):
                    return {**self.policy_context(claim, source), **change}
                prepared = []
                with self.assertRaises(ProviderDenied):
                    self.dispatcher(policy_context=denied,
                        prepare=lambda claim, *, _prepared=prepared: _prepared.append(claim)).dispatch(
                            self.owner, self.cookie_digest)
                self.assertEqual(prepared, [])
        self.assertEqual(self.launches, [])

    def test_policy_binding_rejects_changed_owner_generation_and_context_replay(self):
        claim = self.dispatcher().dispatch(self.owner, self.cookie_digest)
        value = self.policy.policy_input(claim['slot'])
        for name, changed in (
                ('owner', {**self.owner, 'subject': str(uuid4())}),
                ('generation', claim['generation'] + 1),
                ('arguments_digest', '0' * 64),
                ('policy_revisions', {'eligibility': 2, 'permission': 1})):
            with self.subTest(name=name):
                with self.assertRaises(ProviderDenied):
                    self.policy.reserve(claim['slot'], {**value, name: changed})

    def test_preparation_reserves_audit_before_boot_and_dispatch_records_final_generation(self):
        def prepare(claim):
            self.assertEqual((self.events[-1]['action'], self.events[-1]['metadata']['generation']), ('reserve', 1))
            self.generation = 3
            self.retired.add(claim['slot'])
            return self.generation
        claim = self.dispatcher(prepare=prepare).dispatch(self.owner, self.cookie_digest)
        self.assertEqual(claim['generation'], 3)
        self.assertEqual(self.launches[0]['generation'], 3)
        reservations = [event['metadata'] for event in self.events if event['action'] == 'reserve']
        self.assertEqual([(row['run'], row['generation']) for row in reservations],
                         [(claim['slot'], 1), (claim['slot'], 3)])
        # ADR 0243: a deferred turn dispatches at the generation it would boot,
        # reserves no preparation, and admits the boot only at attach.
        self.events.clear()
        booted, connected = [], []
        def defer(claim):
            self.generation = 5
            return 5
        dispatcher = self.dispatcher(
            prepare=lambda claim: booted.append(claim) or 5, defer=defer, connect=connected.append,
            previous_fenced=lambda proof: True)
        queue = dispatcher.queue(self.owner, self.cookie_digest)
        self.addCleanup(queue.close)
        queue.retire(self.owner, claim['slot'])
        queue.enqueue(self.owner, str(uuid4()), self.context)
        deferred = dispatcher.dispatch(self.owner, self.cookie_digest)
        self.assertEqual((deferred['generation'], booted), (5, []))
        self.assertEqual([event.get('outcome') or event['action'] for event in self.events], ['reserve', 'deferred'])
        self.events.clear()
        dispatcher.attach(deferred)
        self.assertEqual([claim['generation'] for claim in booted + connected], [5, 5])
        self.assertEqual([event.get('outcome') or event['action'] for event in self.events], ['reserve', 'prepared'])
        # The boot policy is single-use, so a second attach never boots again.
        with self.assertRaises(ProviderDenied):
            dispatcher.attach(deferred)
        self.assertEqual(len(booted), 1)

    def test_unavailable_preparation_audit_never_boots_guest(self):
        def denied(request):
            raise ProviderDenied('Audit unavailable.')
        with self.assertRaises(ProviderDenied):
            self.dispatcher(audit=denied, prepare=lambda claim: self.fail('Boot without reserved audit.')).dispatch(self.owner, self.cookie_digest)
        self.assertEqual(self.launches, [])

    def test_desktop_blocks_dispatch_until_host_fenced(self):
        queue = self.queue()
        desktop = queue.acquire(self.owner, 'desktop')
        dispatcher = self.dispatcher()
        with self.assertRaises(ProviderDenied):
            dispatcher.dispatch(self.owner, self.cookie_digest)
        self.assertEqual(self.launches, [])
        with self.assertRaises(ProviderDenied):
            dispatcher.reconcile(self.owner)
        self.retired.add(desktop['slot'])
        queue.retire(self.owner, desktop['slot'])
        queue.close()
        self.assertEqual(dispatcher.dispatch(self.owner, self.cookie_digest)['slot'], self.claim['slot'])
        self.assertEqual(len(self.launches), 1)
        self.assertEqual([event['action'] for event in self.events], ['reserve', 'finish'])
        with self.assertRaises(ProviderDenied):
            dispatcher.dispatch(self.owner, self.cookie_digest)
        self.assertEqual(len(self.launches), 1)

    def test_reconcile_after_a_finished_turn_records_no_diagnostic(self):
        dispatcher = self.dispatcher()
        claim = dispatcher.dispatch(self.owner, self.cookie_digest)
        self.assertEqual(claim['slot'], self.claim['slot'])
        self.retired.add(claim['slot'])
        self.assertTrue(self.dispatcher().reconcile(self.owner))
        queue = self.queue()
        self.assertIsNone(queue.failure(self.owner, self.claim['slot']))
        self.assertEqual(self.turn_state(claim['slot']), 'retired')
        queue.close()

    def test_reconcile_requeues_an_admitted_turn_whose_dispatch_never_began(self):
        """A turn the old world admitted but never dispatched runs in the
        successor instead of being retired without a trace."""
        queue = self.queue()
        claim = queue.acquire(self.owner, 'bot')
        self.assertEqual(claim['slot'], self.claim['slot'])
        self.retired.add(claim['slot'])  # the successor's start fenced the old generation
        queue.close()
        self.assertTrue(self.dispatcher().reconcile(self.owner))
        queue = self.queue()
        state = self.turn_state(claim['slot'])
        self.assertEqual(state, 'queued')
        queue.close()
        self.retired.clear()
        self.assertEqual(self.dispatcher().dispatch(self.owner, self.cookie_digest)['slot'], self.claim['slot'])
        self.assertEqual(len(self.launches), 1)
        # ADR 0316: a turn that a restart interrupted resumes only while its first interruption is less than an
        # hour old; past that it retires as before.
        later = str(uuid4())
        queue = self.queue()
        self.addCleanup(queue.close)
        queue.enqueue(self.owner, later, {**self.context, 'message': later})
        self.retired.add(self.claim['slot'])
        queue.retire(self.owner, self.claim['slot'])
        claim = queue.acquire(self.owner, 'bot')
        self.retired.add(claim['slot'])
        self.assertTrue(queue.retire(self.owner, claim['slot'], resume=('host-restart', self.now)))
        claim = queue.acquire(self.owner, 'bot')
        self.assertEqual(claim['slot'], attempt_run(later, 2))
        self.retired.add(claim['slot'])
        self.assertFalse(queue.retire(self.owner, claim['slot'], resume=('host-restart', self.now + 3600)))
        self.assertEqual(self.turn_state(later), 'retired')

    def test_lost_launch_reply_quarantines_across_dispatcher_restart(self):
        def lost(claim):
            self.launches.append(claim)
            raise ProviderDenied('Lost launch reply.')
        dispatcher = self.dispatcher(launch=lost, stop=lambda claim: None)
        with self.assertRaises(ProviderDenied):
            dispatcher.dispatch(self.owner, self.cookie_digest)
        with self.assertRaises(ProviderDenied):
            self.dispatcher().dispatch(self.owner, self.cookie_digest)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.events[-1]['outcome'], 'unknown')
        self.assertTrue(self.dispatcher().reconcile(self.owner))
        self.assertIsNone(self.dispatcher().dispatch(self.owner, self.cookie_digest))
        # The turn is never replayed; the dispatcher already finished its policy
        # as unknown, so reconcile adds no diagnostic of its own (the host's
        # failure path records the launch denial).
        queue = self.queue()
        self.assertIsNone(queue.failure(self.owner, self.claim['slot']))
        queue.close()

    def test_reconcile_retires_or_resumes_a_dispatch_that_a_restart_ended(self):
        """The successor's start finds a slot whose dispatch policy was never
        finished (the old host died mid-turn): with no restart reason it is retired,
        never replayed, and the page learns why. ADR 0316: with the restart reason a
        turn goes back to the queue, and each later attempt runs under its own run
        until the attempt limit retires it as before."""
        queue, dispatcher = self.queue(), self.dispatcher()
        self.addCleanup(queue.close)
        claim = queue.acquire(self.owner, 'bot')
        request = dispatcher._policy_request({'owner': self.owner, 'generation': 1, 'slot': claim['slot'], 'kind': 'bot'}, 'bot.dispatch')
        dispatcher._admit_policy({'owner': self.owner, 'generation': 1, 'slot': claim['slot'], 'kind': 'bot',
                                  'context': self.context}, 'bot.dispatch')
        self.assertIsNotNone(self.policy.find_policy_input(request))
        self.retired.add(claim['slot'])
        self.assertTrue(dispatcher.reconcile(self.owner))
        self.assertEqual(queue.failure(self.owner, self.claim['slot']), {'code': 'turn-interrupted', 'stage': 'admission'})
        self.assertEqual(self.turn_state(claim['slot']), 'retired')
        message = str(uuid4())
        queue.enqueue(self.owner, message, {**self.context, 'message': message})
        # The first attempt began its dispatch; the restart's reconcile queues the second.
        runs = []
        for attempt in (1, 2, 3):
            claim = (dispatcher.dispatch(self.owner, self.cookie_digest) if attempt == 1
                     else queue.acquire(self.owner, 'bot'))
            runs.append(claim['slot'])
            self.assertEqual((claim['slot'], claim['context']['message']), (attempt_run(message, attempt), message))
            self.assertEqual((queue.slot_turn(self.owner, claim['slot']), queue.turn_slot(self.owner, message),
                              queue.run_turn(claim['slot'])), (message, claim['slot'], message))
            self.now += 10
            if attempt == 1:
                self.assertTrue(dispatcher.reconcile(self.owner, resume='host-restart'))
            else:
                self.retired.add(claim['slot'])
                self.assertEqual(queue.retire(self.owner, claim['slot'], resume=('host-restart', self.now)), attempt < 3)
            self.assertEqual(self.turn_state(message), 'queued' if attempt < 3 else 'retired')
        self.assertEqual(len(set(runs)), 3)
        self.assertEqual(self.controller_execute(
            'SELECT resume FROM controller_execution.turns WHERE store=%s AND id=%s',
            (self.controller_store, message)).fetchone()[0], '{"attempt":3,"reason":"host-restart","since":1010.0}')
        self.assertIsNone(queue.failure(self.owner, message))
        # Amendment of 2026-12-28: a routine's turn whose model provider refused for a time waits in the queue. When it
        # cannot wait, it ends with the provider's code, not as interrupted.
        self.now -= 30  # The login is current again.
        for later, end in ((1200, None), (1500, {'code': 'provider-rate-limit', 'stage': 'provider-response'})):
            message = str(uuid4())
            queue.enqueue(self.owner, message, {**self.context, 'message': message}, background=True)
            claim = dispatcher.dispatch(self.owner, self.cookie_digest)
            for resume, until in (('provider-rate-limit', None), ('host-restart', self.now), ('provider-billing', self.now)):
                with self.assertRaises(ProviderDenied):
                    dispatcher.reconcile(self.owner, resume=resume, until=until)
            self.assertTrue(dispatcher.reconcile(self.owner, resume='provider-rate-limit', until=self.now + later))
            self.assertEqual((self.turn_state(message), queue.failure(self.owner, message)),
                             ('queued' if end is None else 'retired', end))
            queue.cancel(self.owner, message)
        # A computer that found no capacity had no guest: the turn waits in the queue again and its next attempt runs.
        # The host does not name the slot of a turn that cannot wait; that turn is retired. The attempts have a limit.
        def full(claim):
            error = StartupCapacityUnavailable('busy')
            error.waiting_slot = claim['slot'] if waits else None
            raise error
        for waits in (True, False):
            message = str(uuid4())
            queue.enqueue(self.owner, message, {**self.context, 'message': message})
            with self.assertRaises(StartupCapacityUnavailable):
                self.dispatcher(prepare=full).dispatch(self.owner, self.cookie_digest)
            self.assertEqual((self.turn_state(message), queue.failure(self.owner, message)),
                             ('queued' if waits else 'retired', None))
            if waits:
                self.assertEqual(self.controller_execute(
                    'SELECT resume FROM controller_execution.turns WHERE store=%s AND id=%s', (self.controller_store, message)
                    ).fetchone()[0], '{"attempt":2,"crashes":0,"reason":"startup-capacity","since":1000.0}')
                resumed = set()
                queue.states(self.owner, [message], resumed=resumed)
                self.assertEqual(resumed, set())  # The member sees a queued turn, not an interrupted one.
                # The wait before the first run does not count in the hour of a later crash.
                with queue.records.transaction(readonly=True):
                    row = queue._execute(AdmissionOperation.TURN_RESUME_SELECT, (message,)).fetchone()
                    crashed = queue._next_attempt({**row, 'state': 'admitted'}, 'host-restart', self.now + 4000)
                self.assertEqual((crashed['since'], crashed['crashes']), (self.now + 4000, 1))
                for attempt in range(2, JOB_ATTEMPTS + 1):
                    claim = queue.acquire(self.owner, 'bot')
                    self.assertEqual(claim['slot'], attempt_run(message, attempt))
                    self.retired.add(claim['slot'])
                    self.assertEqual(queue.retire(self.owner, claim['slot'], resume=('startup-capacity', self.now)),
                                     attempt < JOB_ATTEMPTS)
                self.assertEqual((self.turn_state(message), queue.failure(self.owner, message)),
                                 ('retired', {'code': 'computer-not-started', 'stage': 'host'}))

    def test_audit_outage_and_expired_source_prevent_launch(self):
        def unavailable(request):
            raise ProviderDenied('Audit unavailable.')
        with self.assertRaises(ProviderDenied):
            self.dispatcher(audit=unavailable).dispatch(self.owner, self.cookie_digest)
        self.assertEqual(self.launches, [])

        self.now += 31
        with self.assertRaises(ProviderDenied):
            self.dispatcher().dispatch(self.owner, self.cookie_digest)
        self.assertEqual(self.launches, [])

    def test_missing_audit_reservation_prevents_launch(self):
        with self.assertRaises((ProviderDenied, ValueError, TypeError)):
            self.dispatcher(audit=lambda request: None).dispatch(self.owner, self.cookie_digest)
        self.assertEqual(self.launches, [])

    def test_source_revocation_during_launch_requires_fencing(self):
        def launch(claim):
            result = self.launch(claim)
            self.now += 31
            return result
        with self.assertRaises(ProviderDenied):
            self.dispatcher(launch=launch).dispatch(self.owner, self.cookie_digest)
        self.assertIn(self.claim['slot'], self.retired)
        self.assertEqual(self.events[-1]['outcome'], 'unknown')
