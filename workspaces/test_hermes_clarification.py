"""Host-completed Hermes clarification behavior."""
from uuid import uuid4

from guest.hermes.protocol import LOCAL_TOOL_DECLARATIONS
from .firecracker import ProviderDenied
from .hermes_clarification import MAX_CHOICES, normalize_clarification, render_clarification, validate_clarification_questions
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture, BatchTransport, completed, tool_event


def declaration():
    return next(item for item in LOCAL_TOOL_DECLARATIONS
                if item['function']['name'] == 'clarify')


class ClarificationRenderingTests(ModelBrokerV2Fixture):

    def test_invalid_shapes_are_refused(self):
        self.assertEqual(MAX_CHOICES, 6)
        cases = [None, {}, {'questions': []}, {'questions': [{}]}, {'questions': [{'question': 'x' * 9000}]},
                 {'questions': [{'question': '  '}]},
                 {'questions': [{'question': 'Q?', 'choices': ['  ']}]},
                 {'questions': [{'question': 'Q?'}] * 6}]
        for value in cases:
            with self.subTest(value=value), self.assertRaisesRegex(
                    ProviderDenied, 'Invalid clarification request'):
                render_clarification(value)
        # Hermes tidies what a model sends, so an extra choice never ends the turn (live run, 2026-11-06).
        tidied = render_clarification({'questions': [{'question': ' Which source? ', 'choices': [
            ' Example mail', 'Example mail', 'Sample mail ', 'Slack', 'Chat', 'Drive', 'Calendar', 'Docs', ' ']}]})
        self.assertEqual(tidied.count('\n- ') + tidied.startswith('- '), 6)
        self.assertTrue(tidied.startswith('Which source?'))
        self.assertIn('Calendar', tidied)
        self.assertNotIn('Docs', tidied)
        # normalize_clarification produces the closed list shape, and validate_clarification_questions enforces it.
        normalized = normalize_clarification({'questions': [
            {'question': ' Which source? ', 'choices': [' Mail ', 'Mail', 'Slack'], 'multi_select': True,
             'placeholder': 'ignored when choices exist'},
            {'question': ' Anything else? ', 'multi_select': True, 'placeholder': ' e.g. Friday '},
            {'question': ' Too long? ', 'placeholder': 'p' * 200},
            {'question': ' Blank? ', 'placeholder': '   '}]})
        self.assertEqual(normalized, [
            {'question': 'Which source?', 'choices': ['Mail', 'Slack'], 'multi_select': True},
            {'question': 'Anything else?', 'choices': [], 'multi_select': False, 'placeholder': 'e.g. Friday'},
            {'question': 'Too long?', 'choices': [], 'multi_select': False},
            {'question': 'Blank?', 'choices': [], 'multi_select': False}])
        self.assertEqual(validate_clarification_questions(normalized), normalized)
        self.assertEqual(render_clarification(normalized), render_clarification({'questions': normalized}))
        for bad in (None, [], [{}], [{'question': 'Q?', 'choices': [], 'multi_select': True}],
                    [{'question': 'Q?', 'choices': [' '], 'multi_select': False}],
                    [{'question': 'Q?', 'choices': ['A'], 'multi_select': 'yes'}],
                    [{'question': 'Q?', 'choices': [str(i) for i in range(7)], 'multi_select': False}],
                    [{'question': 'Q?', 'choices': [], 'multi_select': False, 'placeholder': '  '}],
                    [{'question': 'Q?', 'choices': [], 'multi_select': False, 'placeholder': 'p' * 129}],
                    [{'question': 'Q?', 'choices': [], 'multi_select': False, 'placeholder': 7}],
                    [{'question': 'Q?', 'choices': ['A'], 'multi_select': False, 'placeholder': 'hint'}],
                    [{'question': 'Q?', 'choices': [], 'multi_select': False, 'extra': 1}]):
            with self.subTest(bad=bad), self.assertRaisesRegex(
                    ProviderDenied, 'Invalid clarification request'):
                validate_clarification_questions(bad)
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
        # ADR 0097: the content service records that the turn asked a question and its structured choices.
        self.assertEqual(self.content_flags, [{
            'clarification': True,
            'clarification_questions': [{'question': 'Which Alex?', 'choices': ['Alex Chen', 'Alex Rivera'],
                                         'multi_select': False}],
        }])
        self.assertEqual(''.join(text for _, text in self.chunks),
                         'Which Alex?\n\n- Alex Chen *(recommended)*\n\n- Alex Rivera\n\n'
                         'Reply with one choice, or type another answer.')
        self.assertEqual([item['record']['type'] for item in self.records], ['message'])
        self.assertEqual([event['type'] for event in self.delivered], ['text'])
        self.assertIn('A clarify call ends this turn',
                      transport.calls[0][0]['context']['instructions'])
        self.assertIn('choose among options', transport.calls[0][0]['context']['instructions'])
        model_clarify = next(item for item in transport.calls[0][0]['context']['tools']
                             if item['function']['name'] == 'clarify')
        self.assertIn('placeholder',
                      model_clarify['function']['parameters']['properties']['questions']['items']['properties'])
        self.assertIn('interactive card', model_clarify['function']['description'])
        self.assertNotIn('placeholder',
                         declaration()['function']['parameters']['properties']['questions']['items']['properties'])
        self.assertEqual(self.shell_reviews, [])
        # Free-text questions with a placeholder preserve placeholder in structured clarification_questions.
        self.setUp()
        placeholder_transport = BatchTransport([completed(tool_event(
            str(uuid4()), 'clarify', {'questions': [{'question': 'When is it due?', 'placeholder': 'e.g. Friday'}]}))])
        placeholder_terminal = await self.broker(placeholder_transport).respond_v2(None, self.request(tools=[declaration()]))
        self.assertEqual(placeholder_terminal['outcome'], 'completed')
        self.assertEqual(self.content_flags, [{
            'clarification': True,
            'clarification_questions': [{'question': 'When is it due?', 'choices': [],
                                         'multi_select': False, 'placeholder': 'e.g. Friday'}],
        }])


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
