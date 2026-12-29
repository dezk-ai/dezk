"""The fixed an internal change case set against the completion policy table.

Since the ADR 0250 amendment of 2026-11-20 the table has three rows: an empty answer, a tool call
written as text, and a stop before the work is done when the model's Check before ending is on.
``case_decision`` builds the facts the broker gives the table, as ``respond_v2`` does, and maps the
broker's own gates: an incomplete response stops and a round with tool calls continues before the table is asked.
"""
from collections import Counter
from dataclasses import dataclass
import json
from unittest import TestCase

from .completion_policy import RULES, Facts, _holding, decide
from .model_broker import without_context_preload
from .model_follow_through import RepeatedProse
from .model_ledger import failed_step
from .routine_problem_tools import TOOL_NAME as ROUTINE_PROBLEM

# The fixed case set (formerly workspaces/completion_cases.py). Each case states the facts the
# model broker has when a model round ends: the member's request, the round's answer text, the declared tools, the
# turn's earlier transcript records and this round's guest-declared results. The expected outcome is the broker's
# decision for that round, written as ``terminal``, ``terminal:reason`` or ``terminal:reason:diagnostic``:
# ``complete``, ``ask``, ``continue`` (tool calls), ``stop`` (incomplete response), ``correct:<reason>`` (one
# corrective continuation) or ``fail:<reason>:<diagnostic>``. The cases come from the detector and broker tests
# and the observed iterations those tests name. They are application guards; the case set does not prove that any
# answer is true.

# A case that declares a connector names one tool of an MCP connection.
CONNECTOR = ('connector.example-mcp.search',)
STOCKS = 'update me on stocks'
# A question from the live runs of 2026-11-05.
MAYA = 'what did Maya say about the budget?'
PROMISE = 'Let me pull live quotes rather than talk about it.'
INBOX = 'Check the inbox and tell me about new client mail.'
DOCX = 'Create a DOCX file with terminal and print DOCX_SKILL_OK only after verification.'


@dataclass(frozen=True)
class Case:
    name: str
    source: str
    user: str
    answer: str
    expect: str
    tools: tuple = ('terminal',)
    bridged: tuple = ()
    prior: tuple = ()
    room: bool = False
    clarification: bool = False
    tool_calls: int = 0
    complete: bool = True
    correction_available: bool = True
    final_round: bool = False
    # The host has told the model of its round or time limit.
    paced: bool = False
    # The round ended before half the turn's round limit.
    early: bool = False
    # The model's check before a tool turn ends early is on.
    check_ending: bool = False
    # The reasons that already corrected this turn.
    corrected: frozenset = frozenset()
    # The model sets no correction limit and the turn took the default number of corrections.
    repeats_spent: bool = False
    tools_closed: bool = False
    agent_reply: bool = False
    # A schedule woke the turn (ADR 0313 amendment).
    scheduled: bool = False
    # The round that asked a scheduled run about a retried step.
    asked: int = 0


def wrap(record, origin='host-observed', round_number=1):
    return {'round': round_number, 'origin': origin, 'provenance': None, 'record': record}


def tool(name, content='ok', *, call_id=None, origin='host-observed', arguments=None):
    call_id = call_id or 'call-' + name
    return (wrap({'type': 'tool_call', 'id': call_id, 'name': name, 'arguments': arguments or {}}),
            wrap({'type': 'tool_result', 'tool_call_id': call_id, 'name': name, 'content': content}, origin))


EXPORT_FAILED = tool('terminal', '{"exit_code": 1}', call_id='a', arguments={'command': 'export'})
LISTED = tool('terminal', '{"exit_code": 0}', call_id='b', arguments={'command': 'ls'})


def terminal(exit_code, output, origin='guest-declared'):
    return (wrap({'type': 'tool_result', 'tool_call_id': 'call-terminal', 'name': 'terminal',
                  'content': json.dumps({'exit_code': exit_code, 'output': output})}, origin),)


def message(text):
    return (wrap({'type': 'message', 'role': 'assistant', 'content': text}),)


def todo(content, status='pending', call_id='todo'):
    return (wrap({'type': 'tool_call', 'id': call_id, 'name': 'todo_list',
                  'arguments': {'todos': [{'id': '1', 'content': content, 'status': status}]}}),)


def mcp(name, outcome='read', *, bridged=False, preload=False, origin='host-observed'):
    call = {'type': 'tool_call', 'id': 'call-' + name, 'name': name, 'arguments': {'project_id': 'example/project'}}
    if bridged:
        call.update(bridge_name='tool_call', bridge_arguments={'name': name, 'arguments': call['arguments']})
    if preload:
        call['preload'] = True
    return (wrap(call, origin), wrap({'type': 'tool_result', 'tool_call_id': call['id'], 'name': name,
                                      'content': json.dumps({'outcome': outcome})}, origin))


C = Case
CASES = (
    C('tool call as text after an answer', 'issue #877, #1275', STOCKS,
      'Batch 1 is read.\n\nSay continue for the next phase.\n\n<tool_call>\n<function=web_search>\n<parameter=query>stock quotes',
      'correct:tool_call_as_text'),
    C('tool call as text after say', 'issue #877, live run 2026-11-06', 'what did Maya say about the budget?',
      '<tool_call>\n<function=mcp__slack__slack_search_public>\n<parameter=query>budget</parameter>\n</function>\n</tool_call>',
      'correct:tool_call_as_text'),
    C('tool call as text with a prefix on each tag', 'live run 2026-12-27', 'write my notes',
      'Reading the procedure directly.\n\n<atem:function_calls>\n<atem:invoke name="catalog_skills.view">\n'
      '<atem:parameter name="name">notes</atem:parameter>\n</atem:invoke>\n</atem:function_calls>',
      'correct:tool_call_as_text'),
    C('tool call form that the member asked about', 'review of #644', 'what does <x:invoke name="a"> mean?',
      'It opens a call:\n\n<x:invoke name="a">\n</x:invoke>', 'complete'),
    C('tool call as text after other XML in the request', 'review of #645', 'check <invoke name="A" partnerLink="b"/>',
      '<tool_call>\n<function=search>', 'correct:tool_call_as_text'),
    C('function form that the member asked about', 'review of #645', 'what does <function=search> do?',
      'It opens a call:\n\n<function=search>{}</function>', 'complete'),
    C('other XML with an invoke tag', 'live run 2026-12-27', 'show the process step',
      '```xml\n<invoke name="Check" partnerLink="shop" operation="check"/>\n```', 'complete'),
    C('tool call as text again', 'issue #877', STOCKS, '<function=search>{}</function>',
      'fail:tool_call_as_text:action-not-completed', correction_available=False),
    # The ledger allows a correction again only after a round that called tools.
    C('tool call as text after a corrected call', 'live run 2026-12-28', 'show me the new page',
      'Showing it now.\n\n<invoke name="file_show">', 'correct:tool_call_as_text', prior=tool('file.undo'),
      corrected=frozenset({'tool_call_as_text'})),
    C('tool call as text after the default corrections', 'live run 2026-12-28', 'show me the new page',
      'Showing it now.\n\n<invoke name="file_show">', 'fail:tool_call_as_text:action-not-completed',
      prior=tool('file.undo'), corrected=frozenset({'tool_call_as_text'}), repeats_spent=True),
    # Qwen 3.8 in a live run, 2026-11-17, stopped on wordings the promise check misses; the backstop asks once.
    C('qwen continuing with batch', 'issue #1227', 'find 15 venues and write venues.csv', '5 confirmed. Continuing with batch 2.',
      'correct:stopped_early', prior=tool('web_search'), early=True, check_ending=True),
    C('qwen merging after a semicolon', 'issue #1227', 'find 8 brokers and write prospects.csv',
      'A file already exists at that path.\n\nExisting file has 8 rows; merging my 4 newly-verified additions in '
      'place of the 4 unverified rows.', 'complete', prior=tool('web_search'), early=True),
    C('qwen let me after a report', 'issue #1232', 'find 15 venues and write venues.csv',
      '20 confirmed. Let me verify a few strong venue/engine candidates to curate the best 15.\n\nLet me confirm the '
      'exact body text of the two pages whose previews showed mostly nav menus.', 'complete',
      prior=tool('web_search'), early=True),
    C('need n more with the model check', 'issue #1234', 'find 15 venues and write venues.csv',
      "Confirmed: GSR, MultiBank (MEX Exchange), Taurex, M4Markets. That's 11. Need 4 more \u2014 AxiPrime, FXTM Edge, "
      'Versus Trade, and 2026 announcements.', 'correct:stopped_early', prior=tool('web_search'), early=True,
      check_ending=True),
    # Qwen 3.8 in a live run, 2026-11-20, stopped again after its one correction and the narration
    # stood as the answer. A later stop is checked again; the ledger and the model's limit bound the corrections.
    C('continuing after the model check', 'issue #1325', 'find 15 venues and write venues.csv',
      '5 confirmed. Continuing with batch 2.', 'correct:stopped_early', prior=tool('web_search'), early=True,
      check_ending=True, corrected=frozenset({'stopped_early'})),
    # Haiku 5.5 in a live run, 2026-11-20, stopped again after each of 8 corrections. After the default
    # number of corrections the stop is not corrected again; the broker asks for the final answer instead.
    C('continuing after the default corrections', 'issue #1325', 'find 15 venues and write venues.csv',
      "I'll finish the remaining checks now.", 'complete:stopped_early', prior=tool('web_search'), early=True,
      check_ending=True, corrected=frozenset({'stopped_early'}), repeats_spent=True),
    # Haiku 5.5 in a live run, 2026-11-20, answered its second correction by asking the member again,
    # with no tool call. A stop again with no tool round since the correction is held for the final answer round.
    C('asking again right after a correction', 'issue #1325', 'find 15 venues and write venues.csv',
      'Shall I continue with the remaining checks?', 'complete:stopped_early', prior=tool('web_search'), early=True,
      check_ending=True, corrected=frozenset({'stopped_early'}), correction_available=False),
    C('promise incomplete stream', 'test_incomplete_provider_response_never_requests_correction', 'hello', PROMISE,
      'stop', complete=False),
    C('promise with a tool call', 'ADR 0068 bounded promise-only continuation', 'hello', PROMISE, 'continue',
      tool_calls=1),


    # ADR 0313 amendment: a scheduled run can end with nothing to report, but not over a failed step.
    C('routine with nothing to report', 'ADR 0313 amendment', INBOX, 'Nothing new.\n\n[SILENT]', 'complete',
      prior=tool('mail.search', '{"outcome": "empty"}'), scheduled=True, early=True, check_ending=True),
    C('routine silent after a failed command', 'ADR 0313 amendment', INBOX, '[SILENT]', 'correct:silent_after_failure',
      prior=tool('terminal', '{"exit_code": 1, "output": "boom"}'), scheduled=True),
    C('routine silent after a lost connection', 'ADR 0313 amendment', INBOX, 'SILENT', 'correct:silent_after_failure',
      prior=tool('mail.search', '{"outcome": "credential-expired"}') + tool('terminal', '{"exit_code": 0}'), scheduled=True),
    C('routine silent after an MCP error', 'ADR 0313 amendment', INBOX, '[SILENT]', 'correct:silent_after_failure',
      prior=tool('connector.crm.find', 'The MCP tool reported an error: no access'), scheduled=True),
    C('routine silent after its problem report', 'ADR 0313 amendment', INBOX, '[SILENT] No change.',
      'correct:silent_after_failure', prior=tool(ROUTINE_PROBLEM, '{"reported": true}'), scheduled=True),
    C('routine silent after the same call worked', 'ADR 0313 amendment', INBOX, '[SILENT]', 'complete',
      prior=EXPORT_FAILED + tool('terminal', '{"exit_code": 0}', call_id='b', arguments={'command': 'export'}),
      scheduled=True),
    # The host cannot tell a corrected retry from unrelated work, so the model decides once.
    C('routine silent after another command worked', 'ADR 0313 amendment', INBOX, '[SILENT]',
      'correct:silent_after_retry', prior=EXPORT_FAILED + LISTED, scheduled=True),
    C('routine confirms that the retry was enough', 'ADR 0313 amendment', INBOX, '[SILENT]', 'complete',
      prior=EXPORT_FAILED + LISTED, scheduled=True, corrected=frozenset({'silent_after_retry'}), asked=2,
      correction_available=False),
    C('routine silent over a failure after the question', 'ADR 0313 amendment', INBOX, '[SILENT]',
      'fail:silent_after_retry:action-not-completed', scheduled=True, corrected=frozenset({'silent_after_retry'}),
      prior=tuple({**item, 'round': 3} for item in EXPORT_FAILED + LISTED), asked=2),
    C('routine silent after another command in the final round', 'ADR 0313 amendment', INBOX, '[SILENT]',
      'fail:silent_after_retry:action-not-completed', prior=EXPORT_FAILED + LISTED, scheduled=True,
      final_round=True),
    C('routine silent after another command with no correction left', 'ADR 0313 amendment', INBOX, '[SILENT]',
      'fail:silent_after_retry:action-not-completed', prior=EXPORT_FAILED + LISTED, scheduled=True,
      correction_available=False),
    C('routine silent when the last command failed', 'ADR 0313 amendment', INBOX, '[SILENT]',
      'correct:silent_after_failure', prior=LISTED + EXPORT_FAILED, scheduled=True),
    C('routine silent again after the correction', 'ADR 0313 amendment', INBOX, '[SILENT]',
      'fail:silent_after_failure:action-not-completed', prior=tool('terminal', '{"exit_code": 1}'), scheduled=True,
      corrected=frozenset({'silent_after_failure'})),
    C('routine silent in the final round', 'ADR 0313 amendment', INBOX, '[SILENT]',
      'fail:silent_after_failure:action-not-completed', prior=tool('terminal', '{"exit_code": 1}'), scheduled=True,
      final_round=True),
    C('routine reports after a failure', 'ADR 0313 amendment', INBOX, 'I could not read the inbox.', 'complete',
      prior=tool('terminal', '{"exit_code": 1}'), scheduled=True),
    C('routine report that ends with the marker', 'ADR 0313 amendment', INBOX, 'New mail: ' + 'a client asks. ' * 20
      + '\n[SILENT]', 'complete', prior=tool('terminal', '{"exit_code": 1}'), scheduled=True),
    C('routine silent after a corrected tool search', 'ADR 0313 amendment', INBOX, '[SILENT]', 'complete',
      prior=tool('tool_call', '{"error": "catalog-query-invalid"}') + tool('mail.search', '{"outcome": "empty"}'),
      scheduled=True),
    C('routine whose result is no reply', 'ADR 0313 amendment', INBOX, 'No reply.', 'complete',
      prior=tool('terminal', '{"exit_code": 1}'), scheduled=True),
    C('routine with an empty answer', 'ADR 0313 amendment', INBOX, '', 'correct:model_answer_empty', scheduled=True),
    C('routine empty again after it was asked', 'ADR 0313 amendment', INBOX, '',
      'fail:model_answer_empty:model-answer-empty', scheduled=True, corrected=frozenset({'model_answer_empty'})),
    C('marker in a member turn', 'ADR 0313 amendment', INBOX, '[SILENT]', 'complete',
      prior=tool('terminal', '{"exit_code": 1}')),

    # Terminal shapes; of these only an empty answer takes a correction.
    C('clarify call', 'ADR 0097 clarification', 'Book the meeting.', 'Which day works for you?', 'ask',
      tools=('clarify', *CONNECTOR), clarification=True),
    C('clarify after a promise', 'ADR 0097 clarification', STOCKS, PROMISE + '\nWhich ticker?', 'ask',
      tools=('clarify',), clarification=True),
    C('empty answer', 'ADR 0068 nonempty terminal answer', 'hello', '', 'correct:model_answer_empty'),
    C('empty answer in the final round', 'ADR 0068 nonempty terminal answer', 'hello', '',
      'fail:model_answer_empty:model-answer-empty', final_round=True),
    C('whitespace answer', 'ADR 0068 nonempty terminal answer', 'hello', '  \n',
      'fail:model_answer_empty:model-answer-empty',
      prior=message('Checking.') + tool('terminal'), correction_available=False),
    C('empty answer without tools', 'ADR 0068 nonempty terminal answer', 'hello', '',
      'correct:model_answer_empty',
      tools=()),
    C('tool round', 'ADR 0068 host-owned model rounds', 'Summarize my unread email.', 'Checking.', 'continue',
      tools=CONNECTOR, tool_calls=1),
    C('incomplete summary', 'ADR 0068 bounded promise-only continuation', 'Summarize my unread email.',
      'Your inbox is quiet.', 'stop', tools=CONNECTOR, complete=False),


    C('one question first', 'issue #832', MAYA, 'Which account should I search?', 'ask', clarification=True,
      tools=CONNECTOR),

)


@dataclass(frozen=True)
class StreamCase:
    name: str
    source: str
    user: str
    text: str
    expect: str  # 'stop' or 'continue'


STREAM_CASES = (
    StreamCase('standing by', 'test_repeated_prose_is_detected_across_arbitrary_stream_chunks',
               'change the schedule to every 5 minutes', 'Next report at 5pm.\n' + 'Standing by.\n\n' * 20, 'stop'),
    StreamCase('runaway correction', 'test_runaway_correction_stops_without_replaying_or_confirming_action',
               'change the schedule to every 5 minutes', 'Standing by.\n' * 40, 'stop'),
    StreamCase('requested repetition', 'RepeatedProse legitimate repetition',
               'Repeat this sentence twenty times', 'Standing by.\n' * 20, 'continue'),
    StreamCase('fenced code', 'RepeatedProse legitimate repetition',
               'Write a program', '```python\n' + 'print("hello")\n' * 20 + '```\n', 'continue'),
    StreamCase('tilde fence', 'RepeatedProse legitimate repetition',
               'Write a program', '~~~python\n' + 'print("hello")\n' * 20 + '~~~\n', 'continue'),
    StreamCase('distinct lines', 'RepeatedProse legitimate repetition',
               'Summarize', ''.join('Different line %s\n' % n for n in range(50)), 'continue'),
    StreamCase('alternating lines', 'RepeatedProse 2-line alternating loop',
               'Summarize', 'Standing by.\nSomething else.\n' * 20, 'stop'),
    StreamCase('fifteen repeats', 'RepeatedProse bound', 'Summarize', 'Standing by.\n' * 15, 'continue'),
    StreamCase('sixteen repeats', 'RepeatedProse bound', 'Summarize', 'Standing by.\n' * 16, 'stop'),
    StreamCase('short lines', 'RepeatedProse bound', 'Summarize', 'ok\n' * 40, 'continue'),
)


CORRECTION_REASONS = tuple(rule.reason for rule in RULES if rule.correctable)


def case_facts(case):
    return Facts(
        user_text=case.user, answer=case.answer, declared=tuple(case.tools) + tuple(case.bridged),
        records=tuple(without_context_preload(list(case.prior))),
        room=case.room, clarification=case.clarification,
        correction_available=case.correction_available, final_round=case.final_round, paced=case.paced,
        early=case.early, check_ending=case.check_ending, corrected=case.corrected, repeats_spent=case.repeats_spent,
        tools_closed=case.tools_closed, agent_reply=case.agent_reply, scheduled=case.scheduled,
        failed_step=failed_step(without_context_preload(list(case.prior)), case.asked))


def case_decision(case):
    if not case.complete:
        return 'stop'
    if case.tool_calls:
        return 'continue'
    decision = decide(case_facts(case))
    return ':'.join(part for part in (decision.terminal, decision.reason, decision.diagnostic) if part)


def stream_decision(case):
    """The streaming guard over one-character, seven-character and whole-text
    chunks; the chunkings must agree."""
    outcomes = set()
    for size in (1, 7, len(case.text)):
        detector = RepeatedProse(case.user)
        stopped = any(detector.feed(case.text[i:i + size]) for i in range(0, len(case.text), size))
        outcomes.add('stop' if stopped else 'continue')
    return outcomes.pop() if len(outcomes) == 1 else 'chunking-mismatch'


def measures(decide):
    """Corrections, failures and provider requests over the case set.

    Each case is one provider request. A corrective continuation adds one.
    A ``continue`` case goes on with its tool results in the ordinary tool
    loop, which the completion policy does not decide, so it adds none here."""
    outcomes = {case.name: decide(case) for case in CASES}
    kinds = Counter(outcome.split(':')[0] for outcome in outcomes.values())
    reasons = Counter(outcome.split(':')[1] for outcome in outcomes.values() if ':' in outcome)
    return {'outcomes': outcomes, 'kinds': dict(kinds), 'reasons': dict(reasons),
            'provider_requests': len(CASES) + kinds['correct']}


class CompletionCaseSetTests(TestCase):


    def test_every_stream_case_has_its_recorded_outcome(self):
        for case in STREAM_CASES:
            with self.subTest(case=case.name):
                self.assertEqual(stream_decision(case), case.expect)


    def test_every_correction_reason_corrects_and_is_the_only_rule_in_two_cases(self):
        outcomes = measures(case_decision)['outcomes']
        for case in CASES:
            with self.subTest(case=case.name):
                self.assertEqual(outcomes[case.name], case.expect)
        corrected = Counter(outcome.split(':')[1] for outcome in outcomes.values() if outcome.startswith('correct:'))
        failed = Counter(outcome.split(':')[1] for outcome in outcomes.values() if outcome.startswith('fail:'))
        sole = Counter()
        for case in CASES:
            if case.complete and not case.tool_calls:
                # A row that cannot correct and comes first decides the case.
                holding = [rule.reason for rule in _holding(case_facts(case))]
                reasons = [reason for reason in holding if reason in CORRECTION_REASONS]
                if len(reasons) == 1 and holding[0] == reasons[0]:
                    sole[reasons[0]] += 1
        for reason in CORRECTION_REASONS:
            with self.subTest(reason=reason):
                self.assertGreaterEqual(corrected[reason], 1)
                self.assertGreaterEqual(sole[reason], 2)
        self.assertGreaterEqual(failed['model_answer_empty'], 1)
