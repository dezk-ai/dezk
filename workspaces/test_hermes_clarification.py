"""Host-completed Hermes clarification behavior."""
from uuid import uuid4

from guest.hermes.protocol import LOCAL_TOOL_DECLARATIONS
from .denials import DiagnosticDenied
from .dispatch_queue import attempt_run
from .firecracker import ProviderDenied
from .hermes_clarification import MAX_CHOICES, normalize_clarification, render_clarification, validate_clarification_questions
from testing.model_broker_v2_fixture import ModelBrokerV2Fixture, BatchTransport, completed, text_event, tool_event
from unittest import TestCase
from guest.hermes.protocol import HostProtocolError, plugin_files_digest, validate_plugin_frame, validate_turn
from workspaces.model_protocol import build_plugin_frame
from contextlib import redirect_stdout
import io
import json
from types import SimpleNamespace
from unittest import mock
from guest.hermes import worker
from guest.hermes.console_launcher import STAGES
import os
from pathlib import Path
import tempfile
from guest.hermes.project_context import bounded_project_context, install_project_context_tool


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
        # Only background work states what it does without an answer.
        for background, stated in ((False, {}), (True, {'default': 'Mail'})):
            self.assertEqual(normalize_clarification({'question': 'Q?', 'choices': ['Mail'], 'default': ' Mail '},
                                                     background=background),
                             [{'question': 'Q?', 'choices': ['Mail'], 'multi_select': False, **stated}])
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
                    [{'question': 'Q?', 'choices': [], 'multi_select': False, 'default': ' '}],
                    [{'question': 'Q?', 'choices': [], 'multi_select': False, 'default': 'd' * 513}],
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
        # ADR 0316 amendment of 2026-12-28: a job's or a routine's turn asks with the same tool and waits. The next
        # attempt gives the model the answer as the result of the same call; an answer that never came ends the work,
        # or gives the stated default. The content service holds the question, and the guest runs no call.
        job = {'job_turn': True, 'job_deadline': 4600, 'job_spend': 1_000_000, 'background_questions': True}
        named = {'question': 'Which Alex?', 'choices': ['Alex Chen', 'Alex Rivera'], 'multi_select': False}
        limited = {**named, 'default': 'Alex Chen'}
        asked = lambda state, questions=(named,), answer=None: {
            'questions': list(questions), 'until': 5000, 'state': state, 'answer': answer}
        for name, context, question, then in (
                ('job', job, named, asked('answered', answer='Alex Rivera')),
                ('routine', {'scheduled_turn': True, 'background_questions': True}, named, asked('answered', answer='Both')),
                ('default', job, limited, asked('expired', [limited])), ('expired', job, named, asked('expired')),
                ('crash', job, named, asked('open')), ('unkept', job, named, None), ('spent', job, named, 'spent'),
                ('job-end', {**job, 'job_deadline': 1050}, named, 'spent')):
            with self.subTest(name=name):
                self.setUp()
                call_id, kept, tools = str(uuid4()), [], [declaration()]
                transport = BatchTransport([completed(tool_event(call_id, 'clarify', {'questions': [question]})),
                                            completed(text_event('done'))])

                def attempt(number, *, kept=kept, then=then, transport=transport, context=context, **more):
                    self.grant.update(run=attempt_run(self.grant['message'], number), generation=number, session_epoch=number)
                    broker = self.broker(transport, agent_context=lambda grant: {
                        **self.agent_context(grant), **context, **more})
                    broker.note_session = SimpleNamespace(question_ask=lambda grant, call, questions: (
                        kept.append((call, questions)) or (None if then == 'spent' else 5000)))
                    return broker
                broker = attempt(1)
                broker.turn(None)
                if then == 'spent':
                    # A turn that cannot ask, or whose job is almost over, goes on without the member.
                    waits = await broker.respond_v2(None, self.request(tools=tools), deliver=self.deliver)
                    self.assertEqual((waits['outcome'], broker.provider_wait, len(kept)),
                                     ('tool_results_required', None, int(name == 'spent')))
                    self.assertIn('cannot ask a question now', self.records[-1]['record']['content'])
                    continue
                with self.assertRaises(DiagnosticDenied):
                    await broker.respond_v2(None, self.request(tools=tools), deliver=self.deliver)
                self.assertEqual((broker.last_diagnostic['code'], broker.provider_wait, kept),
                                 ('member-answer', {'until': 5000}, [(call_id, [question])]))
                self.assertEqual((self.content_outcomes, self.chunks), ([], []))  # The turn did not end.
                shown = transport.calls[0][0]['context']
                self.assertIn('An answer is not an approval', shown['instructions'])
                self.assertNotIn('A clarify call ends this turn', shown['instructions'])
                self.assertIn('default', shown['tools'][0]['function']['parameters']['properties']['questions']['items'][
                    'properties'])
                later = attempt(2, **({} if then is None else {'question': {'call': call_id, **then}}))
                if name in ('expired', 'crash'):
                    code = {'expired': 'question-expired', 'crash': 'member-answer'}[name]
                    with self.assertRaises(DiagnosticDenied):
                        later.turn(None)
                    self.assertEqual((later.last_diagnostic['code'], later.provider_wait),
                                     (code, {'until': 5000} if name == 'crash' else None))
                    continue
                later.turn(None)
                (result,) = later.resume_plan['segment']
                self.assertEqual((later.resume_plan['round'], result['tool_call_id'], result['name']), (2, call_id, 'clarify'))
                self.assertIn({'default': 'Default: Alex Chen', 'unkept': 'unknown'}.get(name) or then['answer'],
                              result['content'])
                self.assertEqual('is not an approval' in result['content'] or 'not an approval' in result['content'],
                                 name in ('job', 'routine'))
                done = await later.respond_v2(None, self.request(2, tools=tools, segment=[result]), deliver=self.deliver)
                self.assertEqual((done['outcome'], self.content_outcomes), ('completed', ['completed']))
                sent = transport.calls[1][0]['context']
                self.assertEqual((sent['tools'], sent['instructions']),
                                 (shown['tools'], shown['instructions'].replace('ound 1 of', 'ound 2 of')))
                self.assertIn(result['content'], [message.get('content') for message in sent['messages']])

    async def test_clarification_cannot_be_combined_with_another_call(self):
        transport = BatchTransport([completed(
            tool_event(str(uuid4()), 'clarify', {'questions': [{'question': 'Continue?'}]}),
            tool_event(str(uuid4()), 'read_file', {'path': '/run/workspace/home/a'}, sequence=1))])
        terminal = await self.broker(transport).respond_v2(
            None, self.request(tools=[declaration(), self.declaration('read_file')]))
        self.assertEqual(terminal['outcome'], 'tool_results_required')
        self.assertEqual(self.chunks, [])
        refusals = [item['record']['content'] for item in self.records
                    if item['record']['type'] == 'tool_result' and item['record']['name'] == 'clarify']
        self.assertEqual(refusals, ['Call clarify alone, after other tools finish.'])
        # A call that cannot be shown goes back to the model, as Hermes does, and the turn goes on.
        self.setUp()
        transport = BatchTransport([completed(tool_event(str(uuid4()), 'clarify', {'questions': 7}))])
        terminal = await self.broker(transport).respond_v2(None, self.request(tools=[declaration()]), deliver=self.deliver)
        self.assertEqual(terminal['outcome'], 'tool_results_required')
        self.assertEqual([event['type'] for event in self.delivered], ['tool_call', 'tool_result'])
        self.assertIn('Send clarify again', self.delivered[-1]['result']['content'])
        for label, events, tools, expected_count in (
            ('read_file_then_clarify', (
                tool_event(str(uuid4()), 'read_file', {'path': '/run/workspace/home/a'}, sequence=0),
                tool_event(str(uuid4()), 'clarify', {'questions': [{'question': 'Continue?'}]}, sequence=1),
            ), [declaration(), self.declaration('read_file')], 1),
            ('two_clarify_calls', (
                tool_event(str(uuid4()), 'clarify', {'questions': [{'question': 'One?'}]}, sequence=0),
                tool_event(str(uuid4()), 'clarify', {'questions': [{'question': 'Two?'}]}, sequence=1),
            ), [declaration()], 2),
        ):
            with self.subTest(label):
                self.grant = {**self.grant, 'run': str(uuid4()), 'message': str(uuid4())}
                self.records, self.chunks, self.delivered = [], [], []
                self.content_outcomes, self.content_flags = [], []
                res = await self.broker(BatchTransport([completed(*events)])).respond_v2(
                    None, self.request(tools=tools), deliver=self.deliver)
                self.assertEqual(res['outcome'], 'tool_results_required')
                self.assertEqual(self.chunks, [])
                clarify_results = [item['record']['content'] for item in self.records
                                   if item['record']['type'] == 'tool_result' and item['record']['name'] == 'clarify']
                self.assertEqual(clarify_results, ['Call clarify alone, after other tools finish.'] * expected_count)
        with self.subTest('buffered_clarify_rejects_duplicate_call_id'):
            dup_id = str(uuid4())
            self.grant = {**self.grant, 'run': str(uuid4()), 'message': str(uuid4())}
            self.records, self.chunks, self.delivered = [], [], []
            self.content_outcomes, self.content_flags = [], []
            broker = self.broker(BatchTransport([completed(
                tool_event(dup_id, 'clarify', {'questions': [{'question': 'One?'}]}, sequence=0),
                tool_event(dup_id, 'read_file', {'path': '/run/workspace/home/a'}, sequence=1),
            )]))
            res = await broker.respond_v2(
                None, self.request(tools=[declaration(), self.declaration('read_file')]),
                deliver=self.deliver)
            self.assertEqual((res['outcome'], broker.last_diagnostic['code']), ('unknown', 'outcome-unconfirmed'))
            self.assertEqual(broker.last_failure['type'], 'ProviderDenied')
            self.assertEqual(broker.last_failure['frames'][-1]['function'], 'validate_host_event')
            self.assertEqual((self.delivered, self.records, self.chunks), ([], [], []))


# --- Merged from workspaces/test_hermes_company_plugins.py ---

FILES = {'plugin.yaml': 'name: lint-report\n', '__init__.py': 'def register(ctx):\n    pass\n'}

PARAMETERS = {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path'],
              'additionalProperties': False}

DECLARATION = {'type': 'function', 'function': {'name': 'lint_report', 'description': 'Summarise lint results.',
                                                'parameters': PARAMETERS}}

def entry(**changes):
    return {'name': 'lint-report', 'revision': 1, 'digest': plugin_files_digest(FILES), 'tools': [DECLARATION],
            'hooks': ['transform_tool_result'], **changes}

class GuestPluginProtocolTests(TestCase):

    def test_reserved_names_collisions_and_bad_entries_are_refused(self):
        refused = [
            entry(tools=[{**DECLARATION, 'function': {**DECLARATION['function'], 'name': 'write_file'}}]),
            entry(tools=[{**DECLARATION, 'function': {**DECLARATION['function'], 'name': 'tool_call'}}]),
            entry(tools=[{**DECLARATION, 'function': {**DECLARATION['function'], 'name': 'connector.gitlab'}}]),
            entry(hooks=['pre_llm_call']),
            entry(tools=[], hooks=[]),
            entry(digest='x' * 64),
            entry(name='Bad Name'),
        ]
        for value in refused:
            with self.subTest(value=value), self.assertRaises(HostProtocolError):
                validate_turn({'operation': 'turn', 'schema': 1, 'text': 'go', 'cache_label': 'l', 'plugins': [value]})
        with self.assertRaises(HostProtocolError):
            validate_turn({'operation': 'turn', 'schema': 1, 'text': 'go', 'cache_label': 'l',
                           'plugins': [entry(), entry()]})
        frame = build_plugin_frame(entry(), FILES)
        for changed in ({**frame, 'files': {**FILES, 'x.py': 'y'}}, {**frame, 'revision': 2}, {**frame, 'extra': 1}):
            with self.subTest(changed=changed), self.assertRaises(HostProtocolError):
                validate_plugin_frame(changed, entry())


# --- Merged from workspaces/test_hermes_diagnostics.py ---

class HermesDiagnosticsTests(TestCase):
    def run_turn(self):
        bridge = SimpleNamespace(turn={'driver': 'host', 'text': 'PRIVATE PROMPT'})
        output = io.StringIO()
        with mock.patch.object(worker, 'TurnBridge', return_value=bridge), \
                mock.patch('guest.hermes.tool_runner.ToolRunner') as runner, redirect_stdout(output):
            worker.serve_connection(mock.Mock(), mock.Mock())
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertLessEqual(len(rows), 14)
        self.assertTrue(all(set(row) <= {'event', 'schema', 'stage', 'status', 'error_class', 'trust', 'reason', 'elapsed_ms'} for row in rows))
        return rows, runner

    def test_success_reports_stages_without_prompt_response_or_credentials(self):
        rows, runner = self.run_turn()
        self.assertEqual({row['stage'] for row in rows}, STAGES)
        self.assertTrue(all(row['status'] in ('started', 'completed') for row in rows))
        runner.return_value.serve.assert_called_once()

class HermesConsoleSinkTests(TestCase):


    def test_proxy_rejects_raw_extra_duplicate_oversized_and_arbitrary_fields(self):
        from guest.hermes.console_launcher import Records, validate_line
        valid = {'event': 'hermes-guest-stage', 'schema': 1, 'trust': 'guest-declared',
                 'stage': 'tool-runner', 'status': 'started'}
        encoded = json.dumps(valid).encode()
        for raw in (b'PRIVATE', b'x' * 10000,
                    json.dumps({**valid, 'prompt': 'PRIVATE'}).encode(),
                    json.dumps({**valid, 'stage': 'PRIVATE'}).encode(),
                    json.dumps({**valid, 'schema': True}).encode(),
                    b'{"event":"PRIVATE",' + encoded[1:],
                    json.dumps({**valid, 'status': 'failed', 'error_class': 'PRIVATE'}).encode(),
                    json.dumps({**valid, 'reason': 'unexpected-local-conversation-history'}).encode(),
                    json.dumps({**valid, 'status': 'failed', 'error_class': 'HostProtocolError',
                                'reason': 'PRIVATE text'}).encode(),
                    json.dumps({**valid, 'status': 'failed', 'error_class': 'HostProtocolError',
                                'reason': 'a' * 300}).encode()[:250]):
            self.assertIsNone(validate_line(raw))
        # A failed stage may carry the fired rule as a bounded slug.
        failed = {**valid, 'status': 'failed', 'error_class': 'HostProtocolError',
                  'reason': 'every-observed-tool-call-requires-one-local-result'}
        self.assertEqual(json.loads(validate_line(json.dumps(failed).encode())), failed)
        parser = Records()
        self.assertEqual(list(parser.feed(b'x' * 10000)), [])
        self.assertLessEqual(len(parser.buffer), 256)
        accepted = list(parser.feed(b'\n' + encoded[:20]))
        accepted += list(parser.feed(encoded[20:] + b'\n'))
        self.assertEqual(accepted, [validate_line(encoded)])


# --- Merged from workspaces/test_hermes_project_context.py ---

class HermesProjectContextTests(TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def read(self, arguments=None):
        return json.loads(bounded_project_context(arguments or {}, root=self.root))


    def test_escape_symlink_missing_and_non_file_fail_closed(self):
        outside = self.root.parent / (self.root.name + "-outside")
        outside.write_text("secret")
        os.symlink(outside, self.root / "escape")
        (self.root / "directory").mkdir()
        try:
            cases = {
                "../outside": "stay inside",
                "escape": "escapes or is unavailable",
                "missing": "escapes or is unavailable",
                "directory": "not a regular file",
            }
            for path, message in cases.items():
                with self.subTest(path=path):
                    result = self.read({"paths": [path]})
                    self.assertFalse(result["success"])
                    self.assertIn(message, result["error"])
        finally:
            outside.unlink()


    def test_registers_the_closed_platform_declaration(self):
        registered = {}

        class Registry:
            def register(self, **kwargs):
                registered.update(kwargs)

        with mock.patch.dict("sys.modules", {
                "tools": SimpleNamespace(),
                "tools.registry": SimpleNamespace(registry=Registry()),
        }):
            install_project_context_tool()

        self.assertEqual(registered["name"], "project_context")
        self.assertEqual(registered["toolset"], "project_context")
        self.assertFalse(registered["schema"]["parameters"]["additionalProperties"])
