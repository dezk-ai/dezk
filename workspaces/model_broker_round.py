"""Per-round v2 execution phase runner extracted from ``workspaces.model_broker``.

Owns ``_RespondV2Round`` for ``ModelBroker._respond_v2`` (ADRs 0021, 0022, 0111, 0243).
Shared broker constants, helpers, and exception types are resolved dynamically
through ``workspaces.model_broker`` so test patches on that module take effect.
"""
import importlib
import math
import re
import sys

from . import background_questions
from .denials import PROVIDER_WAIT_CODES, ProviderTransportTimeout, connection_failure

STREAM_IDLE_TIMEOUT_SECONDS = 180
_NO_USAGE = {'input_tokens': 0, 'output_tokens': 0}  # Of a request that the provider refused.


class _StreamIdleTimeoutError(TimeoutError):
    """Raised when a provider stream produces no progress within the idle ceiling."""


def _mb():
    """Return the live ``workspaces.model_broker`` module so patches on it take effect."""
    module = sys.modules.get('workspaces.model_broker')
    if module is None:
        module = importlib.import_module('workspaces.model_broker')
    return module


class _RespondV2Round:
    """Per-round state and phase runner for ``ModelBroker._respond_v2``."""

    def __init__(self, broker, channel, request, *, canceled=None, deliver=None):
        mb = _mb()
        self.broker = broker
        self.channel = channel
        self.request = request
        self.canceled = canceled
        self.deliver = deliver
        self.round_started = 0.0
        self.spent = {'provider_seconds': 0.0, 'review_seconds': 0.0, 'alignment_seconds': 0.0}
        self.tool_seconds = 0.0
        self.round_number = self.initial = self.grant = self.context = None
        self.round_limit = self.last_round = mb.DEFAULT_ROUNDS
        self.host_clock = ''
        self.lane = mb.PARENT_LANE
        self.records, self.prior, self.existing = [], [], []
        self.start = self.end = self.boundary = 0
        self.outstanding, self.host_resolved = [], []
        self.bot = None
        self.bot_tools, self.proxy_stubs = (), frozenset()
        self.declared, self.bridged, self.presented, self.event_tools = [], [], (), []
        self.guest_records, self.expected, self.receipts = [], [], []
        self.wrapup_notice = ''
        self.time_final = self.repeat_final = self.streak_final = self.shell_noop_final = False
        self.limit_final = self.content_final = False
        self.repeat_rounds = self.streak = self.shell_noop_count = 0
        self.streak_tool = None
        self.provider_records, self.model_records = [], []
        self.prefix = self.raw_context = self.reviewed = self.assembled = self.alignment = None
        self.window_note = ''
        self.preserves_thinking = self.keep_runtime = self.legacy_time_round = self.correction_used = False
        self.thinking_calls, self.thinking_texts, self.request_options, self.closed_options = {}, {}, {}, {}
        self.turn_messages, self.unkept = [], []
        self.steering = []
        self.built = 0
        self.turn_time_text, self.round_time_sample = '', None
        self.payload = self.metadata = self.policy_input = self.reservation = self.event = None
        self.input_bound = self.reserve = 0
        self.request_digest = self.declarations_digest = ''
        self.policy_pending = False
        self.accepted = self.attempted = self.terminal = False
        self.ledger_checked = self.round_recorded = False
        self.handled_exception = self.undeclared_assistant_call = False
        self.stream = self.pending = self.round_calls = None
        self.outcome = 'denied'
        self.usage = self.charge = self.cache = self.policy_outcome = self.terminal_diagnostic = None
        self.observed, self.observation_receipts, self.host_results = [], [], []
        self.round_records = []
        self.answered_pending, self.buffered_text, self.round_text = [], [], []
        self.clarification = self.clarification_questions = self.repeated_prose = self.host_answer = None
        self.shown_answer = None
        self._pending_clarification = None
        self.observation_start = self.decoded_text_bytes = self.round_argument_bytes = 0
        self.provider_sequence = -1
        self.argument_bytes = mb.LEGACY_ARGUMENT_BYTES
        self.answer_limit = mb.LEGACY_ANSWER_BYTES
        self.answered = self.separator = self.user_text = ''
        self.answer_bytes = self.answer_sequence = self.round_answer_start = self.delivered_bytes = 0
        self.held_turn = self.hold_final = False
        self.connect_retry_used = self.stream_retry_used = self.timeout_retry_used = False
        self.server_retries = 0
        self.provider_waits = False  # The turn waits for its model provider and does not end here.
        self.last_content_at = self.progress_seen = None
        self._round_start_answer_bytes = 0
        self._round_start_decoded_text_bytes = 0

    def prepare_authority_and_context(self):
        mb = _mb()
        broker = self.broker
        if (not callable(broker.agent_context) or not callable(broker.agent_append)
                or not callable(broker.agent_review) or not hasattr(broker.profile, 'request')):
            raise mb.ProviderDenied('Model v2 profile unavailable.')
        broker.last_diagnostic = None
        broker._mark('round_received')
        self.round_started = broker.monotonic()
        self.round_number = self.request.get('round') if isinstance(self.request, dict) else None
        self.initial = broker._initial_context if self.round_number == 1 else None
        try:
            self.grant = broker.check(self.channel, broker._initial_grant if self.initial is not None else None)
        except mb.ProviderDenied:
            if not broker.attempt_deadline_passed():
                raise
            # ADR 0316 amendment of 2026-12-20: a job attempt whose run deadline passed between rounds pauses.
            from .denials import DiagnosticDenied, diagnostic
            broker.last_diagnostic = diagnostic('run-deadline')
            raise DiagnosticDenied('run-deadline') from None
        try:
            self.round_limit = broker.turn_round_limit(self.grant)
        except mb.ModelTurnAuthorityDenied:
            denied_round, request_id, _ = mb.ModelLedger.round_request(self.request)
            return mb.build_terminal_event(request_id, denied_round, 'denied')
        if type(self.round_number) is int and self.round_number > self.round_limit:
            raise mb.ProviderDenied('Model round exceeds the turn round limit.')
        if self.initial is None:
            self.context = broker._turn_context(self.grant)
        else:
            self.context = self.initial
            broker._initial_grant = None
            broker._initial_context = None
        # Each round sees the turn's own host tool view.
        broker._turn_host_tools(self.context)
        from .model_runtime_clock import host_clock_checked
        self.host_clock = host_clock_checked(self.context['host_clock']) if 'host_clock' in self.context else ''
        self.steering = self.context.get('steering') or []
        self.records = self.context['records']
        # The conversation state that the content service holds, which only a route reads (docs/editions.md).
        broker._turn_route_state = broker._route_state(self.context)
        # ADR 0230: the parent and its delegated children share one round sequence.
        self.lane = mb.PARENT_LANE if broker.delegated_child is None else broker.delegated_child['lane']
        if type(self.round_number) is int and broker.delegated_child is None:
            mb.claim_round(broker._round_sequence, self.lane, self.round_number)
        broker._mark('round_context_ready')
        broker._check_browser_sources(self.grant, self.records)
        return None

    def validate_transcript_and_segment(self):
        mb = _mb()
        broker = self.broker
        records = self.records
        round_number = self.round_number
        transcript_rounds = [wrapper.get('round') for wrapper in records]
        if (any(type(value) is not int for value in transcript_rounds)
                or any(left > right for left, right in zip(
                    transcript_rounds, transcript_rounds[1:], strict=False))):
            raise mb.ProviderDenied('Model round transcript is not contiguous.')
        current = [index for index, wrapper in enumerate(records)
                   if wrapper.get('round') == round_number]
        self.start = current[0] if current else len(records)
        self.end = current[-1] + 1 if current else self.start
        if (current != list(range(self.start, self.end))
                or type(round_number) is int and not current
                and any(value >= round_number for value in transcript_rounds)):
            raise mb.ProviderDenied('Model round transcript is not contiguous.')
        self.prior, self.existing = records[:self.start], records[self.start:self.end]
        self.outstanding = broker._outstanding(self.prior)
        self.host_resolved = [wrapper['record']['tool_call_id'] for wrapper in self.prior
                              if wrapper['origin'] == 'host-observed'
                              and wrapper['record']['type'] == 'tool_result']
        mb.validate_request(self.request, outstanding=[(wire['id'], wire['name'])
                                                    for call in self.outstanding
                                                    for wire in (broker._bridge_call(call),)],
                         host_resolved=self.host_resolved)
        # A host tool's result comes only from the host: in-round, or when the
        # guest called it. Check the semantic outstanding call as well as the
        # wire name because a tool-search result names the wrapper.
        outstanding_by_id = {item['id']: item for item in self.outstanding}
        # ADR 0316: the one exception is the closed note of a resumed turn for a call whose result a restart lost.
        from .model_ledger import RESUME_UNKNOWN_NOTE
        if broker.host_tools is not None and any(
                item.get('role') == 'tool'
                and (item.get('name') in broker.host_tools
                     or outstanding_by_id.get(item.get('tool_call_id'), {}).get('name')
                     in broker.host_tools)
                and not ((round_number, item.get('tool_call_id')) in broker._resume_notes
                         and item.get('content') == RESUME_UNKNOWN_NOTE)
                for item in self.request.get('segment', [])):
            raise mb.ProviderDenied('Guest result for a host tool.')

    def resolve_round_tools(self):
        mb = _mb()
        broker = self.broker
        self.bot = broker._bot_record(self.context)
        self.bot_tools = mb._bot_tools(self.bot)
        self.proxy_stubs = frozenset()
        if broker.assistant is not None:
            # ADR 0209 phase 2: the assistant's closed surface, built by the host for each round.
            self.declared, self.presented, self.event_tools, self.bot_tools = broker._assistant_round(
                self.context, self.request.get('tools', []), self.prior)
            self.bridged = []
            if self.deliver is not None:
                self.deliver = broker._assistant_deliver(self.deliver)
        else:
            self.declared = broker._declared_tools(self.request.get('tools', []), self.bot_tools)
            self.proxy_stubs = broker._proxy_mcp_stubs(self.request.get('tools', []))
            self.bridged = broker._bridged_host_tools(self.request.get('tools', []), self.bot_tools)
            self.presented = broker._directly_presented(self.declared, self.bridged)
            if self.presented:
                direct_decls = getattr(broker, '_direct_declarations', {})
                self.declared = self.declared + [
                    mb.deepcopy(direct_decls.get(name, broker.host_tools[name]['declaration']))
                    for name in sorted(self.presented)]
                self.bridged = [name for name in self.bridged if name not in self.presented]
            self.event_tools = self.declared
        if getattr(broker.profile, 'accepts_closed_tools', False):
            # An event may name the host's reserved tool; the provider is not offered it.
            self.event_tools = self.event_tools + [mb.deepcopy(mb.UNAVAILABLE_DECLARATION)]

    async def append_guest_segment_and_preload(self):
        mb = _mb()
        broker = self.broker
        self.guest_records = [broker._segment_record(item, self.outstanding)
                              for item in self.request.get('segment', [])]
        self.expected = [mb.ConversationStore.agent_record(
            self.round_number, 'guest-declared', item) for item in self.guest_records]
        if self.existing and (len(self.existing) < len(self.expected)
                              or self.existing[:len(self.expected)] != self.expected
                              or any(item['origin'] != 'host-observed'
                                     for item in self.existing[len(self.expected):])):
            raise mb.ProviderDenied('Conflicting model round transcript.')
        self.receipts = []
        for offset, record in enumerate(self.guest_records, self.start):
            receipt = broker.agent_append(
                self.grant, self.round_number, offset, 'guest-declared', record)
            broker.check(self.channel, self.grant)
            self.receipts.append(receipt)
        broker._mark('round_segment_ready')
        self._record_trajectory_facts()
        if broker.assistant is not None:
            broker._assistant_marks(self.grant, self.context, self.prior + self.expected)
        preload = broker._context_preload_round(
            self.channel, self.grant, self.request, self.context, self.initial, self.prior,
            self.existing, self.guest_records, self.declared, self.round_limit)
        if preload is not None:
            for index, record in enumerate(preload):
                if self.deliver is not None:
                    wire = broker._bridge_call(record)  # a bridged fetch goes as the guest's bridge call
                    await self.deliver(mb.build_tool_call_event(
                        self.request['request'], self.round_number, record['id'], wire['name'],
                        wire['arguments'], declared_tools=broker._preload_declarations,
                        observed_call_ids=[item['id'] for item in preload[:index]]))
            broker._mark('round_preloaded')
            # The next round's wait starts here; the preload's calls run on the computer meanwhile.
            broker._last_round_end = (broker._turn_key(self.grant), broker.monotonic())
            return mb.build_terminal_event(self.request['request'], self.round_number, 'tool_results_required')
        return None

    def evaluate_round_limits(self):
        mb = _mb()
        broker = self.broker
        round_number, round_limit = self.round_number, self.round_limit
        self.wrapup_notice, self.time_final = broker._pace_turn(self.grant, round_number, round_limit)
        if getattr(broker, '_attempt_pause', False):
            # ADR 0316 amendment of 2026-12-20: the job attempt pauses before this round is reserved; the round's
            # guest segment is recorded, and the next attempt sends it again.
            from .denials import DiagnosticDenied, diagnostic
            broker.last_diagnostic = diagnostic('run-deadline')
            raise DiagnosticDenied('run-deadline')
        self.provider_records = self.prior + self.expected
        # Rounds that only repeat earlier work end the turn early. An application guard.
        model_records_for_limits = mb.without_context_preload(self.provider_records)
        self.repeat_rounds = (mb.repeated_work_rounds(
            model_records_for_limits, cleared_call_ids=broker._cleared_ids_for(self.grant))
                              if round_number < round_limit and not self.time_final else 0)
        self.repeat_final = self.repeat_rounds >= mb.REPEATED_WORK_FINAL_ROUNDS
        if self.repeat_final:
            broker.repeat_stop = {'round': round_number, 'rounds': self.repeat_rounds}
        self.shell_noop_count = (mb.shell_noop_rounds(model_records_for_limits)
                                 if round_number < round_limit and not self.time_final and not self.repeat_final else 0)
        self.shell_noop_final = self.shell_noop_count >= mb.SHELL_NOOP_FINAL_ROUNDS
        if self.shell_noop_final:
            self.repeat_final = True
            broker.repeat_stop = {'round': round_number, 'rounds': self.shell_noop_count,
                                  'tool': 'terminal', 'reason': 'shell_noop'}
        self.streak, self.streak_tool = (
            mb.same_tool_rounds(model_records_for_limits)
            if round_number < round_limit and not self.time_final and not self.repeat_final else (0, None))
        self.streak_final = self.streak >= mb.SAME_TOOL_FINAL_ROUNDS
        if self.streak_final:
            # One stop for both guards: a same-tool streak ends the turn as repeated work does.
            self.repeat_final = True
            broker.repeat_stop = {'round': round_number, 'rounds': self.streak, 'tool': self.streak_tool}
        # The round after the correction-limit continuation is the final answer round.
        self.limit_final = (round_number < round_limit and not self.time_final and not self.repeat_final
                            and broker.ledger.correction_limit_final(self.grant, round_number))
        if self.limit_final:
            broker.correction_limit_final_round = round_number
        # A turn near the content service's limit for its guest records answers before the refusal ends it.
        from . import conversations
        self.content_final = (round_number < round_limit and not self.time_final and not self.repeat_final
                              and not self.limit_final
                              and mb.guest_content_bytes(self.provider_records)
                              >= mb.CONTENT_FINAL_SHARE * conversations.AGENT_GUEST_CONTENT_LIMIT)
        # The round that ends the turn: the admitted limit, or earlier when
        # the remaining run time leaves no room for another (ADR 0131), or
        # when the latest rounds only repeated earlier work, or after
        # the correction-limit continuation.
        self.last_round = (round_number
                           if self.time_final or self.repeat_final or self.limit_final or self.content_final
                           else round_limit)
        if self.round_number == self.last_round and callable(broker.close_steering):
            self.steering = broker.close_steering(self.grant)
        self.boundary = self.start + len(self.guest_records)

    async def assemble_raw_context(self):
        mb = _mb()
        messages, omitted, dropped_turn, dropped_steps = await self._build_turn_messages()
        # The turns that the content service left out of the middle of a history over its frame bound.
        omitted += 2 * ((self.context.get('compaction') or {}).get('omitted') or {}).get('turns', 0)
        instructions, stable_prefix = self._build_instructions()
        # What the window does not show changes from round to round, so it goes in the host's block at the end and
        # not in the system text: a change at the start of a request makes the provider read the full prompt again.
        self.window_note = ((f'{omitted - len(dropped_turn)} earlier messages of this conversation are not shown; '
                             'ask the user rather than guess about them.' if omitted > len(dropped_turn) else '')
                            + dropped_steps).strip()
        self.raw_context = {
            'instructions': instructions,
            'messages': messages,
            'tools': mb.deepcopy(self.declared),
        }
        # ADR 0193: messages appended after this point are the host's own.
        self._apply_pending_correction()
        self._append_steering_notes()
        self._append_runtime_notice(stable_prefix)

    async def _build_turn_messages(self):
        mb = _mb()
        broker = self.broker
        self.prefix = await broker._compacted_prefix(
            self.channel, self.grant, self.context, canceled=self.canceled, tools=self.declared,
            round_number=self.round_number)
        self.preserves_thinking = getattr(broker.profile, 'preserves_thinking', False)
        self.thinking_calls, self.thinking_texts = (
            mb.thinking_preload_messages(self.provider_records)
            if getattr(broker.profile, 'preserves_thinking', False) else ({}, {}))
        # ADR 0024 amendment of 2026-11-20: the condensed tool results of the unfinished turn before come
        # first, as the turn's own oldest results. A profile that keeps signed thinking cannot take a call without
        # its signature, so it keeps the names-only note.
        carried = ([] if self.preserves_thinking
                   else [broker._model_message(record) for record in self.context.get('carried', ())])
        turn_messages = carried + [
            self.thinking_texts.get(item['record'].get('tool_call_id')) or broker._model_message(item['record'])
            for item in self.provider_records
            if (item['record']['type'] != 'provenance_source'
                and 'programmatic_parent' not in item['record']
                and item['record'].get('id') not in self.thinking_calls)]
        # A long tool-heavy turn clears its oldest tool results before it outgrows the model's window.
        from .conversation_compaction import cleared_tool_results, hidden_context
        endpoint = getattr(broker.profile, 'endpoint', None) or {}
        if endpoint.get('context_tokens'):
            turn_messages, _ = cleared_tool_results(
                self.prefix, turn_messages, context_tokens=endpoint['context_tokens'],
                percent=endpoint.get('compact_at'), scale=broker._clear_scale(self.grant, self.round_number))
            broker._track_cleared(self.grant, turn_messages)
        self.turn_messages = turn_messages
        messages, omitted = mb.window_messages(
            self.prefix['messages'] + turn_messages,
            step=mb.MESSAGE_WINDOW // 2 if broker._stable_prefix() else None)
        # The window keeps the newest messages as the same objects, so a turn message that is not kept was
        # dropped; those steps are listed in the host's block instead of an "ask the user" note.
        kept_ids = {id(message) for message in messages}
        dropped_turn = [message for message in turn_messages if id(message) not in kept_ids]
        dropped_steps = mb.dropped_turn_steps(dropped_turn)
        hidden = hidden_context(self.round_number, turn_messages, omitted, summarized=len(dropped_turn))
        if hidden is not None and type(self.round_number) is int:
            broker.hidden_context[self.round_number] = hidden
        self.unkept = messages
        messages, self.keep_runtime = broker._with_kept_runtime(
            self.grant, messages, turn_messages, broker._stable_prefix() or self.preserves_thinking)
        self.built = len(messages)  # a correction below appends to this list
        return messages, omitted, dropped_turn, dropped_steps

    def _build_instructions(self):
        mb = _mb()
        broker = self.broker
        declared = self.declared
        self.turn_time_text, self.round_time_sample, self.legacy_time_round = broker._turn_time_line(
            self.grant, self.round_number, self.request['request'])
        instructions = (
            (broker._model_instructions(
                self.prefix['instructions'],
                has_web_search=any(tool['function']['name'] == 'web_search' for tool in declared))
             + broker._assistant_instructions())
            + (mb.BACKGROUND_TASK_GUIDANCE if getattr(broker, '_job_turn', False) else '')
            + (mb.GOAL_RUN_GUIDANCE if getattr(broker, '_goal_run', False) else '')
            + mb.turn_identity_guidance(self.bot, getattr(broker.profile, 'endpoint', None))
            + mb.CURRENT_TOOL_GUIDANCE
            + mb.workspace_notes_guidance(mb.workspace_notes_generation(self.request.get('tools', [])))
            + mb.runtime_guidance(legacy=self.legacy_time_round)
            + broker._bridged_tool_guidance(self.bridged)
            + broker._skill_discovery_guidance(declared, self.bridged, self.bot_tools)
            # ADR 0080: the round's web_search note; since ADR 0230 slice 6 the tool is
            # Hermes's own, which the host declares from its own table.
            + broker._public_facts_guidance(declared)
            + (mb.FILE_SHOW_GUIDANCE + (mb.FILE_RESULTS_GUIDANCE if getattr(broker, 'file_results', False) else '')
               if broker._file_show_offered(declared, self.bridged) else ''))
        if any(tool['function']['name'] in {'read_file', 'search_files', 'terminal', 'write_file', 'patch', 'execute_code'}
               for tool in declared):
            instructions += mb.WORKSPACE_FILE_GUIDANCE
        if any(tool['function']['name'] == 'todo_list' for tool in declared):
            instructions += (
                '\n\nWhen a request asks for several separate results, use todo_list for a short plan and update '
                'it as work finishes. Do not plan a question or a request for one result, such as one changed '
                'file. A plan is not execution: perform and verify '
                'the requested work before marking it completed. Open items last to the next turn of '
                'this conversation; clear the list when the work is done or no longer wanted. '
                'Reserve rounds for actual work and the final answer.')
        if any(tool['function']['name'] == 'clarify' for tool in declared) and broker.asks_member():
            instructions += background_questions.GUIDANCE
        elif any(tool['function']['name'] == 'clarify' for tool in declared):
            instructions += (
                '\n\nWhen missing information prevents the requested work, or whenever you ask '
                'the user to choose among options (including A/B or Yes/No confirmations) or '
                'answer two or more structured questions, call clarify once instead of writing '
                'options or numbered questions in plain text. Include short choices (with '
                'multi_select when more than one applies) or a brief placeholder for free-text '
                'questions. Prefer deciding low-stakes details yourself. A clarify call ends '
                'this turn; do not combine it with another tool call or claim that the '
                'requested work was completed.')
        self.correction_used = not broker.ledger.correction_available(self.grant, self.round_number)
        # A prompt-cached turn keeps the system prefix byte-identical across
        # rounds; the round number moves to a notice after the newest result
        # (ADR 0045 amendment 2026-10-07: every iteration 632 round wrote the
        # cache and none read it, because this sentence changed each round).
        stable_prefix = self.preserves_thinking or broker._stable_prefix()
        if declared:
            # browser-hermes-names-v1 declares the read tool as browser_read.
            read_tool = ('browser_read' if any(tool['function']['name'] == 'browser_read' for tool in declared)
                         else 'browser.read')
            instructions += (
                (f'\n\nHost turn budget: at most {mb.ROUND_WORDS[self.round_limit]} model rounds. '
                 if stable_prefix else
                 f'\n\nHost turn budget: this is model round {self.round_number} of {self.round_limit}. ') +
                'Reserve the final round for an answer from the results already obtained. ' +
                (f'Make at most {mb.MAX_TOOL_CALLS} tool calls in one response; more than {mb.MAX_TOOL_CALLS} will fail the round. '
                 if getattr(broker.profile, 'preserves_thinking', False) else
                 f'Make at most {mb.MAX_TOOL_CALLS} tool calls in one response; calls past that are dropped unrun. ') +
                'Bound searches and reads to a useful subset; state any incomplete coverage. '
                'Cite only sources you actually read, using their returned citation identifiers. '
                'When citing a browser page with a Markdown link, use the final URL returned by '
                f'{read_tool} in this turn. A navigation target alone is not a page read. '
                'When the answer describes messages, events, files or other items a connector '
                'returned, cite each item you describe with its citation identifier. '
                'Do not keep searching after you have enough information to answer. '
                'For a request to change files or run commands, use the tools in this turn; '
                'providing code or commands as text alone does not run them.')
            if self.round_number == self.round_limit and not stable_prefix:
                instructions += (
                    ' This is the final round. Answer now without requesting more tools. '
                    'Report what you completed, what you found, and what remains, so the user can continue.')
        if broker.background_default and any(tool['function']['name'] == mb.DELEGATE_TASK for tool in declared):
            instructions += mb.LONG_WORK_GUIDANCE
        # ADR 0111: host-authored guidance of the exact model's family, fixed
        # for the turn and placed before any correction.
        family_guidance = getattr(getattr(broker.profile, 'presentation', None), 'guidance', '')
        if family_guidance:
            instructions += '\n\n' + family_guidance
        return instructions, stable_prefix

    def _apply_pending_correction(self):
        mb = _mb()
        broker = self.broker
        previous = broker.ledger.previous_continuation_code(self.grant, self.round_number)
        if previous == mb.STEERING_CONTINUATION:
            return
        limit_stop = broker.ledger.continuation_diagnostic(self.grant, self.round_number)
        if not broker.ledger.correction_pending(self.grant, self.round_number):
            return
        correction = mb.CORRECTION if self.round_number < self.last_round else mb.FINAL_CORRECTION
        latest = broker.follow_through_corrections[-1] if broker.follow_through_corrections else {}
        if self.round_number < self.last_round and latest.get('kind') == 'stopped_early':
            correction = mb.STOPPED_EARLY_CORRECTION
            if still_open := broker._ending_open.get(latest.get('round')):
                correction += mb.ENDING_CHECK_OPEN.format(step=still_open)
        if latest.get('kind') == 'silent_after_failure':
            # The final round too: the report is a text answer, so it needs no tool.
            correction = mb.SILENT_FAILURE_CORRECTION
        elif latest.get('kind') == 'silent_after_retry':
            correction = mb.SILENT_RETRY_CORRECTION
        if self.round_number == self.last_round and previous == mb.FINAL_TOOL_CALL_RETRY:
            correction = mb.FINAL_TOOL_CALL_CORRECTION
        if self.round_number < self.last_round and previous == mb.EMPTY_ANSWER_RETRY:
            correction = mb.EMPTY_ANSWER_CORRECTION
        if self.round_number < self.last_round and limit_stop is not None:
            # From the ledger, so a reconnected worker builds the same round.
            correction = (mb.REASONING_LIMIT_CORRECTION if limit_stop == 'model-reasoning-limit'
                          else mb.OUTPUT_LIMIT_CORRECTION)
        # The correction goes at the newest turn, never in the system text: Opus binds its thinking signatures to the
        # earlier system prefix, and a changed system text makes every provider read the full prompt again (the
        # correction rounds on dev read 21-35% of their input from the cache, the other rounds 81-89%).
        # A copy of the member's request read as a new one, and Haiku 5.5 did finished work again; so for a
        # model that does not keep its thinking, a short host line first says that the same request continues.
        # The Opus correction is itself the newest user message, as before.
        self.raw_context['messages'].append({'role': 'user', 'content': correction if self.preserves_thinking
                                             else mb.CONTINUE_SAME_REQUEST + '\n\n' + correction.lstrip()})

    def _append_steering_notes(self):
        if not self.steering:
            return
        from .connector_completion import SPOKEN_NOTE
        body = (self.steering[0]['text'] if len(self.steering) == 1
                else '\n'.join(f'- {item["text"]}' for item in self.steering))
        # ADR 0316 section 3: only the main agent can steer a background job; its note is not the member's word.
        sender, tag = (('main agent', 'main_agent_steering') if getattr(self.broker, '_job_turn', False)
                       else ('member', 'member_steering'))
        note = (
            f'The {sender} sent this steering note while you were working. '
            'Adjust your current work and final answer accordingly without starting over:\n'
            f'<{tag}>\n{body}\n</{tag}>')
        if any(item.get('spoken') for item in self.steering):
            note += SPOKEN_NOTE
        self.raw_context['messages'].append({'role': 'user', 'content': note})

    def _shows_final_file(self):
        """Whether this answer-only round may still show a finished file (ADR 0145).

        A long round that wrote the file can be the last one before time closes the tools. The member then read about
        a file that never arrived (live runs, 2026-12-30). Only the first round that time chose may show it, so a
        refused call still leaves the round after it for a text answer. A family whose final round declares no tools
        keeps that rule."""
        broker = self.broker
        if (not self.time_final or self.round_number >= self.round_limit
                or getattr(getattr(broker.profile, 'presentation', None), 'final_tools', None) is False
                or not any(tool['function']['name'] == _mb().FILE_SHOW for tool in self.declared)):
            return False
        return broker.ledger.turn_pacing(self.grant)[1] == self.round_number

    def _tools_open(self):
        return self.round_number != self.last_round or self._shows_final_file()

    def _append_runtime_notice(self, stable_prefix):
        mb = _mb()
        broker = self.broker
        round_number, round_limit, last_round = self.round_number, self.round_limit, self.last_round
        notice = ((mb.job_final_notice(broker.ledger.final_limit(self.grant)) if getattr(broker, '_job_turn', False)
                   else mb.TIME_FINAL_NOTICE) + (mb.FINAL_FILE_NOTICE if self._shows_final_file() else '')
                  if self.time_final
                  else mb.CONTENT_FINAL_NOTICE if self.content_final
                  else mb.SHELL_NOOP_FINAL_NOTICE.format(count=self.shell_noop_count) if self.shell_noop_final
                  else mb.SAME_TOOL_FINAL_NOTICE.format(count=self.streak, tool=self.streak_tool) if self.streak_final
                  else mb.REPEATED_WORK_FINAL_NOTICE.format(count=self.repeat_rounds) if self.repeat_final
                  else self.wrapup_notice)
        if (round_number == round_limit and not self.time_final and not self.preserves_thinking
                and (getattr(getattr(broker.profile, 'presentation', None), 'final_notice_in_turn', False)
                     or broker._stable_prefix())):
            # A prompt-cached turn gets it only here, never in the system text.
            notice = mb.ROUND_FINAL_NOTICE
        # The host's context preload is not the model's work (ADR 0024, 2026-10-07).
        self.model_records = mb.without_context_preload(self.provider_records)
        empty_rounds = mb.empty_read_rounds(self.model_records) if round_number < last_round else 0
        if empty_rounds >= mb.EMPTY_READ_ROUNDS:
            # Derived from the transcript alone, so a replay rebuilds it exactly.
            empty_notice = mb.EMPTY_READS_NOTICE.format(count=empty_rounds)
            notice = notice + '\n\n' + empty_notice if notice else empty_notice
        repeats = mb.repeated_call_rounds(self.model_records) if round_number < last_round else 0
        if repeats >= mb.REPEATED_CALL_ROUNDS and empty_rounds < mb.EMPTY_READ_ROUNDS:
            repeat_notice = mb.REPEATED_CALLS_NOTICE.format(count=repeats)
            notice = notice + '\n\n' + repeat_notice if notice else repeat_notice
        singles, single_tool = (mb.single_read_rounds(self.model_records) if round_number < last_round
                                else (0, None))
        if (singles >= mb.SINGLE_READ_ROUNDS and empty_rounds < mb.EMPTY_READ_ROUNDS
                and repeats < mb.REPEATED_CALL_ROUNDS):
            single_notice = mb.SINGLE_READS_NOTICE.format(count=singles, tool=single_tool)
            notice = notice + '\n\n' + single_notice if notice else single_notice
        if (mb.REPEATED_WORK_NOTICE_ROUNDS <= self.repeat_rounds and not self.repeat_final
                and repeats < mb.REPEATED_CALL_ROUNDS and empty_rounds < mb.EMPTY_READ_ROUNDS):
            work_notice = mb.REPEATED_WORK_NOTICE.format(count=self.repeat_rounds)
            notice = notice + '\n\n' + work_notice if notice else work_notice
        elif (mb.SAME_TOOL_NOTICE_ROUNDS <= self.streak and not self.repeat_final and repeats < mb.REPEATED_CALL_ROUNDS
                and empty_rounds < mb.EMPTY_READ_ROUNDS and singles < mb.SINGLE_READ_ROUNDS):
            streak_notice = mb.SAME_TOOL_NOTICE.format(count=self.streak, tool=self.streak_tool)
            notice = notice + '\n\n' + streak_notice if notice else streak_notice
        if len(self.model_records) != len(self.provider_records) and not self.thinking_calls and not any(
                wrapper['record'].get('type') == 'tool_call' for wrapper in self.model_records):
            notice = mb.HOST_PRELOAD_NOTICE + '\n\n' + notice if notice else mb.HOST_PRELOAD_NOTICE
        if roster := mb.roster_note(self.context.get('agent_roster'), self.context.get('agent_roster_more', 0)):
            notice = roster + '\n\n' + notice if notice else roster
        if self.context.get('earlier_tools'):
            notice = self.context['earlier_tools'] + '\n\n' + notice if notice else self.context['earlier_tools']
        if self.context.get('plan') and broker._host_todo is None:
            # dezk-ai/dezk#363: the kept plan, until the turn's first todo_list call reads or changes it.
            kept = mb.plan_note(self.context['plan'])
            notice = kept + '\n\n' + notice if notice else kept
        if suggestions := broker._skill_suggestions():
            notice = notice + '\n\n' + suggestions if notice else suggestions
        if compacted := broker._compact_command_notice():
            notice = notice + '\n\n' + compacted if notice else compacted
        # A count of the rounds and seconds that are left, repeated after each step, made GPT-6 Luna take more steps
        # for the same task. The model reads it only when half of one budget is used (ADR 0111).
        spent = (type(self.round_time_sample) is tuple and self.round_time_sample[0] * 2 >= self.round_time_sample[1])
        budget_shown = spent or round_number * 2 > round_limit
        if budget_shown and self.declared and stable_prefix and not self.preserves_thinking:
            round_notice = f'[Host notice: this is model round {round_number} of {round_limit}.]'
            notice = round_notice + '\n\n' + notice if notice else round_notice
        # Always reserve the final standalone message for host-only runtime
        # guidance. Never append it to a tool result or infer provenance from
        # matching text supplied by a member. The fixed protocol in the host
        # instructions keeps cached prefixes and signed thinking unchanged.
        budget = f'Model round {round_number} of {round_limit}.' + self.turn_time_text if budget_shown else ''
        # Haiku 5.5 took this last block for the member's message and left a request
        # unanswered (dev, 2026-11-06), so the block now says so at its end.
        runtime = '\n\n'.join(part for part in (
            self.host_clock, budget, self.window_note, notice, mb.RUNTIME_NOT_A_REQUEST) if part)
        if self._runtime_already_said(runtime):
            return
        runtime_message = {'role': 'user', 'content': '<platform_runtime>\n' + runtime + '\n</platform_runtime>'}
        if self.keep_runtime and len(self.raw_context['messages']) == self.built:
            # No correction was appended, so the next round can send this block where it is now.
            broker._kept_runtime[1].append((len(self.turn_messages), mb.deepcopy(runtime_message)))
        self.raw_context['messages'].append(runtime_message)

    def _runtime_already_said(self, runtime):
        """Whether the newest block kept above says the same as this round's block would.

        The same block again after each step made GPT-6 Luna take more steps for the same task. A notice that no
        longer applies, or a clock in another ten minutes, makes a new block."""
        kept = self.broker._kept_runtime[1] if self.keep_runtime else []
        if not kept or len(self.raw_context['messages']) != self.built:
            return False

        def said(text):
            # Only the first round has the note on the host's own reads, and it stays true.
            text = text.replace(_mb().HOST_PRELOAD_NOTICE + '\n\n', '').strip()
            return re.sub(r'\A(Current date and time: .*?\d\d:\d).*', r'\1', text) if self.host_clock else text
        return said(runtime) == said(kept[-1][1]['content'].removeprefix('<platform_runtime>').removesuffix('</platform_runtime>'))

    def _probe_context_with_images(self, raw_context):
        mb, broker = _mb(), self.broker
        probed = mb.deepcopy(raw_context)
        for enabled, attr, args in (
            (self.context is not None, '_with_turn_images', (self.grant, self.context)),
            (True, '_with_workspace_images', (self.grant, self.provider_records)),
        ):
            helper = getattr(broker, attr, None) if enabled else None
            if callable(helper):
                try:
                    probed = helper(*args, probed)
                except mb.ProviderDenied:
                    pass  # Defer image errors to review_and_build_payload.
        return probed

    def check_overflow_and_fit_context(self):
        mb = _mb()
        broker = self.broker
        closed_tools = ((tuple(broker._assistant_closed_tools) if broker.assistant is not None else ())
                        + (mb.UNAVAILABLE_TOOL,)
                        if getattr(broker.profile, 'accepts_closed_tools', False) else ())
        self.closed_options = {'closed_tools': closed_tools} if closed_tools else {}
        self.request_options = {**self.closed_options, **broker._bound_options(self.grant, self.round_number)}
        allow_tools = self._tools_open()
        probed = self._probe_context_with_images(self.raw_context)
        # A turn that already compacted has made its one summary call; it keeps that history and shortens tool results.
        if (getattr(broker, '_forced_compaction', None) != broker._turn_key(self.grant) and broker._may_compact()
                and self.context.get('compaction') is not None
                and getattr(broker, 'compaction_outcome', None) not in ('compacted', 'failed')
                and broker._overflows(probed, self.request_options, allow_tools=allow_tools)):
            broker._forced_compaction = broker._overflow_compaction = broker._turn_key(self.grant)
            return mb._REBUILD
        window = (getattr(broker.profile, 'endpoint', None) or {}).get('context_tokens')
        from .conversation_compaction import fitted_tool_results, request_tokens
        # Follow-up: still too large after compaction; the turn's tool results shorten until it fits. The
        # profile's own check runs only for a context of half its window or more.
        if (type(window) is int and request_tokens(probed) >= window // 2
                and broker._overflows(probed, self.request_options, allow_tools=allow_tools)):
            if len(self.unkept) < self.built:
                # The runtime blocks of earlier rounds go first: they only keep the server's prompt cache.
                # On dev a LOCALLLM turn at a 32,768-token window was refused at round 10 with 23 KB of them
                # (run ca161db2, 2026-11-22). This round's own block stays kept, so later rounds extend it.
                self.raw_context['messages'] = list(self.unkept) + self.raw_context['messages'][self.built:]
                kept = broker._kept_runtime[1]
                broker._kept_runtime = (broker._kept_runtime[0],
                                        kept[-1:] if kept and kept[-1][0] == len(self.turn_messages) else [])
                probed = self._probe_context_with_images(self.raw_context)
            orig, base = self.raw_context['messages'], probed['messages']

            def _candidate(each):
                if len(each) != len(base) or len(each) != len(orig):
                    return self._probe_context_with_images({**self.raw_context, 'messages': each})
                return {**probed, 'messages': [
                    base[i] if each[i] is orig[i] else ({**each[i], 'images': base[i]['images']}
                                                       if 'images' in base[i] and 'images' not in each[i] else each[i])
                    for i in range(len(each))]}

            messages, fitted = fitted_tool_results(
                orig,
                lambda each: not broker._overflows(_candidate(each), self.request_options, allow_tools=allow_tools))
            if fitted:
                self.raw_context['messages'] = messages
                broker._track_cleared(self.grant, messages)
                if type(self.round_number) is int:
                    broker.hidden_context.setdefault(
                        self.round_number, {'round': self.round_number, 'cleared': 0, 'condensed': 0,
                                            'window_dropped': 0})['fitted'] = fitted
        return None

    async def review_and_build_payload(self):
        mb = _mb()
        broker = self.broker
        alignment_started = broker.monotonic()
        try:
            self.reviewed = broker.agent_review(self.grant, self.raw_context)
        finally:
            self.spent['alignment_seconds'] += broker.monotonic() - alignment_started
        broker.check(self.channel, self.grant)
        broker._mark('round_reviewed')
        if (not isinstance(self.reviewed, dict)
                or set(self.reviewed) != {'context', 'alignment', 'statement_version'}):
            raise mb.ProviderDenied('Model v2 alignment result unavailable.')
        self.assembled, self.alignment = self.reviewed['context'], self.reviewed['alignment']
        self.assembled = broker._with_turn_images(self.grant, self.context, self.assembled)
        self.assembled = broker._with_workspace_images(self.grant, self.provider_records, self.assembled)
        broker._routing_check(self.provider_records, self.assembled)
        broker._expose_alignment(self.grant, self.round_number, self.alignment)
        broker.check(self.channel, self.grant)
        if not self.model_records and self.prefix['messages']:
            # ADR 0289 section 8: the model's first round of the turn warms the server's cache at the member's message.
            await broker._cache_warmup(
                self.channel, self.grant, {**self.reviewed, 'context': self.assembled},
                self.prefix['messages'][-1]['content'], canceled=self.canceled)
        broker._mark('round_warmed')
        request_options = dict(self.request_options)
        if (getattr(broker.profile, 'leans_reasoning', False) is True
                and broker.ledger.continuation_diagnostic(self.grant, self.round_number) == 'model-reasoning-limit'):
            # As pinned Hermes retries a thinking-only length stop, this round turns reasoning down.
            request_options['lean'] = True
        try:
            self.payload, self.input_bound, self.reserve = (
                broker.profile.request(self.assembled, allow_tools=False, **request_options)
                if not self._tools_open()
                else broker.profile.request(self.assembled, **request_options))
        except mb.DiagnosticDenied as exc:
            # The parts of a request refused as too large, for the run report (run 99a3e466 left none).
            if isinstance(getattr(exc, 'context_bound', None), dict):
                broker.last_failure = {'code': 'model_context_limit', 'stage': 'payload',
                                       'context_bound': {**exc.context_bound, 'round': self.round_number}}
            raise
        broker._mark('round_payload_ready')

    def admit_and_reserve_audit(self):
        mb = _mb()
        broker = self.broker
        self.request_digest = mb.hashlib.sha256(
            mb.bounded_model_json(self.request, mb.MAX_FRAME_BYTES)).hexdigest()
        # The round's durable table holds what an event may name: an assistant round's presented
        # tool is recorded under the guest's tool_call wrapper, which the provider table omits.
        self.declarations_digest = mb.hashlib.sha256(
            mb.bounded_model_json(self.event_tools, mb.MAX_TOOL_BYTES)).hexdigest()
        alignment_digest = mb.hashlib.sha256(mb.canonical_bytes(self.alignment)).hexdigest()
        payload_digest = mb.hashlib.sha256(mb.encode_context(self.payload)).hexdigest()
        self.metadata = {
            'operation': 'model.respond', 'schema': 2, 'owner': self.grant['owner'],
            'run': self.grant['run'], 'model': broker.profile.model,
            'profile': broker.profile.version, 'request': self.request['request'],
            'round': self.round_number, 'request_digest': self.request_digest,
            'transcript_start': self.start, 'transcript_end': self.boundary,
            'declarations_digest': self.declarations_digest,
            'generation': self.grant['generation'], 'bot_version': self.grant['bot_version'],
            'statement_version': self.reviewed['statement_version'],
            'alignment_digest': alignment_digest, 'payload_digest': payload_digest,
        }
        if self.round_limit != mb.DEFAULT_ROUNDS:
            # A missing limit in this record denotes the original eight-round bound.
            self.metadata['round_limit'] = self.round_limit
        if getattr(broker, '_catalog', None) is not None:
            self.metadata['catalog_revision'] = broker._catalog.revision
        broker._deliver_observations(self.grant['owner'])
        retained_failure = broker.ledger.retained_failure(
            self.grant, self.request, broker.profile.version, self.payload)
        if retained_failure is not None:
            # A finished failed policy must never admit a provider effect. Return
            # only its exactly bound terminal failure, before any new reservation.
            _, retained_policy = broker._model_policy_input(
                broker.check(self.channel, self.grant), self.request, self.metadata)
            policy_record = broker.policy_store.inspect(self.request['request'])
            if (not retained_policy or policy_record['state'] != 'finished'
                    or policy_record['decision']['decision'] != 'allow'
                    or policy_record['outcome']['state'] != 'failed'):
                raise mb.ProviderDenied('Retained model failure policy conflicts.')
            from .denials import diagnostic
            broker.last_diagnostic = diagnostic(retained_failure['diagnostic'])
            return mb.build_terminal_event(
                self.request['request'], self.round_number, 'failed', retained_failure['usage'])
        # Preparation can outlive the first grant snapshot. Policy must use
        # the renewed same-run grant returned by the trusted channel check.
        self.policy_input = broker._admit_model_policy(
            broker.check(self.channel, self.grant), self.request, self.metadata)
        broker._mark('round_policy_admitted')
        self.policy_pending = (broker.policy_store.inspect(
            self.request['request'])['state'] != 'finished')
        try:
            self.reservation = broker._round_reservation(
                self.metadata, self.input_bound, self.reserve, grant=self.grant)
            self.event = broker.audit(self.reservation)
            mb.identifier(self.event)
            broker._mark('round_audit_reserved')
        except Exception as exc:
            broker._finish_model_policy(
                self.policy_input, self.request, self.metadata, 'denied', None, None)
            broker._reservation_refused(exc, self.round_number)
            raise
        return None

    def init_stream_state(self):
        mb = _mb()
        broker = self.broker
        # The extension's observer of the round's model calls, or none (docs/editions.md).
        observer = getattr(broker.ledger, 'call_observer', None)
        # The model gave its answer with the file that it showed, so the host ends the turn with that text and
        # makes no model call. A steering note, or a record after the results, needs the model again.
        self.shown_answer = (mb.shown_answer(self.prior) if self.prior and not self.expected and not self.steering
                             and broker.assistant is None and broker.delegated_child is None else None)
        self.round_calls = (observer.round(broker, self.grant, self.reservation)
                            if observer is not None and self.shown_answer is None else None)
        self.observation_start = self.boundary
        # The argument bound the guest named in this request, checked by validate_request.
        self.argument_bytes = self.request.get('argument_bytes', mb.LEGACY_ARGUMENT_BYTES)
        # The answer bound the guest named; a guest that names none accepts 64 KiB.
        self.answer_limit = self.request.get('answer_bytes', mb.LEGACY_ANSWER_BYTES)
        # A later round's text is a new paragraph of the same answer. The page
        # joins the turn's parts verbatim, so without this the last sentence of
        # one round and the first of the next ran together ("before ruling it
        # out.There is a stocks skill", the product owner, 2026-09-22).
        self.answered = ''.join(item['record']['content'] for item in self.prior
                                if item['origin'] == 'host-observed'
                                and item['record']['type'] == 'message')
        self.separator = ''
        if self.answered:
            trimmed = self.answered.rstrip(' \t')
            if not self.answered[-1].isspace():
                self.separator = '\n\n'
            elif trimmed.endswith('\n') and not trimmed.endswith('\n\n'):
                self.separator = '\n'
            elif trimmed.rstrip('"\')]\u201d\u2019').endswith(('.', '!', '?', ':')):
                self.separator = '\n\n'
        self.user_text = next((item.get('content', '') for item in reversed(
            self.context['prefix']['messages']) if item.get('role') == 'user'), '')
        self.repeated_prose = mb.RepeatedProse(self.user_text)
        self.answer_bytes = sum(len(item['record']['content'].encode('utf-8'))
                                for item in self.prior
                                if item['origin'] == 'host-observed'
                                and item['record']['type'] == 'message')
        from .connector_manifest import turn_answers
        # docs/editions.md: a connector kind can hold a turn's text and give the host's own answer instead; the
        # open edition has no kind that does, so no turn is held.
        answers = turn_answers()
        self.held_turn = answers is not None and answers.holds_answer(self.user_text)
        self.answer_sequence = (0 if self.held_turn else sum(
            1 for item in self.prior
            if item['origin'] == 'host-observed'
            and item['record']['type'] == 'message'))
        self.host_answer = None if answers is None else answers.host_answer(self.user_text, self.prior)
        # The answer pieces before this round, so a stream retry knows whether it showed text.
        self.round_answer_start = self.answer_sequence
        self.delivered_bytes = 0 if self.held_turn else self.answer_bytes
        # A family whose answer-only final round declares no tools (final_tools) still wrote a
        # tool call as text there (Qwen, an install, 2026-11-14). That round's text is held and shown
        # without the call; the turn shows paused (ADR 0131).
        self.hold_final = (self.round_number == self.last_round and getattr(
            getattr(broker.profile, 'presentation', None), 'final_tools', None) is False)

    def _retain_buffered(self, text):
        if not text:
            return
        record = {'type': 'message', 'role': 'assistant', 'content': text}
        sequence = self.observation_start + len(self.observation_receipts)
        receipt = self.broker.agent_append(self.grant, self.round_number, sequence, 'host-observed', record)
        self.observation_receipts.append(receipt)
        self.broker.check(self.channel, self.grant)

    async def _emit_buffered(self, text):
        mb = _mb()
        if not text:
            return
        if self.delivered_bytes + len(text.encode('utf-8')) > self.answer_limit:
            raise mb.ProviderDenied('Model answer limit exceeded.')
        sequence = self.observation_start + len(self.observation_receipts)
        self.observation_receipts.append(
            self.broker._store_answer(self.grant, self.round_number, sequence, self.answer_sequence, text))
        self.answer_sequence += 1
        self.broker.check(self.channel, self.grant)
        if self.deliver is not None:
            await self.deliver(mb.build_text_event(
                self.request['request'], self.round_number, text,
                answer_bytes=self.delivered_bytes, answer_limit=self.answer_limit))
            self.broker.check(self.channel, self.grant)
        self.delivered_bytes += len(text.encode('utf-8'))

    async def reserve_ledger(self):
        mb = _mb()
        broker = self.broker
        skipped_rounds, first_round = mb.round_gap(broker._round_sequence, self.lane, self.round_number)
        status = broker.ledger.reserve_round(
            self.grant, self.request, broker.profile.version, self.payload, self.reserve, self.event,
            skipped_rounds=skipped_rounds, first_round=first_round,
            base_cursor=self.context['base_cursor'], transcript_start=self.start,
            transcript_end=self.boundary, round_limit=self.round_limit, outstanding_calls=self.outstanding,
            input_receipts=self.receipts, declarations=self.event_tools,
            host_resolved=self.host_resolved, correction_limit=broker.correction_limit,
            call_deployment=self.round_calls.ledger_deployment() if self.round_calls is not None else None,
            time_sample=self.round_time_sample)
        broker._mark('round_ledger_reserved')
        self.ledger_checked = True
        self.accepted = status['accepted']
        projected = broker.project_pending_tool_reviews(self.grant, self.request, self.event)
        if not self.accepted:
            return await self._replay_unaccepted_round(status, projected)
        return None

    async def _replay_unaccepted_round(self, status, projected):
        mb = _mb()
        broker = self.broker
        if projected:
            replay_outcome = status['state'] if status['state'] in (
                'completed', 'failed', 'canceled', 'denied', 'unknown', 'tool_results_required',
                'continuation_required', 'round_limit') else 'unknown'
            replay_finish = dict(action='finish', event=self.event, outcome=replay_outcome)
            if status['usage'] is not None:
                replay_finish['usage'] = status['usage']
            if replay_outcome in ('tool_results_required', 'round_limit'):
                replay_finish['observed_call_count'] = status['observed_call_count']
            if not mb.audit_accepted(broker.audit(replay_finish)):
                raise mb.ProviderDenied('Model audit outcome acknowledgment unavailable.')
            broker._acknowledge_retirement(self.grant, self.request, replay_finish)
        if self.round_number == 1 and status['turn_state'] == 'completed':
            return await self._replay_retained_completion(status)
        retained = status['state']
        if retained == 'tool_results_required' and status['turn_state'] == 'active':
            self.policy_outcome, self.usage = retained, status['usage']
            return mb.build_terminal_event(self.request['request'], self.round_number, 'unknown')
        replay_outcome = retained if retained in (
            'completed', 'tool_results_required', 'continuation_required', 'failed', 'canceled',
            'unknown', 'denied', 'round_limit') else 'unknown'
        self.policy_outcome, self.usage = replay_outcome, status['usage']
        if replay_outcome == 'failed' and status['terminal_diagnostic'] is not None:
            from .denials import diagnostic
            broker.last_diagnostic = diagnostic(status['terminal_diagnostic'])
        if replay_outcome == 'round_limit':
            from .denials import diagnostic
            broker.last_diagnostic = diagnostic('tool-round-limit')
        if self.deliver is not None and retained in (
                'completed', 'tool_results_required', 'continuation_required', 'round_limit'):
            await self._deliver_replayed_records()
        return mb.build_terminal_event(self.request['request'], self.round_number, replay_outcome, status['usage'])

    async def _replay_retained_completion(self, status):
        mb = _mb()
        completion = self.broker.ledger.retained_completion(self.grant)
        if completion is None:
            raise mb.ProviderDenied('Durable model completion unavailable.')
        completion_start = completion['observation_start']
        completion_end = completion['observation_end']
        if completion_end != len(self.records):
            raise mb.ProviderDenied('Retained model completion conflicts with transcript.')
        retained_records = self.records[completion_start:completion_end]
        retained_digests = [mb.agent_record_digest(
            wrapper['round'], wrapper['origin'], wrapper['record'])
            for wrapper in retained_records]
        if (retained_digests != completion['record_digests']
                or any(wrapper['round'] != completion['round']
                       or wrapper['origin'] != 'host-observed'
                       or wrapper['record']['type'] != 'message'
                       for wrapper in retained_records)):
            raise mb.ProviderDenied('Retained model completion conflicts with transcript.')
        replay_answer = 0
        if self.deliver is not None:
            for wrapper in retained_records:
                text = wrapper['record']['content']
                await self.deliver(mb.build_text_event(
                    self.request['request'], self.round_number, text,
                    answer_bytes=replay_answer, answer_limit=self.answer_limit))
                replay_answer += len(text.encode('utf-8'))
        self.policy_outcome, self.usage = status['state'], status['usage']
        return mb.build_terminal_event(
            self.request['request'], self.round_number, 'completed', completion['usage'])

    async def _deliver_replayed_records(self):
        mb = _mb()
        broker = self.broker
        replay_answer = self.answer_bytes
        replay_calls, replay_resolved = [], []
        for wrapper in self.existing[len(self.expected):]:
            record = wrapper['record']
            if record['type'] == 'provenance_source':
                continue
            if record['type'] == 'message':
                host_event = mb.build_text_event(
                    self.request['request'], self.round_number, record['content'],
                    answer_bytes=replay_answer, answer_limit=self.answer_limit)
                replay_answer += len(record['content'].encode('utf-8'))
            elif record['type'] == 'tool_call':
                host_event = mb.build_tool_call_event(
                    self.request['request'], self.round_number, record['id'],
                    record['name'], record['arguments'],
                    # ADR 0230: a proxy MCP call reached through tool_call.
                    declared_tools=[broker.native_mcp_tools[record['name']]['declaration']]
                    if 'bridge_name' in record and record['name'] in broker.native_mcp_tools else self.declared,
                    observed_call_ids=[item[0] for item in replay_calls])
                replay_calls.append((record['id'], record['name']))
            elif record['type'] == 'tool_result':
                host_event = mb.build_tool_result_event(
                    self.request['request'], self.round_number, record['tool_call_id'],
                    record['name'], record['content'],
                    observed_calls=replay_calls,
                    resolved_call_ids=replay_resolved)
                replay_resolved.append(record['tool_call_id'])
            else:
                raise mb.ProviderDenied('Invalid retained model observation.')
            await self.deliver(host_event)

    def start_provider_stream(self):
        mb = _mb()
        broker = self.broker
        try:
            secret = broker.credential(self.grant, self.request)
        except mb.ProviderDenied:
            # Custody also refuses ended runs. Prefer current authority and
            # preserve the source diagnostic; a refusal alone proves no key fault.
            broker.check(self.channel, self.grant)
            raise
        broker.check(self.channel, self.grant)
        broker._mark('round_credential_ready')
        if self.canceled is not None and self.canceled.is_set():
            self.outcome = 'denied'
            return mb.build_terminal_event(self.request['request'], self.round_number, self.outcome)
        broker._revalidate_model_policy(broker.check(self.channel, self.grant), self.metadata, self.policy_input)
        if broker.assistant is not None:
            from .assistant_tools import stopped
            stop = stopped(list(self.prior) + list(self.expected))
            if stop is not None:
                # ADR 0209: an unanswered or failed assistant call ends the turn with a plain message.
                broker.last_failure = {'code': stop.replace('-', '_'), 'stage': 'assistant_call'}
                raise mb.AssistantStopped(stop)
        fruitless, failure_kind = mb.fruitless_rounds(mb.without_context_preload(list(self.prior) + list(self.expected)))
        if fruitless >= mb.FRUITLESS_ROUND_LIMIT:
            broker.last_failure = {'code': 'fruitless_rounds', 'stage': 'follow_through', 'kind': failure_kind}
            raise mb.FruitlessRounds(failure_kind)
        broker.ledger.attempt_round(self.grant, self.request)
        broker._mark('round_provider_starting')
        self.attempted, self.outcome = True, 'unknown'
        if self.round_calls is not None:
            self.round_calls.begin()
        if hasattr(broker.transport, 'cache_scope'):
            owner = self.grant['owner']
            # One key for each member, so that a new conversation reads the instructions and tools that the member's
            # last one cached. Members never share a key.
            broker.transport.cache_scope = (owner['tenant'], owner['subject'])
        self._round_start_answer_bytes = self.answer_bytes
        self._round_start_decoded_text_bytes = self.decoded_text_bytes
        self.stream = (broker.transport.events(self.payload, secret) if self.shown_answer is None
                       else mb.shown_answer_events(self.shown_answer))
        self.last_content_at = broker.monotonic()
        del secret
        return None

    def _reopen_stream(self):
        broker = self.broker
        broker._revalidate_model_policy(broker.check(self.channel, self.grant), self.metadata, self.policy_input)
        secret = broker.credential(self.grant, self.request)
        broker.check(self.channel, self.grant)
        if self.round_calls is not None:
            self.round_calls.begin()
        self._round_start_answer_bytes = self.answer_bytes
        self._round_start_decoded_text_bytes = self.decoded_text_bytes
        self.stream = broker.transport.events(self.payload, secret)
        self.last_content_at = broker.monotonic()
        del secret

    def _note_stream_progress(self):
        # Thinking text and the pieces of a tool call stay in the decoder, which gives no event for them. The
        # transport's count (local_model.StreamProgress) shows that the model works, so no event is stored for it.
        progress = getattr(self.broker.transport, 'stream_progress', None)
        if progress is not None and progress.count and (progress, progress.count) != self.progress_seen:
            self.progress_seen = (progress, progress.count)
            self.last_content_at = self.broker.monotonic()

    async def _poll_stream_event(self):
        mb = _mb()
        broker = self.broker
        if self.last_content_at is None:
            self.last_content_at = broker.monotonic()
        idle_limit = next(
            (float(v) for src in (broker.transport, broker)
             if type(v := getattr(src, 'stream_idle_timeout_seconds', None)) in (int, float)
             and math.isfinite(v) and v > 0),
            float(STREAM_IDLE_TIMEOUT_SECONDS),
        )
        self.pending = mb.asyncio.create_task(anext(self.stream))
        provider_started = broker.monotonic()
        try:
            while not self.pending.done():
                await mb.asyncio.wait({self.pending}, timeout=.1)
                broker.check(self.channel, self.grant)
                if self.canceled is not None and self.canceled.is_set():
                    self.outcome = 'canceled'
                    raise mb.ProviderDenied('Local model cancellation.')
                self._note_stream_progress()
                if not self.pending.done() and broker.monotonic() - self.last_content_at > idle_limit:
                    self.pending.cancel()
                    try:
                        await self.pending
                    except mb.asyncio.CancelledError:
                        task = mb.asyncio.current_task()
                        if task is not None and task.cancelling():
                            raise
                    except Exception:
                        pass
                    self.pending = None
                    raise _StreamIdleTimeoutError('Provider stream idle timeout exceeded.')
        finally:
            self.spent['provider_seconds'] += broker.monotonic() - provider_started
        return self.pending.result()

    async def _retry_connect_timeout(self):
        mb = _mb()
        broker = self.broker
        if (not self.connect_retry_used and self.provider_sequence == -1
                and getattr(broker.transport, 'retry_pre_send_connect_timeout', False) is True
                and broker.wall() + 6.5 < self.grant['run_deadline']
                and (self.canceled is None or not self.canceled.is_set())):
            # The HTTP client timed out acquiring a connection before
            # sending the POST. Keep the same durable round and its sink
            # reservation; every other timeout remains uncertain.
            self.connect_retry_used = True
            await self.stream.aclose()
            await self._wait_retry_delay(mb.provider_retry_delay(0.5, rand=broker.retry_random))
            broker.check(self.channel, self.grant)
            self._reopen_stream()
            return
        from .denials import ProviderTransportTimeout
        raise ProviderTransportTimeout(connect=self.provider_sequence == -1) from None

    async def _retry_stream_break(self, exc):
        # The provider's reply stream broke, for example a body that ended early
        # (ClientPayloadError) after a proxy or tunnel dropped it. While this round has run or
        # recorded no tool call and seen no terminal event, send the same request once more under
        # the same durable round and its sink reservation, as for an HTTP 5xx.
        # Only the answered call's usage counts. A break after a tool call keeps its
        # failure, because a replay could repeat the call's effect.
        # Owner decision of 2026-11-19 ("Retry, replace the text"): text that the member already
        # saw stays stored, and the finish sets it aside as an interrupted draft, so the page
        # shows the new answer in its place and says that the answer restarted.
        mb = _mb()
        broker = self.broker
        if (self.stream_retry_used or self.terminal or self.observed or self.host_results
                or self.answered_pending or broker.wall() + 6.5 >= self.grant['run_deadline']
                or (self.canceled is not None and self.canceled.is_set())):
            raise
        self.stream_retry_used = True
        facts = getattr(exc, 'stream_break', None)
        retry = {'round': self.round_number, 'stream_break': dict(facts) if isinstance(facts, dict)
                 else {'error': type(exc).__name__}}
        if self.answer_sequence > self.round_answer_start:
            # The pieces stored so far, this round's and earlier rounds', become the draft.
            broker.answer_restart = self.answer_sequence
            retry['text_set_aside'] = self.answer_sequence
        broker.provider_retries.append(retry)
        # Restore round-start byte counts so earlier rounds stay counted while discarded draft bytes reset.
        self.round_text, self.buffered_text, self.separator = [], [], ''
        self.answer_bytes = self._round_start_answer_bytes
        self.decoded_text_bytes = self._round_start_decoded_text_bytes
        self.repeated_prose = mb.RepeatedProse(self.user_text)
        await self.stream.aclose()
        await self._wait_retry_delay(mb.provider_retry_delay(0.5, rand=broker.retry_random))
        broker.check(self.channel, self.grant)
        self._reopen_stream()
        # The new stream numbers its events from the start again.
        self.provider_sequence = -1

    async def _wait_retry_delay(self, delay):
        mb = _mb()
        broker = self.broker
        waited_until = broker.monotonic() + delay
        while True:
            broker.check(self.channel, self.grant)
            if self.canceled is not None and self.canceled.is_set():
                self.outcome = 'canceled'
                raise mb.ProviderDenied('Local model cancellation.')
            remaining = waited_until - broker.monotonic()
            if remaining <= 0:
                break
            await mb.asyncio.sleep(min(.1, remaining))

    async def _retry_pre_output_timeout(self):
        mb = _mb()
        broker = self.broker
        base = broker.provider_retry_delays[0] if broker.provider_retry_delays else 0.0
        delay = mb.provider_retry_delay(base, rand=broker.retry_random)
        if (not self.timeout_retry_used and self.provider_sequence == -1
                and delay is not None
                and getattr(broker.transport, 'retry_pre_send_connect_timeout', False) is True
                and broker.wall() + delay + 6 < self.grant['run_deadline']
                and (self.canceled is None or not self.canceled.is_set())):
            # No event arrived before the read timed out, so no text was stored
            # and no tool ran. Retry once on remote HTTP transports under the same
            # durable round; a second timeout keeps outcome unknown. A model that
            # thought or wrote part of a call before it fell silent also gets this
            # retry: both stayed in the decoder, so there is no effect to repeat.
            self.timeout_retry_used = True
            broker.provider_retries.append({
                'round': self.round_number, 'provider_timeout': 'pre-output'})
            await self.stream.aclose()
            await self._wait_retry_delay(delay)
            self._reopen_stream()
            return
        from .denials import ProviderTransportTimeout
        raise ProviderTransportTimeout(connect=False) from None

    async def _retry_server_refusal(self, exc):
        # The provider answered HTTP 5xx or a transient rate-limit / throttling refusal
        # instead of the stream. No event of this round was observed, so no text was
        # stored and no tool call ran: the round has no effect to repeat. Send the same
        # request again under the same durable round and its sink reservation; only the
        # answered call's usage counts. Backoff is jittered and honors bounded Retry-After
        # hints while the run deadline leaves time.
        mb = _mb()
        broker = self.broker
        base = (broker.provider_retry_delays[self.server_retries]
                if self.server_retries < len(broker.provider_retry_delays) else None)
        delay = (mb.provider_retry_delay(base, getattr(exc, 'retry_after', None), rand=broker.retry_random)
                 if base is not None else None)
        if not (delay is not None and self.provider_sequence == -1
                and mb.retryable_provider_refusal(exc)
                and broker.wall() + delay + 6 < self.grant['run_deadline']
                and (self.canceled is None or not self.canceled.is_set())):
            raise
        self.server_retries += 1
        status = getattr(exc, 'status', getattr(exc, 'provider_http_status', None))
        category = getattr(exc, 'category', getattr(exc, 'provider_error_category', None))
        broker.provider_retries.append({
            'round': self.round_number, 'provider_http_status': status,
            'provider_error_category': category})
        await self.stream.aclose()
        await self._wait_retry_delay(delay)
        self._reopen_stream()

    async def _next_stream_event(self):
        mb = _mb()
        while True:
            try:
                value = await self._poll_stream_event()
            except StopAsyncIteration:
                if not self.terminal:
                    raise mb.ProviderDenied('Provider ended without terminal usage.') from None
                return False, None
            except _StreamIdleTimeoutError as exc:
                if self.provider_sequence == -1:
                    await self._retry_pre_output_timeout()
                else:
                    await self._retry_stream_break(exc)
                continue
            except mb.aiohttp.ConnectionTimeoutError:
                await self._retry_connect_timeout()
                continue
            except TimeoutError:
                await self._retry_pre_output_timeout()
                continue
            except mb.aiohttp.ClientError as exc:
                await self._retry_stream_break(exc)
                continue
            except mb.ProviderDenied as exc:
                await self._retry_server_refusal(exc)
                continue
            return True, value

    async def consume_provider_stream(self):
        mb = _mb()
        while True:
            has_event, value = await self._next_stream_event()
            if not has_event:
                break
            self.broker.check(self.channel, self.grant)
            number = value.get('sequence_number')
            if type(number) is not int or number != self.provider_sequence + 1 or self.terminal:
                raise mb.ProviderDenied('Invalid provider sequence.')
            self.provider_sequence = number
            kind = value.get('type')
            if kind in ('response.output_text.delta', 'response.refusal.delta'):
                if value.get('delta'):
                    self.last_content_at = self.broker.monotonic()
                await self._handle_text_delta(value)
                if value.get('delta'):
                    self.last_content_at = self.broker.monotonic()
            elif kind == 'response.output_item.done' and value.get('item', {}).get('type') == 'function_call':
                self.last_content_at = self.broker.monotonic()
                await self._handle_function_call(value)
                self.last_content_at = self.broker.monotonic()
            elif kind in ('response.completed', 'response.failed', 'response.incomplete'):
                self.last_content_at = self.broker.monotonic()
                self._handle_terminal_event(kind, value)
            elif kind == 'response.output_item.done':
                if value.get('item', {}).get('type') != 'message':
                    raise mb.ProviderDenied('Unsupported provider output item.')
                self.last_content_at = self.broker.monotonic()
            elif kind in ('response.reasoning.delta', 'response.reasoning_text.delta',
                          'response.reasoning_summary_text.delta'):
                if value.get('delta'):
                    self.last_content_at = self.broker.monotonic()
            elif kind in ('response.output_item.added', 'response.content_part.added',
                          'response.content_part.done', 'response.output_text.done',
                          'response.refusal.done'):
                self.last_content_at = self.broker.monotonic()
            elif kind not in ('response.created', 'response.in_progress'):
                raise mb.ProviderDenied('Unsupported provider event.')

    async def _handle_text_delta(self, value):
        mb = _mb()
        broker = self.broker
        for text in broker._text_parts(value.get('delta')):
            self.decoded_text_bytes += len(text.encode('utf-8'))
            text, self.separator = self.separator + text, ''
            if self.repeated_prose.feed(text):
                from .denials import diagnostic
                exc = mb.ProviderDenied('Repeated model output stopped.')
                exc.diagnostic = diagnostic('model-output-repeated')
                raise exc
            self.round_text.append(text)
            self.answer_bytes += len(text.encode('utf-8'))
            if self.answer_bytes > self.answer_limit:
                raise mb.ProviderDenied('Model answer limit exceeded.')
            if self.held_turn or self.hold_final:
                self.buffered_text.append(text)
                continue
            sequence = self.observation_start + len(self.observation_receipts)
            self.observation_receipts.append(
                broker._store_answer(self.grant, self.round_number, sequence, self.answer_sequence, text))
            self.answer_sequence += 1
            host_event = mb.build_text_event(
                self.request['request'], self.round_number, text,
                answer_bytes=self.answer_bytes - len(text.encode('utf-8')), answer_limit=self.answer_limit)
            broker.check(self.channel, self.grant)
            if self.deliver is not None:
                await self.deliver(host_event)
                broker.check(self.channel, self.grant)

    def _prepare_function_call(self, item):
        mb = _mb()
        broker = self.broker
        arguments = item.get('arguments')
        if isinstance(arguments, str):
            arguments = mb.decode_v2(arguments.encode('utf-8'))
        # Every call reaches the guest, so each is held to the bound the
        # guest named, and all of a response's calls to a total that fits its frame.
        if isinstance(arguments, dict) and not item.get('oversized'):
            size = mb._encoded_size(arguments)
            if size > self.argument_bytes or self.round_argument_bytes + size > mb.MAX_ROUND_ARGUMENT_BYTES:
                arguments, item = {}, {**item, 'oversized': True}
            else:
                self.round_argument_bytes += size
        call = {'type': 'tool_call', 'id': item.get('call_id'),
                'name': item.get('name'), 'arguments': arguments}
        if call['name'] in self.presented:
            call = broker._wrapped_direct_call(call, self.event_tools)
        elif (self.round_number == self.last_round and isinstance(call['name'], str)
              and call['name'] not in {entry['function']['name'] for entry in self.declared}
              and any(entry['function']['name'] == 'tool_call' for entry in self.declared)):
            # A final round may hide its tools (ADR 0111), so the
            # decoder could not wrap a deferred name; it is the call
            # tool_call carries, and the final round runs none.
            call = broker._wrapped_direct_call(call, self.event_tools)
        try:
            host_event = mb.build_tool_call_event(
                self.request['request'], self.round_number, call['id'], call['name'],
                call['arguments'], declared_tools=self.event_tools,
                observed_call_ids=[entry['id'] for entry in self.observed] + (
                    [self._pending_clarification[0]['id']] if self._pending_clarification is not None else []))
        except mb.UndeclaredModelTool:
            # Only this trusted pre-review/pre-delivery validator can
            # prove the local refusal; a transport exception cannot.
            self.undeclared_assistant_call = broker.assistant is not None
            raise
        return call, item, host_event

    def _review_function_call(self, call, item, host_event):
        mb = _mb()
        broker = self.broker
        if item.get('oversized') is True:
            reviewed_call, routing_correction = call, mb.oversized_call_refusal(self.argument_bytes)
        elif item.get('malformed') is True:
            reviewed_call, routing_correction = call, mb.malformed_call_refusal(
                item.get('raw_arguments'), item.get('parse_error'),
                truncated=item.get('raw_arguments_truncated', False))
        elif item.get('truncated') is True:
            reviewed_call, routing_correction = call, mb.truncated_call_refusal(
                broker.profile.max_output_tokens, self.argument_bytes)
        elif call['name'] == mb.UNAVAILABLE_TOOL:
            reviewed_call, routing_correction = call, mb.UNAVAILABLE_REFUSAL
        elif self.round_number == self.last_round and not (
                call['name'] == mb.FILE_SHOW and self._shows_final_file()):
            reviewed_call, routing_correction = call, (
                'The final model round is reserved for the answer. '
                'This tool invocation ran nothing; no further tool calls are allowed.')
        else:
            reviewed_call, routing_correction = broker._resolve_tool_search_call(
                call, self.bot_tools if broker.assistant is not None else mb._bot_tools(self.bot),
                direct_tools=(entry['function']['name'] for entry in self.declared
                              if entry['function']['name'] not in self.presented),
                proxy_stubs=self.proxy_stubs)
            if (routing_correction is None and call['name'] == 'tool_call'
                    and reviewed_call['name'].startswith(mb.PROXY_MCP_PREFIX)
                    and broker._mcp_declaration(reviewed_call['name']) is not None):
                # ADR 0230: the guest's own MCP client runs it, so the guest is
                # sent the proxy tool's own call; the model's transcript keeps the wrapper.
                # By the rule of guest_call, which the guest's tool.call must
                # match, and not by this round's stubs. A host-run tool that the stubs
                # left out went as the wrapper, and its call was not outstanding.
                host_event = mb.build_tool_call_event(
                    self.request['request'], self.round_number, call['id'], reviewed_call['name'],
                    reviewed_call['arguments'],
                    declared_tools=[broker._mcp_declaration(reviewed_call['name'])],
                    observed_call_ids=[entry['id'] for entry in self.observed] + (
                        [self._pending_clarification[0]['id']] if self._pending_clarification is not None else []))
            if broker.assistant is not None and routing_correction is None:
                routing_correction = broker._assistant_refusal(reviewed_call)
        if routing_correction is None:
            if self.round_calls is not None:
                self.round_calls.host_work()
            review_started = broker.monotonic()
            try:
                broker.review_tool_call(
                    self.grant, self.request, reviewed_call, self.declarations_digest, self.event)
            except mb.DiagnosticDenied as exc:
                # ADR 0083 (2026-10-02): a blocked or held call runs
                # nothing and the turn goes on, as a refused browser
                # action already did; the model answers the member.
                refusal = mb.REVIEW_REFUSALS.get(exc.diagnostic['code'])
                if refusal is None:
                    raise
                routing_correction = refusal
            finally:
                self.spent['review_seconds'] += broker.monotonic() - review_started
        return reviewed_call, host_event, routing_correction

    def _resolve_catalog_discovery(self, call):
        mb = _mb()
        broker = self.broker
        from .tool_catalog import canonical
        lookup = broker._catalog.search if call['name'] == 'tool_search' else broker._catalog.describe
        try:
            return canonical(lookup(broker._catalog_owner, call['arguments'])).decode()
        except mb.ProviderDenied as exc:
            if str(exc) != 'catalog-query-invalid':
                raise
            # Keep the rejected lookup closed while giving the
            # model the declared shape it can retry this turn.
            if call['name'] == 'tool_search':
                correction = {
                    'error': 'catalog-query-invalid',
                    'message': ('Use tool_search with queries as one to four '
                                'nonempty strings, not objects; limit is an '
                                'optional integer from one to ten.'),
                    'example': {'queries': ['browser navigate'], 'limit': 5},
                }
            else:
                correction = {
                    'error': 'catalog-query-invalid',
                    'message': ('Use tool_describe with names as one to five '
                                'exact tool-name strings, not objects.'),
                    'example': {'names': ['service.action']},
                }
            return canonical(correction).decode()

    async def _emit_host_tool_result(self, call, observed_call, result_name, content):
        mb = _mb()
        broker = self.broker
        result = {'type': 'tool_result', 'tool_call_id': call['id'],
                  'name': result_name, 'content': content}
        if 'bridge_name' in observed_call:
            result['bridge_name'] = observed_call['bridge_name']
        result_event = mb.build_tool_result_event(
            self.request['request'], self.round_number, call['id'], call['name'],
            content, observed_calls=[(entry['id'], entry['name'])
                                     for stored in self.observed
                                     for entry in (broker._bridge_call(stored),)],
            resolved_call_ids=self.host_results)
        sequence = self.observation_start + len(self.observation_receipts)
        receipt = broker.agent_append(self.grant, self.round_number, sequence, 'host-observed', result)
        self.round_records.append({'round': self.round_number, 'origin': 'host-observed', 'record': result})
        self.observation_receipts.append(receipt)
        self.host_results.append(call['id'])
        broker.check(self.channel, self.grant)
        if self.deliver is not None:
            await self.deliver(result_event)
            broker.check(self.channel, self.grant)

    async def _execute_in_round_host_tool(self, call, observed_call, reviewed_call):
        mb = _mb()
        broker = self.broker
        # The host executes its own tool after the call is durable
        # and delivered; the result is host-observed evidence of
        # the relay reply, never of the semantic website outcome.
        # A guest-called tool stays outstanding until the guest's
        # ``tool.call`` (``call_tool`` below).
        if self.round_calls is not None:
            self.round_calls.host_work()
        tool_started = broker.monotonic()
        try:
            if broker.guest_absent and reviewed_call['name'] in mb.BROWSER_TOOL_NAMES:
                # ADR 0243: the browser service starts with the computer.
                await broker.ensure_guest()
            content = broker._execute_host_tool(self.grant, self.request, reviewed_call)
        finally:
            self.tool_seconds += broker.monotonic() - tool_started
        broker.check(self.channel, self.grant)
        from .tool_provenance import personal_connector_tool
        connector_source = personal_connector_tool(
            reviewed_call['name'], broker.host_tools[reviewed_call['name']],
            reviewed_call.get('arguments'))
        from .browser_console import is_browser_refusal
        refused = reviewed_call['name'] in mb.BROWSER_TOOL_NAMES and is_browser_refusal(content)
        # A refusal carries no page content, so it is no source.
        if (mb.browser_page_result(reviewed_call['name'], content) and not refused) or connector_source:
            source_record = broker._provenance_source(
                self.grant, self.round_number, self.request_digest, call['id'], reviewed_call, content,
                self.policy_input['policy_revisions'], connector=bool(connector_source))
            sequence = self.observation_start + len(self.observation_receipts)
            receipt = broker.agent_append(self.grant, self.round_number, sequence, 'host-observed', source_record)
            mb.content_receipts([receipt], grant=self.grant, round_number=self.round_number,
                             start=sequence, end=sequence + 1, origin='host-observed')
            if receipt['record_digest'] != mb.agent_record_digest(
                    self.round_number, 'host-observed', source_record):
                raise mb.ProviderDenied('Browser provenance receipt conflicts.')
            self.observation_receipts.append(receipt)
            broker.check(self.channel, self.grant)
        await self._emit_host_tool_result(call, observed_call, reviewed_call['name'], content)

    async def _observe_and_deliver(self, call, reviewed_call, host_event):
        broker = self.broker
        broker.check(self.channel, self.grant)
        observed_call = broker._observed_call(call, reviewed_call)
        sequence = self.observation_start + len(self.observation_receipts)
        receipt = broker.agent_append(self.grant, self.round_number, sequence, 'host-observed', observed_call)
        self.observed.append(observed_call)
        self.round_records.append({'round': self.round_number, 'origin': 'host-observed', 'record': observed_call})
        self.observation_receipts.append(receipt)
        broker.check(self.channel, self.grant)
        if self.deliver is not None:
            await self.deliver(host_event)
            broker.check(self.channel, self.grant)
        return observed_call

    async def _handle_function_call(self, value):
        mb = _mb()
        broker = self.broker
        if self.buffered_text:
            if self.held_turn:
                for part in self.buffered_text:
                    self._retain_buffered(part)
            else:
                await self._emit_buffered(''.join(self.buffered_text))
            self.buffered_text.clear()
            self.host_answer = None
        call, item, host_event = self._prepare_function_call(value['item'])
        reviewed_call, host_event, routing_correction = self._review_function_call(call, item, host_event)
        if self._pending_clarification is not None:
            pending_call, pending_reviewed, pending_event, _, _ = self._pending_clarification
            self._pending_clarification = None
            pending_observed = await self._observe_and_deliver(pending_call, pending_reviewed, pending_event)
            await self._emit_host_tool_result(pending_call, pending_observed, pending_observed['name'], mb.CLARIFY_ALONE_REFUSAL)
        if call['name'] == 'clarify' and routing_correction is None:
            if self.clarification is not None or self.observed or self.host_results:
                routing_correction = mb.CLARIFY_ALONE_REFUSAL
            else:
                try:
                    questions = (background_questions.called(call['arguments']) if broker.asks_member()
                                 else mb.normalize_clarification(call['arguments']))
                    self._pending_clarification = (
                        call, reviewed_call, host_event, questions, mb.render_clarification(questions))
                    return
                except mb.ProviderDenied:
                    # The model can correct its own call, so this does not end the turn.
                    routing_correction = mb.CLARIFY_RESEND
        observed_call = await self._observe_and_deliver(call, reviewed_call, host_event)
        discovery = (getattr(broker, '_catalog', None) is not None
                     and call['name'] in ('tool_search', 'tool_describe'))
        if discovery and routing_correction is None:
            routing_correction = self._resolve_catalog_discovery(call)
        if routing_correction is not None:
            # Name the result as the in-round host results do: the
            # stored record carries the resolved name and its bridge,
            # the event is checked against the wire (bridge) names.
            # A review block on a call made through tool_call once
            # failed here, ending the turn (iteration 506).
            from .browser_console import browser_refusal, is_browser_refusal
            from .conversations import resolved_agent_record
            # The next round reads an unresolved bridge call by the name of the tool that it asked for.
            if mb.browser_page_result(resolved_agent_record(observed_call, {})['name'], routing_correction) and not (
                    is_browser_refusal(routing_correction)):
                # A correction holds no page content, so it has no source. In the closed refusal shape the next
                # round accepts it; as plain text it ended the turn (load test, 2026-12-31).
                routing_correction = browser_refusal(routing_correction)
            await self._emit_host_tool_result(call, observed_call, observed_call['name'], routing_correction)
            return
        if (broker.assistant is not None and broker.host_tools is not None
                and reviewed_call['name'] in broker.host_tools
                and broker.host_tools[reviewed_call['name']]['execution'] == mb.ANSWERED):
            # ADR 0209: recorded for the member's page or the answer worker;
            # the answer is awaited after the provider stream ends.
            self.answered_pending.append(
                broker._assistant_record_call(self.grant, reviewed_call, self.prior + self.expected))
            return
        if (broker.host_tools is not None and reviewed_call['name'] in broker.host_tools
                and broker.host_tools[reviewed_call['name']]['execution'] == 'in-round'):
            await self._execute_in_round_host_tool(call, observed_call, reviewed_call)

    def _handle_terminal_event(self, kind, value):
        mb = _mb()
        broker = self.broker
        reported = value.get('response', {}).get('usage')
        self.usage = mb.closed_usage(reported)
        if self.usage is None:
            raise mb.ProviderDenied('Terminal model usage unavailable.')
        self.cache = mb.round_cache(value.get('response', {}).get('cache'), self.usage)
        self.charge = broker.profile.charge(self.usage)
        if (self.usage['input_tokens'] > self.input_bound
                or self.usage['output_tokens'] > broker.profile.max_output_tokens):
            self.outcome = 'failed'
            raise mb.ProviderDenied('Provider exceeded reserved token profile.')
        if getattr(broker.profile, 'scales_bound', False) is True:
            broker._observe_bound_scale(
                self.grant, self.usage['input_tokens'], self.raw_context, self.assembled,
                {**self.closed_options, 'allow_tools': self._tools_open()})
        self.outcome = ('tool_results_required' if self.observed else
                        'completed' if kind == 'response.completed' else 'failed')
        if (self.outcome == 'failed' and kind == 'response.incomplete'
                and value.get('response', {}).get('incomplete_details') == {'reason': 'max_output_tokens'}):
            from .denials import diagnostic
            # A reply with no visible text spent the whole limit on reasoning.
            self.terminal_diagnostic = ('model-output-limit' if ''.join(self.round_text).strip()
                                        else 'model-reasoning-limit')
            if (self.declared and self.round_number < self.last_round and not self.correction_used
                    and broker.ledger.output_limit_continuations(self.grant, self.round_number)
                    < mb.OUTPUT_LIMIT_CONTINUATIONS):
                # As pinned Hermes does, a tool turn continues instead of failing: the next
                # round asks for a shorter answer, or runs with reasoning turned down.
                self.outcome = 'continuation_required'
                broker._note_correction({'round': self.round_number,
                                         'kind': self.terminal_diagnostic.replace('-', '_')})
            else:
                broker.last_diagnostic = diagnostic(self.terminal_diagnostic)
                broker.last_failure = {'code': self.terminal_diagnostic.replace('-', '_'),
                                       'stage': 'final_answer'}
        self.terminal = True

    async def _resolve_post_stream_outputs(self):
        mb = _mb()
        broker = self.broker
        for call in self.answered_pending:
            # ADR 0209: each answered call's result, or the timeout or unavailable result.
            content = await broker._assistant_answer(self.channel, self.grant, call, self.canceled)
            result = {'type': 'tool_result', 'tool_call_id': call['id'], 'name': call['name'],
                      'content': content}
            result_event = mb.build_tool_result_event(
                self.request['request'], self.round_number, call['id'], call['name'], content,
                observed_calls=[(entry['id'], entry['name'])
                                for stored in self.observed for entry in (broker._bridge_call(stored),)],
                resolved_call_ids=self.host_results)
            sequence = self.observation_start + len(self.observation_receipts)
            receipt = broker.agent_append(self.grant, self.round_number, sequence, 'host-observed', result)
            self.round_records.append({'round': self.round_number, 'origin': 'host-observed', 'record': result})
            self.observation_receipts.append(receipt)
            self.host_results.append(call['id'])
            broker.check(self.channel, self.grant)
            if self.deliver is not None:
                await self.deliver(result_event)
                broker.check(self.channel, self.grant)
        if self._pending_clarification is not None:
            asked, self._pending_clarification = self._pending_clarification, None
            if self.outcome == 'completed' and broker.asks_member():
                await self._ask_member(*asked[:4])
            else:
                self.clarification_questions, self.clarification = asked[3:]
        if self.clarification is not None and self.outcome == 'completed':
            for text in broker._text_parts(self.clarification):
                text, self.separator = self.separator + text, ''
                self.round_text.append(text)
                self.answer_bytes += len(text.encode('utf-8'))
                if self.answer_bytes > self.answer_limit:
                    raise mb.ProviderDenied('Model answer limit exceeded.')
                if self.held_turn:
                    self.buffered_text.append(text)
                    continue
                sequence = self.observation_start + len(self.observation_receipts)
                self.observation_receipts.append(
                    broker._store_answer(self.grant, self.round_number, sequence, self.answer_sequence, text))
                self.answer_sequence += 1
                if self.deliver is not None:
                    await self.deliver(mb.build_text_event(
                        self.request['request'], self.round_number, text,
                        answer_bytes=self.answer_bytes - len(text.encode('utf-8')),
                        answer_limit=self.answer_limit))
                    broker.check(self.channel, self.grant)
        if self.outcome == 'completed' and not self.observed and self.host_answer is not None:
            self.round_text = [self.host_answer]
            await self._emit_buffered(self.host_answer)
        elif self.buffered_text:
            if self.held_turn:
                for part in self.buffered_text:
                    self._retain_buffered(part)
            else:
                held = ''.join(self.buffered_text)
                if self.hold_final:
                    stripped, did_strip = mb.strip_text_tool_call(held, user_text=self.user_text)
                    if did_strip:
                        held = stripped
                        self.round_text = [held]
                        mb.logging.getLogger(__name__).warning(
                            'Final round wrote a tool call as text: round=%s limit=%s time_final=%s',
                            self.round_number, self.round_limit, self.time_final)
                await self._emit_buffered(held)
        self.buffered_text.clear()
        if (self.hold_final and not self.held_turn and self.outcome == 'completed' and not self.observed
                and not ''.join(self.round_text).strip() and self.round_number < self.round_limit
                and not broker.ledger.final_continuation_taken(
                    self.grant, self.round_number, mb.FINAL_TOOL_CALL_RETRY)):
            # The reply was only a tool call written as text, which the server stops at (remote_llama), or no
            # text at all: with a round left, the final round runs once more and is told that tools are
            # closed, instead of ending with an empty answer, as Hermes retries an empty summary once.
            self.outcome = 'continuation_required'
            self.terminal_diagnostic = mb.FINAL_TOOL_CALL_RETRY

    async def _ask_member(self, call, reviewed_call, host_event, questions):
        """ADR 0316 amendment of 2026-12-28: background work asks its member a question. The call is recorded with no
        result, the content service keeps the question, and the turn waits in the queue as for its model provider. The
        next attempt gives the answer as the result of this call. A turn that cannot wait gets a closed result."""
        from .denials import diagnostic
        broker = self.broker
        observed_call = await self._observe_and_deliver(call, reviewed_call, host_event)
        self.outcome, until = 'tool_results_required', None
        if self.round_number < self.round_limit and broker.waits_for_provider(self.prior + self.expected, None):
            until = broker.note_session.question_ask(self.grant, call['id'], questions)
            broker.check(self.channel, self.grant)
        if until is None:
            await self._emit_host_tool_result(call, observed_call, observed_call['name'], background_questions.REFUSED)
            return
        broker.last_diagnostic, broker.provider_wait = diagnostic('member-answer'), {'until': until}
        broker.keep_goal_cost(self.grant, self.usage, self.cache)

    def _record_trajectory_facts(self):
        mb = _mb()
        base = self.provider_records if self.provider_records else self.prior + self.expected
        extra = (self.round_records if self.round_records
                 else self.existing[len(self.expected):] if len(self.existing) > len(self.expected)
                 else [])
        self.broker.trajectory_facts = mb._turn_trajectory_facts(
            mb.without_context_preload(base + extra))

    async def _evaluate_completion_policy(self):
        mb = _mb()
        broker = self.broker
        # One table decides a completed text-only round (ADR 0068
        # amendment 2026-10-23). A search-bridge round offers its connectors
        # by name, not by declaration, so the bridged names count as offered.
        # ADR 0230: the answer checks run on the parent's answer only.
        if not (self.outcome == 'completed' and not self.observed and broker.delegated_child is None):
            return
        # The preload calls are in ``prior``, so filtering the turn
        # once drops the same records from ``prior`` and the segment.
        model_records = mb.without_context_preload(self.provider_records)
        broker.trajectory_facts = mb._turn_trajectory_facts(model_records)
        # Only trusted call-log evidence can add provider answer sources.
        if callable(broker.proxy_connector_sources):
            broker.proxy_connector_sources(self.grant)
        corrected = frozenset(broker.follow_through_kinds)
        if broker.ledger.final_continuation_taken(self.grant, self.round_number, mb.EMPTY_ANSWER_RETRY):
            corrected |= {'model_answer_empty'}  # From the ledger, so a reconnected worker does not ask again.
        # ADR 0250 amendment of 2026-11-20: the rows read observed facts, not answer wording.
        facts = mb.Facts(
            user_text=self.user_text, answer=''.join(self.round_text),
            declared=tuple(entry['function'].get('name') for entry in self.declared
                           if isinstance(entry, dict) and isinstance(entry.get('function'), dict))
            + tuple(self.bridged),
            records=tuple(model_records),
            room=getattr(broker, '_room_turn', False),
            clarification=self.clarification is not None,
            correction_available=not self.correction_used, final_round=self.round_number >= self.last_round,
            corrected=corrected,
            limit_reached=broker._model_corrections_spent(self.grant, self.round_number),
            repeats_spent=(getattr(broker, 'model_correction_limit', None) is None
                           and broker.ledger.correction_count(self.grant, self.round_number) >= mb.REPEAT_CORRECTIONS),
            paced=broker._pacing_noticed(
                self.grant, self.round_number, self.round_limit, self.wrapup_notice, self.time_final),
            early=2 * self.round_number < self.round_limit,
            check_ending=(getattr(broker.profile, 'endpoint', None) or {}).get('check_ending') is True,
            # ADR 0260: a read-only turn has its tools closed by the host in the same way.
            agent_reply=getattr(broker, '_agent_reply_turn', False),
            scheduled=getattr(broker, '_scheduled_turn', False),
            failed_step=(mb.failed_step(model_records, max(
                (item['round'] for item in broker.follow_through_corrections if item['kind'] == 'silent_after_retry'),
                default=0)) if getattr(broker, '_scheduled_turn', False) else ''),
            tools_closed=bool(getattr(broker, '_read_only_turn', False) or (
                broker.assistant is not None and (broker._assistant_state or {}).get('closed'))))
        decision = mb.decide(facts)
        # At a correction limit a stop is checked too; only an unfinished one gets the final round.
        if decision.reason == 'stopped_early' and (decision.stage == 'follow_through' or decision.limited):
            # The setting alone corrected every finished tool turn once; a model call
            # without tools now decides, and only an unfinished turn is corrected.
            still_open = await broker._ending_check(
                self.channel, self.grant, facts, self.round_number, canceled=self.canceled)
            if still_open is None:
                decision = mb.decide(mb.replace(facts, check_ending=False))
            else:
                broker._ending_open[self.round_number] = still_open
        if decision.stage == 'follow_through' or (decision.terminal == 'correct'
                                                  and decision.reason == 'model_answer_empty'):
            broker._note_correction({'round': self.round_number, 'kind': decision.reason})
        elif decision.limited and broker.correction_limit_reached is None:
            broker.correction_limit_reached = self.round_number
        if (decision.limited and decision.terminal == 'complete' and self.round_number < self.last_round
                and ''.join(self.round_text).strip() and self.declared
                and not broker.ledger.correction_limit_final_taken(self.grant, self.round_number)):
            # At the correction limit the narration does not stand as the answer; the next
            # round is a final answer round with no tools, as at the step and time limits.
            self.outcome = 'continuation_required'
            self.terminal_diagnostic = mb.CORRECTION_LIMIT_FINAL
        elif (decision.terminal == 'fail' and decision.reason == 'tool_call_as_text'
              and self.last_round == self.round_number < self.round_limit
              and not broker.ledger.final_continuation_taken(
                  self.grant, self.round_number, mb.FINAL_TOOL_CALL_RETRY)):
            # The host closed the tools early, for example for time, and the model wrote its next call as text
            # (DeepSeek V3.2, live run, 2026-12-29): it is asked once for a text answer, so its work is not lost.
            self.outcome = 'continuation_required'
            self.terminal_diagnostic = mb.FINAL_TOOL_CALL_RETRY
        elif decision.terminal == 'correct':
            self.outcome = 'continuation_required'
            if decision.reason == 'model_answer_empty':
                # The ledger keeps why the round has no text, and the next round takes its correction from there.
                self.terminal_diagnostic = mb.EMPTY_ANSWER_RETRY
        elif decision.terminal == 'fail':
            from .denials import diagnostic
            self.outcome = 'failed'
            # The reply stays visible; its own code labels it, since a
            # model that never read the connector writes plausible
            # invented items (iteration 541, 2026-10-03).
            broker.last_diagnostic = diagnostic(decision.diagnostic)
            if decision.ledger_diagnostic:
                # A reconnect replays the same reason without a model call.
                self.terminal_diagnostic = decision.diagnostic
            broker.last_failure = {'code': decision.failure, 'stage': decision.stage}
            if decision.stage == 'follow_through':
                broker.last_failure['kind'] = decision.reason
            if decision.reason == 'model_answer_empty':
                # The shape has its own name: the provider stream is
                # still closed in the cleanup below.
                shape = getattr(broker.transport, 'last_stream', None)
                if isinstance(shape, dict):
                    broker.last_failure['stream'] = shape

    def _finish_content(self, recorded):
        broker = self.broker
        if recorded in ('tool_results_required', 'continuation_required'):
            return
        broker.keep_plan(self.grant)  # dezk-ai/dezk#363: before the finish, so the next turn reads it.
        broker.keep_goal_cost(self.grant, self.usage, self.cache)
        corrected = (broker.ledger.last_continuation(self.grant, self.round_number)
                     if recorded in ('completed', 'failed') and not self.held_turn else None)
        working = {} if self.held_turn else broker._working(self.prior, self.answer_sequence)
        if recorded == 'completed' and self.clarification is not None:
            # ADR 0097: the member is asked a question; the notifier says so.
            broker.finish_content(
                self.grant, recorded, clarification=True,
                clarification_questions=self.clarification_questions,
                **broker._turn_fill(self.grant), **working)
            return
        flags = {}
        if recorded == 'completed':
            flags.update(working)
            flags.update(broker._turn_fill(self.grant))
        if recorded == 'round_limit':
            flags['corrected'] = broker.ledger.last_continuation(self.grant, self.round_number) is not None
        if recorded == 'completed' and self.round_number == self.last_round:
            # ADR 0131: an answer from the final round is shown paused.
            flags['stopped'] = ('time' if self.time_final else 'repeats' if self.repeat_final
                                else 'corrections' if self.limit_final else 'rounds')
        if recorded == 'failed':
            flags.update(broker._failure())
        if recorded in ('completed', 'failed') and not self.held_turn:
            # ADR 0068 amendment 2026-10-14: the answer text
            # streamed before the latest correction is set aside; issue
            # On a failed turn too.
            flags.update(broker._set_aside(
                self.grant, self.round_number, self.prior, self.answer_sequence, ''.join(self.round_text),
                corrected=corrected))
            flags = broker._restart_aside(flags, self.answer_sequence)
        broker.finish_content(self.grant, recorded, **flags)

    async def finalize_round(self):
        mb = _mb()
        broker = self.broker
        await self._resolve_post_stream_outputs()
        await self._evaluate_completion_policy()
        recorded = ('round_limit' if self.outcome == 'tool_results_required'
                    and self.round_number == self.round_limit else self.outcome)
        self.policy_outcome = recorded
        if recorded == 'round_limit':
            from .denials import diagnostic
            broker.last_diagnostic = diagnostic('tool-round-limit')
        broker.check(self.channel, self.grant)
        if recorded == 'completed' and broker.assistant is not None:
            broker._assistant_host_check(self.grant, self.answered + ''.join(self.round_text))
        if recorded == 'completed' and self.clarification is None:
            await broker._compact_after_answer(self.channel, self.grant, canceled=self.canceled)
        try:
            self._finish_content(recorded)
        except mb.ProviderDenied as exc:
            # The content service marks a pending steering note by its code; the service RPC drops the text.
            pending = (getattr(exc, 'diagnostic', None) or {}).get('code') == mb.STEERING_CONTINUATION
            if recorded == 'completed' and self.round_number < self.last_round and pending:
                self.outcome = self.policy_outcome = recorded = 'continuation_required'
                self.terminal_diagnostic = mb.STEERING_CONTINUATION
            else:
                raise
        if recorded == 'completed':
            await broker._capture_memory(self.channel, self.grant, canceled=self.canceled)
        return mb.build_terminal_event(self.request['request'], self.round_number, recorded, self.usage)

    def handle_not_attempted(self, exc):
        mb = _mb()
        broker = self.broker
        from .denials import diagnostic, from_exception
        provider_timeout = isinstance(exc.__cause__, TimeoutError)
        broker.last_diagnostic = (diagnostic('provider-unreachable') if provider_timeout
                                  else from_exception(exc))
        if provider_timeout:
            broker.last_failure = {'type': 'ModelNotAttempted', 'frames': []}
        self.handled_exception = True
        self.outcome, self.charge = 'denied', 0
        if self.attempted:
            self._wait_for_provider(exc)
            broker.keep_goal_cost(self.grant, _NO_USAGE)
        return mb.build_terminal_event(self.request['request'], self.round_number, self.outcome)

    def handle_cancelled(self):
        self.terminal_diagnostic = None
        self.outcome = 'canceled' if self.attempted else 'denied'

    def _wait_for_provider(self, exc):
        """ADR 0316 amendment of 2026-12-28: let the turn wait for its model provider when nobody waits for its answer,
        the refusal is temporary and nothing of this round was observed. The round ends as it did, the turn stays open,
        and the host queues its next attempt (``WorkspaceAdmission.provider_wait``)."""
        mb = _mb()
        broker = self.broker
        temporary = mb.retryable_provider_refusal(exc) or isinstance(
            exc, (ProviderTransportTimeout, mb.ModelNotAttempted, mb.aiohttp.ClientConnectionError))
        hint = getattr(exc, 'reset_after', None)
        hint = getattr(exc, 'retry_after', None) if hint is None else hint
        until = None if hint is None else broker.wall() + hint
        if (not temporary or broker.last_diagnostic['code'] not in PROVIDER_WAIT_CODES or self.outcome == 'canceled'
                or self.provider_sequence != -1 or self.terminal or self.observed or self.host_results
                or self.observation_receipts or self.answered_pending
                or self.round_number >= self.round_limit
                or not broker.waits_for_provider(self.prior + self.expected, until)):
            return False
        self.provider_waits, broker.provider_wait = True, {'until': until}
        return True

    def _record_exception_failure(self, exc):
        mb = _mb()
        broker = self.broker
        self.terminal_diagnostic = None
        # Diagnostic code locations only; never retain exception messages,
        # provider output, credentials, or conversation text.
        from .denials import from_exception
        broker.last_diagnostic = from_exception(exc)
        if isinstance(exc, mb.aiohttp.ClientConnectionError) and self.provider_sequence == -1:
            from .denials import diagnostic
            broker.last_diagnostic = diagnostic(connection_failure(exc))
        broker.last_failure = {'type': type(exc).__name__, 'frames': [
            {'function': frame.name, 'line': frame.lineno}
            for frame in mb.traceback.extract_tb(exc.__traceback__)[-8:]]}
        # A broken provider stream's closed facts from the transport, with this round.
        stream_break = getattr(exc, 'stream_break', None)
        if isinstance(stream_break, dict):
            broker.last_failure['stream_break'] = {**stream_break, 'round': self.round_number}
        # A host service's refusal names its socket and action (custody.rpc), never its reason.
        for field in ('rpc_service', 'rpc_action'):
            if isinstance(getattr(exc, field, None), str):
                broker.last_failure[field] = getattr(exc, field)[:64]
        # A refusal that names the provider block kind it could not carry
        # keeps that closed label, which is a constant of the provider's
        # schema and never a value it returned.
        kind = getattr(exc, 'kind', None)
        if isinstance(kind, str) and kind:
            broker.last_failure['provider_block_kind'] = kind
        if broker.tool_routing_reasons:
            # Closed constants of _resolve_tool_search_call, never a name.
            broker.last_failure['tool_routing_reasons'] = list(broker.tool_routing_reasons)
        from .anthropic_model import AnthropicResponseDenied
        if isinstance(exc, AnthropicResponseDenied):
            # The adapter's reason is one of its own constants.
            broker.last_failure['provider_reason'] = exc.code
            if exc.kind is not None:
                # BLOCK_KINDS or "other", checked by the exception itself.
                broker.last_failure['provider_block_kind'] = exc.kind
        from .remote_llama import ModelStreamSelectionDenied
        if isinstance(exc, ModelStreamSelectionDenied):
            # Closed categories and our own field names only.
            broker.last_failure['provider_http_status'] = exc.status
            broker.last_failure['provider_error_category'] = exc.category
            if exc.param is not None:
                broker.last_failure['provider_error_param'] = exc.param
        from .anthropic_model import AnthropicStreamSelectionDenied
        if isinstance(exc, AnthropicStreamSelectionDenied):
            broker.last_failure['provider_http_status'] = exc.status
            broker.last_failure['provider_stream_reason'] = exc.reason
            broker.last_failure['provider_error_category'] = exc.category
        elif not isinstance(exc, ModelStreamSelectionDenied) and getattr(exc, 'retryable_provider_refusal', False) is True:
            if type(getattr(exc, 'provider_http_status', None)) is int:
                broker.last_failure['provider_http_status'] = exc.provider_http_status
            if isinstance(getattr(exc, 'provider_error_category', None), str):
                broker.last_failure['provider_error_category'] = exc.provider_error_category

    def handle_exception(self, exc):
        mb = _mb()
        broker = self.broker
        self._record_exception_failure(exc)
        from .anthropic_model import AnthropicStreamSelectionDenied
        from .remote_llama import ModelStreamSelectionDenied
        stream_refusal = isinstance(exc, (AnthropicStreamSelectionDenied, ModelStreamSelectionDenied))
        no_effect = getattr(exc, 'no_effect', False)
        confirmed_tool_refusal = False
        if (self.attempted and self.outcome != 'canceled' and self.undeclared_assistant_call
                and not self.observed and not self.host_results and self.clarification is None
                and self._pending_clarification is None):
            try:
                reviews = broker.ledger.pending_tool_reviews(self.grant, self.request)
                confirmed_tool_refusal = type(reviews) is list and not reviews
            except Exception:
                # Unavailable evidence cannot prove that no review/effect is pending.
                broker.last_failure['tool_refusal_proof'] = 'unavailable'
        retryable_refusal = getattr(exc, 'retryable_provider_refusal', False) is True
        if (stream_refusal or retryable_refusal) and self.provider_sequence != -1:
            # A late adapter failure cannot erase output already observed.
            no_effect = False
        self.handled_exception = True
        # A provider HTTP 5xx in a round that observed no tool
        # call has no tool effect to confirm. The round failed; its text, if
        # any, stays as written. A round with a tool call stays unknown.
        service_error = (self.attempted and self.outcome != 'canceled' and mb.server_refusal(exc)
                         and not self.observed and not self.host_results
                         and broker.last_diagnostic['code'] == 'operation-denied')
        if self.attempted and self.outcome != 'canceled':
            self.outcome = ('failed' if self.terminal or no_effect or service_error or confirmed_tool_refusal
                            else 'unknown')
            if self.outcome == 'unknown' and broker.last_diagnostic['code'] == 'operation-denied':
                from .denials import diagnostic
                broker.last_diagnostic = diagnostic('outcome-unconfirmed')
        # A refusal at or past the run's deadline is the turn's time limit:
        # three slow Qwen skill runs read as outcome-unconfirmed or
        # operation-denied at 295-299 s of a 300 s run (iteration 573).
        run_deadline = self.grant.get('run_deadline') if isinstance(self.grant, dict) else None
        if (type(run_deadline) in (int, float) and run_deadline <= broker.wall() + 1
                and broker.last_diagnostic.get('code') in ('operation-denied', 'outcome-unconfirmed')):
            from .denials import diagnostic
            broker.last_diagnostic = diagnostic('turn-time-limit')
        if confirmed_tool_refusal and self.outcome == 'failed':
            # Keep the provider attempt/reservation; only the tool refusal is
            # confirmed. The ledger retains this closed diagnostic.
            self.terminal_diagnostic = broker.last_diagnostic['code']
        if stream_refusal and no_effect and self.outcome == 'failed':
            if broker.last_diagnostic['code'] == 'operation-denied':
                from .denials import diagnostic, provider_refusal
                refusal = provider_refusal(exc.category)
                broker.last_diagnostic = (diagnostic('provider-rate-limit')
                                          if refusal['code'] == 'provider-request-refused' and exc.status == 429
                                          else diagnostic('provider-unreachable')
                                          if refusal['code'] == 'provider-request-refused' and exc.status == 408
                                          else refusal)
            # A reconnect keeps the same reason without another model call.
            self.terminal_diagnostic = broker.last_diagnostic['code']
        elif retryable_refusal and no_effect and self.outcome == 'failed':
            # A reconnect keeps the provider-rate-limit denial without another model call.
            self.terminal_diagnostic = broker.last_diagnostic['code']
        if service_error and self.outcome == 'failed':
            if broker.last_diagnostic['code'] == 'operation-denied':
                from .denials import diagnostic
                broker.last_diagnostic = diagnostic('model-service-error')
            # A reconnect keeps the same reason without another model call.
            self.terminal_diagnostic = broker.last_diagnostic['code']
        if self.attempted:
            never_sent = isinstance(exc, mb.aiohttp.ClientConnectorError)
            refused = self.provider_sequence == -1 and (
                self.outcome == 'failed' or never_sent and self.outcome == 'unknown')
            waits = self._wait_for_provider(exc)
            if waits and refused:
                # The provider did no work for this round, so the round gives its reservation back.
                self.outcome, self.usage, self.charge = 'failed', _NO_USAGE, 0
            try:
                broker.check(self.channel, self.grant)
                broker.keep_goal_cost(self.grant, _NO_USAGE if waits and refused else self.usage, self.cache)
                if waits:
                    pass  # The turn's content stays open for its next attempt.
                elif self.outcome == 'canceled':
                    broker.finish_content(self.grant, 'canceled')
                else:
                    # A turn that failed after a correction round
                    # keeps its earlier text apart, as a completed one does.
                    broker.finish_content(
                        self.grant, 'failed',
                        **broker._restart_aside(
                            broker._set_aside(self.grant, self.round_number, self.prior, self.answer_sequence),
                            self.answer_sequence),
                        **broker._failure())
            except Exception:
                pass
        return mb.build_terminal_event(self.request['request'], self.round_number, self.outcome)

    async def settle(self):
        mb = _mb()
        broker = self.broker
        if self.pending is not None and not self.pending.done():
            self.pending.cancel()
            try:
                await self.pending
            except BaseException:
                pass
        try:
            if self.stream is not None:
                await self.stream.aclose()
        finally:
            broker._mark('round_stream_ended')
            if self.accepted:
                source_outcome_saved = False
                try:
                    broker.ledger.finish_round(
                        self.grant, self.request, self.outcome, self.usage, self.charge,
                        no_effect=not self.attempted or self.outcome == 'denied',
                        observed_calls=self.observed,
                        content_receipt_values=self.observation_receipts,
                        observation_start=self.observation_start,
                        observation_end=self.observation_start + len(self.observation_receipts),
                        terminal_diagnostic=self.terminal_diagnostic,
                        call_observations=(self.round_calls.observations(self.outcome, self.tool_seconds)
                                           if self.round_calls is not None else ()),
                        wait=self.provider_waits)
                    source_outcome_saved = True
                finally:
                    pending_reviews = broker.ledger.pending_tool_reviews(self.grant, self.request)
                    audit_outcome = ('round_limit'
                                     if self.outcome == 'tool_results_required'
                                     and self.round_number == self.round_limit
                                     else self.outcome)
                    audit_finish = {'action': 'finish', 'event': self.event, 'outcome': audit_outcome}
                    if self.usage is not None:
                        audit_finish['usage'] = self.usage
                        if self.cache is not None:
                            audit_finish['cache'] = self.cache
                    if audit_outcome in ('tool_results_required', 'round_limit'):
                        audit_finish['observed_call_count'] = len(self.observed)
                    if not pending_reviews:
                        if not mb.audit_accepted(broker.audit(audit_finish)):
                            raise mb.ProviderDenied('Model audit outcome acknowledgment unavailable.')
                        if source_outcome_saved:
                            broker._acknowledge_retirement(self.grant, self.request, audit_finish)
                    broker._record_turn_usage(self.event, self.usage, self.cache)
                broker._deliver_observations(self.grant['owner'])
                self.round_recorded = True
            elif not self.ledger_checked:
                if not mb.audit_accepted(broker.audit({'action': 'finish', 'event': self.event, 'outcome': 'denied'})):
                    raise mb.ProviderDenied('Model audit outcome acknowledgment unavailable.')
            if self.policy_pending and (self.ledger_checked or self.handled_exception):
                broker._finish_model_policy(
                    self.policy_input, self.request, self.metadata,
                    self.policy_outcome or self.outcome, self.usage, self.event)
            if self.round_recorded:
                # After every round effect, so host time covers them.
                broker._record_round_timing(self.grant, self.request, self.round_started, self.spent,
                                            self.usage, self.cache)
                if self.attempted and self.terminal:
                    broker._record_reply_observation(self.round_number, self.decoded_text_bytes, self.round_text)
            # Closed numeric counts stay updated on failed, canceled, round-limit, and child rounds too.
            try:
                self._record_trajectory_facts()
            except Exception:
                pass
