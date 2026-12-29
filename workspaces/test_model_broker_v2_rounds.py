"""Round, transcript, replay, reconnect, and uncertainty tests for the model.respond v2 broker path."""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
import aiohttp
from .anthropic_model import AnthropicStreamSelectionDenied
from .denials import DiagnosticDenied
from .firecracker import ProviderDenied
from .model_broker import job_final_notice, ROUND_STAGE_KEYS, ROUND_TIMING_KEYS, ModelNotAttempted
from .model_prices import MICRO, RATE_FIELDS

from testing.model_broker_v2_fixture import (ModelBrokerV2Fixture, BatchTransport, ToolProfile,
                                      completed, text_event, tool_event)
from testing.provider_stream_fixture import PRIVATE, provider_session, provider_streams
from .conversations import ANSWER_LIMIT
from .model_reply_observation import reply_observation
from .model_broker import MESSAGE_WINDOW, dropped_turn_steps, window_messages
from .anthropic_model import AnthropicProfileV2
from .denials import diagnostic, from_exception, provider_refusal, public, relabeled
from .test_profiles import TextProfileV1, ollama_profile
from .remote_llama import RemoteLlamaProfileV2
import threading
from types import SimpleNamespace
from unittest import mock
from scripts.published_model_worker import broker_diagnostics, delegated_diagnostics, measured_host_call


class ModelBrokerV2RoundsTests(ModelBrokerV2Fixture):
    async def test_reply_observation_preserves_fragmented_text_and_replay(self):
        transport = BatchTransport([completed(text_event('WARMUP'), text_event('-OK', 1))])
        transport.last_stream = {'text_bytes': 9, 'finish_reason': 'stop', 'payload': 'PRIVATE'}
        broker = self.broker(transport)
        broker.turn('trusted')
        request = self.request()
        first = await broker.respond_v2('trusted', request, deliver=self.deliver)
        self.assertEqual(first['outcome'], 'completed')
        self.assertEqual(''.join(text for _, text in self.chunks), 'WARMUP-OK')
        self.assertEqual(broker.reply_observations, [{'round': 1, 'provider_text_bytes': 9,
            'decoded_text_bytes': 9, 'broker_text_bytes': 9, 'finish_reason': 'stop'}])
        before = list(broker.reply_observations)
        # Replaying the round after closing & reopening the PostgreSQL ledger and advancing wall time
        # reads the durable round time_sample so payload_digest still matches.
        self.ledger.close()
        self.ledger = self.reopen_ledger()
        fresh_broker = self.broker(BatchTransport([]), wall=lambda: 1025)
        fresh_broker.turn('trusted')
        replayed = await fresh_broker.respond_v2('trusted', request, deliver=self.deliver)
        self.assertEqual(replayed['outcome'], 'completed')
        self.assertEqual(broker.reply_observations, before)
        # Binding an unavailable time sample (None -> 'none') also survives reopening the ledger
        # and replays cleanly once the clock recovers.
        self.grant.update({name: str(uuid4()) for name in ('run', 'message')})
        self.records = []
        self.ledger.close()
        self.ledger = self.model_ledger()
        unavail_transport = BatchTransport([completed(text_event('RECOVERED'))])
        unavail_broker = self.broker(unavail_transport)
        # Make only the timing sample read fail (simulating an unavailable clock/timing read) while
        # grant validity checks still see wall=1000.
        orig_wall = unavail_broker.wall
        def fail_once_in_sample():
            import traceback
            if any(frame.name == 'sample' for frame in traceback.extract_stack(limit=6)):
                raise RuntimeError('clock unavailable')
            return orig_wall()
        unavail_broker.wall = fail_once_in_sample
        unavail_request = self.request()
        first_unavail = await unavail_broker.respond_v2('trusted', unavail_request, deliver=self.deliver)
        self.assertEqual(first_unavail['outcome'], 'completed')
        self.assertNotIn('Turn time:', unavail_transport.calls[0][0]['context']['messages'][-1]['content'])
        self.ledger.close()
        self.ledger = self.reopen_ledger()
        recovered_broker = self.broker(BatchTransport([]), wall=lambda: 1020)
        second_unavail = await recovered_broker.respond_v2('trusted', unavail_request, deliver=self.deliver)
        self.assertEqual(second_unavail['outcome'], 'completed')
        # A pre-migration round row (time_sample IS NULL, built with legacy runtime instructions and no
        # Turn time line) also replays cleanly after reopening the ledger under the new code.
        from .model_broker import _TIME_SAMPLE_UNSET
        self.grant.update({name: str(uuid4()) for name in ('run', 'message')})
        self.records = []
        self.ledger.close()
        self.ledger = self.model_ledger()
        legacy_transport = BatchTransport([completed(text_event('PRE-MIGRATION'))])
        legacy_broker = self.broker(legacy_transport)
        legacy_broker._turn_time_line = lambda *_args: ('', _TIME_SAMPLE_UNSET, True)
        legacy_request = self.request()
        first_legacy = await legacy_broker.respond_v2('trusted', legacy_request, deliver=self.deliver)
        self.assertEqual(first_legacy['outcome'], 'completed')
        self.assertNotIn('Turn time:', legacy_transport.calls[0][0]['context']['messages'][-1]['content'])
        self.assertNotIn('the turn time', legacy_transport.calls[0][0]['context']['instructions'])
        stored_legacy = self.ledger_db.execute(
            'SELECT time_sample FROM rounds WHERE subject=? AND message=? AND round_number=1',
            (self.owner['subject'], self.grant['message'])).fetchone()[0]
        self.assertIsNone(stored_legacy)
        self.ledger.close()
        self.ledger = self.reopen_ledger()
        upgraded_broker = self.broker(BatchTransport([]), wall=lambda: 1025)
        second_legacy = await upgraded_broker.respond_v2('trusted', legacy_request, deliver=self.deliver)
        self.assertEqual(second_legacy['outcome'], 'completed')

    async def test_unavailable_reply_diagnostic_does_not_fail_completed_round(self):
        class BrokenShape(BatchTransport):
            @property
            def last_stream(self):
                raise RuntimeError('PRIVATE')
        broker = self.broker(BrokenShape([completed(text_event('WARMUP-OK'))]))
        broker.turn('trusted')
        result = await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
        self.assertEqual(result['outcome'], 'completed')
        self.assertEqual(''.join(text for _, text in self.chunks), 'WARMUP-OK')
        self.assertEqual(broker.reply_observations, [{'round': 1, 'provider_text_bytes': None,
            'decoded_text_bytes': 9, 'broker_text_bytes': 9, 'finish_reason': None}])

    async def test_new_turn_clocks_leave_cached_system_bytes_fixed_and_reach_review(self):
        from .anthropic_model import AnthropicProfileV2
        from .bot_effects import BotEffectsService
        from .model_protocol import MAX_ROUNDS
        fixtures = [self, self.subject_fixture(tenant=self.owner['tenant'])]
        payloads = []
        for fixture, now in zip(fixtures, (1_800_000_000, 1_800_000_060), strict=True):
            # Clock-looking instruction text is preserved; the broker does not parse it.
            fixture.prefix['instructions'] += ' Current date and time: instruction text.'
            fixture.host_clock = BotEffectsService.clock_text(now, 'America/Chicago')
            profile = AnthropicProfileV2()
            self.assertTrue(profile.enable_prompt_cache())
            transport = BatchTransport([completed(text_event('done'))])
            reviewed = []
            def review(grant, context, *, _reviewed=reviewed, _fixture=fixture):
                _reviewed.append(deepcopy(context))
                return _fixture.review(grant, context)
            ledger = fixture.model_ledger(budget=1_000_000, attempts=MAX_ROUNDS + 2)
            self.addCleanup(ledger.close)
            broker = fixture.broker(transport, profile=profile, agent_review=review, ledger=ledger)
            broker.turn('trusted')
            result = await broker.respond_v2('trusted', fixture.request(), deliver=fixture.deliver)
            self.assertEqual(result['outcome'], 'completed')
            payload = transport.calls[0][0]
            payloads.append(payload)
            self.assertIn('instruction text.', payload['system'][0]['text'])
            self.assertNotIn(fixture.host_clock, payload['system'][0]['text'])
            self.assertIn(fixture.host_clock, reviewed[0]['messages'][-1]['content'])
            self.assertIn('America/Chicago', reviewed[0]['messages'][-1]['content'])
            self.assertEqual(reviewed[0]['messages'][0], {'role': 'user', 'content': 'hello'})
        self.assertEqual(payloads[0]['system'], payloads[1]['system'])
        self.assertNotEqual(payloads[0]['messages'], payloads[1]['messages'])


    async def test_the_system_text_stays_the_same_in_each_round_of_a_turn(self):
        # A change at the start of a request makes the provider read the full prompt again. A correction and what the
        # message window does not show go at the end of the request, for a profile that keeps its thinking and for
        # a prompt-cached one that does not.
        from .model_broker import MESSAGE_WINDOW
        from .test_model_follow_through import TOOL_TEXT
        for fixture, preserves_thinking in ((self, True), (self.subject_fixture(tenant=self.owner['tenant']), False)):
            profile = ToolProfile()
            profile.preserves_thinking, profile.stable_prefix = preserves_thinking, True
            fixture.prefix['messages'] = [{'role': ('user', 'assistant')[number % 2], 'content': f'earlier {number}'}
                                          for number in range(MESSAGE_WINDOW + 3)] + [
                {'role': 'user', 'content': 'Create a file on disk.'}]
            call_id = str(uuid4())
            transport = BatchTransport([completed(text_event(TOOL_TEXT)), completed(tool_event(call_id)),
                                        completed(text_event('done'))])
            transport.cache_scope = None
            ledger = fixture.model_ledger()
            self.addCleanup(ledger.close)
            broker = fixture.broker(transport, profile=profile, ledger=ledger)
            broker.turn('trusted')
            tools = [fixture.declaration()]
            first = await broker.respond_v2('trusted', fixture.request(tools=tools), deliver=fixture.deliver)
            self.assertEqual(first['outcome'], 'continuation_required')
            second = await broker.respond_v2('trusted', fixture.request(2, tools=tools), deliver=fixture.deliver)
            self.assertEqual(second['outcome'], 'tool_results_required')
            third = await broker.respond_v2('trusted', fixture.request(3, segment=[{
                'role': 'tool', 'tool_call_id': call_id, 'name': 'terminal', 'content': '/workspace',
            }], tools=tools), deliver=fixture.deliver)
            self.assertEqual(third['outcome'], 'completed')
            # A transport with a provider cache key gets the turn's member from its grant.
            self.assertEqual(transport.cache_scope, (fixture.owner['tenant'], fixture.owner['subject']))
            contexts = [call[0]['context'] for call in transport.calls]
            self.assertEqual(len({context['instructions'] for context in contexts}), 1)
            self.assertIn('# Finish the requested action', json.dumps(contexts[1]['messages'][-2]))
            for number, context in enumerate(contexts):
                self.assertNotIn('earlier messages of this conversation are not shown', context['instructions'])
                # The third round has nothing new to say, so a profile that keeps the earlier blocks sends no new one.
                self.assertIn('earlier messages of this conversation are not shown', '\n'.join(
                    message['content'] for message in context['messages']
                    if message.get('content', '').startswith('<platform_runtime>')))
                self.assertEqual(context['messages'][-1]['role'], 'tool' if number == 2 and not preserves_thinking else 'user')

    async def test_anthropic_non_stream_status_is_retained_without_provider_content(self):
        class RefusedTransport(BatchTransport):
            async def events(self, payload, credential):
                raise AnthropicStreamSelectionDenied(429, "http-status", "rate-limit")
                yield  # Keep the transport shape as an async iterator.

        broker = self.broker(RefusedTransport([]))
        terminal = await broker.respond_v2('trusted', self.request())
        self.assertEqual(terminal['outcome'], 'failed')
        self.assertEqual(broker.last_diagnostic['code'], 'provider-rate-limit')
        self.assertEqual(broker.last_failure['provider_http_status'], 429)
        self.assertEqual(broker.last_failure['provider_stream_reason'], 'http-status')
        self.assertEqual(broker.last_failure['provider_error_category'], 'rate-limit')
        self.assertEqual(set(broker.last_failure),
                         {'type', 'frames', 'provider_http_status', 'provider_stream_reason',
                          'provider_error_category'})


    async def test_read_timeout_and_output_before_connect_timeout_are_not_retried(self):
        class TimedStream:
            retry_pre_send_connect_timeout = True

            def __init__(self, error):
                self.calls = 0
                self.error = error

            async def events(self, payload, credential):
                self.calls += 1
                yield text_event('partial')
                raise self.error

        for error in (aiohttp.SocketTimeoutError(), aiohttp.ConnectionTimeoutError()):
            with self.subTest(error=type(error).__name__):
                fixture = self if isinstance(error, aiohttp.SocketTimeoutError) else self.subject_fixture()
                transport = TimedStream(error)
                broker = fixture.broker(transport)
                terminal = await broker.respond_v2('trusted', fixture.request())
                self.assertEqual(terminal['outcome'], 'unknown')
                self.assertEqual(broker.last_diagnostic['code'], 'provider-unreachable')
                self.assertEqual(transport.calls, 1)
        # A body that broke mid-stream keeps the transport's closed facts, with the round.
        error = aiohttp.ClientPayloadError()
        error.stream_break = {'error': 'ClientPayloadError<TransferEncodingError', 'reused': True}
        fixture = self.subject_fixture()
        broker = fixture.broker(TimedStream(error))
        self.assertEqual((await broker.respond_v2('trusted', fixture.request()))['outcome'], 'unknown')
        self.assertEqual((broker.last_failure['type'], broker.last_failure['stream_break']),
                         ('ClientPayloadError', {'error': 'ClientPayloadError<TransferEncodingError',
                                                 'reused': True, 'round': 1}))
        # A pre-output TimeoutError on a remote transport retries once and recovers; a second timeout or
        # a transport without pre-send retry support keeps outcome unknown.
        class PreOutputTimeoutTransport:
            def __init__(self, steps, *, remote=True):
                self.steps = list(steps)
                self.calls = 0
                if remote:
                    self.retry_pre_send_connect_timeout = True

            async def events(self, payload, credential):
                self.calls += 1
                step = self.steps[self.calls - 1]
                if isinstance(step, Exception):
                    raise step
                for event in step:
                    yield event

        fixture = self.subject_fixture()
        recovered = PreOutputTimeoutTransport([aiohttp.SocketTimeoutError(), completed(text_event('answer'))])
        broker = fixture.broker(recovered)
        self.assertEqual((await broker.respond_v2('trusted', fixture.request()))['outcome'], 'completed')
        self.assertEqual(recovered.calls, 2)
        self.assertEqual(broker.provider_retries, [{'round': 1, 'provider_timeout': 'pre-output'}])
        fixture = self.subject_fixture()
        repeated = PreOutputTimeoutTransport([aiohttp.SocketTimeoutError(), aiohttp.SocketTimeoutError()])
        broker = fixture.broker(repeated)
        self.assertEqual((await broker.respond_v2('trusted', fixture.request()))['outcome'], 'unknown')
        self.assertEqual(broker.last_diagnostic['code'], 'provider-unreachable')
        self.assertEqual(repeated.calls, 2)
        fixture = self.subject_fixture()
        local_only = PreOutputTimeoutTransport([aiohttp.SocketTimeoutError(), completed(text_event('answer'))],
                                               remote=False)
        broker = fixture.broker(local_only)
        self.assertEqual((await broker.respond_v2('trusted', fixture.request()))['outcome'], 'unknown')
        self.assertEqual(local_only.calls, 1)

    async def test_provider_preflight_timeout_is_denied_without_a_post(self):
        class PreflightTimeout:
            def __init__(self):
                self.calls = 0

            async def events(self, payload, credential):
                self.calls += 1
                try:
                    raise aiohttp.ConnectionTimeoutError()
                except aiohttp.ConnectionTimeoutError as exc:
                    raise ModelNotAttempted('preflight timed out') from exc
                yield

        transport = PreflightTimeout()
        broker = self.broker(transport)
        terminal = await broker.respond_v2('trusted', self.request())
        self.assertEqual(terminal['outcome'], 'denied')
        self.assertEqual(broker.last_diagnostic['code'], 'provider-unreachable')
        self.assertEqual(broker.last_failure['type'], 'ModelNotAttempted')
        self.assertEqual(transport.calls, 1)


    async def test_first_round_consumes_the_turn_context_once_and_a_restarted_turn_continues(self):
        calls = []
        timings = []

        def context(grant):
            calls.append(grant['run'])
            return self.agent_context(grant)

        broker = self.broker(
            BatchTransport([completed(text_event('answer'))]),
            agent_context=context, timing=timings.append)
        self.assertEqual(broker.turn('trusted')['text'], 'hello')
        terminal = await broker.respond_v2(
            'trusted', self.request(), deliver=self.deliver)
        self.assertEqual(terminal['outcome'], 'completed')
        self.assertEqual(calls, [self.grant['run']])
        self.assertEqual(timings[:4], [
            'turn_started', 'turn_ready', 'round_received', 'round_context_ready'])
        self.assertEqual(timings[-2:], ['round_provider_starting', 'round_stream_ended'])
        # The stored round timing splits the round into stages that add up to it.
        stored = json.loads(self.ledger_db.execute(
            'SELECT timings FROM rounds WHERE round_number=1').fetchone()[0])
        self.assertEqual(set(stored), set(ROUND_TIMING_KEYS) | set(ROUND_STAGE_KEYS) | {'tools_before_seconds'})
        self.assertAlmostEqual(sum(stored[key] for key in ROUND_STAGE_KEYS),
                               sum(stored[key] for key in ROUND_TIMING_KEYS), delta=.01)
        # ADR 0316: a restart after round 1 loses the guest's result. The turn's next attempt continues at round 2
        # under its own run, with a closed note for that call: no round or tool call runs again, and round 1 costs
        # nothing more. A first attempt runs under its message.
        from .dispatch_queue import attempt_run
        from .model_ledger import RESUME_UNKNOWN_NOTE
        message, call_id = str(uuid4()), str(uuid4())
        self.grant.update(message=message, run=message)
        self.records = []
        transport = BatchTransport([completed(tool_event(call_id)), completed(text_event('done'))])
        broker = self.broker(transport)
        broker.turn('trusted')
        self.assertIsNone(broker.resume_plan)
        first = await broker.respond_v2('trusted', self.request(tools=[self.declaration()]), deliver=self.deliver)
        self.assertEqual(first['outcome'], 'tool_results_required')
        rounds = 'SELECT round_number,state,charged,binding FROM rounds WHERE message=? ORDER BY round_number'
        before, available = [tuple(row) for row in self.ledger_db.execute(rounds, (message,))], self.ledger.records.budget()[0]
        self.grant.update(run=attempt_run(message, 2), generation=2, session_epoch=2)
        resumed = self.broker(transport)
        # The later attempt replays the plan of the earlier rounds (the kept-plan test covers the replay).
        with patch.object(resumed, '_replay_plan', wraps=resumed._replay_plan) as replay:
            resumed.turn('trusted')
        self.assertEqual([len(call.args[0]) for call in replay.call_args_list], [len(self.records)])
        plan = resumed.resume_plan
        self.assertEqual(plan, {'round': 2, 'segment': [{'role': 'tool', 'tool_call_id': call_id, 'name': 'terminal',
                                                          'content': RESUME_UNKNOWN_NOTE}],
                                'corrections': 0, 'final_taken': 0, 'progress_since_correction': False,
                                'seen_calls': [call_id]})
        second = await resumed.respond_v2('trusted', self.request(2, tools=[self.declaration()], segment=plan['segment']),
                                          deliver=self.deliver)
        self.assertEqual(second['outcome'], 'completed')
        self.assertEqual(len(transport.calls), 2)
        after = [tuple(row) for row in self.ledger_db.execute(rounds, (message,))]
        self.assertEqual(after[0], before[0])
        self.assertEqual((after[1][:2], available - self.ledger.records.budget()[0]), ((2, 'completed'), after[1][2]))
        self.assertEqual([item['record'].get('content') for item in self.records
                          if item['record'].get('tool_call_id') == call_id and item['record']['type'] == 'tool_result'],
                         [RESUME_UNKNOWN_NOTE])
        # ADR 0316 amendment of 2026-12-20: a job attempt that a later attempt continues pauses before a round of
        # its own when its time runs short. The round's guest results stay recorded, and the next attempt sends them
        # again: no model call repeats. The next attempt has no round timing of its own at its first round, so it
        # does not pause there.
        message, call_id = str(uuid4()), str(uuid4())
        self.grant.update(message=message, run=message, generation=3, session_epoch=3, expires_at=1115)
        self.records = []

        def job_context(grant):
            return {**self.agent_context(grant), 'job_turn': True, 'job_deadline': 4600}
        transport = BatchTransport([completed(tool_event(call_id)), completed(text_event('done'))])
        paused = self.broker(transport, agent_context=job_context)
        paused.turn('trusted')
        self.assertEqual((paused.attempt_continues(), paused.attempt_deadline_passed()), (True, False))
        await paused.respond_v2('trusted', self.request(tools=[self.declaration()]), deliver=self.deliver)
        result = {'role': 'tool', 'tool_call_id': call_id, 'name': 'terminal', 'content': '/workspace'}
        # Past the attempt's run deadline (a slow tool), the next round pauses before it records anything.
        recorded, paused.wall = len(self.records), lambda: 1120
        with self.assertRaises(DiagnosticDenied):
            await paused.respond_v2('trusted', self.request(2, tools=[self.declaration()], segment=[result]),
                                    deliver=self.deliver)
        self.assertEqual((paused.last_diagnostic['code'], len(self.records)), ('run-deadline', recorded))
        paused.wall = lambda: 1110
        with self.assertRaises(DiagnosticDenied):
            await paused.respond_v2('trusted', self.request(2, tools=[self.declaration()], segment=[result]),
                                    deliver=self.deliver)
        self.assertEqual(paused.last_diagnostic['code'], 'run-deadline')
        self.grant.update(run=attempt_run(message, 2), generation=4, session_epoch=4)
        resumed = self.broker(transport, agent_context=job_context)
        resumed.turn('trusted')
        self.assertEqual(resumed.resume_plan['segment'], [result])
        self.policy_expires_at, self.policy_reevaluate_at = 1116.0, 1112.0
        resumed.wall = lambda: 1110
        done = await resumed.respond_v2('trusted', self.request(2, tools=[self.declaration()], segment=[result]),
                                        deliver=self.deliver)
        self.assertEqual((done['outcome'], len(transport.calls)), ('completed', 2))
        # The job's spend limit counts the earlier attempts and the job's other model calls. At one micro-dollar for
        # a token, and half of it for a cache read, round 1 costs 11 and the other call 5. The limit must keep room for two more rounds of 1.5 times
        # that round (33), so 49 lets round 2 use its tools and 48 makes it the final round. A model with no price has
        # no limit.
        rates = {**dict.fromkeys(RATE_FIELDS, MICRO), 'cache_read': MICRO // 2}
        # The final round's notice names the limit that chose it, as the ledger bound it.
        for number, (limit, priced, early, timed, reached) in enumerate(
                ((49, True, False, False, None), (48, True, False, False, 2), (48, True, True, False, 2),
                 (1, False, False, False, None), (49, True, False, True, 1))):
            with self.subTest(limit=limit, priced=priced, early=early, timed=timed):
                message, call_id, first_epoch = str(uuid4()), str(uuid4()), 5 + 2 * number
                self.grant.update(message=message, run=message, generation=first_epoch, session_epoch=first_epoch)
                self.records = []
                cached = completed(tool_event(call_id), input_tokens=16)
                cached[-1]['response']['cache'] = {'read': 16, 'write': 0}
                transport = BatchTransport([cached, completed(text_event('done'))])
                context = lambda grant, limit=limit: {**self.agent_context(grant), 'job_turn': True, 'job_spend': limit, 'job_deadline': 1120}
                broker = self.broker(transport, agent_context=context)
                broker.turn_rates = {broker.profile.model: rates} if priced else None
                broker.turn('trusted')
                other = {'input_tokens': 10, 'output_tokens': 0}, {'read': 10, 'write': 0}
                if early:
                    broker.job_spend.side(*other)
                await broker.respond_v2('trusted', self.request(tools=[self.declaration()]), deliver=self.deliver)
                if not early:
                    broker.job_spend.side(*other)
                later = broker
                if timed:
                    # Time paces only from the rounds of the same attempt.
                    broker.wall = lambda: 1111
                else:
                    self.grant.update(run=attempt_run(message, 2), generation=first_epoch + 1, session_epoch=first_epoch + 1)
                    later = self.broker(transport, agent_context=context)
                    later.turn_rates = broker.turn_rates
                    later.turn('trusted')
                await later.respond_v2('trusted', self.request(2, tools=[self.declaration()], segment=[
                    {**result, 'tool_call_id': call_id}]), deliver=self.deliver)
                sent = json.dumps(transport.calls[1][0], ensure_ascii=False)
                self.assertEqual([key for key in (None, 1, 2) if job_final_notice(key) in sent],
                                 [reached] if reached else [])
                self.assertEqual(later.ledger.final_limit(self.grant), reached)

    async def test_later_round_reloads_context_after_tool_results(self):
        """A later round reads the stored records again. ADR 0024 amendment of 2026-11-13 (owner):
        a turn reads its earlier turns once, so the later round asks for the narrow context and keeps
        the prefix of the turn's first context. A broker with no narrow read reads the whole context at
        each round, as the other tests of several rounds do."""
        whole, narrow = [], []

        def context(grant):
            whole.append(len(self.records))
            return self.agent_context(grant)

        def round_context(grant, start=0):
            narrow.append((len(self.records), start))
            return self.agent_round(grant, start)

        call_id, again = str(uuid4()), str(uuid4())
        transport = BatchTransport([
            completed(tool_event(call_id)),
            completed(tool_event(again, arguments={'command': 'ls'}), input_tokens=9),
            completed(text_event('done'), input_tokens=10)])
        broker = self.broker(transport, agent_context=context, agent_round=round_context)
        # A profile that takes a measured prompt size gets, from round 2 on, the provider's count of the round
        # before and the estimate of the same request.
        counts, original = [], broker.profile.request
        broker.profile.scales_bound = True

        def scaled(context, *, allow_tools=True, estimate_only=False, **options):
            if estimate_only:
                return 1024
            counts.append(options.get('measured'))
            return original(context, allow_tools=allow_tools)
        broker.profile.request = scaled
        broker.turn('trusted')
        first = await broker.respond_v2(
            'trusted', self.request(tools=[self.declaration()]), deliver=self.deliver)
        self.assertEqual(first['outcome'], 'tool_results_required')
        # A change of the earlier turns while the turn runs does not reach its later rounds.
        self.prefix = {**self.prefix, 'instructions': 'Changed while the turn runs.'}
        second = await broker.respond_v2('trusted', self.request(2, tools=[self.declaration()], segment=[{
            'role': 'tool', 'tool_call_id': call_id,
            'name': 'terminal', 'content': '/workspace',
        }]), deliver=self.deliver)
        self.assertEqual(second['outcome'], 'tool_results_required')
        # An earlier guest image gave Hermes's RPC token in the kernel's environment; history stores a mark.
        third = await broker.respond_v2('trusted', self.request(3, segment=[{
            'role': 'tool', 'tool_call_id': again,
            'name': 'terminal', 'content': "/second {'HERMES_RPC_TOKEN': 'x9_-Q'}",
        }]), deliver=self.deliver)
        self.assertEqual(third['outcome'], 'completed')
        self.assertEqual(counts, [None, (8, 1024), (9, 1024)])
        # A round that is built again in this process keeps the measurement that it first used, and a measurement
        # is of one turn and one model.
        grant = broker.check('trusted')
        self.assertEqual([broker._bound_options(grant, number) for number in (1, 2, 3, 4)],
                         [{}, {'measured': (8, 1024)}, {'measured': (9, 1024)}, {'measured': (10, 1024)}])
        self.assertEqual(broker._bound_options({**grant, 'message': str(uuid4())}, 4), {})
        # Clearing keeps the monotonic max ratio so cleared outputs stay cleared, while planning uses the latest ratio.
        raw = {'instructions': 'x' * 2000, 'messages': [{'role': 'user', 'content': 'hi'}], 'tools': []}
        broker._observe_bound_scale(grant, 700, raw, raw, {})
        high_plan = broker._plan_scale(grant)
        # Round 5 freezes the plan ratio it first reads so a replay in this process builds the same decision.
        frozen_plan = broker._plan_scale(grant, 5)
        broker._observe_bound_scale(grant, 10, raw, raw, {})
        self.assertTrue(broker._clear_scale(grant, 2) < broker._clear_scale(grant, 5) < 1)
        self.assertEqual(broker._plan_scale(grant, 5), frozen_plan)
        self.assertEqual(frozen_plan, high_plan)
        self.assertLess(broker._plan_scale(grant), high_plan)
        self.assertEqual(broker._bound_options(grant, 5), {'measured': (700, 1024)})
        self.assertEqual(broker._bound_options(grant, 6), {'measured': (10, 1024)})
        # Measured plan ratio carries across turns of the same conversation & model; prefix measurement stays per-turn.
        next_turn = {**grant, 'message': str(uuid4())}
        self.assertEqual(broker._bound_options(next_turn, 4), {})
        self.assertEqual(broker._plan_scale(next_turn), broker._plan_scale(grant))
        self.assertEqual(broker._plan_scale({**grant, 'conversation': str(uuid4())}), 1)
        # Replayed thinking text bytes (absent from raw_context) do not inflate plan or clear density ratios;
        # signatures, visible text, and tool_use blocks are excluded from thinking_size.
        from .anthropic_model import OPUS_THINKING_MODEL
        thinking_profile = AnthropicProfileV2(model=OPUS_THINKING_MODEL, context_tokens=400_000)
        t_call = str(uuid4())
        thinking_profile.remember_tool_response([
            {'type': 'thinking', 'thinking': 't' * 140_000, 'signature': 'sig' * 5_000},
            {'type': 'text', 'text': 'visible'},
            {'type': 'tool_use', 'id': 'toolu_1', 'name': 'terminal', 'input': {'command': 'ls'}},
        ], {t_call: {'name': 'terminal', 'arguments': {'command': 'ls'}, 'alias': 'terminal', 'provider_id': 'toolu_1'}})
        think_raw = {'instructions': 'rules', 'messages': [
            *[{'role': 'user', 'content': 'u' * 55_600} for _ in range(5)],
            {'role': 'assistant', 'content': 'visible'},
            {'role': 'assistant', 'tool_calls': [{'id': t_call, 'type': 'function',
                                                  'function': {'name': 'terminal', 'arguments': {'command': 'ls'}}}]},
            {'role': 'tool', 'tool_call_id': t_call, 'name': 'terminal', 'content': 'ok'},
        ], 'tools': [self.declaration()]}
        self.assertEqual(thinking_profile.replayed_thinking_bytes(think_raw), 140_000)
        saved_profile = broker.profile
        broker.profile = thinking_profile
        try:
            think_grant = {**grant, 'message': str(uuid4())}
            broker._observe_bound_scale(think_grant, 105_000, think_raw, think_raw, {})
            self.assertAlmostEqual(broker._plan_scale(think_grant), 1.0, delta=0.05)
            self.assertAlmostEqual(broker._clear_scale(think_grant, 2), 0.6, delta=0.05)
        finally:
            broker.profile = saved_profile
        broker.profile.model = 'another-model'
        self.assertEqual([broker._bound_options(grant, number) for number in (2, 4)], [{}, {}])
        self.assertEqual(broker._plan_scale(grant), 1)
        # Each round read asks only for the records after those the turn's reads gave.
        self.assertEqual(whole, [0])
        self.assertEqual([start for _, start in narrow], [0, narrow[0][0]])
        self.assertGreater(narrow[0][0], 0)
        sent = [json.dumps(payload) for payload, _ in transport.calls]
        self.assertIn('Follow the host instructions.', sent[2])
        self.assertNotIn('Changed while the turn runs.', sent[2])
        for text in ('/workspace', '/second'):  # The records of the later rounds are the stored ones.
            self.assertIn(text, sent[2])
        self.assertEqual([item['record']['content'] for item in self.records if item['record'].get('tool_call_id') == again],
                         ["/second {'HERMES_RPC_TOKEN': '[Hermes RPC token]'}"])
        # Another turn in this process reads its whole context again.
        self.assertEqual(broker._turn_context({**self.grant, 'message': str(uuid4())})['prefix']['instructions'],
                         'Changed while the turn runs.')
        self.assertEqual(len(whole), 2)

    async def test_a_later_round_starts_a_paragraph_of_the_same_answer(self):
        """The page joins a turn's parts verbatim, so the host separates rounds, but not mid-sentence."""
        for first, later, expected in (
                ('Let me check that.', 'There is a stocks skill.', 'Let me check that.\n\nThere is a stocks skill.'),
                ('Working on that.\n', 'You have two meetings.', 'Working on that.\n\nYou have two meetings.'),
                ('Working on that. ', 'You have two meetings.', 'Working on that. \n\nYou have two meetings.'),
                ('Working on that: ', 'You have two meetings.', 'Working on that: \n\nYou have two meetings.'),
                ('Working on that.) ', 'You have two meetings.', 'Working on that.) \n\nYou have two meetings.'),
                ('The price is ', '42 dollars.', 'The price is 42 dollars.')):
            self.chunks, self.records = [], []
            self.grant.update(run=str(uuid4()), message=str(uuid4()))
            call_id = str(uuid4())
            broker = self.broker(BatchTransport([
                completed(text_event(first), tool_event(call_id, sequence=1)),
                completed(text_event(later)),
            ]))
            broker.turn('trusted')
            await broker.respond_v2('trusted', self.request(tools=[self.declaration()]), deliver=self.deliver)
            await broker.respond_v2('trusted', self.request(2, segment=[{
                'role': 'tool', 'tool_call_id': call_id,
                'name': 'terminal', 'content': '/workspace',
            }]), deliver=self.deliver)
            answer = ''.join(text for _sequence, text in self.chunks)
            self.assertEqual(answer, expected)
            # The durable record and the chunk stay identical.
            messages = [item['record']['content'] for item in self.records
                        if item['record']['type'] == 'message' and item['record'].get('role') == 'assistant']
            self.assertEqual(''.join(messages), answer)
            # The first round's text is working text; a room post or an agent reply starts after it.
            self.assertEqual(self.content_flags[-1], {'working': 1})


    async def test_changed_authority_denies_cached_context_before_provider(self):
        grant = deepcopy(self.grant)
        transport = BatchTransport([completed(text_event('must not run'))])
        broker = self.broker(
            transport, authorize=lambda _channel: deepcopy(grant))
        broker.turn('trusted')
        grant['generation'] += 1
        with self.assertRaisesRegex(ProviderDenied, 'binding changed'):
            await broker.respond_v2('trusted', self.request())
        self.assertEqual(transport.calls, [])


    async def test_alignment_exposure_records_each_reviewed_round(self):
        call_id = str(uuid4())
        transport = BatchTransport([
            completed(tool_event(call_id)),
            completed(text_event('done')),
        ])
        recorded = []
        broker = self.broker(transport, record_alignment=lambda grant, round_number, alignment:
                             recorded.append((round_number, deepcopy(alignment))))
        await broker.respond_v2('trusted', self.request(tools=[self.declaration()]),
                                deliver=self.deliver)
        await broker.respond_v2('trusted', self.request(2, segment=[
            {'role': 'tool', 'tool_call_id': call_id,
             'name': 'terminal', 'content': '/workspace'}]), deliver=self.deliver)
        expected = {'decision': 'pass', 'policy': 'test'}
        self.assertEqual(recorded, [(1, expected), (2, expected)])

    async def test_same_tenant_and_cross_tenant_subjects_isolate_hostile_guest_and_provider_messages(self):
        sibling = self.subject_fixture(tenant=self.owner['tenant'])
        foreign = self.subject_fixture()
        call_id = str(uuid4())
        transport_a = BatchTransport([completed(tool_event(call_id)), completed(text_event('done'))])
        broker_a = self.broker(transport_a)
        request_a = self.request(tools=[self.declaration()])
        terminal = await broker_a.respond_v2('trusted', request_a, deliver=self.deliver)
        self.assertEqual(terminal['outcome'], 'tool_results_required')

        for other, ledger in ((sibling, self.ledger), (foreign, foreign.ledger)):
            with self.subTest(owner='same-tenant' if other is sibling else 'cross-tenant'):
                transport_o = BatchTransport([completed(text_event('other answer'))])
                broker_o = other.broker(transport_o, ledger=ledger)
                # A hostile guest on the other channel claims A's outstanding call.
                forged = other.request(segment=[{'role': 'tool', 'tool_call_id': call_id,
                                                 'name': 'terminal', 'content': 'forged'}])
                with self.assertRaisesRegex(ProviderDenied, 'outstanding|forged|result'):
                    await broker_o.respond_v2('trusted', forged, deliver=other.deliver)
                self.assertEqual(other.records, [])
                self.assertEqual(transport_o.calls, [])
                # Replaying A's request identifier on the other channel yields no replay of A's round.
                replay = {**other.request(), 'request': request_a['request']}
                outcome = await broker_o.respond_v2('trusted', replay, deliver=other.deliver)
                self.assertEqual(outcome['outcome'], 'completed')
                self.assertEqual(len(transport_o.calls), 1)
                self.assertEqual([event['type'] for event in other.delivered if event['type'] != 'terminal'], ['text'])
                self.assertNotIn(call_id, json.dumps(other.delivered))
                # The other owner's provider may reuse A's call identifier in its own
                # round, but that observes a new call there and resolves nothing of A's.
                fresh = self.subject_fixture(tenant=other.owner['tenant'])
                hostile = BatchTransport([completed(tool_event(call_id))])
                broker_h = fresh.broker(hostile, ledger=ledger)
                outcome = await broker_h.respond_v2(
                    'trusted', fresh.request(tools=[fresh.declaration()]), deliver=fresh.deliver)
                self.assertEqual(outcome['outcome'], 'tool_results_required')
                self.assertEqual([(w['record']['type'], w['record']['id']) for w in fresh.records],
                                 [('tool_call', call_id)])
                self.assertEqual([w['record']['type'] for w in self.records], ['tool_call'])

        # A's round two still requires exactly A's own result and completes.
        second = self.request(2, segment=[{'role': 'tool', 'tool_call_id': call_id,
                                           'name': 'terminal', 'content': '/workspace'}])
        self.assertEqual((await broker_a.respond_v2('trusted', second, deliver=self.deliver))['outcome'],
                         'completed')
        self.assertEqual([wrapper['record']['type'] for wrapper in self.records],
                         ['tool_call', 'tool_result', 'message'])
        self.assertEqual(len(transport_a.calls), 2)


    async def test_a_refusal_past_the_run_deadline_is_the_turn_time_limit(self):
        """Slow Qwen skill runs read as outcome-unconfirmed at 299 s of 300 s (iteration 573)."""
        clock = {'now': 1000}

        class LateTransport(BatchTransport):
            async def events(self, payload, credential):
                async for event in super().events(payload, credential):
                    clock['now'] = 1200  # past the fixture's run_deadline of 1120
                    yield event

        broker = self.broker(LateTransport([[text_event('durable prefix')]]))
        broker.wall = lambda: clock['now']
        terminal = await broker.respond_v2('trusted', self.request())
        self.assertEqual(terminal['outcome'], 'unknown')
        self.assertEqual(broker.last_diagnostic['code'], 'turn-time-limit')
        self.assertEqual(broker.trajectory_facts, {
            'tool_calls': 0, 'tool_errors': 0, 'tool_errors_unrecovered': 0, 'repeated_tool_calls': 0})

        # Non-completed outcomes (round_limit, failed/unknown, canceled) and delegated children
        # still populate closed trajectory_facts and per-child diagnostics without aliasing the parent.
        import asyncio
        from guest.hermes.protocol import DELEGATE_TASK, DELEGATE_TASK_HOST_TOOLS_DECLARATION

        # 1. round_limit: repeated failing tool across both rounds.
        limit_fx = self.subject_fixture(tenant=self.owner['tenant'])
        c1, c2 = str(uuid4()), str(uuid4())
        limit_ledger = limit_fx.model_ledger()
        self.addCleanup(limit_ledger.close)
        limit_broker = limit_fx.broker(BatchTransport([
            completed(tool_event(c1, arguments={'command': 'pwd'})),
            completed(tool_event(c2, arguments={'command': 'pwd'})),
        ]), ledger=limit_ledger)
        limit_broker.round_limit = 2
        limit_broker.turn('trusted')
        r1 = await limit_broker.respond_v2('trusted', limit_fx.request(tools=[limit_fx.declaration()]),
                                           deliver=limit_fx.deliver)
        self.assertEqual(r1['outcome'], 'tool_results_required')
        r2_req = limit_fx.request(2, tools=[limit_fx.declaration()], segment=[{
            'role': 'tool', 'tool_call_id': c1, 'name': 'terminal', 'content': '{"error": "boom"}',
        }])
        r2 = await limit_broker.respond_v2('trusted', r2_req, deliver=limit_fx.deliver)
        self.assertEqual(r2['outcome'], 'round_limit')
        self.assertEqual(limit_broker.trajectory_facts, {
            'tool_calls': 2, 'tool_errors': 1, 'tool_errors_unrecovered': 1, 'repeated_tool_calls': 1})

        # 2. Failed/unknown stream break and CancelledError both keep trajectory_facts up to the failure.
        for mode in ('broken', 'canceled'):
            fx = self.subject_fixture(tenant=self.owner['tenant'])
            call = str(uuid4())
            ledger = fx.model_ledger()
            self.addCleanup(ledger.close)

            class FailingRoundTwo(BatchTransport):
                def __init__(self, batches, *, cancel_second=False):
                    super().__init__(batches)
                    self.cancel_second = cancel_second

                async def events(self, payload, credential):
                    if len(self.calls) == 1 and self.cancel_second:
                        self.calls.append((deepcopy(payload), credential))
                        raise asyncio.CancelledError()
                    async for item in super().events(payload, credential):
                        yield item

            transport = FailingRoundTwo([completed(tool_event(call, arguments={'command': 'pwd'})),
                                         [text_event('partial')]], cancel_second=(mode == 'canceled'))
            b = fx.broker(transport, ledger=ledger)
            b.turn('trusted')
            self.assertEqual(
                (await b.respond_v2('trusted', fx.request(tools=[fx.declaration()]), deliver=fx.deliver))['outcome'],
                'tool_results_required')
            seg = [{'role': 'tool', 'tool_call_id': call, 'name': 'terminal', 'content': '{"error": "503"}'}]
            if mode == 'canceled':
                with self.assertRaises(asyncio.CancelledError):
                    await b.respond_v2('trusted', fx.request(2, tools=[fx.declaration()], segment=seg),
                                       deliver=fx.deliver)
            else:
                out = await b.respond_v2('trusted', fx.request(2, tools=[fx.declaration()], segment=seg),
                                         deliver=fx.deliver)
                self.assertEqual(out['outcome'], 'unknown')
            self.assertEqual(b.trajectory_facts, {
                'tool_calls': 1, 'tool_errors': 1, 'tool_errors_unrecovered': 1, 'repeated_tool_calls': 0})

        # 3. Delegated child records isolated trajectory_facts/round_timings/reply_observations and refusal_reason.
        del_fx = self.subject_fixture(tenant=self.owner['tenant'])
        del_ledger = del_fx.model_ledger()
        self.addCleanup(del_ledger.close)
        d_call, child_call = str(uuid4()), str(uuid4())
        parent_transport = BatchTransport([
            completed(tool_event(d_call, name=DELEGATE_TASK, arguments={'tasks': [{'goal': 'check logs'}]})),
            completed(tool_event(child_call, arguments={'command': 'ls'})),
            completed(text_event('child done')),
        ])
        del_broker = del_fx.broker(parent_transport, ledger=del_ledger, agent_context=lambda grant: {
            **del_fx.agent_context(grant), 'job_turn': True, 'job_spend': 20_000_000})
        del_broker.turn_rates = {del_broker.profile.model: dict.fromkeys(RATE_FIELDS, MICRO)}
        del_broker.delegation = True
        del_broker.turn('trusted')
        first = await del_broker.respond_v2(
            'trusted', del_fx.request(tools=[del_fx.declaration(), DELEGATE_TASK_HOST_TOOLS_DECLARATION]),
            deliver=del_fx.deliver)
        self.assertEqual(first['outcome'], 'tool_results_required')
        child_r1 = await del_broker.respond_delegated('trusted', {
            'operation': 'model.delegate', 'schema': 1, 'call_id': d_call, 'task': 0,
            'respond': del_fx.request(2, tools=[del_fx.declaration()]),
        })
        self.assertEqual(child_r1['outcome'], 'tool_results_required')
        child_r2 = await del_broker.respond_delegated('trusted', {
            'operation': 'model.delegate', 'schema': 1, 'call_id': d_call, 'task': 0,
            'respond': del_fx.request(3, tools=[del_fx.declaration()], segment=[{
                'role': 'tool', 'tool_call_id': child_call, 'name': 'terminal', 'content': '{"error": "nope"}',
            }]),
        })
        self.assertEqual(child_r2['outcome'], 'completed')
        # ADR 0316: a job's spend counts the rounds of its children at the round that started them.
        self.assertEqual(del_ledger.turn_costs(del_fx.grant, None), [(11, 22)])
        # The child has the job's own spend, so its rounds and its host-only calls stop at the job's limit too.
        spend = del_broker.job_spend
        self.assertIs(del_broker._delegations[(d_call, 0)]['broker'].job_spend, spend)
        # A damaged record of the round does not end the turn; the next round's record takes the cost.
        with patch.object(del_ledger.records, 'round_costs', return_value=[
                {'round_number': 1, 'binding': del_ledger.binding(del_fx.grant), 'timings': '{'}]):
            spend.side({'input_tokens': 4, 'output_tokens': 0})
        self.assertEqual(spend.pending, 4)
        refused = await del_broker.respond_delegated('trusted', {
            'operation': 'model.delegate', 'schema': 1, 'call_id': d_call, 'task': 1,
            'respond': del_fx.request(4, tools=[del_fx.declaration()]),
        })
        self.assertEqual(refused['outcome'], 'denied')
        # A later refusal on an already-started child preserves its broker and collected diagnostics.
        later_refused = await del_broker.respond_delegated('trusted', {
            'operation': 'model.delegate', 'schema': 1, 'call_id': d_call, 'task': 0,
            'respond': del_fx.request(5, tools=[del_fx.declaration(), DELEGATE_TASK_HOST_TOOLS_DECLARATION]),
        })
        self.assertEqual(later_refused['outcome'], 'denied')
        child_state = del_broker._delegations[(d_call, 0)]
        child_broker = child_state['broker']
        self.assertTrue(child_state['refused'])
        self.assertEqual(child_state['refusal_reason'], 'blocked-tool')
        self.assertEqual(child_broker.trajectory_facts, {
            'tool_calls': 1, 'tool_errors': 1, 'tool_errors_unrecovered': 1, 'repeated_tool_calls': 0})
        self.assertEqual([item['round'] for item in child_broker.round_timings], [2, 3])
        self.assertEqual([item['round'] for item in child_broker.reply_observations], [2, 3])
        self.assertEqual(del_broker.trajectory_facts, {
            'tool_calls': 1, 'tool_errors': 0, 'tool_errors_unrecovered': 0, 'repeated_tool_calls': 0})

        # ADR 0316 amendment of 2026-12-22: only a turn that a member's own message started, and that may start
        # background jobs, starts them by default and reads the rule for long work.
        from guest.hermes.protocol import delegate_task_declaration
        for context, jobs, default in (({'member_turn': True}, True, True), ({}, True, False),
                                       ({'scheduled_turn': True}, True, False), ({'member_turn': True}, False, False)):
            with self.subTest(context=context, jobs=jobs):
                own = self.subject_fixture(tenant=self.owner['tenant'])
                transport = BatchTransport([completed(text_event('done'))])
                ledger = own.model_ledger()
                self.addCleanup(ledger.close)
                broker = own.broker(transport, ledger=ledger,
                                    agent_context=lambda grant, own=own, context=context: {
                                        **own.agent_context(grant), **context})
                broker.delegation = True
                broker.job_content = (lambda *args, **kwargs: None) if jobs else None
                broker.turn('trusted')
                self.assertEqual((broker.background_jobs, broker.background_default), (jobs, default))
                done = await broker.respond_v2('trusted', own.request(
                    tools=[own.declaration(), delegate_task_declaration(jobs, default)]), deliver=own.deliver)
                self.assertEqual(done['outcome'], 'completed')
                self.assertEqual('# Long work' in transport.calls[0][0]['context']['instructions'], default)
                # A Write tool call of a turn that no member started says so, for the alert of its approval.
                asked = []
                broker.host_mcp_labels = frozenset({'docs'})
                broker.host_mcp_call = lambda _grant, tool, _arguments, asked=asked, **options: asked.append(
                    (tool['tool'], options.get('unattended')))
                broker.native_mcp_tools = {f'mcp__docs__{name}': {
                    'label': 'docs', 'tool': name, 'read': name == 'search', 'host_name': f'connector.docs.{name}',
                    'declaration': own.declaration(f'mcp__docs__{name}')} for name in ('search', 'create')}
                broker._host_mcp_tools('trusted')
                for name in broker.native_mcp_tools:
                    broker.host_tools[name]['execute'](own.grant, {}, {'arguments': {}})
                self.assertEqual(asked, [('search', None), ('create', None if 'member_turn' in context else True)])
        self.assertEqual([item['round'] for item in del_broker.round_timings], [1])
        self.assertEqual(del_broker._delegations[(d_call, 1)],
                         {'refused': True, 'refusal_reason': 'task-out-of-range'})
        # Replaying the round_limit round produces the exact same trajectory_facts as the live round.
        replayed_limit = limit_fx.broker(BatchTransport([]), ledger=limit_ledger)
        replayed_limit.round_limit = 2
        replayed_limit.turn('trusted')
        replayed_r2 = await replayed_limit.respond_v2('trusted', r2_req, deliver=limit_fx.deliver)
        self.assertEqual(replayed_r2['outcome'], 'round_limit')
        self.assertEqual(replayed_limit.trajectory_facts, limit_broker.trajectory_facts)
        # Non-executing routing corrections never clear an earlier unrecovered tool error.
        from .model_broker import _turn_trajectory_facts
        self.assertEqual(_turn_trajectory_facts([
            {'record': {'type': 'tool_call', 'id': 'r1', 'name': 'terminal', 'arguments': {'command': 'pwd'}}},
            {'record': {'type': 'tool_result', 'tool_call_id': 'r1', 'name': 'terminal', 'content': '{"error": "boom"}'}},
            {'record': {'type': 'tool_call', 'id': 'r2', 'name': 'terminal', 'arguments': {'command': 'pwd'}}},
            {'record': {'type': 'tool_result', 'tool_call_id': 'r2', 'name': 'terminal',
                        'content': 'Tool routing error: terminal is already available directly. Nothing ran.'}},
        ]), {'tool_calls': 2, 'tool_errors': 1, 'tool_errors_unrecovered': 1, 'repeated_tool_calls': 1})


    async def test_reordered_context_conflicts_before_second_attempt(self):
        transport = BatchTransport([[text_event('prefix')]])
        request = self.request(segment=[{'role': 'user', 'content': 'guest'}])
        broker = self.broker(transport)
        self.assertEqual((await broker.respond_v2('trusted', request))['outcome'],
                         'unknown')
        self.records.reverse()
        with self.assertRaisesRegex(ProviderDenied, 'Conflicting model round transcript'):
            await broker.respond_v2('trusted', request)
        self.assertEqual(len(transport.calls), 1)


    async def test_changed_host_context_conflicts_with_audited_replay(self):
        transport = BatchTransport([completed(text_event('answer'))])
        request = self.request()
        broker = self.broker(transport)
        self.assertEqual((await broker.respond_v2('trusted', request))['outcome'],
                         'completed')
        self.prefix['instructions'] = 'Changed host instructions.'
        with self.assertRaisesRegex(ProviderDenied, 'policy binding conflicts'):
            await broker.respond_v2('trusted', request)
        self.assertEqual(len(transport.calls), 1)


class RoundCacheTests(TestCase):
    def test_a_round_reports_cache_only_inside_its_input(self):
        import asyncio
        from .model_broker import round_cache
        from .model_broker_round import STREAM_IDLE_TIMEOUT_SECONDS, _RespondV2Round, _StreamIdleTimeoutError
        from .model_ledger import retryable_provider_refusal
        from .model_protocol import LEGACY_ANSWER_BYTES
        from .remote_llama import ModelStreamSelectionDenied
        usage = {'input_tokens': 100, 'output_tokens': 4}
        self.assertIsNone(round_cache(None, usage))
        self.assertEqual(round_cache({'read': 60, 'write': 40}, usage), {'read': 60, 'write': 40})
        for value in ({'read': 60, 'write': 41}, {'read': 1}, {'read': 1, 'write': 0, 'extra': 0},
                      {'read': True, 'write': 0}, {'read': -1, 'write': 0}, [1, 2]):
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                round_cache(value, usage)

        # HTTP 408 retry classification across transports.
        with self.subTest('http-408-retry-classification'):
            self.assertTrue(retryable_provider_refusal(ModelStreamSelectionDenied(408, 'provider-error-other')))
            self.assertTrue(retryable_provider_refusal(
                AnthropicStreamSelectionDenied(408, 'http-status', 'provider-error-other')))
            self.assertFalse(retryable_provider_refusal(AnthropicStreamSelectionDenied(200, 'content-type')))

        def make_round(transport, now_box, *, answer_bytes=0, decoded_text_bytes=0, rand=lambda: 0.5,
                       payload=None, credential=None):
            broker = SimpleNamespace(
                transport=transport, provider_retries=[], answer_restart=None,
                provider_retry_delays=(2.0, 8.0, 20.0), retry_random=rand,
                wall=lambda: now_box[0], monotonic=lambda: now_box[0],
                check=lambda c, g: g, credential=lambda g, r: credential,
                _revalidate_model_policy=lambda *a, **kw: None,
                _text_parts=lambda d: [d] if d else [],
                _store_answer=lambda g, r, s, a, t: {'seq': a, 'text': t},
                profile=SimpleNamespace(charge=lambda u: u['input_tokens'] + u['output_tokens'],
                                        max_output_tokens=1024, scales_bound=False),
            )
            rnd = _RespondV2Round.__new__(_RespondV2Round)
            rnd.__dict__.update(
                broker=broker, channel='trusted', grant={'run_deadline': 2000.0, 'owner': {'tenant': str(uuid4())}, 'run': str(uuid4())},
                request={'request': str(uuid4()), 'round': 1}, round_number=1, last_round=8,
                canceled=None, deliver=None, round_calls=None, metadata={}, policy_input={}, payload=payload or {},
                spent={'provider_seconds': 0.0, 'review_seconds': 0.0, 'alignment_seconds': 0.0},
                connect_retry_used=False, stream_retry_used=False, timeout_retry_used=False,
                server_retries=0, provider_sequence=-1, terminal=False,
                observed=[], host_results=[], answered_pending=[],
                answer_sequence=0, round_answer_start=0,
                answer_bytes=answer_bytes, _round_start_answer_bytes=answer_bytes,
                decoded_text_bytes=decoded_text_bytes, _round_start_decoded_text_bytes=decoded_text_bytes,
                answer_limit=LEGACY_ANSWER_BYTES, round_text=[], buffered_text=[], separator='',
                user_text='hello', held_turn=False, hold_final=False,
                observation_start=0, observation_receipts=[], input_bound=1000, declared=[],
                correction_used=False, last_content_at=now_box[0], progress_seen=None, outcome='unknown',
                usage=None, charge=None, cache=None, terminal_diagnostic=None,
                repeated_prose=SimpleNamespace(feed=lambda t: False),
            )
            rnd.stream = transport.events(rnd.payload, credential)
            return broker, rnd

        class _ScriptedTransport:
            retry_pre_send_connect_timeout = True
            stream_idle_timeout_seconds = 0.05

            def __init__(self, script):
                self.script, self.calls = script, 0

            async def events(self, payload, credential):
                self.calls += 1
                async for ev in self.script(self.calls):
                    yield ev

        async def check_idle_and_retries():
            now, slept, orig_wait = [100.0], [], asyncio.wait

            async def fake_sleep(amount):
                slept.append(amount)
                now[0] += amount

            async def tick_wait(aws, timeout=None):
                res = await orig_wait(aws, timeout=0.01)
                if not res[0]:
                    now[0] += 0.06
                return res

            async def stall_script(call):
                if call == 1:
                    yield text_event('draft ')
                    yield {'type': 'response.in_progress', 'sequence_number': 1}
                    now[0] += 0.2
                    await asyncio.Event().wait()
                for ev in completed(text_event('final answer')):
                    yield ev

            # 1. Idle timeout aborts keepalive-only stall, retries once with jittered delay.
            t1 = _ScriptedTransport(stall_script)
            b1, r1 = make_round(t1, now)
            with patch('workspaces.model_broker.asyncio.wait', side_effect=tick_wait), patch(
                    'workspaces.model_broker.asyncio.sleep', side_effect=fake_sleep):
                await r1.consume_provider_stream()
            self.assertEqual((r1.outcome, t1.calls, b1.answer_restart), ('completed', 2, 1))
            self.assertEqual(b1.provider_retries[0]['stream_break'], {'error': _StreamIdleTimeoutError.__name__})
            self.assertTrue(0.25 <= sum(slept) <= 0.5 and STREAM_IDLE_TIMEOUT_SECONDS > 0)

            # 2. Reasoning/progress events and slow _handle_text_delta refresh last_content_at.
            now_p = [200.0]

            async def progress_script(_):
                yield {'type': 'response.reasoning_summary_text.delta', 'delta': 'plan', 'sequence_number': 0}
                now_p[0] += 0.04
                yield {'type': 'response.output_item.added', 'sequence_number': 1}
                yield {'type': 'response.output_text.delta', 'delta': 'hi', 'sequence_number': 2}
                yield {'type': 'response.completed', 'sequence_number': 3,
                       'response': {'usage': {'input_tokens': 1, 'output_tokens': 1}}}

            _, r2 = make_round(_ScriptedTransport(progress_script), now_p)
            orig_handle = r2._handle_text_delta

            async def slow_handle(v):
                await orig_handle(v)
                now_p[0] += 0.2

            r2._handle_text_delta = slow_handle
            await r2.consume_provider_stream()
            self.assertEqual(r2.outcome, 'completed')
            self.assertEqual(r2.last_content_at, now_p[0])

            # 3. Stream-break retry restores round-start byte counters (not 0).
            half = LEGACY_ANSWER_BYTES // 2 + 100

            async def break_script(call):
                if call == 1:
                    yield text_event('a' * half)
                    raise aiohttp.ClientPayloadError('dropped')
                for ev in completed(text_event('b' * half)):
                    yield ev

            t3 = _ScriptedTransport(break_script)
            _, r3 = make_round(t3, now, answer_bytes=500, decoded_text_bytes=200, rand=lambda: 0.0)
            with patch('workspaces.model_broker.asyncio.sleep', side_effect=fake_sleep):
                await r3.consume_provider_stream()
            self.assertEqual((r3.outcome, t3.calls, r3.answer_bytes, r3.decoded_text_bytes),
                             ('completed', 2, 500 + half, 200 + half))

            # 4. Connect-timeout applies jittered backoff; ineligible retries never draw retry_random.
            async def conn_script(call):
                if call == 1:
                    raise aiohttp.ConnectionTimeoutError()
                for ev in completed(text_event('ok')):
                    yield ev

            slept.clear()
            t4 = _ScriptedTransport(conn_script)
            _, r4 = make_round(t4, now, rand=lambda: 0.5)
            with patch('workspaces.model_broker.asyncio.sleep', side_effect=fake_sleep):
                await r4.consume_provider_stream()
            self.assertEqual((r4.outcome, t4.calls), ('completed', 2))
            self.assertTrue(slept and 0.25 <= sum(slept) <= 0.5)

            rng_calls = []

            def track_rng():
                rng_calls.append(1)
                return 0.5

            for script, exc in ((conn_script, Exception), (break_script, aiohttp.ClientPayloadError)):
                _, nr = make_round(_ScriptedTransport(script), [1999.0], rand=track_rng)
                with self.assertRaises(exc):
                    await nr.consume_provider_stream()
            self.assertEqual(rng_calls, [])

            # 5. Completed pending event/exception past idle_limit is never converted to idle timeout.
            now_d = [300.0]

            async def late_wait(aws, timeout=None):
                res = await orig_wait(aws, timeout=timeout)
                now_d[0] += 0.2
                return res

            async def one_event(_):
                yield {'type': 'response.output_text.delta', 'delta': 'late', 'sequence_number': 0}

            async def one_error(_):
                raise RuntimeError('boom')
                yield  # pragma: no cover

            with patch('workspaces.model_broker.asyncio.wait', side_effect=late_wait):
                _, r_ev = make_round(_ScriptedTransport(one_event), now_d)
                self.assertEqual((await r_ev._poll_stream_event())['delta'], 'late')
                _, r_err = make_round(_ScriptedTransport(one_error), now_d)
                with self.assertRaisesRegex(RuntimeError, 'boom'):
                    await r_err._poll_stream_event()

        async def check_real_decoder(case, beats, working):
            # Thinking and tool arguments give the broker no event, but they show that the model works, also when
            # Claude hides the thinking text. A keepalive or another empty delta does not. The provider's clock
            # moves only after the broker looked.
            orig_wait, orig_sleep = asyncio.wait, asyncio.sleep
            now, looks, calls, events, stored = [100.0], [0], [], [], []

            async def chunks():
                calls.append(case.name)
                if len(calls) > 1:
                    yield case.answer
                    return
                for beat in beats:
                    yield beat
                    looked = looks[0]
                    while looks[0] == looked:
                        await orig_sleep(0)
                    now[0] += 0.6 if working else 1.1 / len(beats)
                if not working:
                    await asyncio.Event().wait()
                yield case.call_end

            async def quick_wait(aws, timeout=None):
                return await orig_wait(aws, timeout=0.001)

            async def fake_sleep(amount):
                now[0] += amount

            def look(_channel, grant):
                looks[0] += 1
                return grant

            case.transport.stream_idle_timeout_seconds = 1.0
            broker, rnd = make_round(case.transport, now, payload=case.payload, credential=case.credential)
            broker.check, broker._store_answer = look, lambda g, r, s, a, text: stored.append(text)
            rnd._handle_function_call = mock.AsyncMock()
            poll = rnd._poll_stream_event

            async def seen_event():
                events.append(await poll())
                return events[-1]

            rnd._poll_stream_event = seen_event
            with patch('aiohttp.ClientSession', provider_session(case.content_type, chunks)), patch(
                    'workspaces.model_broker.asyncio.wait', side_effect=quick_wait), patch(
                    'workspaces.model_broker.asyncio.sleep', side_effect=fake_sleep):
                try:
                    await asyncio.wait_for(rnd.consume_provider_stream(), 5)
                finally:
                    await case.transport.stop_readers()
            # A silent provider gets its one retry also after thinking: nothing was stored and no tool ran.
            self.assertEqual((rnd.outcome, len(calls), broker.provider_retries, ''.join(stored)),
                             ('completed', 1, [], '') if working else
                             ('completed', 2, [{'round': 1, 'provider_timeout': 'pre-output'}], 'done'))
            self.assertEqual(rnd._handle_function_call.await_count > 0, working)
            self.assertNotIn(PRIVATE, repr(events))

        async def check_retry_progress_isolation(case):
            # Closing Attempt 1 cancels its reader on remote Chat/Responses/Ollama transports, clears
            # stream_progress only if it still owns it, and late headers/chunks from a stale Attempt 1
            # can never overwrite or increment Attempt 2's StreamProgress.
            cancels_on_close = not case.name.startswith(('anthropic ', 'bedrock '))
            entered = [asyncio.Event(), asyncio.Event()]
            release = [asyncio.Event(), asyncio.Event()]
            first_fed = asyncio.Event()
            seen = []

            class Reply:
                status, headers = 200, {}

                def __init__(self, idx):
                    self.idx = idx
                    self.content_type = case.content_type
                    self.content = self

                async def __aenter__(self):
                    entered[self.idx].set()
                    await release[self.idx].wait()
                    return self

                async def __aexit__(self, *_args):
                    return False

                def iter_chunked(self, _size):
                    async def gen():
                        yield case.thinking[0]
                        if self.idx == 0:
                            first_fed.set()
                        else:
                            await asyncio.Event().wait()
                    return gen()

            class Session:
                def __init__(self, *_args, **_kwargs):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_args):
                    return False

                def post(self, *_args, **_kwargs):
                    idx = len(seen)
                    seen.append(idx)
                    return Reply(idx)

            async def start(stream):
                task = asyncio.create_task(anext(stream))
                return task

            async def cancel_wait(task):
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

            with patch('aiohttp.ClientSession', Session):
                try:
                    s1 = case.transport.events(case.payload, case.credential)
                    t1 = await start(s1)
                    await asyncio.wait_for(entered[0].wait(), 2)
                    p1 = case.transport.stream_progress
                    self.assertIsNotNone(p1)
                    readers1 = set(case.transport._readers)
                    self.assertEqual(len(readers1), 1)
                    reader1 = next(iter(readers1))

                    await cancel_wait(t1)
                    await s1.aclose()
                    self.assertIsNone(case.transport.stream_progress)
                    if cancels_on_close:
                        self.assertTrue(reader1.done())

                    s2 = case.transport.events(case.payload, case.credential)
                    t2 = await start(s2)
                    await asyncio.wait_for(entered[1].wait(), 2)
                    p2 = case.transport.stream_progress
                    self.assertIsNotNone(p2)
                    self.assertIsNot(p2, p1)

                    if not cancels_on_close:
                        # Late Attempt 1 HTTP 200 headers and thinking chunk must not touch Attempt 2's progress.
                        release[0].set()
                        await asyncio.wait_for(first_fed.wait(), 2)
                        await asyncio.sleep(0)
                        await asyncio.sleep(0)
                        self.assertIs(case.transport.stream_progress, p2)
                        self.assertEqual(p2.count, 0)
                        self.assertGreater(p1.count, 0)

                    release[1].set()
                    async def wait_p2():
                        while p2.count == 0:
                            await asyncio.sleep(0)
                    await asyncio.wait_for(wait_p2(), 2)
                    self.assertIs(case.transport.stream_progress, p2)
                    await cancel_wait(t2)
                    await s2.aclose()
                    self.assertIsNone(case.transport.stream_progress)

                    if cancels_on_close and not case.name.startswith('openai '):
                        # Closing an older stream after a newer stream started must not clear the newer progress.
                        entered[:] = [asyncio.Event(), asyncio.Event()]
                        release[:] = [asyncio.Event(), asyncio.Event()]
                        seen.clear()
                        oa = case.transport.events(case.payload, case.credential)
                        ta = await start(oa)
                        await asyncio.wait_for(entered[0].wait(), 2)
                        pa = case.transport.stream_progress
                        ob = case.transport.events(case.payload, case.credential)
                        tb = await start(ob)
                        await asyncio.wait_for(entered[1].wait(), 2)
                        pb = case.transport.stream_progress
                        self.assertIsNot(pa, pb)
                        await cancel_wait(ta)
                        await oa.aclose()
                        self.assertIs(case.transport.stream_progress, pb)
                        await cancel_wait(tb)
                        await ob.aclose()
                        self.assertIsNone(case.transport.stream_progress)
                finally:
                    for ev in release:
                        ev.set()
                    await case.transport.stop_readers()

        with self.subTest('stream-idle-timeout-and-retry-hygiene'):
            asyncio.run(check_idle_and_retries())
        for sent in ('thinking', 'hidden', 'quiet'):
            for case in provider_streams():
                if beats := getattr(case, sent):
                    beats = case.thinking[:1] + beats if sent == 'quiet' else beats + case.call
                    with self.subTest('real-decoder-progress', stream=case.name, sent=sent):
                        asyncio.run(check_real_decoder(case, beats, sent != 'quiet'))
        for case in provider_streams():
            with self.subTest('stream-progress-retry-race', stream=case.name):
                asyncio.run(check_retry_progress_isolation(case))
        with self.subTest('responses-non-string-working-delta'):
            from .openai_model import ResponsesDecoder
            dec = ResponsesDecoder('scope', set(), text_batch_seconds=0)
            frame = ('data: ' + json.dumps({'type': 'response.reasoning_summary_text.delta', 'delta': ['x']}) + '\n\n').encode()
            dec.feed(frame)
            self.assertEqual(dec.progress.count, 0)


# --- Merged from workspaces/test_model_reply_observation.py ---

class ReplyObservationTests(TestCase):


    def test_local_counts_and_rounds_are_bounded(self):
        for values in ((True, 9, 9), (0, 9, 9), (1, -1, 9), (1, 9, ANSWER_LIMIT+1)):
            with self.assertRaises(ValueError):
                reply_observation(values[0], object(), *values[1:])
        from types import SimpleNamespace
        from .model_broker import ModelBroker, ROUND_TIMING_KEYS, WRAPUP_NOTICE
        from .model_protocol import DEFAULT_ROUNDS

        def pace(timings, round_number, deadline, limit=DEFAULT_ROUNDS):
            bound = {}
            broker = object.__new__(ModelBroker)
            broker.profile = SimpleNamespace(presentation=None)
            broker.wall = lambda: 1000.0
            broker.attempt_continues = lambda: False
            broker.pacing_timings = lambda _g: {
                k: {key: (v if key == 'host_seconds' else 0.0) for key in ROUND_TIMING_KEYS}
                for k, v in timings.items()}
            broker.ledger = SimpleNamespace(
                turn_pacing=lambda _g: (bound.get('w'), bound.get('f')),
                bind_pacing=lambda _g, rn, wrapup=False, final=False, limit=None: (
                    bound.__setitem__('w', rn) if wrapup else None,
                    bound.__setitem__('f', rn) if final else None,
                    (bound.get('w'), bound.get('f')))[-1])
            return broker._pace_turn({'run_deadline': deadline}, round_number, limit)

        wrapup = (WRAPUP_NOTICE.format(limit='time limit'), False)
        for label, timings, rn, deadline, limit, expected in (
            ('spike_3', {1: 60.0, 2: 2.0, 3: 2.0}, 4, 1040, DEFAULT_ROUNDS, ('', False)),
            ('spike_4', {1: 40.0, 2: 3.0, 3: 3.0, 4: 3.0}, 5, 1040, DEFAULT_ROUNDS, ('', False)),
            ('under_3_uses_max', {1: 60.0, 2: 2.0}, 3, 1040, DEFAULT_ROUNDS, ('', True)),
            ('even_unsorted_no_wrap', {4: 4.0, 1: 100.0, 3: 10.0, 2: 2.0}, 5, 1050, DEFAULT_ROUNDS, ('', False)),
            ('even_unsorted_wrap', {4: 4.0, 1: 100.0, 3: 10.0, 2: 2.0}, 5, 1030, DEFAULT_ROUNDS, wrapup),
            ('rising_final', {1: 5.0, 2: 10.0, 3: 20.0, 4: 40.0, 5: 80.0}, 6, 1100, 20, ('', True)),
            ('rising_wrap', {1: 5.0, 2: 10.0, 3: 20.0, 4: 40.0, 5: 80.0}, 6, 1200, 20, wrapup),
            ('sustained_final', {1: 2.0, 2: 2.0, 3: 2.0, 4: 60.0, 5: 60.0}, 6, 1040, 20, ('', True)),
            ('string_keys_numeric_sort', {'1': 2.0, '2': 2.0, '10': 60.0}, 11, 1040, 20, ('', True)),
        ):
            with self.subTest(label):
                self.assertEqual(pace(timings, rn, deadline, limit), expected)


# --- Merged from workspaces/test_model_message_window.py ---

def turn(index, tool=False):
    user = {'role': 'user', 'content': f'question {index}'}
    if not tool:
        return [user, {'role': 'assistant', 'content': f'answer {index}'}]
    return [user, {'role': 'assistant', 'tool_calls': [{'id': f'c{index}', 'type': 'function',
                   'function': {'name': 'terminal', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': f'c{index}', 'name': 'terminal', 'content': 'ok'},
            {'role': 'assistant', 'content': f'answer {index}'}]

class MessageWindowTests(TestCase):


    def test_a_stepped_window_keeps_its_start_while_the_turn_grows(self):
        """Iteration 634: a window that slid every round changed a prompt-cached
        prefix every round. In steps, the dropped count changes rarely."""
        messages = sum((turn(i, tool=True) for i in range(80)), [])
        step = MESSAGE_WINDOW // 2
        lengths = range(MESSAGE_WINDOW + 1, MESSAGE_WINDOW + 41)
        stepped = [window_messages(messages[:n], step=step) for n in lengths]
        plain = [window_messages(messages[:n]) for n in lengths]
        for kept, _ in stepped:
            self.assertLessEqual(len(kept), MESSAGE_WINDOW)
            self.assertEqual(kept[0]['role'], 'user')
        self.assertLessEqual(len({omitted for _, omitted in stepped}), 2)
        self.assertGreater(len({omitted for _, omitted in plain}), len({omitted for _, omitted in stepped}))

    def test_one_turn_longer_than_the_window_keeps_its_question_and_whole_steps(self):
        """A single tool-heavy turn past the window: no tool result is kept
        without its call, and the window still opens on the turn's question
."""
        history = sum((turn(i) for i in range(3)), [])
        question = {'role': 'user', 'content': 'the long task'}
        # The broker stores each call of a round as its own message; a live round of three calls
        # failed in a live run when the window began at the round's second call.
        def rounds(separate):
            steps = []
            for round_index in range(80):
                calls = [{'id': f'r{round_index}c{n}', 'type': 'function',
                          'function': {'name': 'terminal', 'arguments': '{}'}} for n in range(3)]
                steps.extend([{'role': 'assistant', 'tool_calls': [call]} for call in calls] if separate
                             else [{'role': 'assistant', 'tool_calls': calls}])
                steps.extend({'role': 'tool', 'tool_call_id': call['id'], 'name': 'terminal', 'content': 'ok'}
                             for call in calls)
            return steps
        for separate, extra in ((separate, extra) for separate in (False, True) for extra in range(8)):
            steps = rounds(separate)
            messages = history + [question] + steps[:len(steps) - extra]
            if messages[-1].get('role') != 'tool':
                continue
            with self.subTest(separate=separate, cut=extra):
                kept, omitted = window_messages(messages)
                self.assertLessEqual(len(kept), MESSAGE_WINDOW)
                self.assertEqual(kept[0], question)
                self.assertNotEqual(kept[1]['role'], 'tool')
                self.assertEqual(kept[-1], messages[-1])
                self.assertEqual(omitted, len(messages) - len(kept))
                calls = {c['id'] for m in kept if m.get('tool_calls') for c in m['tool_calls']}
                for message in kept:
                    if message.get('role') == 'tool':
                        self.assertIn(message['tool_call_id'], calls)
        # The dropped steps of the turn are listed with their argument and outcome, so the model knows that
        # they ran (Haiku 5.5 said no search had run after ten had succeeded in a live run).
        steps = []
        for number in range(140):
            call = {'id': f's{number}', 'type': 'function', 'function': {
                'name': 'web_search', 'arguments': json.dumps({'query': f'Firm {number} news November 2026'})}}
            result = {'success': False, 'error': 'This turn already made 16 web searches.'} if number % 7 == 6 \
                else {'success': True, 'data': {'web': []}}
            steps += [{'role': 'assistant', 'tool_calls': [call]},
                      {'role': 'tool', 'tool_call_id': call['id'], 'name': 'web_search', 'content': json.dumps(result)}]
        messages = history + [question] + steps
        kept, omitted = window_messages(messages)
        ids = {id(message) for message in kept}
        dropped = [message for message in steps if id(message) not in ids]
        self.assertEqual(len(dropped), omitted - len(history))
        text = dropped_turn_steps(dropped)
        self.assertIn(f'{len(dropped) // 2} earlier steps of this turn are not shown', text)
        self.assertIn('- web_search: query Firm 0 news November 2026 (succeeded)', text)
        self.assertIn('- web_search: query Firm 6 news November 2026 (failed)', text)
        self.assertIn('do not report that it did not run', text)
        self.assertEqual(text, dropped_turn_steps(dropped))
        self.assertEqual(dropped_turn_steps([]), '')

        def _no_orphans(kept_msgs):
            seen = set()
            for m in kept_msgs:
                if m.get('role') == 'tool':
                    self.assertIn(m.get('tool_call_id'), seen)
                seen.update(c['id'] for c in m.get('tool_calls') or ())

        call = lambda cid: {'role': 'assistant', 'tool_calls': [{'id': cid, 'type': 'function', 'function': {'name': 't'}}]}
        res = lambda cid, body='r': {'role': 'tool', 'tool_call_id': cid, 'name': 't', 'content': body}
        q = {'role': 'user', 'content': 'real task'}

        with self.subTest('trailing_orphan_backup_is_bounded_and_keeps_parallel_in_bounds'):
            for msgs, lim, want in (
                ([q, call('c1'), call('c2'), res('c1'), res('c2')], 2, [q]),
                ([q, call('c1'), call('c2'), res('c1'), res('c2')], 4, [q, call('c2'), res('c2')]),
                ([q, res('missing')], 1, [q]),
            ):
                kept, omitted = window_messages(msgs, limit=lim)
                self.assertEqual(kept, want)
                self.assertEqual(omitted, len(msgs) - len(kept))
                _no_orphans(kept)
            chained = [q, *(call(f'ch{i}') for i in range(10)), *(res(f'ch{i}') for i in range(10))]
            kept, omitted = window_messages(chained, limit=6)
            self.assertLessEqual(len(kept), 6)
            self.assertEqual(omitted, len(chained) - len(kept))
            _no_orphans(kept)

        with self.subTest('does_not_cut_on_synthetic_in_turn_user_messages'):
            for synthetic in (
                {'role': 'user', 'content': '<platform_runtime>\nround 2\n</platform_runtime>'},
                {'role': 'user', 'content': 'The member sent this steering note while you were working.\n<member_steering>go</member_steering>'},
                {'role': 'user', 'content': 'The main agent sent this steering note while you were working.\n<main_agent_steering>go</main_agent_steering>'},
                {'role': 'user', 'content': 'preload note', 'preload': True},
                {'role': 'user', 'content': '[Host: continue the same request of this turn from the results above.\nContinue.'},
                {'role': 'user', 'content': '[Host note: the host read the demo skill for this message.\n\n<untrusted>body</untrusted>'},
            ):
                msgs = [q, call('c1'), res('c1'), synthetic, call('c2'), res('c2')]
                kept, omitted = window_messages(msgs, limit=3)
                self.assertEqual(kept, [q, call('c2'), res('c2')])
                self.assertEqual(omitted, 3)
                _no_orphans(kept)


# --- Merged from workspaces/test_context_limit_diagnostics.py ---

class ContextLimitDiagnosticsTests(TestCase):
    def test_each_profile_rejects_oversize_context_with_the_actionable_reason(self):
        context = {'instructions': 'PRIVATE statement',
                   'messages': [{'role': 'user', 'content': 'PRIVATE question'}]}
        for profile in (TextProfileV1(), ollama_profile(), RemoteLlamaProfileV2(),
                        AnthropicProfileV2()):
            with self.subTest(profile=type(profile).__name__):
                profile.context_tokens = 1
                request = context if type(profile) is TextProfileV1 else {**context, 'tools': []}
                with self.assertRaises(ProviderDenied) as caught:
                    profile.request(request)
                error = relabeled('Host wrapper.', caught.exception)
                self.assertEqual(from_exception(error), diagnostic('model-context-limit'))
                message = public(from_exception(error))['message']
                self.assertIn('Admin → Models → Edit', message)
                self.assertIn('Context window (tokens)', message)
                self.assertIn('Maximum response (tokens)', message)
                self.assertIn('Earlier steps may have completed', message)
                self.assertNotIn('PRIVATE', message)
                if type(profile) is RemoteLlamaProfileV2:
                    # The parts of the refused request, as counts and sizes, for the run report; never content.
                    facts = caught.exception.context_bound
                    self.assertEqual((facts['context_tokens'], facts['messages'], facts['tools']), (1, 2, 0))
                    self.assertGreater(facts['bytes']['user'], 0)
                    self.assertNotIn('PRIVATE', repr(facts))


    def test_confirmed_provider_context_refusal_has_the_same_recovery_path(self):
        self.assertEqual(provider_refusal('context-limit'), diagnostic('model-context-limit'))
        self.assertEqual(provider_refusal('PRIVATE'), diagnostic('provider-request-refused'))

        from . import model_broker
        from .model_broker_parts.turns_and_compaction import TurnsAndCompactionMixin
        from .model_broker_round import _RespondV2Round

        class _ProbeBroker(TurnsAndCompactionMixin):
            def __init__(self, profile, *, turn=(), workspace=(), turn_err=None, ws_err=None, mutate=False):
                self.profile, self.hidden_context, self._kept_runtime = profile, {}, (None, [])
                self._forced_compaction = self._overflow_compaction = None
                self._turn, self._ws, self._turn_err, self._ws_err, self._mutate = turn, workspace, turn_err, ws_err, mutate
                self.image_calls = 0

            def _bound_options(self, grant, round_number): return {}
            def _turn_key(self, grant): return ('turn', grant['message'])
            def _may_compact(self): return True

            def _attach(self, assembled, imgs, err):
                if err:
                    raise err
                if not imgs:
                    return assembled
                if self._mutate:
                    assembled['messages'][-1]['images'] = [*assembled['messages'][-1].get('images', ()), *imgs]
                    return assembled
                msgs = list(assembled['messages'])
                msgs[-1] = {**msgs[-1], 'images': [*msgs[-1].get('images', ()), *imgs]}
                return {**assembled, 'messages': msgs}

            def _with_turn_images(self, grant, context, assembled):
                self.image_calls += 1
                return self._attach(assembled, self._turn, self._turn_err)

            def _with_workspace_images(self, grant, records, assembled):
                return self._attach(assembled, self._ws, self._ws_err)

            def _track_cleared(self, grant, messages):
                pass

        def _round(broker, messages, rnum=8, last=8):
            rnd = _RespondV2Round(broker, 'ch', {})
            rnd.grant, rnd.context = {'message': 'm1'}, {'compaction': {'turns': [], 'summary': False}}
            rnd.round_number, rnd.last_round = rnum, last
            rnd.raw_context = {'instructions': 'sys', 'messages': messages, 'tools': []}
            rnd.unkept, rnd.built = messages, len(messages)
            return rnd

        img = lambda c, n=10: [{'media_type': 'image/png', 'data': c * n}]

        with self.subTest('overflow_probe_images_allow_tools_and_no_mutation'):
            seen = []
            def req(ctx, *, allow_tools=True, **opts):
                n = sum(len(m.get('images', ())) for m in ctx['messages'])
                seen.append((allow_tools, n))
                if n or not allow_tools:
                    raise DiagnosticDenied('model-context-limit')
                return {}, 10, 10
            rnd = _round(_ProbeBroker(SimpleNamespace(endpoint={'context_tokens': 100}, request=req),
                                      turn=img('a', 200), workspace=img('b', 200), mutate=True),
                         [{'role': 'user', 'content': 'hi'}])
            self.assertIs(rnd.check_overflow_and_fit_context(), model_broker._REBUILD)
            self.assertEqual(seen, [(False, 2)])
            self.assertNotIn('images', rnd.raw_context['messages'][0])

        with self.subTest('overflow_probe_reads_a_call_to_the_reserved_tool'):
            # The check gets the names that the request gets, or it could not read this history and saw no overflow.
            from .anthropic_model import AnthropicProfileV2
            profile = AnthropicProfileV2(context_tokens=65_536)
            profile.endpoint, call = {'context_tokens': 65_536}, str(uuid4())
            broker = _ProbeBroker(profile)
            broker.assistant = None
            rnd = _round(broker, [
                {'role': 'user', 'content': 'x' * 60_000}, {'role': 'user', 'content': 'x' * 60_000},
                {'role': 'assistant', 'tool_calls': [{'id': call, 'type': 'function', 'function': {
                    'name': model_broker.UNAVAILABLE_TOOL, 'arguments': {}}}]},
                {'role': 'tool', 'tool_call_id': call, 'name': model_broker.UNAVAILABLE_TOOL, 'content': 'No.'}], 2, 8)
            self.assertIs(rnd.check_overflow_and_fit_context(), model_broker._REBUILD)

        with self.subTest('overflow_probe_defers_each_image_error_independently'):
            for label, kw, want in (
                ('turn', {'turn_err': ProviderDenied('no'), 'workspace': img('b')}, 1),
                ('workspace', {'ws_err': ProviderDenied('no'), 'turn': img('a')}, 1),
            ):
                seen = []
                def req(ctx, *, allow_tools=True, _seen=seen, **opts):
                    _seen.append((allow_tools, sum(len(m.get('images', ())) for m in ctx['messages'])))
                    return {}, 10, 10
                rnd = _round(_ProbeBroker(SimpleNamespace(endpoint={'context_tokens': 100}, request=req), **kw),
                             [{'role': 'user', 'content': 'hi'}], 1, 8)
                self.assertIsNone(rnd.check_overflow_and_fit_context(), label)
                self.assertEqual(seen, [(True, want)] * 2, label)

        with self.subTest('overflow_probe_fits_once_and_preserves_images'):
            seen_imgs = []
            def req(ctx, *, allow_tools=True, **opts):
                seen_imgs.append(sum(len(m.get('images', ())) for m in ctx['messages']))
                if sum(len(str(m.get('content', ''))) for m in ctx['messages']) > 600:
                    raise DiagnosticDenied('model-context-limit')
                return {}, 10, 10
            broker = _ProbeBroker(SimpleNamespace(endpoint={'context_tokens': 100}, request=req), workspace=img('a'))
            broker._forced_compaction = ('turn', 'm1')
            rnd = _round(broker, [{'role': 'user', 'content': 'hi'},
                                  {'role': 'tool', 'name': 'read', 'tool_call_id': 'c1', 'content': 'x' * 1200}], 2, 8)
            self.assertIsNone(rnd.check_overflow_and_fit_context())
            self.assertEqual(broker.image_calls, 1)
            self.assertTrue(all(n == 1 for n in seen_imgs))
            self.assertTrue(broker.hidden_context.get(2, {}).get('fitted'))
            self.assertNotIn('images', rnd.raw_context['messages'][-1])
            # A failed turn-start compaction also skips _REBUILD on overflow so it does not trigger a second call.
            failed_broker = _ProbeBroker(SimpleNamespace(endpoint={'context_tokens': 100}, request=req))
            failed_broker.compaction_outcome = 'failed'
            failed_rnd = _round(failed_broker, [{'role': 'user', 'content': 'hi'},
                                                {'role': 'tool', 'name': 'read', 'tool_call_id': 'c1',
                                                 'content': 'x' * 1200}], 2, 8)
            self.assertIsNone(failed_rnd.check_overflow_and_fit_context())
            self.assertIsNone(failed_broker._forced_compaction)

        with self.subTest('overflows_forwards_allow_tools_without_clobbering_options'):
            calls = []
            broker = _ProbeBroker(SimpleNamespace(request=lambda c, *, allow_tools=True, **o: (calls.append((allow_tools, o)), ({}, 10, 10))[1]))
            self.assertFalse(broker._overflows({'messages': []}, {'measured': (8, 9)}, allow_tools=False))
            self.assertFalse(broker._overflows({'messages': []}, {'allow_tools': False}, allow_tools=True))
            self.assertEqual(calls, [(False, {'measured': (8, 9)}), (False, {})])


# --- Merged from workspaces/test_model_rpc_diagnostics.py ---

class ModelRPCDiagnosticTests(TestCase):


    def test_success_is_returned_unchanged_and_record_list_stays_bounded(self):
        calls = [{} for _ in range(256)]
        value = {'private-result': 'PRIVATE'}
        with mock.patch('scripts.published_model_worker.rpc', return_value=value) as remote:
            result = measured_host_call({'socket': '/unused', 'uid': 1},
                                        {'action': 'agent.context'}, role='content', calls=calls,
                                        calls_lock=threading.Lock())
        self.assertIs(result, value)
        self.assertEqual(len(calls), 256)
        self.assertEqual(calls[-1]['status'], 'completed')
        self.assertNotIn('PRIVATE', json.dumps(calls))
        self.assertEqual(remote.call_count, 1)
        self.assertIn('response_limit', remote.call_args.kwargs)
        child = SimpleNamespace(
            tool_routing_reasons=['alias-resolved'], argument_refusals=[{'tool': 'terminal'}],
            follow_through_corrections=[{'round': 2, 'kind': 'stopped_early'}], follow_through_count=1,
            ending_checks=[{'round': 2, 'verdict': 'not_finished'}],
            provider_retries=[{'round': 2, 'status': 503}],
            trajectory_facts={'tool_calls': 2, 'tool_errors': 1, 'tool_errors_unrecovered': 1,
                              'repeated_tool_calls': 1},
            correction_limit_reached=2, correction_limit_final_round=3,
            hidden_context={2: {'round': 2, 'cleared': 1, 'condensed': 2, 'window_dropped': 0}},
            repeat_stop={'round': 3, 'rounds': 3},
            round_timings=[{'round': 2, 'provider_seconds': 1.2, 'review_seconds': 0.0,
                            'alignment_seconds': 0.0, 'host_seconds': 0.1}],
            reply_observations=[{'round': 2, 'provider_text_bytes': 12, 'decoded_text_bytes': 12,
                                 'broker_text_bytes': 12, 'finish_reason': 'stop'}],
            last_failure={'code': 'provider_rate_limit', 'stage': 'stream'},
            last_review_failure={'type': 'TimeoutError', 'frames': []},
            last_diagnostic=diagnostic('provider-rate-limit'),
        )
        parent = SimpleNamespace(
            tool_routing_reasons=[], argument_refusals=[], follow_through_corrections=[],
            follow_through_count=0, ending_checks=[], provider_retries=[],
            trajectory_facts={'tool_calls': 1, 'tool_errors': 0, 'tool_errors_unrecovered': 0,
                              'repeated_tool_calls': 0},
            hidden_context={}, repeat_stop=None,
            _delegations={
                ('call-b', 1): {'refused': True, 'refusal_reason': 'blocked-tool'},
                ('call-a', 0): {'broker': child, 'refused': False},
            },
        )
        self.assertEqual(broker_diagnostics(parent)['trajectory_facts']['tool_calls'], 1)
        rolled = delegated_diagnostics(parent)
        self.assertEqual(len(rolled), 2)
        self.assertEqual((rolled[0]['delegation'], rolled[0]['task'], rolled[0]['refused']), (0, 0, False))
        self.assertEqual(rolled[0]['round_timings'], child.round_timings)
        self.assertEqual(rolled[0]['provider_retries'], child.provider_retries)
        self.assertEqual(rolled[0]['ending_checks'], child.ending_checks)
        self.assertEqual(rolled[0]['trajectory_facts'], child.trajectory_facts)
        self.assertEqual((rolled[0]['tool_results_cleared'], rolled[0]['context_window_dropped']), (3, 0))
        self.assertEqual(rolled[0]['diagnostic']['code'], 'provider-rate-limit')
        self.assertEqual(rolled[1], {'delegation': 1, 'task': 1, 'refused': True, 'refusal_reason': 'blocked-tool'})
        self.assertEqual(delegated_diagnostics(SimpleNamespace(_delegations={})), [])

    def test_untrusted_metadata_is_not_copied_into_diagnostic(self):
        error = ProviderDenied('PRIVATE')
        error.rpc_phase = error.rpc_error_class = 'PRIVATE'
        calls = []
        with mock.patch('scripts.published_model_worker.rpc', side_effect=error):
            with self.assertRaises(ProviderDenied):
                measured_host_call({'socket': '/unused', 'uid': 1}, {'action': 'PRIVATE'},
                                   role='PRIVATE', calls=calls, calls_lock=threading.Lock())
        self.assertNotIn('PRIVATE', json.dumps(calls))
        self.assertEqual(calls[0]['phase'], 'unknown')
        self.assertEqual(calls[0]['error_class'], 'Exception')
        child = SimpleNamespace(
            tool_routing_reasons=[], argument_refusals=[], follow_through_corrections=[],
            follow_through_count=0, ending_checks=[], provider_retries=[],
            trajectory_facts={}, hidden_context={}, repeat_stop=None,
            round_timings=[], reply_observations=[],
            last_failure=None, last_review_failure=None, last_diagnostic={'code': 'PRIVATE'},
        )
        rolled = delegated_diagnostics(SimpleNamespace(_delegations={
            ('PRIVATE-call-id', 0): {'broker': child, 'refused': True, 'refusal_reason': 'PRIVATE'},
        }))
        self.assertNotIn('PRIVATE', json.dumps(rolled))
        self.assertNotIn('refusal_reason', rolled[0])
        self.assertEqual(rolled[0]['diagnostic'], diagnostic('turn-failed'))
