"""ADR 0131: the host wrap-up notice and the final round chosen by time."""
import json
from uuid import uuid4

from .model_broker import WRAPUP_NOTICE
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture, BatchTransport, completed, tool_event, text_event
from .model_protocol import DEFAULT_ROUNDS


def last_message(call):
    return call[0]['context']['messages'][-1]['content']


class PausedTurnTests(ModelBrokerV2Fixture):
    def paced_broker(self, replies, clock, **options):
        # A live grant renews; this one stays fresh up to the run deadline.
        self.grant['expires_at'] = self.grant['run_deadline'] - 1
        self.policy_expires_at = self.policy_reevaluate_at = float(self.grant['run_deadline'] - 1)
        _, tools = self.host_tools(name='connector.mail.read')
        transport = BatchTransport(replies)
        return self.broker(transport, host_tools=tools, wall=lambda: clock['now'], **options), transport


    async def test_the_time_notice_replaces_the_round_notice_and_comes_once(self):
        clock = {'now': 1000}
        broker, transport = self.paced_broker(
            # Each round reads another message: a repeated read would end the turn early.
            [completed(tool_event(str(uuid4()), 'connector.mail.read', {'message_id': f'm{n}'}))
             for n in range(DEFAULT_ROUNDS - 1)], clock)
        await broker.respond_v2('trusted', self.request(1), deliver=self.deliver)
        clock['now'] = 1105  # fifteen seconds left: under two projected rounds, over one
        for n in range(2, DEFAULT_ROUNDS):
            await broker.respond_v2('trusted', self.request(n), deliver=self.deliver)
        texts = [last_message(call) for call in transport.calls]
        time_notice = WRAPUP_NOTICE.format(limit='time limit')
        self.assertEqual([n + 1 for n, text in enumerate(texts) if time_notice in text], [2])
        self.assertFalse(any(WRAPUP_NOTICE.format(limit='round limit') in text for text in texts))
        self.assertEqual(self.ledger.turn_pacing(self.grant), (2, None))
        self.assertTrue(all(payload['allow_tools'] for payload, _ in transport.calls))
        # From the notice's round on, a stop that names the limit is not corrected; before it, it is.
        self.assertEqual([broker._pacing_noticed(self.grant, n, DEFAULT_ROUNDS, '', False) for n in (1, 2, 3)],
                         [False, True, True])
        # Each round's <platform_runtime> samples remaining time directly from the actual grant deadline,
        # reflecting tool wait immediately before the current round and any grant cap below presentation.run_limit.
        wall = {'now': 1000.0}
        self.grant.update({name: str(uuid4()) for name in ('run', 'message')})
        self.grant['run_deadline'] = 1300
        self.grant['expires_at'] = 1299
        self.policy_expires_at = self.policy_reevaluate_at = 1299.0
        self.records = []
        self.ledger = self.model_ledger()
        from .model_family import Presentation
        from testing.model_broker_v2_fixture import ToolProfile
        timed_profile = ToolProfile()
        timed_profile.presentation = Presentation('f', 1, max_rounds=DEFAULT_ROUNDS, run_seconds=600)

        _, tools = self.host_tools(name='connector.mail.read')
        timed_transport = BatchTransport([
            completed(tool_event(str(uuid4()), 'connector.mail.read', {'message_id': 't1'})),
            completed(text_event('Finished within budget.'))])
        timed_broker = self.broker(timed_transport, host_tools=tools, profile=timed_profile,
                                   wall=lambda: wall['now'])
        await timed_broker.respond_v2('trusted', self.request(1), deliver=self.deliver)
        # 20s first round + 250s tool wait before round 2, even across a reopened ledger: round 2
        # recovers the turn's 300s baseline from round 1's durable time_sample and sees 30s remaining.
        self.ledger.close()
        self.ledger = self.reopen_ledger()
        wall['now'] = 1270.0
        timed_broker = self.broker(timed_transport, host_tools=tools, profile=timed_profile,
                                   wall=lambda: wall['now'])
        await timed_broker.respond_v2('trusted', self.request(2), deliver=self.deliver)
        timed_texts = [last_message(call) for call in timed_transport.calls]
        self.assertNotIn('Turn time:', timed_texts[0])  # less than half of the time is used
        self.assertIn('Turn time: 270s elapsed of 300s (30s remaining).', timed_texts[1])


    async def test_three_rounds_of_empty_reads_bring_the_empty_reads_notice(self):
        # Iteration 580: Qwen repeated an empty Example mail read every round to its limit.
        from .model_broker import EMPTY_READS_NOTICE
        results = iter(['{"outcome":"empty"}'] * 3 + ['{"outcome":"read","fields":{"subject":"x"}}']
                       + ['{"outcome":"empty"}'] * 3)
        _, tools = self.host_tools(execute=lambda grant, request, call: next(results),
                                   name='connector.mail.read')
        transport = BatchTransport(
            [completed(tool_event(str(uuid4()), 'connector.mail.read', {})) for _ in range(DEFAULT_ROUNDS - 1)])
        self.grant['expires_at'] = self.grant['run_deadline'] - 1
        broker = self.broker(transport, host_tools=tools)
        for n in range(1, DEFAULT_ROUNDS):
            await broker.respond_v2('trusted', self.request(n), deliver=self.deliver)
        marked = [n + 1 for n, call in enumerate(transport.calls)
                  if '[Host notice: the reads of the last' in last_message(call)]
        # Rounds 1-3 empty: round 4 is told. Round 4's read finds something,
        # so the count restarts and round 7 is not yet told.
        self.assertEqual(marked, [4])
        self.assertIn(EMPTY_READS_NOTICE.format(count=3), last_message(transport.calls[3]))

    async def test_repeated_calls_bring_notices_and_repeated_work_ends_the_turn(self):
        # Iteration 583: Qwen made one identical read every round to its limit.
        from .model_broker import REPEATED_CALLS_NOTICE, REPEATED_WORK_FINAL_NOTICE, REPEATED_WORK_NOTICE
        _, tools = self.host_tools(execute=lambda grant, request, call: '{"outcome":"read","fields":{"subject":"x"}}',
                                   name='connector.mail.read')
        same = {'message_id': 'm1'}
        transport = BatchTransport(
            [completed(tool_event(str(uuid4()), 'connector.mail.read', same)) for _ in range(4)]
            + [completed(tool_event(str(uuid4()), 'connector.mail.read', {'message_id': f'm{n}'})) for n in range(2)])
        self.grant['expires_at'] = self.grant['run_deadline'] - 1
        broker = self.broker(transport, host_tools=tools)
        for n in range(1, 7):
            await broker.respond_v2('trusted', self.request(n), deliver=self.deliver)
        marked = [n + 1 for n, call in enumerate(transport.calls)
                  if '[Host notice: the last' in last_message(call) and 'same calls' in last_message(call)]
        # Rounds 1-3 identical: round 4 is told, round 5 (four identical) is
        # told again; round 6 follows a changed call and is not.
        self.assertEqual(marked, [4, 5])
        self.assertIn(REPEATED_CALLS_NOTICE.format(count=3), last_message(transport.calls[3]))
        # The repeated-calls notice already covers adjacent identical rounds.
        self.assertFalse(any('only repeated calls' in last_message(call) for call in transport.calls))
        self.assertTrue(all(payload['allow_tools'] for payload, _ in transport.calls))

        # A cycle (a, b, a, b, ...) never repeats the round before it, but from round 3 every
        # round only repeats earlier work with unchanged results. Round 7 is final, before the limit of 8.
        self.grant.update({name: str(uuid4()) for name in ('run', 'message')})
        self.records = []  # the new turn's transcript
        self.ledger = self.model_ledger()  # a new namespace: the first turn used most of the attempt quota
        _, tools = self.host_tools(
            execute=lambda grant, request, call: '{"outcome":"read","fields":{"subject":"same"}}',
            name='connector.mail.read')
        transport = BatchTransport(
            [completed(tool_event(str(uuid4()), 'connector.mail.read', {'message_id': 'ab'[n % 2]}))
             for n in range(6)] + [completed(text_event('Both messages say the same; nothing changed.'))])
        broker = self.broker(transport, host_tools=tools)
        for n in range(1, 7):
            await broker.respond_v2('trusted', self.request(n), deliver=self.deliver)
        reply = await broker.respond_v2('trusted', self.request(7), deliver=self.deliver)
        self.assertEqual(reply['outcome'], 'completed')
        texts = [last_message(call) for call in transport.calls]
        self.assertEqual([n + 1 for n, text in enumerate(texts) if 'only repeated calls' in text], [5, 6, 7])
        self.assertIn(REPEATED_WORK_NOTICE.format(count=3), texts[5])
        self.assertIn(REPEATED_WORK_FINAL_NOTICE.format(count=4), texts[6])
        self.assertEqual([payload['allow_tools'] for payload, _ in transport.calls], [True] * 6 + [False])
        self.assertEqual(self.content_flags[-1], {'stopped': 'repeats'})
        self.assertEqual(broker.repeat_stop, {'round': 7, 'rounds': 4})

        # A streak of rounds that each call only one tool, with new arguments and results each time, is not
        # repeated work. With the thresholds at 2 and 4 here, round 3 is told and round 5 is the final answer round.
        from unittest.mock import patch
        from . import model_broker
        from .model_broker import SAME_TOOL_FINAL_NOTICE, SAME_TOOL_NOTICE
        self.grant.update({name: str(uuid4()) for name in ('run', 'message')})
        self.records = []
        self.ledger = self.model_ledger()
        _, tools = self.host_tools(
            execute=lambda grant, request, call: json.dumps({'outcome': 'read', 'fields': {'subject': str(uuid4())}}),
            name='connector.mail.read')
        transport = BatchTransport(
            [completed(tool_event(str(uuid4()), 'connector.mail.read', {'message_id': f'a{n}'}),
                       tool_event(str(uuid4()), 'connector.mail.read', {'message_id': f'b{n}'}, sequence=1))
             for n in range(4)] + [completed(text_event('Read eight messages; the rest remains.'))])
        broker = self.broker(transport, host_tools=tools)
        with patch.object(model_broker, 'SAME_TOOL_NOTICE_ROUNDS', 2), patch.object(model_broker, 'SAME_TOOL_FINAL_ROUNDS', 4):
            for n in range(1, 6):
                await broker.respond_v2('trusted', self.request(n), deliver=self.deliver)
        texts = [last_message(call) for call in transport.calls]
        self.assertIn(SAME_TOOL_NOTICE.format(count=2, tool='connector.mail.read'), texts[2])
        self.assertIn(SAME_TOOL_FINAL_NOTICE.format(count=4, tool='connector.mail.read'), texts[4])
        self.assertEqual([payload['allow_tools'] for payload, _ in transport.calls], [True] * 4 + [False])
        self.assertEqual(broker.repeat_stop, {'round': 5, 'rounds': 4, 'tool': 'connector.mail.read'})
        # Different commands in a row are normal work: they make no streak, so the turn goes on.
        def rounds(name):
            return [{'round': n, 'record': {'type': 'tool_call', 'name': name, 'arguments': {'command': f'step {n}'}}}
                    for n in range(1, 31)]
        self.assertEqual(model_broker.same_tool_rounds(rounds('read_file')), (30, 'read_file'))
        for name in ('terminal', 'execute_code'):
            self.assertEqual(model_broker.same_tool_rounds(rounds(name)), (0, None))
