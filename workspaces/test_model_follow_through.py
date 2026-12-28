"""A bounded behavior correction preserves the existing model authority and accounting."""
import json
from .firecracker import ProviderDenied
from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from testing.model_broker_v2_fixture import (
    ModelBrokerV2Fixture, BatchTransport, completed, text_event, tool_event)
from .job_spend import JobSpend
from .model_prices import MICRO, RATE_FIELDS
from .completion_policy import (
    CONTINUE_SAME_REQUEST, CORRECTION, ENDING_CHECK_OPEN, SILENT_FAILURE_CORRECTION, SILENT_RETRY_CORRECTION)

# ADR 0250: a tool call written as text is the one answer shape that still takes a correction.
TOOL_TEXT = '<tool_call>\n<function=fetch>\n</function>\n</tool_call>'
COMBINED_READ_PROMPT = (
    'Please run a fresh read-only connector check after the restart: read one individual calendar event '
    'from October 16–23 and one recent unread email, then give one short sentence about each with a '
    'citation. Do not change any mail, event, or read status.')
CALENDAR_SOURCE = 'calendar:event/synthetic_20261016@updated/2026-10-16T10:00:00.123Z'
MAIL_SOURCE = 'gmail:message/synthetic@history/9'
COMBINED_READ_ANSWER = (f'Calendar: Synthetic meeting. cite{CALENDAR_SOURCE}\n'
                        f'Email: Synthetic notice. cite{MAIL_SOURCE}')


class RepeatedProseTests(TestCase):
    def test_repeated_prose_is_detected_across_arbitrary_stream_chunks(self):
        from .model_follow_through import RepeatedProse
        text = 'Next report at 5pm.\n' + 'Standing by.\n\n' * 20
        for size in (1, 7, 10000):
            detector = RepeatedProse('change the schedule to every 5 minutes')
            self.assertTrue(any(detector.feed(text[i:i + size]) for i in range(0, len(text), size)))


class FollowThroughTests(ModelBrokerV2Fixture):

    async def test_combined_connector_reads_complete_without_a_write_correction(self):
        self.prefix['messages'] = [{'role': 'user', 'content': COMBINED_READ_PROMPT}]
        reads = ('connector.calendar.list', 'connector.mail.search',
                 'connector.calendar.read', 'connector.mail.read')
        calls = []

        def execute(grant, request, call):
            calls.append(call['name'])
            return json.dumps({'outcome': 'read', 'untrusted': True, 'truncated': False,
                               'fields': {'summary': 'Synthetic content'}})

        host_tools = {name: {'declaration': self.declaration(name), 'execute': execute}
                      for name in (*reads, 'connector.calendar.write')}
        transport = BatchTransport([
            completed(*(tool_event(str(uuid4()), name, sequence=i) for i, name in enumerate(reads))),
            completed(text_event(COMBINED_READ_ANSWER)),
        ])
        broker = self.broker(transport, host_tools=host_tools)
        self.assertEqual((await broker.respond_v2('trusted', self.request()))['outcome'], 'tool_results_required')
        # A mid-turn steering note injected before a subsequent round reaches its messages without changing instructions.
        self.steering = [{'sequence': 0, 'text': 'Keep it brief.', 'spoken': True}]
        result = await broker.respond_v2('trusted', self.request(2), deliver=self.deliver)
        self.assertEqual(result['outcome'], 'completed', broker.follow_through_corrections)
        self.assertEqual(calls, list(reads))
        self.assertEqual(broker.follow_through_corrections, [])
        self.assertEqual(self.content_outcomes, ['completed'])
        self.assertEqual(''.join(text for _, text in self.chunks), COMBINED_READ_ANSWER)
        self.assertEqual(len(transport.calls), 2)
        round1_ctx = transport.calls[0][0]['context']
        round2_ctx = transport.calls[1][0]['context']
        self.assertEqual(round1_ctx['instructions'].replace('round 1 of 8.', 'round 2 of 8.'),
                         round2_ctx['instructions'])
        from .connector_completion import SPOKEN_NOTE
        steering_msg = round2_ctx['messages'][-2]
        self.assertEqual(steering_msg['role'], 'user')
        self.assertIn('<member_steering>\nKeep it brief.\n</member_steering>', steering_msg['content'])
        self.assertIn(SPOKEN_NOTE, steering_msg['content'])
        self.assertIn('<platform_runtime>', round2_ctx['messages'][-1]['content'])


    async def test_runaway_correction_stops_without_replaying_or_confirming_action(self):
        self.prefix['messages'] = [{'role': 'user', 'content': 'change the schedule to every 5 minutes'}]
        transport = BatchTransport([completed(text_event(TOOL_TEXT)),
                                    completed(*[text_event('Standing by.\n', sequence=i) for i in range(40)])])
        broker = self.broker(transport)
        # No fixed cap by default; the progress rule and the guards below end a runaway turn.
        from .model_protocol import MAX_ROUNDS
        self.assertEqual(broker.correction_limit, MAX_ROUNDS)
        tools = [self.declaration()]
        first = await broker.respond_v2('trusted', self.request(tools=tools))
        self.assertEqual(first['outcome'], 'continuation_required')
        second = await broker.respond_v2('trusted', self.request(2, tools=tools))
        self.assertEqual(second['outcome'], 'unknown')
        self.assertEqual(broker.last_diagnostic['code'], 'model-output-repeated')
        self.assertEqual(self.content_outcomes, ['failed'])
        self.assertEqual(len(transport.calls), 2)
        row = self.ledger_db.execute('SELECT state,usage,charged,observation_end-observation_start FROM rounds WHERE round_number=2').fetchone()
        self.assertEqual(tuple(row), ('unknown', None, None, 15))

    async def test_explicit_execution_correction_reaches_real_remote_profile(self):
        from .model_protocol import MAX_ROUNDS
        from .remote_llama import RemoteLlamaProfileV2
        # The default remote model's family takes the platform round maximum;
        # the published worker sizes its ledger the same way.
        self.ledger = self.model_ledger(attempts=MAX_ROUNDS + 2)
        self.prefix['messages'] = [{'role': 'user', 'content': 'Create a file on disk.'}]
        call_id, run_id = str(uuid4()), str(uuid4())
        transport = BatchTransport([completed(text_event(TOOL_TEXT)),
                                    completed(tool_event(call_id)),
                                    completed(text_event('Created and checked.')),
                                    completed(text_event('NOT FINISHED: run the file once')),
                                    completed(tool_event(run_id)),
                                    completed(text_event('Ran it.')),
                                    completed(text_event('NOT FINISHED: show the output')),
                                    completed(text_event('I will show the output next.')),
                                    completed(text_event('NOT FINISHED: show the output')),
                                    completed(text_event('Created, checked and ran it once: it prints 42.'))])
        # With the model check on, a host call without tools decides whether the turn is finished.
        profile = RemoteLlamaProfileV2()
        profile.endpoint = {'check_ending': True}
        admitted = self.grant['message']

        def node_policy(grant, metadata):
            # As the node policy, which compares every grant field with the run's admission.
            if grant['message'] != admitted:
                raise ProviderDenied('Model node admission changed.')
            return self.policy_context(grant, metadata)
        broker = self.broker(transport, profile=profile, policy_adapter=node_policy)
        broker.job_spend = JobSpend(20_000_000, self.ledger, self.grant, lambda: dict.fromkeys(RATE_FIELDS, MICRO))
        broker._goal_run, costs = True, []
        broker.note_session = SimpleNamespace(goal_cost=lambda grant, cost: costs.append(cost))
        tools = [self.declaration()]
        first = await broker.respond_v2('trusted', self.request(tools=tools))
        self.assertEqual(first['outcome'], 'continuation_required')
        second = await broker.respond_v2('trusted', self.request(2, tools=tools))
        self.assertEqual(second['outcome'], 'tool_results_required')
        # A host line continues the request; a copy of the request read as a new one. The correction follows it at
        # the end of the request, so the system text stays the same.
        self.assertEqual(transport.calls[1][0]['messages'][-2],
                         {'role': 'user', 'content': CONTINUE_SAME_REQUEST + '\n\n' + CORRECTION.lstrip()})
        self.assertEqual(transport.calls[1][0]['messages'][0], transport.calls[0][0]['messages'][0])
        self.assertEqual(transport.calls[0][0]['tool_choice'], 'auto')
        self.assertEqual(transport.calls[1][0]['tool_choice'], 'required')
        third = await broker.respond_v2('trusted', self.request(3, tools=tools, segment=[{
            'role': 'tool', 'tool_call_id': call_id, 'name': 'terminal', 'content': 'verified'}]))
        self.assertEqual(third['outcome'], 'continuation_required')
        self.assertEqual(transport.calls[2][0]['tool_choice'], 'auto')
        self.assertEqual(transport.calls[2][0]['messages'][-2]['role'], 'tool')
        check = transport.calls[3][0]
        self.assertEqual((check.get('tools') or [], check['messages'][0]['role']), ([], 'system'))
        # Room to think before the one-line verdict: a model that used up 64 tokens gave none.
        self.assertEqual(check['max_tokens'], 1024)
        self.assertIn('Tools called in this turn: terminal (ok)', check['messages'][-1]['content'])
        self.assertIn('Assistant answer:\nCreated and checked.', check['messages'][-1]['content'])
        # Compact outcome helper reports failed and empty results distinctly for the ending checker.
        from .model_broker import _ending_check_tool_summary
        self.assertEqual(
            _ending_check_tool_summary([
                {'record': {'type': 'tool_call', 'id': 'c1', 'name': 'mail.search'}},
                {'record': {'type': 'tool_result', 'tool_call_id': 'c1', 'name': 'mail.search', 'content': '{"items": []}'}},
                {'record': {'type': 'tool_call', 'id': 'c2', 'name': 'terminal'}},
                {'record': {'type': 'tool_result', 'tool_call_id': 'c2', 'name': 'terminal', 'content': '{"exit_code": 1, "error": "boom"}'}},
            ]),
            'mail.search (empty), terminal (failed)',
        )
        self.assertEqual(broker.ending_checks, [{'round': 3, 'verdict': 'not_finished'}])
        fourth = await broker.respond_v2('trusted', self.request(4, tools=tools))
        self.assertEqual(fourth['outcome'], 'tool_results_required')
        self.assertIn(ENDING_CHECK_OPEN.format(step='run the file once'), json.dumps(transport.calls[4][0]))
        # Qwen 3.8, live run: a stop after the correction and more tool work is checked again.
        fifth = await broker.respond_v2('trusted', self.request(5, tools=tools, segment=[{
            'role': 'tool', 'tool_call_id': run_id, 'name': 'terminal', 'content': '42'}]))
        self.assertEqual(fifth['outcome'], 'continuation_required')
        self.assertEqual(broker.ending_checks, [{'round': 3, 'verdict': 'not_finished'},
                                                {'round': 5, 'verdict': 'not_finished'}])
        # Haiku 5.5, live run, 8 corrections: the model sets no correction limit, so after three
        # corrections a stop is checked once more and, unfinished, gets the final answer round without tools.
        sixth = await broker.respond_v2('trusted', self.request(6, tools=tools))
        self.assertEqual(sixth['outcome'], 'continuation_required')
        self.assertIn(ENDING_CHECK_OPEN.format(step='show the output'), json.dumps(transport.calls[7][0]))
        # ADR 0316: a job's spend counts its three ending checks.
        self.assertEqual(sum(side for _, side in self.ledger.turn_costs(self.grant, None)), 33)
        seventh = await broker.respond_v2('trusted', self.request(7, tools=tools))
        self.assertEqual(seventh['outcome'], 'completed')
        # A goal's run gives its cost once, before its last round settles, and it is what the ledger then holds.
        self.assertEqual(costs, [sum(own + side for own, side in self.ledger.turn_costs(self.grant, None))])
        self.assertIn('Goal run:', transport.calls[0][0]['messages'][0]['content'])
        self.assertFalse(transport.calls[9][0].get('tools'))
        self.assertEqual((len(transport.calls), broker.follow_through_count, broker.correction_limit_reached),
                         (10, 3, 6))


    async def test_a_scheduled_run_with_a_failed_step_is_asked_for_its_report_before_it_ends(self):
        # ADR 0313 amendment: the marker for nothing to report never hides a failed step of an unattended run.
        call_id, other_id, tools = str(uuid4()), str(uuid4()), [self.declaration()]
        self.scheduled_turn = True
        transport = BatchTransport([completed(tool_event(call_id)), completed(text_event('[SILENT]')),
                                    completed(tool_event(other_id, arguments={'command': 'ls'})),
                                    completed(text_event('[SILENT]')),
                                    completed(text_event('[SILENT]'))])
        broker = self.broker(transport)
        await broker.respond_v2('trusted', self.request(tools=tools))
        silent = await broker.respond_v2('trusted', self.request(2, tools=tools, segment=[{
            'role': 'tool', 'tool_call_id': call_id, 'name': 'terminal', 'content': '{"exit_code": 1, "output": ""}'}]))
        self.assertEqual(silent['outcome'], 'continuation_required')
        self.assertEqual([item['kind'] for item in broker.follow_through_corrections], ['silent_after_failure'])
        listed = await broker.respond_v2('trusted', self.request(3, tools=tools))
        self.assertEqual(listed['outcome'], 'tool_results_required')
        # Other work of the same tool does not settle the failed step: the model is asked about it once.
        silent = await broker.respond_v2('trusted', self.request(4, tools=tools, segment=[{
            'role': 'tool', 'tool_call_id': other_id, 'name': 'terminal', 'content': '{"exit_code": 0, "output": ""}'}]))
        self.assertEqual(silent['outcome'], 'continuation_required')
        self.assertEqual(broker.follow_through_corrections[-1]['kind'], 'silent_after_retry')
        # Its second silent answer confirms that the step is done, so the run ends quietly.
        confirmed = await broker.respond_v2('trusted', self.request(5, tools=tools))
        self.assertEqual(confirmed['outcome'], 'completed')
        self.assertIn(json.dumps(SILENT_RETRY_CORRECTION)[1:-1], json.dumps(transport.calls[4][0]))
        self.assertIn(json.dumps(SILENT_FAILURE_CORRECTION)[1:-1], json.dumps(transport.calls[2][0]))
        self.assertEqual((self.content_outcomes, self.content_flags[-1]['set_aside']), (['completed'], 2))

    async def test_a_repeated_tool_call_as_text_fails_without_third_attempt(self):
        transport = BatchTransport([completed(text_event(TOOL_TEXT)), completed(text_event(TOOL_TEXT))])
        broker = self.broker(transport)
        await broker.respond_v2('trusted', self.request(tools=[self.declaration()]))
        result = await broker.respond_v2('trusted', self.request(2, tools=[self.declaration()]))
        self.assertEqual(result['outcome'], 'failed')
        self.assertEqual(self.content_outcomes, ['failed'])
        self.assertEqual(broker.last_failure['code'], 'action_not_completed')
        self.assertEqual(broker.last_failure['kind'], 'tool_call_as_text')
        self.assertEqual(broker.last_diagnostic['code'], 'action-not-completed')
        self.assertEqual((await broker.respond_v2('trusted',
            self.request(3, tools=[self.declaration()])))['outcome'], 'denied')
        self.assertEqual(len(transport.calls), 2)


    async def test_supplied_note_review_finishes_without_an_unrelated_calendar_read(self):
        self.prefix['messages'] = [{'role': 'user', 'content':
            'Review these supplied notes for the week and plan next week. Working hours are unknown.'}]
        answer = ('Ada is at risk and Ben is waiting. '
                  'No calendar, task store, or message source was consulted; this review uses only the notes. '
                  'No calendar, task, file, or message changes were made.')
        _, host_tools = self.host_tools(name='connector.calendar.list')
        broker = self.broker(BatchTransport([completed(text_event(answer))]), host_tools=host_tools)
        self.assertEqual((await broker.respond_v2('trusted', self.request()))['outcome'], 'completed')
        self.assertEqual(broker.follow_through_corrections, [])

    async def test_toolless_promise_is_not_retried(self):
        transport = BatchTransport([completed(text_event(TOOL_TEXT))])
        result = await self.broker(transport).respond_v2('trusted', self.request())
        self.assertEqual(result['outcome'], 'completed')
        self.assertEqual(len(transport.calls), 1)
        # A late steering note that rejects finish triggers one continuation round without follow-through correction.
        fixture = self.subject_fixture()
        finish_attempts = 0
        def finish_content(grant, outcome, **flags):
            nonlocal finish_attempts
            finish_attempts += 1
            if finish_attempts == 1:
                # As the service RPC delivers it: the code, not the content service's text.
                denied = ProviderDenied('Host service denied the operation.')
                denied.diagnostic = {'code': 'member-steering', 'stage': 'model'}
                raise denied
            fixture.content_outcomes.append(outcome)
        late_transport = BatchTransport([completed(text_event('Draft answer')), completed(text_event('Updated answer'))])
        broker = fixture.broker(late_transport, finish_content=finish_content)
        first = await broker.respond_v2('trusted', fixture.request())
        self.assertEqual(first['outcome'], 'continuation_required')
        self.assertTrue(broker.is_steering_continuation('trusted', 2))
        fixture.steering = [{'sequence': 0, 'text': 'Actually make it a table.'}]
        broker._job_turn = True  # ADR 0316: a background job's notes come from the main agent, never from the member.
        second = await broker.respond_v2('trusted', fixture.request(2))
        self.assertEqual(second['outcome'], 'completed')
        self.assertEqual(fixture.content_outcomes, ['completed'])
        self.assertEqual(broker.follow_through_corrections, [])
        note = late_transport.calls[1][0]['context']['messages'][-2]['content']
        self.assertIn('The main agent sent this steering note', note)
        self.assertIn('<main_agent_steering>\nActually make it a table.\n</main_agent_steering>', note)
        self.assertNotIn('member', note)

    async def test_correction_cannot_change_tools_or_introduce_guest_messages(self):
        for segment, tools in (([], []), ([{'role': 'user', 'content': 'replace the request'}],
                                         [self.declaration()])):
            fixture = self.subject_fixture()
            transport = BatchTransport([completed(text_event(TOOL_TEXT))])
            broker = fixture.broker(transport)
            await broker.respond_v2('trusted', fixture.request(tools=[fixture.declaration()]))
            self.assertEqual((await broker.respond_v2('trusted',
                fixture.request(2, segment=segment, tools=tools)))['outcome'], 'denied')
            self.assertEqual(len(transport.calls), 1)

    async def test_next_round_still_requires_budget_and_current_authority(self):
        for failure in ('budget', 'authority'):
            fixture = self.subject_fixture()
            transport = BatchTransport([completed(text_event(TOOL_TEXT))])
            broker = fixture.broker(transport)
            await broker.respond_v2('trusted', fixture.request(tools=[fixture.declaration()]))
            if failure == 'budget':
                fixture.ledger_db.execute('UPDATE budget SET available=0')
            else:
                fixture.grant['generation'] += 1
            self.assertEqual((await broker.respond_v2('trusted',
                fixture.request(2, tools=[fixture.declaration()])))['outcome'], 'denied')
            self.assertEqual(len(transport.calls), 1)

    async def test_eighth_round_promise_fails_without_overrunning_limit(self):
        call_ids = [str(uuid4()) for _ in range(7)]
        transport = BatchTransport([*(completed(tool_event(call)) for call in call_ids),
                                    completed(text_event(TOOL_TEXT))])
        broker = self.broker(transport)
        for number in range(1, 9):
            segment = [] if number == 1 else [{'role': 'tool',
                'tool_call_id': call_ids[number-2], 'name': 'terminal', 'content': f'ok {number}'}]  # Not repeats
            result = await broker.respond_v2('trusted', self.request(
                number, segment=segment, tools=[self.declaration()]))
        self.assertEqual(result['outcome'], 'failed')
        self.assertEqual(len(transport.calls), 8)
        self.assertEqual(self.content_outcomes, ['failed'])

    async def test_incomplete_provider_response_never_requests_correction(self):
        transport = BatchTransport([[text_event(TOOL_TEXT)]])
        result = await self.broker(transport).respond_v2('trusted', self.request(tools=[self.declaration()]))
        self.assertEqual(result['outcome'], 'unknown')
        self.assertEqual(len(transport.calls), 1)


class FruitlessRoundsTests(ModelBrokerV2Fixture):
    async def test_four_rounds_of_refused_network_calls_end_the_turn_with_a_named_failure(self):
        """2026-09-19: a whois-and-DNS turn against a host off the allow list
        ran seven rounds and five minutes to nothing. Four consecutive
        rounds whose every tool result failed the same way end the turn with
        a failure that names the cause (three cut the harness's curl_failure
        case short of its own report); a round with one success resets."""
        calls = [str(uuid4()) for _ in range(5)]
        transport = BatchTransport([completed(tool_event(c)) for c in calls])
        broker = self.broker(transport)
        tools = [self.declaration()]
        refused = 'curl: (6) Could not resolve host: openworkagent.ai'
        self.assertEqual((await broker.respond_v2('trusted', self.request(tools=tools)))['outcome'],
                         'tool_results_required')
        for round_number, call_id in ((2, calls[0]), (3, calls[1]), (4, calls[2])):
            result = await broker.respond_v2('trusted', self.request(round_number, tools=tools, segment=[{
                'role': 'tool', 'tool_call_id': call_id, 'name': 'terminal', 'content': refused}]))
            self.assertEqual(result['outcome'], 'tool_results_required')
        result = await broker.respond_v2('trusted', self.request(5, tools=tools, segment=[{
            'role': 'tool', 'tool_call_id': calls[3], 'name': 'terminal', 'content': refused}]))
        self.assertEqual(result['outcome'], 'denied')
        self.assertEqual(broker.last_diagnostic['code'], 'network-refused-repeated')
        self.assertEqual(broker.last_failure['code'], 'fruitless_rounds')
        self.assertEqual(len(transport.calls), 4)  # no fifth provider round, nothing reserved
        self.assertEqual(self.content_outcomes, [])  # the host records the failed turn, as for any denial
        with self.subTest('four_shell_true_noop_rounds_force_final_round'):
            from .model_broker import SHELL_NOOP_FINAL_NOTICE
            self.grant = {**self.grant, 'run': str(uuid4()), 'message': str(uuid4())}
            self.records = []
            self.chunks = []
            self.content_outcomes = []
            self.content_flags = []
            self.delivered = []
            tools = [self.declaration('terminal')]
            call_ids = [str(uuid4()) for _ in range(4)]
            noop_transport = BatchTransport([
                *(completed(tool_event(cid, 'terminal', {'command': cmd}))
                  for cid, cmd in zip(call_ids, ('true', ' true ', 'TRUE', 'true'))),
                completed(text_event('Stopped after no-ops.')),
            ])
            noop_broker = self.broker(noop_transport)
            for round_number in range(1, 5):
                segment = [] if round_number == 1 else [{
                    'role': 'tool', 'tool_call_id': call_ids[round_number - 2],
                    'name': 'terminal', 'content': f'tick-{round_number}',
                }]
                res = await noop_broker.respond_v2('trusted', self.request(round_number, tools=tools, segment=segment))
                self.assertEqual(res['outcome'], 'tool_results_required')
            final = await noop_broker.respond_v2('trusted', self.request(5, tools=tools, segment=[{
                'role': 'tool', 'tool_call_id': call_ids[3], 'name': 'terminal', 'content': 'tick-5',
            }]))
            self.assertEqual(final['outcome'], 'completed')
            self.assertFalse(noop_transport.calls[4][0]['allow_tools'])
            self.assertIn(SHELL_NOOP_FINAL_NOTICE.format(count=4), noop_transport.calls[4][0]['context']['messages'][-1]['content'])
            self.assertEqual(noop_broker.repeat_stop, {'round': 5, 'rounds': 4, 'tool': 'terminal', 'reason': 'shell_noop'})

    def test_a_command_that_exits_zero_is_not_a_failure_whatever_it_prints(self):
        from .hermes_guidance import untrusted_wrapped
        from .model_broker import (
            READ_SEARCH_TOOLS,
            fruitless_rounds,
            repeated_call_rounds,
            repeated_work_rounds,
            shell_noop_rounds,
            tool_result_failure,
        )
        shown = json.dumps({'output': 'curl: (6) Could not resolve host: x.invalid\nCURL_FAILURE_OK', 'exit_code': 0})
        failed = json.dumps({'output': 'curl: (6) Could not resolve host: x.invalid', 'exit_code': 6})
        self.assertIsNone(tool_result_failure(shown))
        self.assertEqual(tool_result_failure(failed), 'network')
        self.assertEqual(tool_result_failure(json.dumps({'output': 'Permission denied', 'exit_code': 1})), 'tool')
        record = lambda r, text: {'round': r, 'origin': 'guest-declared',
                                  'record': {'type': 'tool_result', 'tool_call_id': 'c', 'name': 'terminal', 'content': text}}
        self.assertEqual(fruitless_rounds([record(r, shown) for r in range(1, 6)]), (0, None))
        self.assertEqual(fruitless_rounds([record(r, failed) for r in range(1, 6)]), (5, 'network'))

        wrap_call = lambda round_number, call_id, name, arguments: {
            'round': round_number, 'origin': 'host-observed', 'record': {
                'type': 'tool_call', 'id': call_id, 'name': name, 'arguments': arguments}}
        wrap_result = lambda round_number, call_id, name, content, origin='guest-declared': {
            'round': round_number, 'origin': origin, 'record': {
                'type': 'tool_result', 'tool_call_id': call_id, 'name': name, 'content': content}}

        with self.subTest('read_search_tools_guardrails'):
            raw_log = 'stderr: Permission denied\nNo such file or directory\nConnection refused'
            for tool in sorted(READ_SEARCH_TOOLS):
                self.assertIsNone(tool_result_failure(raw_log, name=tool))
                self.assertIsNone(tool_result_failure(json.dumps({'success': True, 'content': raw_log}), name=tool))
                self.assertEqual(
                    tool_result_failure(json.dumps({'success': False, 'error': 'Permission denied'}), name=tool),
                    'tool',
                )
                self.assertEqual(
                    tool_result_failure(json.dumps({'error': 'Connection refused'}), name=tool),
                    'network',
                )
                self.assertEqual(
                    tool_result_failure(json.dumps({'exit_code': 2, 'output': 'No such file or directory'}), name=tool),
                    'tool',
                )
            # Plain-text read/search failure envelopes still count as fruitless.
            self.assertEqual(tool_result_failure('No such file or directory: /missing.txt', name='read_file'), 'tool')
            self.assertEqual(tool_result_failure('Error: Permission denied: /secret', name='read_file'), 'tool')
            # Large file starting with Error: is file content, not a read failure.
            self.assertIsNone(tool_result_failure('Error: No such file or directory\n' + 'x' * 600, name='read_file'))
            # Wrapped <untrusted_tool_result> JSON failure is unwrapped before parsing.
            wrapped_fail = (
                '<untrusted_tool_result source="read_file">\n'
                'The following content was retrieved from an external source.\n\n'
                f'{json.dumps({"success": False, "error": "Permission denied"})}\n'
                '</untrusted_tool_result>'
            )
            self.assertEqual(tool_result_failure(wrapped_fail, name='read_file'), 'tool')
            self.assertEqual(tool_result_failure(raw_log, name='terminal'), 'network')
            self.assertEqual(tool_result_failure('Permission denied', name='terminal'), 'tool')
            records = [wrap_result(r, f'c{r}', 'read_file', raw_log) for r in range(1, 6)]
            self.assertEqual(fruitless_rounds(records), (0, None))
            failed_reads = [
                wrap_result(r, f'c{r}', 'read_file', json.dumps({'success': False, 'error': 'Permission denied'}))
                for r in range(1, 5)
            ]
            self.assertEqual(fruitless_rounds(failed_reads), (4, 'tool'))

        with self.subTest('repeated_work_exempts_cleared_and_condensed_results'):
            same_args = {'path': '/run/workspace/home/report.txt'}
            big_output = 'line of output\n' * 30
            records = [
                wrap_call(1, 'c1', 'read_file', same_args),
                wrap_result(1, 'c1', 'read_file', big_output),
                wrap_call(2, 'c2', 'read_file', {'path': '/run/workspace/home/other.txt'}),
                wrap_result(2, 'c2', 'read_file', 'other'),
                wrap_call(3, 'c3', 'read_file', same_args),
                wrap_result(3, 'c3', 'read_file', big_output),
            ]
            self.assertEqual(repeated_work_rounds(records), 1)
            self.assertEqual(repeated_work_rounds(records, cleared_call_ids={'c1'}), 0)
            records_again = records + [
                wrap_call(4, 'c4', 'read_file', same_args),
                wrap_result(4, 'c4', 'read_file', big_output),
            ]
            self.assertEqual(repeated_work_rounds(records_again, cleared_call_ids={'c1'}), 1)
            cleared_placeholder = (
                '[Old tool output cleared to save context space: read_file, 500 characters. '
                'Call the tool again if you need it.]'
            )
            condensed_wrapped = untrusted_wrapped(
                'web_search',
                '[Old web_search result condensed to save context space; the full text is gone.]\n'
                '- title | https://example.com',
            )
            for placeholder in (cleared_placeholder, condensed_wrapped):
                r = [
                    wrap_call(1, 'p1', 'web_search', {'query': 'x'}),
                    wrap_result(1, 'p1', 'web_search', placeholder),
                    wrap_call(2, 'p2', 'web_search', {'query': 'x'}),
                    wrap_result(2, 'p2', 'web_search', placeholder),
                ]
                self.assertEqual(repeated_work_rounds(r), 0)

        with self.subTest('broker_track_cleared_keeps_only_current_turn'):
            from .model_broker import ModelBroker
            holder = SimpleNamespace(_cleared_tool_call_ids=(None, set()), _turn_key=lambda g: (g['run'], g['message']))
            cleared_placeholder = (
                '[Old tool output cleared to save context space: read_file, 500 characters. '
                'Call the tool again if you need it.]'
            )
            g1, g2 = {'run': 'r1', 'message': 'm1'}, {'run': 'r2', 'message': 'm2'}
            ModelBroker._track_cleared(holder, g1, [{'role': 'tool', 'tool_call_id': 'a1', 'content': cleared_placeholder}])
            self.assertEqual(ModelBroker._cleared_ids_for(holder, g1), {'a1'})
            ModelBroker._track_cleared(holder, g2, [{'role': 'tool', 'tool_call_id': 'b1', 'content': cleared_placeholder}])
            self.assertEqual(ModelBroker._cleared_ids_for(holder, g1), frozenset())
            self.assertEqual(ModelBroker._cleared_ids_for(holder, g2), {'b1'})

        with self.subTest('canonical_signature_and_shell_true_noop_sentinel'):
            records = [
                wrap_call(1, 'a1', 'tool_a', {'outer': {'b': 2, 'a': 1}}),
                wrap_call(1, 'b1', 'tool_b', json.dumps({'y': 9, 'x': 8})),
                wrap_call(2, 'b2', 'tool_b', {'x': 8, 'y': 9}),
                wrap_call(2, 'a2', 'tool_a', {'outer': {'a': 1, 'b': 2}}),
            ]
            self.assertEqual(repeated_call_rounds(records), 2)
            noop_records = [
                wrap_call(1, 't1', 'terminal', {'command': 'true'}),
                wrap_call(2, 't2', 'terminal', {'command': '  TRUE  '}),
                wrap_call(3, 't3', 'terminal.run', {'cmd': 'true'}),
                wrap_call(4, 't4', 'terminal', json.dumps({'command': 'true\n'})),
            ]
            self.assertEqual(repeated_call_rounds(noop_records), 4)
            self.assertEqual(shell_noop_rounds(noop_records), 4)
            mixed = noop_records + [wrap_call(5, 't5', 'terminal', {'command': 'true && echo hi'})]
            self.assertEqual(shell_noop_rounds(mixed), 0)
            self.assertEqual(shell_noop_rounds([wrap_call(1, 'e1', 'terminal', {'command': 'echo true'})]), 0)
