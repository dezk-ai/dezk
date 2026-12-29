"""The final admitted round can answer from reads but cannot execute more work."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from .denials import NoEffectDiagnosticDenied
from .firecracker import ProviderDenied
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture, BatchTransport, ToolProfile, completed, tool_event, text_event
from .model_family import Presentation
from .model_protocol import DEFAULT_ROUNDS


from .model_broker import RUNTIME_NOT_A_REQUEST


class FinalAnswerRoundTests(ModelBrokerV2Fixture):
    async def run_tool_rounds(self, broker, tools):
        for n in range(1, DEFAULT_ROUNDS):
            reply = await broker.respond_v2('trusted', self.request(n, tools=tools), deliver=self.deliver)
            self.assertEqual(reply['outcome'], 'tool_results_required')


    async def final_round_messages(self, in_turn):
        _, tools = self.host_tools(name='connector.mail.read')
        transport = BatchTransport([
            *[completed(tool_event(str(uuid4()), 'connector.mail.read', {})) for _ in range(DEFAULT_ROUNDS - 1)],
            completed(text_event('Done. Coverage is limited to the messages read.'))])
        profile = ToolProfile()
        profile.presentation = Presentation('f', 1, max_rounds=DEFAULT_ROUNDS, final_notice_in_turn=in_turn)
        broker = self.broker(transport, host_tools=tools, profile=profile)
        await self.run_tool_rounds(broker, [])
        await broker.respond_v2('trusted', self.request(DEFAULT_ROUNDS), deliver=self.deliver)
        return [call[0]['context']['messages'][-1]['content'] for call in transport.calls]

    async def test_a_family_can_place_the_final_round_notice_after_the_newest_tool_result(self):
        """One Claude Sonnet 5 final round answered with one token (iteration 615)."""
        newest = await self.final_round_messages(True)
        self.assertIn('reached its round limit', newest[-1])
        self.assertFalse(any('reached its round limit' in text for text in newest[:-1]))
        with self.assertRaises(ProviderDenied):
            Presentation('f', 0, final_notice_in_turn=True)
        with self.assertRaises(ProviderDenied):
            Presentation('f', 1, final_notice_in_turn=1)


    async def test_a_prompt_cached_turn_keeps_the_system_prefix_identical_across_rounds(self):
        """Iteration 632: the round number in the system text broke every cache read."""
        _, tools = self.host_tools(name='connector.mail.read')
        transport = BatchTransport([
            *[completed(tool_event(str(uuid4()), 'connector.mail.read', {})) for _ in range(DEFAULT_ROUNDS - 1)],
            completed(text_event('Done. Coverage is limited to the messages read.'))])
        profile = ToolProfile()
        profile.prompt_cache = True
        broker = self.broker(transport, host_tools=tools, profile=profile)
        await self.run_tool_rounds(broker, [])
        await broker.respond_v2('trusted', self.request(DEFAULT_ROUNDS), deliver=self.deliver)
        contexts = [call[0]['context'] for call in transport.calls]
        # The final round too: its notice arrives in the turn, not the system text.
        self.assertEqual(len({context['instructions'] for context in contexts}), 1)
        self.assertIn('reached its round limit', json.dumps(contexts[-1]['messages'][-1]))
        self.assertNotIn('model round 3 of', contexts[2]['instructions'])
        # The count of rounds and seconds comes only after half of the rounds, because it made a model take more steps.
        self.assertEqual(contexts[0]['messages'][-1], {
            'role': 'user', 'content': f'<platform_runtime>\n{RUNTIME_NOT_A_REQUEST}\n</platform_runtime>'})
        # The same block again after each step made a model take more steps, so it comes only with something new.
        self.assertEqual([context['messages'][-1]['role'] for context in contexts[1:3]], ['tool', 'tool'])
        from .model_broker_round import _RespondV2Round
        clock, body = '\n\nCurrent date and time: Monday, December 28, 2026 18:{} in UTC.', '\n\nStop soon.\n\n' + RUNTIME_NOT_A_REQUEST
        kept = SimpleNamespace(_kept_runtime=('turn', [(1, {'content': f'<platform_runtime>\n{clock.format(20)}{body}\n</platform_runtime>'})]))
        for minute, text, same in ((29, body, True), (30, body, False), (21, '\n\n' + RUNTIME_NOT_A_REQUEST, False)):
            fake = SimpleNamespace(broker=kept, keep_runtime=True, raw_context={'messages': []}, built=0, host_clock=clock)
            self.assertIs(_RespondV2Round._runtime_already_said(fake, clock.format(minute) + text), same)
        late = DEFAULT_ROUNDS // 2 + 1
        self.assertTrue(contexts[late - 1]['messages'][-1]['content'].startswith(
            f'<platform_runtime>\nModel round {late} of {DEFAULT_ROUNDS}. Turn time: 0s elapsed of 120s (120s remaining).\n\n'
            f'[Host notice: this is model round {late} of {DEFAULT_ROUNDS}.]\n\n'))
        # Each round's request begins with the whole request before it, earlier runtime blocks
        # included, so a server that resumes only from the end of a cached prompt (Gemma on llama.cpp) reuses
        # it. Replacing the block made every round of a live run read 13,800 tokens again.
        for earlier, later in zip(contexts, contexts[1:], strict=False):
            self.assertEqual(later['messages'][:len(earlier['messages'])], earlier['messages'])
        blocks = [message['content'] for message in contexts[late - 1]['messages']
                  if '<platform_runtime>' in message.get('content', '')]
        self.assertEqual(blocks[::len(blocks) - 1], [contexts[0]['messages'][-1]['content'], contexts[late - 1]['messages'][-1]['content']])
        self.assertIn('only the newest one is current', contexts[2]['instructions'])
        # The kept blocks count against the message window, so a long turn stays within the transport's
        # message count (128 then, 256 since an internal issue); a 42-round live turn failed with "Invalid v2 remote model
        # message count".
        from .model_broker import MESSAGE_WINDOW
        broker = self.broker(BatchTransport([]), profile=profile)
        grant, turn = {'run': 'r', 'message': 'm'}, [{'role': 'user', 'content': 'go'}]
        sizes = []
        for rounds in range(1, 120):
            turn = turn + [{'role': 'assistant', 'content': f'step {rounds}'}]
            messages, keep = broker._with_kept_runtime(grant, [{'role': 'user', 'content': 'p'}] * 80 + turn[-140:],
                                                       turn[-140:], True)
            sizes.append(len(messages) + 1)
            if keep:
                broker._kept_runtime[1].append((len(turn[-140:]), {'role': 'user', 'content': 'runtime'}))
        self.assertLessEqual(max(sizes), MESSAGE_WINDOW)
        self.assertGreater(max(sizes), MESSAGE_WINDOW - 10)
        # An OpenAI-compatible server (Ollama, vLLM, llama.cpp) caches a matching prefix by itself, so
        # its profile keeps the prefix stable too. In a live run the round number changed 7,056 tokens into a Gemma
        # prompt, and Ollama read all 20,000 tokens again on every round.
        from .remote_llama import RemoteLlamaProfileV2
        server = ToolProfile()
        server.stable_prefix = RemoteLlamaProfileV2.stable_prefix
        self.assertEqual([self.broker(BatchTransport([]), profile=item)._stable_prefix() for item in (server, ToolProfile())],
                         [True, False])
        # A round too large for a small window sends without the earlier rounds' blocks, which only keep the cache
        # (live run, a local model at 32,768 tokens: refused at round 10 with 23 KB of them).
        from .denials import DiagnosticDenied
        tight = ToolProfile()
        tight.prompt_cache, tight.endpoint, plain = True, {'context_tokens': 200}, tight.request

        def request(context, *, allow_tools=True, **options):
            if sum('<platform_runtime>' in json.dumps(message) for message in context['messages']) > 1:
                raise DiagnosticDenied('model-context-limit')
            return plain(context, allow_tools=allow_tools)
        tight.request = request
        transport = BatchTransport([
            *[completed(tool_event(str(uuid4()), 'connector.mail.read', {})) for _ in range(DEFAULT_ROUNDS - 1)],
            completed(text_event('Done.'))])
        self.setUp()
        _, tools = self.host_tools(name='connector.mail.read')
        broker = self.broker(transport, host_tools=tools, profile=tight)
        await self.run_tool_rounds(broker, [])
        await broker.respond_v2('trusted', self.request(DEFAULT_ROUNDS), deliver=self.deliver)
        self.assertEqual([sum('<platform_runtime>' in json.dumps(message) for message in call[0]['context']['messages'])
                          for call in transport.calls], [1] * DEFAULT_ROUNDS)


    async def assert_empty_final_answer(self, final_events, profile=None):
        outputs, tools = self.host_tools(name='connector.mail.read')
        self.prefix['messages'] = [{'role': 'user', 'content':
            'What important email arrived in the last three days? Read each cited message before answering.'}]
        batches = [completed(text_event("I'll search your mailbox for recent messages first."),
                             tool_event(str(uuid4()), 'connector.mail.read', {}, sequence=1))]
        batches += [completed(tool_event(str(uuid4()), 'connector.mail.read', {'message_id': f'm{n}'}))
                    for n in range(DEFAULT_ROUNDS - 2)]
        transport = BatchTransport([*batches, completed(*final_events)])
        options = {} if profile is None else {'profile': profile}
        broker = self.broker(transport, host_tools=tools, **options)
        await self.run_tool_rounds(broker, [])
        request = self.request(DEFAULT_ROUNDS)
        reply = await broker.respond_v2('trusted', request, deliver=self.deliver)
        self.assertEqual(reply['outcome'], 'failed')
        self.assertEqual(broker.last_diagnostic['code'], 'model-answer-empty')
        self.assertEqual(self.content_outcomes, ['failed'])
        self.assertEqual(len(outputs), DEFAULT_ROUNDS - 1)
        self.assertIn("I'll search", ''.join(text for _, text in self.chunks))
        self.assertNotIn('<tool_call>', ''.join(text for _, text in self.chunks))
        row = self.ledger_db.execute('SELECT state, charged, terminal_diagnostic FROM rounds WHERE round_number=8').fetchone()
        self.assertEqual(tuple(row), ('failed', 11, 'model-answer-empty'))
        self.ledger.close()
        self.ledger = self.reopen_ledger()
        reopened = self.broker(transport, host_tools=tools, **options)
        again = await reopened.respond_v2('trusted', request, deliver=self.deliver)
        self.assertEqual(again, reply)
        self.assertEqual(reopened.last_diagnostic['code'], 'model-answer-empty')
        self.assertEqual(len(transport.calls), DEFAULT_ROUNDS)
        self.assertEqual(len(outputs), DEFAULT_ROUNDS - 1)
        with self.assertRaises(ProviderDenied):
            await reopened.respond_v2('trusted', self.request(DEFAULT_ROUNDS), deliver=self.deliver)
        self.assertEqual(len(transport.calls), DEFAULT_ROUNDS)

    async def test_silent_terminal_after_progress_and_tools_is_failed_and_replayed(self):
        await self.assert_empty_final_answer([])
        # A final round without tool declarations: Qwen wrote its call as text (live run, 2026-11-14).
        self.setUp()
        profile = ToolProfile()
        profile.presentation = Presentation('f', 1, max_rounds=DEFAULT_ROUNDS, final_tools=False)
        await self.assert_empty_final_answer([text_event(
            '<tool_call>\n<function=file.show>\n<parameter=path>\n/run/workspace/home/a.pptx\n'
            '</parameter>\n</function>\n</tool_call>')], profile)


    async def test_an_empty_answer_is_asked_for_once_more_and_then_fails_with_its_stream_shape(self):
        """A turn is not lost to one empty reply. The empty-answer path once put the stream shape in the variable
        that held the provider stream, so the cleanup called ``aclose`` on a
        dictionary and the round raised after it was recorded."""
        shape = {'fields': {}, 'finish_reason': 'stop', 'text_bytes': 0, 'calls': 0, 'dropped': 0}

        closed = []

        class ShapeTransport(BatchTransport):
            last_stream = shape

            def events(self, payload, credential):
                stream = super().events(payload, credential)

                class Recorded:
                    def __aiter__(self):
                        return self

                    def __anext__(self):
                        return stream.__anext__()

                    async def aclose(self):
                        closed.append(True)
                        await stream.aclose()
                return Recorded()

        from .completion_policy import EMPTY_ANSWER_CORRECTION
        read, retry = tool_event(str(uuid4()), 'connector.mail.read', {}), ('continuation_required', 'empty-answer-retry')
        failed = ('failed', 'model-answer-empty')
        for index, (case, host_read, replies, rounds) in enumerate((
                ('empty twice, no tools', False, [[], []], [retry, failed]),
                ('blank text, then an answer', True, [[text_event(' \n')], [text_event('Done.')]], [retry, ('completed', None)]),
                ('empty again after a tool round', True, [[], [read], []], [retry, ('tool_results_required', None), failed]))):
            with self.subTest(case=case):
                if index:
                    while self._cleanups:
                        cleanup, args, kwargs = self._cleanups.pop()
                        cleanup(*args, **kwargs)
                    self.setUp()
                closed.clear()
                options = {'host_tools': self.host_tools(name='connector.mail.read')[1]} if host_read else {}
                transport = ShapeTransport([completed(*reply) for reply in replies])
                broker = self.broker(transport, **options)
                request = self.request(1)
                first = await broker.respond_v2('trusted', request, deliver=self.deliver)
                self.assertEqual((first['outcome'], self.content_outcomes), ('continuation_required', []))
                self.assertEqual(broker.follow_through_corrections, [{'round': 1, 'kind': 'model_answer_empty'}])
                # A reconnected worker replays the round without a model call, asks in the same words, and asks once.
                self.ledger.close()
                self.ledger = self.reopen_ledger()
                broker = self.broker(transport, **options)
                self.assertEqual(await broker.respond_v2('trusted', request, deliver=self.deliver), first)
                for number in range(2, len(rounds) + 1):
                    result = await broker.respond_v2('trusted', self.request(number), deliver=self.deliver)
                self.assertEqual((result['outcome'], self.content_outcomes), (rounds[-1][0], [rounds[-1][0]]))
                self.assertNotIn('set_aside', self.content_flags[-1])
                self.assertEqual([tuple(row) for row in self.ledger_db.execute(
                    'SELECT state, terminal_diagnostic FROM rounds ORDER BY round_number').fetchall()], rounds)
                asked = [message.get('content') or '' for message in transport.calls[1][0]['context']['messages']]
                self.assertTrue(any(EMPTY_ANSWER_CORRECTION.strip() in text for text in asked), asked)
                self.assertEqual((len(transport.calls), closed), (len(rounds), [True] * len(rounds)))
                if rounds[-1] == failed:
                    self.assertEqual(broker.last_diagnostic['code'], 'model-answer-empty')
                    self.assertEqual(broker.last_failure['stream'], shape)

    async def test_guest_called_and_nested_reads_cannot_execute_in_final_round(self):
        outputs, tools = self.host_tools(name='connector.mail.read')
        broker = self.broker(BatchTransport([]), host_tools=tools)
        request = {'operation': 'tool.call', 'schema': 1, 'request': str(uuid4()),
                   'round': DEFAULT_ROUNDS, 'call_id': str(uuid4()), 'name': 'connector.mail.read', 'arguments': {}}
        with self.assertRaises(NoEffectDiagnosticDenied) as denied:
            broker.call_tool('trusted', request)
        self.assertEqual(denied.exception.diagnostic['code'], 'tool-round-limit')
        with self.assertRaises(NoEffectDiagnosticDenied):
            broker.call_programmatic_read('trusted', {**request, 'operation': 'tool.read', 'parent_call_id': str(uuid4())})
        self.assertEqual(outputs, [])


class FinalAnswerProfileTests(TestCase):
    def context(self):
        call_id = str(uuid4())
        declaration = ModelBrokerV2Fixture.declaration('connector.mail.read')
        return {'instructions': 'Answer from the retrieved messages.', 'tools': [declaration],
                'messages': [{'role': 'user', 'content': 'Summarize the email.'},
                    {'role': 'assistant', 'tool_calls': [{'id': call_id, 'type': 'function',
                        'function': {'name': 'connector.mail.read', 'arguments': {}}}]},
                    {'role': 'tool', 'tool_call_id': call_id, 'name': 'connector.mail.read',
                     'content': 'Synthetic email. Citation: gmail:message/synthetic@history/1'}]}

    def test_remote_and_anthropic_disable_new_calls_but_preserve_tool_history(self):
        from .remote_llama import RemoteLlamaProfileV2, _validate_transport_payload
        from .anthropic_model import AnthropicProfileV2, _validate_payload
        for profile, validate, choice in ((RemoteLlamaProfileV2(), _validate_transport_payload, 'none'),
                                          (AnthropicProfileV2(), _validate_payload, {'type': 'none'})):
            with self.subTest(profile=type(profile).__name__):
                context = self.context()
                original = deepcopy(context)
                payload, bound, reserved = profile.request(context, allow_tools=False)
                validate(payload, profile)
                self.assertEqual(payload['tool_choice'], choice)
                # A family may declare no tools on this round (ADR 0111,
                # 2026-10-05); the tool history stays in the messages.
                hidden = getattr(getattr(profile, 'presentation', None), 'final_tools', None) is False
                self.assertEqual(bool(payload['tools']), not hidden)
                self.assertIn('gmail:message/synthetic@history/1', json.dumps(payload['messages']))
                self.assertEqual(context, original)
                self.assertEqual(reserved, bound + profile.max_output_tokens)
                with self.assertRaises(ProviderDenied):
                    profile.request(context, allow_tools=0)
                forged = {**payload, 'tool_choice': 'arbitrary'}
                with self.assertRaises(ProviderDenied):
                    validate(forged, profile)

    def test_ollama_profile_can_answer_with_prior_tool_results_and_no_new_tools(self):
        from .local_model import OllamaTransport, _validate_v2_transport_payload
        from .test_profiles import ollama_profile
        for profile in (ollama_profile(), ollama_profile(context_tokens=65536, max_output_tokens=512)):
            payload, bound, reserved = profile.request(self.context(), allow_tools=False)
            _validate_v2_transport_payload(payload, (profile, profile))
            self.assertTrue(payload['tools'])
            wire = OllamaTransport._wire(payload)
            self.assertEqual(wire['tools'], [])
            self.assertNotIn('allow_tools', wire)
            self.assertIn('gmail:message/synthetic@history/1', json.dumps(payload['messages']))
            self.assertEqual(reserved, bound + profile.max_output_tokens)
