"""Host-completed Hermes clarification behavior."""
from uuid import uuid4

from guest.hermes.protocol import LOCAL_TOOL_DECLARATIONS
from .firecracker import ProviderDenied
from .hermes_clarification import render_clarification
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture, BatchTransport, completed, tool_event


def declaration():
    return next(item for item in LOCAL_TOOL_DECLARATIONS
                if item['function']['name'] == 'clarify')


class ClarificationRenderingTests(ModelBrokerV2Fixture):

    def test_invalid_shapes_are_refused(self):
        cases = [None, {}, {'questions': []}, {'questions': [{}]}, {'questions': [{'question': 'x' * 9000}]},
                 {'questions': [{'question': '  '}]},
                 {'questions': [{'question': 'Q?', 'choices': ['  ']}]},
                 {'questions': [{'question': 'Q?'}] * 6}]
        for value in cases:
            with self.subTest(value=value), self.assertRaisesRegex(
                    ProviderDenied, 'Invalid clarification request'):
                render_clarification(value)
        # Hermes tidies what a model sends, so a fifth choice never ends the turn (live run, 2026-11-06).
        tidied = render_clarification({'questions': [{'question': ' Which source? ', 'choices': [
            ' Example mail', 'Example mail', 'Sample mail ', 'Slack', 'Chat', 'Drive', ' ']}]})
        self.assertEqual(tidied.count('\n- ') + tidied.startswith('- '), 4)
        self.assertTrue(tidied.startswith('Which source?'))
        self.assertNotIn('Drive', tidied)
        # Bare shapes that a model sends read as one question.
        for bare in ({'question': 'Which?'}, {'questions': 'Which?'}, {'questions': ['Which?']},
                     {'questions': {'question': 'Which?'}}):
            self.assertEqual(render_clarification(bare), 'Which?')
        # An extra field, a long question and a choice-less multi_select all read as Hermes reads them.
        long = 'Which site? ' + 'x' * 600
        self.assertEqual(render_clarification({'questions': [{'question': long, 'header': 'Site', 'multi_select': True}],
                                               'context': 'more'}), long)

    async def test_clarify_call_completes_as_visible_answer_without_guest_callback(self):
        request = self.request(tools=[declaration()])
        transport = BatchTransport([completed(tool_event(
            str(uuid4()), 'clarify', {'questions': [{
                'question': 'Which Alex?', 'choices': ['Alex Chen', 'Alex Rivera']}]}))])
        broker = self.broker(transport)

        terminal = await broker.respond_v2(None, request, deliver=self.deliver)

        self.assertEqual(terminal['outcome'], 'completed')
        self.assertEqual(self.content_outcomes, ['completed'])
        # ADR 0097: the content service records that the turn asked a question.
        self.assertEqual(self.content_flags, [{'clarification': True}])
        self.assertEqual(''.join(text for _, text in self.chunks),
                         'Which Alex?\n\n- Alex Chen *(recommended)*\n\n- Alex Rivera\n\n'
                         'Reply with one choice, or type another answer.')
        self.assertEqual([item['record']['type'] for item in self.records], ['message'])
        self.assertEqual([event['type'] for event in self.delivered], ['text'])
        self.assertIn('A clarify call ends this turn',
                      transport.calls[0][0]['context']['instructions'])
        self.assertEqual(self.shell_reviews, [])


    async def test_clarification_cannot_be_combined_with_another_call(self):
        transport = BatchTransport([completed(
            tool_event(str(uuid4()), 'clarify', {'questions': [{'question': 'Continue?'}]}),
            tool_event(str(uuid4()), 'read_file', {'path': '/run/workspace/home/a'}, sequence=1))])
        terminal = await self.broker(transport).respond_v2(
            None, self.request(tools=[declaration(), self.declaration('read_file')]))
        self.assertEqual(terminal['outcome'], 'unknown')
        self.assertEqual(self.chunks, [])
        # A call that cannot be shown goes back to the model, as Hermes does, and the turn goes on.
        self.setUp()
        transport = BatchTransport([completed(tool_event(str(uuid4()), 'clarify', {'questions': 7}))])
        terminal = await self.broker(transport).respond_v2(None, self.request(tools=[declaration()]), deliver=self.deliver)
        self.assertEqual(terminal['outcome'], 'tool_results_required')
        self.assertEqual([event['type'] for event in self.delivered], ['tool_call', 'tool_result'])
        self.assertIn('Send clarify again', self.delivered[-1]['result']['content'])
