"""Closed model.respond broker core and multi-round tool harness (ADRs 0021, 0022, 0111, 0243).

Trusted adapters supply channel authority, private context, credential
resolution, and durable content writes. The local fixture supplies an explicit quota.
The callback tests do not qualify host channels or a live model provider.

``ModelLedger`` and pure transcript/windowing helpers live in ``workspaces.model_ledger``
and are re-exported here for backwards compatibility.
``_RespondV2Round`` lives in ``workspaces.model_broker_round`` and is re-exported here.
"""
from dataclasses import replace as replace
from types import MappingProxyType
import asyncio as asyncio
import aiohttp as aiohttp
from guest.hermes.protocol import (DELEGATE_TASK as DELEGATE_TASK,
                                   delegate_task_declaration as delegate_task_declaration,
                                   MCP_TOOL_DECLARATIONS as MCP_TOOL_DECLARATIONS,
                                   proxy_mcp_stub as proxy_mcp_stub,
                                   proxy_mcp_tool_name as proxy_mcp_tool_name,
                                   single_tool_search_call as single_tool_search_call)
import copy as copy
from copy import deepcopy
import hashlib as hashlib
import json
import logging
import re as re
import math
import random
import statistics
import threading
import time
import traceback as traceback
from uuid import UUID as UUID, uuid5 as uuid5

from .agent_message_tools import (TOOL_NAME as AGENT_MESSAGE_TOOL, refused as refused_agent_message,  # noqa: F401
                                  roster_note as roster_note)
from .routine_problem_tools import TOOL_NAME as ROUTINE_PROBLEM_TOOL  # noqa: F401
from .goal_tools import GUIDANCE as GOAL_RUN_GUIDANCE, TOOL_NAME as GOAL_TOOL, proposing as proposing_goal  # noqa: F401
from .model_delegation import (BACKGROUND_TASK_GUIDANCE as BACKGROUND_TASK_GUIDANCE,
                               CHILD_REFUSED_TOOLS as CHILD_REFUSED_TOOLS,
                               LONG_WORK_GUIDANCE as LONG_WORK_GUIDANCE, PARENT as _PARENT_LANE,
                               claim_round as claim_round,
                               delegated_tool_broker as delegated_tool_broker,
                               respond_delegated as respond_delegated,
                               round_gap as round_gap,
                               turn_other_messages as turn_other_messages)

from .alignment import (ACTION_CLASSES as ACTION_CLASSES, ActionReviewer,
                        RequiredCheckDenied as RequiredCheckDenied,
                        action_proposal as action_proposal)
from .identifiers import json_copy as json_copy
from .conversations import (ANSWER_LIMIT as ANSWER_LIMIT, ConversationStore as ConversationStore,
                            bounded_text as bounded_text, identifier as identifier)
from .desktop_authority import canonical_bytes as canonical_bytes
from .denials import DiagnosticDenied as DiagnosticDenied
from .edition import audit_accepted as audit_accepted
from .errors import FreshnessUnavailable as FreshnessUnavailable, ProviderDenied
from .model_wording import wording as wording
from .review_modes import review_modes_checked
from .observations import PERMITTED_WITH_GAP as OBSERVATION_CLASSES  # noqa: F401
from .completion_policy import (CORRECTION as CORRECTION, FINAL_CORRECTION as FINAL_CORRECTION,
                                FINAL_TOOL_CALL_CORRECTION as FINAL_TOOL_CALL_CORRECTION,
                                EMPTY_ANSWER_CORRECTION as EMPTY_ANSWER_CORRECTION,
                                STOPPED_EARLY_CORRECTION as STOPPED_EARLY_CORRECTION,
                                SILENT_FAILURE_CORRECTION as SILENT_FAILURE_CORRECTION,
                                SILENT_RETRY_CORRECTION as SILENT_RETRY_CORRECTION,
                                CONTINUE_SAME_REQUEST as CONTINUE_SAME_REQUEST, ENDING_CHECK as ENDING_CHECK,
                                ENDING_CHECK_OPEN as ENDING_CHECK_OPEN,
                                ENDING_CHECK_TOKENS as ENDING_CHECK_TOKENS,
                                OUTPUT_LIMIT_CONTINUATIONS as OUTPUT_LIMIT_CONTINUATIONS,
                                OUTPUT_LIMIT_CORRECTION as OUTPUT_LIMIT_CORRECTION,
                                REASONING_LIMIT_CORRECTION as REASONING_LIMIT_CORRECTION,
                                REPEAT_CORRECTIONS as REPEAT_CORRECTIONS, Facts as Facts, decide as decide)
from .skill_index import message_text as message_text
from .hermes_guidance import (CURRENT_TOOL_GUIDANCE as CURRENT_TOOL_GUIDANCE,
                              HOST_PRELOAD_NOTICE as HOST_PRELOAD_NOTICE,
                              adapt_web_search_guidance as adapt_web_search_guidance,
                              turn_identity_guidance as turn_identity_guidance,
                              without_strict_tool_rules as without_strict_tool_rules,
                              WORKSPACE_FILE_GUIDANCE as WORKSPACE_FILE_GUIDANCE,
                              untrusted_wrapped as untrusted_wrapped,
                              workspace_notes_guidance as workspace_notes_guidance)
from .shown_files import (
    FILE_SHOW as FILE_SHOW,
    FILE_RESULTS_GUIDANCE as FILE_RESULTS_GUIDANCE,
    FILE_SHOW_GUIDANCE as FILE_SHOW_GUIDANCE,
    shown_answer as shown_answer,
    shown_answer_events as shown_answer_events,
)
from .web_search_contract import (ASSISTANT_WEB_SEARCH_GUIDANCE as ASSISTANT_WEB_SEARCH_GUIDANCE,
                                  NEWS_WITHOUT_SEARCH as NEWS_WITHOUT_SEARCH,
                                  WEB_SEARCH_GUIDANCE as WEB_SEARCH_GUIDANCE)
from .hermes_clarification import (
    RESEND as _CLARIFY_RESEND,
    normalize_clarification as normalize_clarification,
    render_clarification as render_clarification,
)
from .tool_provenance import (BROWSER_TOOL_NAMES as BROWSER_TOOL_NAMES,
                              browser_page_result as browser_page_result,
                              personal_connector_call_operation as personal_connector_call_operation)
from .model_family import Presentation
from .model_follow_through import RepeatedProse as RepeatedProse, strip_text_tool_call as strip_text_tool_call
from .model_protocol import call_observer as call_observer
from .model_protocol import (CORRECTION_LIMITS, MODEL_CORRECTION_LIMIT, DEFAULT_ROUNDS, DEFAULT_TURN_ROUNDS,
                             MAX_DECLARED_TOOLS as MAX_DECLARED_TOOLS, MAX_FRAME_BYTES as MAX_FRAME_BYTES,
                             MAX_RECORD_BYTES as MAX_RECORD_BYTES,
                             LEGACY_ANSWER_BYTES as LEGACY_ANSWER_BYTES,
                             LEGACY_ARGUMENT_BYTES as LEGACY_ARGUMENT_BYTES,
                             MAX_ROUND_ARGUMENT_BYTES as MAX_ROUND_ARGUMENT_BYTES, _encoded_size as _encoded_size,
                             MAX_ROUNDS, MAX_RUN_SECONDS as MAX_RUN_SECONDS, MIN_RUN_SECONDS as MIN_RUN_SECONDS,
                             UNAVAILABLE_DECLARATION,
                             UNAVAILABLE_TOOL as UNAVAILABLE_TOOL, UndeclaredModelTool as UndeclaredModelTool,
                             build_plugin_frame as build_plugin_frame, round_limit_checked,
                             MAX_TOOLS as MAX_TOOLS, MAX_TOOL_BYTES, MAX_TOOL_CALLS as MAX_TOOL_CALLS,
                             MAX_PROGRAMMATIC_READS as MAX_PROGRAMMATIC_READS,
                             build_programmatic_read_result as build_programmatic_read_result,
                             build_terminal_event as build_terminal_event,
                             build_text_event as build_text_event,
                             build_tool_call_event as build_tool_call_event,
                             build_tool_result_event as build_tool_result_event,
                             build_turn_event as build_turn_event, decode_v2 as decode_v2,
                             encode_context as encode_context,
                             validate_guest_observation_report as validate_guest_observation_report,
                             validate_programmatic_read as validate_programmatic_read,
                             validate_request as validate_request, validate_text as validate_text,
                             validate_tool_call as validate_tool_call)
from .policy_decision import (PolicyDecisionStore, compile_policy_input as compile_policy_input,
                              compile_terminal_outcome as compile_terminal_outcome)

# Re-exports from model_ledger for backwards compatibility. Constants (such as
# BROWSER_CALL_LIMIT) are bound by value here; callers or tests patching them
# must patch workspaces.model_ledger directly.
from .model_ledger import (
    EXECUTION_MODES as EXECUTION_MODES,
    ANSWERED as ANSWERED,
    TABLE_EXECUTION_MODES as TABLE_EXECUTION_MODES,
    BROWSER_CALL_LIMIT as BROWSER_CALL_LIMIT,
    TOOL_CALL_TEXT as TOOL_CALL_TEXT,
    OUTPUT_LIMIT_CODES as OUTPUT_LIMIT_CODES,
    CORRECTION_LIMIT_FINAL as CORRECTION_LIMIT_FINAL,
    FINAL_TOOL_CALL_RETRY as FINAL_TOOL_CALL_RETRY,
    STEERING_CONTINUATION as STEERING_CONTINUATION,
    EMPTY_ANSWER_RETRY as EMPTY_ANSWER_RETRY,
    FINAL_CONTINUATION_CODES as FINAL_CONTINUATION_CODES,
    CONTINUATION_CODES as CONTINUATION_CODES,
    truncated_call_refusal as truncated_call_refusal,
    oversized_call_refusal as oversized_call_refusal,
    RUNTIME_NOT_A_REQUEST as RUNTIME_NOT_A_REQUEST,
    RUNTIME_GUIDANCE as RUNTIME_GUIDANCE,
    _LEGACY_RUNTIME_GUIDANCE as _LEGACY_RUNTIME_GUIDANCE,
    runtime_guidance as runtime_guidance,
    WRAPUP_NOTICE,
    EMPTY_READS_NOTICE as EMPTY_READS_NOTICE,
    EMPTY_READ_ROUNDS as EMPTY_READ_ROUNDS,
    REPEATED_CALLS_NOTICE as REPEATED_CALLS_NOTICE,
    REPEATED_CALL_ROUNDS as REPEATED_CALL_ROUNDS,
    REPEATED_WORK_NOTICE as REPEATED_WORK_NOTICE,
    REPEATED_WORK_FINAL_NOTICE as REPEATED_WORK_FINAL_NOTICE,
    REPEATED_WORK_NOTICE_ROUNDS as REPEATED_WORK_NOTICE_ROUNDS,
    REPEATED_WORK_FINAL_ROUNDS as REPEATED_WORK_FINAL_ROUNDS,
    REPEATABLE_TOOLS as REPEATABLE_TOOLS,
    SAME_TOOL_NOTICE as SAME_TOOL_NOTICE,
    SAME_TOOL_FINAL_NOTICE as SAME_TOOL_FINAL_NOTICE,
    SAME_TOOL_NOTICE_ROUNDS as SAME_TOOL_NOTICE_ROUNDS,
    SAME_TOOL_FINAL_ROUNDS as SAME_TOOL_FINAL_ROUNDS,
    CONTENT_FINAL_SHARE as CONTENT_FINAL_SHARE,
    CONTENT_FINAL_NOTICE as CONTENT_FINAL_NOTICE,
    guest_content_bytes as guest_content_bytes,
    SINGLE_READS_NOTICE as SINGLE_READS_NOTICE,
    SINGLE_READ_ROUNDS as SINGLE_READ_ROUNDS,
    ROUND_FINAL_NOTICE as ROUND_FINAL_NOTICE,
    job_final_notice as job_final_notice,
    FINAL_FILE_NOTICE as FINAL_FILE_NOTICE,
    TIME_FINAL_NOTICE as TIME_FINAL_NOTICE,
    MALFORMED_CALL_REFUSAL as MALFORMED_CALL_REFUSAL,
    MALFORMED_ECHO_BYTES as MALFORMED_ECHO_BYTES,
    malformed_call_refusal as malformed_call_refusal,
    CLARIFY_ALONE_REFUSAL as CLARIFY_ALONE_REFUSAL,
    UNAVAILABLE_REFUSAL as UNAVAILABLE_REFUSAL,
    REVIEW_REFUSALS as REVIEW_REFUSALS,
    GUEST_TOOL_ACTION_CLASSES as GUEST_TOOL_ACTION_CLASSES,
    MESSAGE_WINDOW as MESSAGE_WINDOW,
    window_messages as window_messages,
    DROPPED_STEP_LINES as DROPPED_STEP_LINES,
    DROPPED_STEP_CHARACTERS as DROPPED_STEP_CHARACTERS,
    _STEP_ARGUMENTS as _STEP_ARGUMENTS,
    _step_argument as _step_argument,
    _step_outcome as _step_outcome,
    _ending_check_outcome,
    _ending_check_tool_summary as _ending_check_tool_summary,
    dropped_turn_steps as dropped_turn_steps,
    agent_tools as agent_tools,
    turn_extension as turn_extension,
    GUEST_RPC_TOKEN as GUEST_RPC_TOKEN,
    without_guest_rpc_token as without_guest_rpc_token,
    redacted_request as redacted_request,
    _bot_tools as _bot_tools,
    NON_REVIEWED_GUEST_TOOLS as NON_REVIEWED_GUEST_TOOLS,
    TOOL_SEARCH_BRIDGE_NAMES as TOOL_SEARCH_BRIDGE_NAMES,
    PINNED_GUEST_TOOLS as PINNED_GUEST_TOOLS,
    HASHLINE_GUEST_TOOLS as HASHLINE_GUEST_TOOLS,
    WORKSPACE_NOTES_APPEND_DECLARATION as WORKSPACE_NOTES_APPEND_DECLARATION,
    WORKSPACE_NOTES_PROFILE_DECLARATION as WORKSPACE_NOTES_PROFILE_DECLARATION,
    WORKSPACE_NOTES_GENERATIONS as WORKSPACE_NOTES_GENERATIONS,
    workspace_notes_generation as workspace_notes_generation,
    notes_reader as notes_reader,
    BRIDGED_SUMMARY_CHARS as BRIDGED_SUMMARY_CHARS,
    DEFERRED_LOCAL_GUEST_TOOLS as DEFERRED_LOCAL_GUEST_TOOLS,
    PROXY_MCP_PREFIX as PROXY_MCP_PREFIX,
    PROXY_MCP_DIRECT_TOOLS as PROXY_MCP_DIRECT_TOOLS,
    LOCAL_MCP_TOOL_NAMES as LOCAL_MCP_TOOL_NAMES,
    _mcp_words as _mcp_words,
    CATALOGED_GUEST_TOOLS as CATALOGED_GUEST_TOOLS,
    HUB_INSTALL_TOOLS as HUB_INSTALL_TOOLS,
    HUB_INSTALL_OFF as HUB_INSTALL_OFF,
    HOST_TOOL_DESCRIPTIONS as HOST_TOOL_DESCRIPTIONS,
    _host_described as _host_described,
    CONTEXT_PRELOAD_CALLS as CONTEXT_PRELOAD_CALLS,
    CONTEXT_PRELOAD_KIND as CONTEXT_PRELOAD_KIND,
    CONTEXT_PRELOAD_NAMESPACE as CONTEXT_PRELOAD_NAMESPACE,
    attachment_preload_records as attachment_preload_records,
    skill_command_records as skill_command_records,
    HOST_ATTACHMENT_TEXT as HOST_ATTACHMENT_TEXT,
    HOST_SKILL_TEXT as HOST_SKILL_TEXT,
    thinking_preload_messages as thinking_preload_messages,
    SKILL_VIEW_TOOLS as SKILL_VIEW_TOOLS,
    SKILL_VIEW_UNCHANGED as SKILL_VIEW_UNCHANGED,
    repeat_skill_view as repeat_skill_view,
    context_preload_records as context_preload_records,
    opening_context_records as opening_context_records,
    without_context_preload as without_context_preload,
    guest_segment_record as guest_segment_record,
    MODEL_POLICY_CONTEXT_FIELDS as MODEL_POLICY_CONTEXT_FIELDS,
    bounded_model_json,
    _TASK_URL as _TASK_URL,
    _tool_family as _tool_family,
    _task_families as _task_families,
    _ONES as _ONES,
    _TENS as _TENS,
    ROUND_WORDS as ROUND_WORDS,
    FRUITLESS_ROUND_LIMIT as FRUITLESS_ROUND_LIMIT,
    _NETWORK_FAILURE as _NETWORK_FAILURE,
    _TOOL_FAILURE as _TOOL_FAILURE,
    READ_SEARCH_TOOLS as READ_SEARCH_TOOLS,
    SHELL_NOOP_FINAL_ROUNDS as SHELL_NOOP_FINAL_ROUNDS,
    SHELL_NOOP_FINAL_NOTICE as SHELL_NOOP_FINAL_NOTICE,
    tool_result_failure as tool_result_failure,
    fruitless_rounds as fruitless_rounds,
    failed_step as failed_step,
    empty_read_rounds as empty_read_rounds,
    repeated_call_rounds as repeated_call_rounds,
    shell_noop_rounds as shell_noop_rounds,
    repeatable_tool as repeatable_tool,
    repeated_work_rounds as repeated_work_rounds,
    same_tool_rounds as same_tool_rounds,
    _connector_read_names as _connector_read_names,
    single_read_rounds as single_read_rounds,
    round_cache as round_cache,
    closed_usage as closed_usage,
    agent_record_digest as agent_record_digest,
    guest_call as guest_call,
    canonical_observed_calls as canonical_observed_calls,
    transcript_span as transcript_span,
    content_receipts as content_receipts,
    observation_receipt_digests as observation_receipt_digests,
    room_profile_tools as room_profile_tools,
    read_only_tools as read_only_tools,
    PROVIDER_RETRY_DELAYS,
    MAX_RETRY_AFTER_SECONDS as MAX_RETRY_AFTER_SECONDS,
    provider_retry_delay as provider_retry_delay,
    rate_limit_refusal as rate_limit_refusal,
    retryable_provider_refusal as retryable_provider_refusal,
    server_refusal as server_refusal,
    ModelNotAttempted as ModelNotAttempted,
    AssistantStopped as AssistantStopped,
    FruitlessRounds as FruitlessRounds,
    ROUND_TIMING_KEYS,
    ROUND_STAGES as ROUND_STAGES,
    ROUND_STAGE_KEYS,
    ROUND_STAGE_BY_MARK,
    LEGACY_STAGE_KEYS as LEGACY_STAGE_KEYS,
    ROUND_WAIT_KEYS as ROUND_WAIT_KEYS,
    MAX_ROUND_TIMING_SECONDS as MAX_ROUND_TIMING_SECONDS,
    round_timing_checked,
    RESULT_FILE_DIRECTORY as RESULT_FILE_DIRECTORY,
    RESULT_FILE_ROOT as RESULT_FILE_ROOT,
    result_file_content as result_file_content,
    oversized_result_file as oversized_result_file,
    _TIME_SAMPLE_UNSET,
    _encode_time_sample as _encode_time_sample,
    _decode_time_sample as _decode_time_sample,
    ModelTurnAuthorityDenied as ModelTurnAuthorityDenied,
    ModelLedger as ModelLedger,
    HostTodo as HostTodo,
    _REBUILD as _REBUILD,
    COMPACT_COMMAND as COMPACT_COMMAND,
    AFTER_ANSWER_PERCENT as AFTER_ANSWER_PERCENT,
    _CallLedger as _CallLedger,
)
from .kept_plan import plan_note as plan_note  # dezk-ai/dezk#363
from .model_broker_parts.assistant_and_preload import AssistantAndPreloadMixin as _AssistantAndPreloadMixin
from .model_broker_parts.policy_and_observations import PolicyAndObservationsMixin as _PolicyAndObservationsMixin
from .model_broker_parts.tool_execution import ToolExecutionMixin as _ToolExecutionMixin
from .model_broker_parts.tools_and_guidance import ToolsAndGuidanceMixin as _ToolsAndGuidanceMixin
from .model_broker_parts.turns_and_compaction import TurnsAndCompactionMixin as _TurnsAndCompactionMixin
from .model_broker_round import _RespondV2Round as _RespondV2Round

PARENT_LANE = _PARENT_LANE
CLARIFY_RESEND = _CLARIFY_RESEND


def _compact_declaration(declaration, *, limit=160):
    """Return a copy of declaration with a compact first-sentence description (<= limit chars)
    so verbose connector/MCP schemas fit inside MAX_TOOL_BYTES before deferring to tool_search."""
    fn = (declaration or {}).get('function')
    desc = fn.get('description') if isinstance(fn, dict) else None
    if not isinstance(desc, str) or len(desc) <= limit:
        return declaration
    first = desc.strip().split('\n', 1)[0].strip()
    period = first.find('. ')
    if 0 < period + 1 <= limit:
        short = first[:period + 1]
    elif len(first) <= limit:
        short = first
    else:
        short = first[:limit - 3].rstrip() + '...'
    compact = deepcopy(declaration)
    compact['function']['description'] = short
    return compact


_NO_EFFECT_REFUSAL_PREFIXES = (
    'The final model round is reserved for the answer.',
    'This tool call was cut off at the model output limit of ',
    'This tool call was over the ',
    'This tool call ran nothing because ',
    'This agent does not have that tool, so the call ran nothing.',
    'Tool routing error: ',
    'Public skill hub search and install are off for this company. Nothing ran.',
    'This clarify call could not be shown.',
)


def _turn_trajectory_facts(records):
    """Closed numeric trajectory counts for one turn's tool calls and results (no model text or values)."""
    results = {
        item['record'].get('tool_call_id'): item['record'].get('content')
        for item in records
        if item['record'].get('type') == 'tool_result' or item['record'].get('role') == 'tool'
    }
    seen_calls = set()
    unrecovered = set()
    tool_calls = 0
    tool_errors = 0
    repeated_tool_calls = 0
    for item in records:
        record = item['record']
        if record.get('type') != 'tool_call' or not record.get('name'):
            continue
        tool_calls += 1
        name = record['name']
        try:
            arg_sig = json.dumps(record.get('arguments') or {}, sort_keys=True, separators=(',', ':'))
        except (TypeError, ValueError):
            arg_sig = ''
        key = (name, arg_sig)
        if key in seen_calls:
            repeated_tool_calls += 1
        seen_calls.add(key)
        result_content = results.get(record.get('id'))
        if isinstance(result_content, str) and result_content.startswith(_NO_EFFECT_REFUSAL_PREFIXES):
            outcome = 'no result'
        else:
            outcome = _ending_check_outcome(result_content)
        if outcome == 'failed':
            tool_errors += 1
            unrecovered.add(key)
        elif outcome in ('ok', 'empty'):
            unrecovered.discard(key)
    return {
        'tool_calls': tool_calls,
        'tool_errors': tool_errors,
        'tool_errors_unrecovered': len(unrecovered),
        'repeated_tool_calls': repeated_tool_calls,
    }


def _round_tool_bytes():
    """The byte bound of the tools offered to the provider. It leaves room for the host's reserved tool,
    which the round's event table adds; a table filled to MAX_TOOL_BYTES failed every round (dev, 2026-11-07)."""
    return MAX_TOOL_BYTES - len(bounded_model_json([UNAVAILABLE_DECLARATION], MAX_TOOL_BYTES))


class ModelBroker(
    _ToolsAndGuidanceMixin,
    _PolicyAndObservationsMixin,
    _AssistantAndPreloadMixin,
    _ToolExecutionMixin,
    _TurnsAndCompactionMixin,
):
    # ADR 0209 phase 2: an assistant bot turn's host table and state, set by the
    # worker assembly from the turn's trusted configuration; None for every other bot:
    # {'kind', 'summary', 'executor'}. Every assistant bot turn is interactive (ADR 0209 section 7).
    assistant = None
    # ADR 0230 slice 5b: the turn's proxy MCP servers and their tool table; none by default.
    native_mcp_labels = ()
    # ADR 0243: the booted computer has the tool runner.
    host_loop_image = False
    turn_name = False  # ADR 0300: the guest takes the turn's name for the route proxy.
    # ADR 0243: the booted runner passes a host call to the host, so a copy tool can stream a file.
    runner_host_calls = False
    # ADR 0243: this turn runs on the host loop. No guest asks for its rounds, so a round
    # without a guest report is not silence; the runner reports at the start and the end.
    host_driven = False
    host_web_tools_factory = None  # ADR 0259: the host's web tools of this run, set by the worker.
    _host_web_tools = None
    host_delegation = False
    # ADR 0316 section 3: the worker session's content effect for background jobs, set only where the host
    # runs them; ``background_jobs`` is whether this turn may start one.
    job_content = None
    background_jobs = False
    background_default = False  # whether a delegate_task call that does not say starts one
    _note_tool = None
    _room_notes = None
    _host_todo = None
    _kept_plan = None  # dezk-ai/dezk#363
    _plan_revision = 0
    # ADR 0243 section 5: this turn's notes are on the host.
    host_notes = False
    note_session = None
    runner_notes = False
    native_mcp_tools = MappingProxyType({})
    host_mcp_call = None
    # No member's own message started this turn: a routine, a background job, a goal or a report of jobs.
    _unattended_turn = False
    host_mcp_labels = frozenset()
    # ADR 0230 slice 6: the company's search provider and Hermes's web tools for it; none by default.
    native_web_tools = MappingProxyType({})
    proxy_connector_sources = None
    # ``connected(grant)``, the owner's provider connection state; None when a launch has none.
    provider_connection = None
    _provider_connected = None
    _assistant_state = None
    # ADR 0230: whether the turn runs Hermes's delegate_task, set by the worker
    # assembly for an image that has it; a child broker's lane and transcript, None for a turn.
    delegation = False
    delegated_child = None
    # ADR 0230: whether the booted image gives a delegated child host tools.
    guest_absent = False  # ADR 0243: this turn has no computer yet.
    ensure_guest = None  # ADR 0243: the awaitable that starts it, set by the turn's channel.
    # docs/editions.md: the terms of each round's reservation that an extension gives for the turn (the
    # ``round_limits`` of ``workspaces.worker_assembly.round_settings``), or None. The terms add their fields to the
    # reservation and read a refused reservation; the open edition has none.
    round_limits = None
    # The further provider headers of the turn (``workspaces.provider_headers``); the open edition has none.
    request_headers = {}
    # docs/editions.md decision 2g: the open edition's per-turn usage record, which takes each model call's tokens
    # (``ModelSession.record_turn_usage``), and the company's own rates by model. Both are None in a worker that
    # does not set them (``workspaces.worker_assembly.set_turn_usage``).
    turn_usage = None
    turn_rates = None
    # ADR 0316: the spend limit of a background job's turn (``workspaces.job_spend.JobSpend``), or None. A child or a
    # host-only call of the job has the same object as ``side_spend`` and adds its model calls to it.
    job_spend = None
    side_spend = None

    def model_rates(self):
        """The rates that this turn's model runs at now, as its reservation and its usage record read them, or None."""
        from .model_prices import default_rates
        model = self.profile.model
        rates = ((self.turn_rates or {}).get(model) if self.round_limits is None else self.round_limits.rates(model))
        return rates or default_rates(model, self.wall())

    def _store_answer(self, grant, round_number, sequence, answer_sequence, text):
        """One visible text piece: its transcript record and answer chunk.

        A production session stores both in one effect. A fixture session
        without `agent_answer` stores them one after the other.
        """
        if self.agent_answer is not None:
            return self.agent_answer(grant, round_number, sequence, answer_sequence, text)
        receipt = self.agent_append(grant, round_number, sequence, 'host-observed',
                                    {'type': 'message', 'role': 'assistant', 'content': text})
        self.append(grant, answer_sequence, text)
        return receipt

    def __init__(self, *, authorize, context, credential, append, finish_content, audit,
                 ledger, profile, transport, wall=time.time, agent_context=None, agent_round=None,
                 agent_append=None, agent_answer=None, agent_review=None, action_reviewer=None,
                 policy_store=None, policy_adapter=None, record_alignment=None, observations=None,
                 host_tools=None, timing=None, agent_plugin=None,
                 record_plugins=None, record_plugin_loads=None, review_modes=None, advisory_reviewer=None,
                 monotonic=time.monotonic, correction_limit=None, context_preload=False,
                 attachment_images=None, close_steering=None):
        self._init_limits(profile, ledger, correction_limit, context_preload, attachment_images)
        self.authorize, self.context, self.credential = authorize, context, credential
        self.append, self.finish_content, self.audit = append, finish_content, audit
        self.ledger, self.profile, self.transport, self.wall = ledger, profile, transport, wall
        # A ledger may have been allocated under the old default. Check the full
        # limit once the turn's grant can identify an existing row.
        self._check_round_capacity(DEFAULT_ROUNDS if self._uses_default_round_limit else self.round_limit)
        self.agent_context = agent_context
        # ADR 0024 amendment of 2026-11-13: the narrow context of a round after a turn's first,
        # and what the turn's first context gave from the earlier turns.
        self.agent_round = agent_round
        if close_steering is not None and not callable(close_steering):
            raise ProviderDenied('Invalid steering closure callback.')
        self.close_steering = close_steering
        self._turn_base = None
        self._turn_records = None
        self.agent_append = agent_append
        self.agent_answer = agent_answer
        # Closed reasons _resolve_tool_search_call recorded this turn.
        self.tool_routing_reasons = []
        self.argument_refusals = []
        # Each follow-through correction, kept for the run report (first 8; count and kinds cover all).
        self.follow_through_corrections = []
        # The ending checks of the turn for the run report, and the open step each one named.
        self.ending_checks, self._ending_open, self.call_refusal = [], {}, None
        self.trajectory_facts = {}
        self._direct_declarations = {}
        self.follow_through_count = 0
        self.follow_through_kinds = set()
        self.correction_limit_reached = None
        self.correction_limit_final_round = None
        # Per round, the tool results that clearing hid and the messages the window dropped.
        self.hidden_context = {}
        # Per-turn tool call IDs whose results were cleared/condensed (bounded LRU on long-lived brokers).
        self._cleared_tool_call_ids = {}
        self.repeat_stop = None
        self.provider_retries = []
        # ADR 0316 amendment of 2026-12-28: set when the turn waits for its model provider, with the provider's own
        # reset time as ``until``, or None.
        self.provider_wait = None
        self.answer_restart = None
        self.provider_retry_delays = PROVIDER_RETRY_DELAYS
        self.retry_random = random.random
        self._init_review_and_policy(
            agent_review, action_reviewer, review_modes, advisory_reviewer,
            policy_store, policy_adapter, record_alignment, observations)
        self.host_tools = self._host_tools_checked(host_tools)
        # ADR 0230: the whole table; a turn may hide the provider host tools.
        self._host_tools_all, self._proxy_families, self._proxy_view = self.host_tools, (), None
        self._init_diagnostics_and_plugins(
            timing, monotonic, agent_plugin, record_plugins, record_plugin_loads)

    def _track_cleared(self, grant, messages):
        from .conversation_compaction import is_cleared_placeholder
        key = self._turn_key(grant)
        cleared = self._cleared_tool_call_ids.pop(key, None) or set()
        self._cleared_tool_call_ids[key] = cleared
        while len(self._cleared_tool_call_ids) > 32:
            self._cleared_tool_call_ids.pop(next(iter(self._cleared_tool_call_ids)))
        cleared.update(
            m['tool_call_id'] for m in messages
            if m.get('role') == 'tool' and isinstance(m.get('tool_call_id'), str)
            and is_cleared_placeholder(m.get('content')))

    def _cleared_ids_for(self, grant):
        return self._cleared_tool_call_ids.get(self._turn_key(grant), frozenset())

    def _init_limits(self, profile, ledger, correction_limit, context_preload, attachment_images):
        if ledger.units != profile.units:
            raise ProviderDenied("Model ledger units mismatch.")
        # ADR 0024 amendment 2026-09-26: the family's round limit within the
        # platform maximum; a profile without a family presentation keeps the default.
        presentation = getattr(profile, 'presentation', None)
        self._uses_default_round_limit = not isinstance(presentation, Presentation) or presentation.max_rounds is None
        self.round_limit = round_limit_checked(
            presentation.round_limit if isinstance(presentation, Presentation) else DEFAULT_TURN_ROUNDS)
        # ADR 0250 "Corrections" states where a turn's correction limit comes from.
        if correction_limit is None:
            # Owner, 2026-11-17: no fixed cap by default. Each correction after the first still needs a tool
            # round since the previous one, and the round limit and the fruitless-rounds stop bound the turn.
            correction_limit = MAX_ROUNDS
            # Owner, 2026-11-19: the administrator's Maximum corrections per turn for this model.
            model_limit = (getattr(profile, 'endpoint', None) or {}).get('correction_limit')
            if type(model_limit) is int and MODEL_CORRECTION_LIMIT[0] <= model_limit <= MODEL_CORRECTION_LIMIT[1]:
                correction_limit = model_limit
                self.model_correction_limit = model_limit
        if correction_limit not in CORRECTION_LIMITS:
            raise ProviderDenied('Invalid model turn correction limit.')
        self.correction_limit = correction_limit
        # ADR 0024 amendment 2026-10-07: a new conversation's first round is the
        # host reading the workspace context. Only real Hermes guests turn it
        # on; scripted profiles keep their own first rounds.
        if type(context_preload) is not bool:
            raise ProviderDenied('Invalid context preload setting.')
        self.context_preload = context_preload
        if attachment_images is not None and not callable(attachment_images):
            raise ProviderDenied('Invalid attachment image reader.')
        self.attachment_images, self._turn_images = attachment_images, None

    def _init_review_and_policy(self, agent_review, action_reviewer, review_modes, advisory_reviewer,
                                policy_store, policy_adapter, record_alignment, observations):
        self.agent_review = agent_review
        if action_reviewer is not None and not isinstance(action_reviewer, ActionReviewer):
            raise ProviderDenied('Invalid guest tool action reviewer.')
        self.action_reviewer = action_reviewer
        # ADR 0083: the subject's resolved review mode per class, fixed for the run.
        self.review_modes = None if review_modes is None else review_modes_checked(review_modes)
        if advisory_reviewer is not None and (not isinstance(advisory_reviewer, ActionReviewer)
                                              or advisory_reviewer.mode != 'advisory'):
            raise ProviderDenied('Invalid advisory action reviewer.')
        self.advisory_reviewer = advisory_reviewer
        if policy_store is not None and not isinstance(policy_store, PolicyDecisionStore):
            raise ProviderDenied('Invalid model policy decision store.')
        if policy_adapter is not None and not callable(policy_adapter):
            raise ProviderDenied('Invalid model policy adapter.')
        self.policy_store = policy_store
        self.policy_adapter = policy_adapter
        if record_alignment is not None and not callable(record_alignment):
            raise ProviderDenied('Invalid company alignment recorder.')
        self.record_alignment = record_alignment
        # ADR 0036: the ledger that records collection gaps and withholds the
        # operation classes whose review depends on knowing what ran.
        observation_methods = ('admit', 'record', 'round_complete', 'require', 'stop')
        if observations is not None and not all(
                hasattr(observations, name) for name in observation_methods):
            raise ProviderDenied('Invalid observation ledger.')
        self.observations = observations

    def _init_diagnostics_and_plugins(self, timing, monotonic, agent_plugin, record_plugins, record_plugin_loads):
        if timing is not None and not callable(timing):
            raise ProviderDenied('Invalid model timing recorder.')
        self.timing = timing
        # Diagnostics only: the per-round wall-time split, never an input.
        self.monotonic = monotonic
        self.round_timings = []
        self._round_marks = []
        self.reply_observations = []
        # ADR 0290: the turn's compacted prefix, kept for its later rounds; a delegated child sets compaction off.
        self.compaction, self._compacted, self.compaction_outcome = True, None, None
        self.turn_route = None
        self._host_web_tools_lock = threading.Lock()
        self._turn_route_state = 'unknown'
        self._initial_grant = None
        self._initial_context = None
        if agent_plugin is not None and not callable(agent_plugin):
            raise ProviderDenied('Invalid company plugin reader.')
        self.agent_plugin = agent_plugin
        if record_plugins is not None and not callable(record_plugins):
            raise ProviderDenied('Invalid company plugin recorder.')
        self.record_plugins = record_plugins
        if record_plugin_loads is not None and not callable(record_plugin_loads):
            raise ProviderDenied('Invalid company plugin load recorder.')
        self.record_plugin_loads = record_plugin_loads
        self._offered_plugins = {}  # name -> revision, the turn's frozen set
        # ADR 0096: the turn's frozen plugin set, fixed when the turn starts.
        self._turn_plugin_tools = {}   # tool name -> (declaration, action class)
        self._plugin_frames = []
        self.native_mcp_labels = ()
        self.native_mcp_tools = {}
        self._context_texts = {}  # ADR 0243 section 6: this turn's reads of the host's copies.
        self.native_web_tools = {}
        # ADR 0230: the owner of each round number of the turn, and its children.
        self._round_sequence = {}
        self._delegations = {}
        # ADR 0316: a later attempt's plan, and the (round, call) pairs whose closed note the host may send.
        self.resume_plan, self._resume_notes = None, frozenset()

    def _check_round_capacity(self, limit):
        # Each model round uses an attempt, and the turn can add a summary call.
        attempts = getattr(self.ledger, 'attempt_limit', None)
        if type(attempts) is int and attempts < limit + 1:
            raise ProviderDenied('Model ledger attempts cannot serve the turn round limit.')

    def turn_round_limit(self, grant):
        """The round limit of this admitted turn: the one its ledger row bound, else this profile's.

        The first reserved round binds the limit durably. The old eight-round
        default also remains valid for an existing turn with the same profile.
        """
        bound = self.ledger.turn_round_limit(grant, profile=self.profile.version)
        configured = DEFAULT_TURN_ROUNDS if self._uses_default_round_limit else self.round_limit
        if bound is None:
            bound = configured
        if bound != configured and not (self._uses_default_round_limit and bound == DEFAULT_ROUNDS):
            raise ProviderDenied('Conflicting model turn round limit.')
        self._check_round_capacity(bound)
        return bound

    def _pace_turn(self, grant, round_number, round_limit):
        """ADR 0131: (wrap-up notice text or '', whether time chose this round as final).

        The round trigger is fixed by the round number and limit. A time
        trigger is decided once, before its round is reserved, from the
        longest recorded round so far, and bound in the ledger; a replay reads
        the bound values and never the clock.
        """
        pacing = getattr(self.ledger, 'turn_pacing', None)
        if pacing is None or type(round_number) is not int or round_number >= round_limit:
            return '', False
        try:
            return self._paced(grant, round_number, round_limit, pacing)
        except ProviderDenied:
            # Guidance only: the round's reservation still checks the turn's
            # authority and fails closed on its own path.
            return '', False

    def _pacing_noticed(self, grant, round_number, round_limit, wrapup_notice, time_final):
        """Whether this turn's model was told of its round or time limit by this round."""
        if wrapup_notice or time_final or round_number >= math.ceil(.75 * round_limit):
            return True
        pacing = getattr(self.ledger, 'turn_pacing', None)
        if pacing is None:
            return False
        try:
            wrapup, final = pacing(grant)
        except ProviderDenied:
            return True
        return any(type(bound) is int and bound <= round_number for bound in (wrapup, final))

    def pacing_timings(self, grant):
        """ADR 0131: the recorded round timings that project this turn's next round."""
        return self.ledger.round_timings(grant)

    def _paced(self, grant, round_number, round_limit, pacing):
        wrapup, final = pacing(grant)
        round_trigger = math.ceil(.75 * round_limit)
        deadline = grant.get('run_deadline') if isinstance(grant, dict) else None
        # A family whose final round declares no tools can write a tool call as text there; its final
        # round starts with room for the one retry of that round (Qwen 3.8, dev run 4d4f8ea4).
        rounds = 2 if getattr(getattr(self.profile, 'presentation', None), 'final_tools', None) is False else 1
        # A delegated child keeps one more round for its parent's answer.
        rounds += getattr(self, 'pacing_reserve_rounds', 0)
        spend = getattr(self, 'job_spend', None)
        if round_number >= 2 and final is None and spend is not None and spend.near(rounds):
            wrapup, final = self.ledger.bind_pacing(grant, round_number, final=True, limit=2)
        if round_number >= 2 and final is None and type(deadline) in (int, float):
            durations = [sum(timing[key] for key in ROUND_TIMING_KEYS)
                         for _, timing in sorted(self.pacing_timings(grant).items(), key=lambda kv: int(kv[0]))]
            if durations:
                # Ignore isolated earlier spikes once 3+ rounds exist while respecting the latest round's slowdown.
                typical = max(statistics.median(durations), durations[-1]) if len(durations) >= 3 else max(durations)
                projected = 1.5 * typical + 10
                remaining = deadline - self.wall()
                if self.attempt_continues():
                    # ADR 0316 amendment of 2026-12-20: a job attempt that a later attempt continues binds no time
                    # pacing. It pauses where the turn would get its wrap-up notice. The timings are those of this
                    # attempt's grant, so an attempt never pauses before a round of its own.
                    if remaining < (rounds + 1) * projected:
                        self._attempt_pause = True
                elif remaining < rounds * projected:
                    wrapup, final = self.ledger.bind_pacing(
                        grant, round_number, final=True, limit=1 if getattr(self, '_job_turn', False) else None)
                elif (wrapup is None and remaining < (rounds + 1) * projected
                      and round_number < round_trigger):
                    wrapup, final = self.ledger.bind_pacing(grant, round_number, wrapup=True)
        if final is not None and final <= round_number:
            # Time and a job's spend only run down: every round from the chosen one is final.
            return '', True
        if wrapup == round_number:
            return WRAPUP_NOTICE.format(limit='time limit'), False
        if round_number == round_trigger and (wrapup is None or wrapup > round_number):
            return WRAPUP_NOTICE.format(limit='round limit'), False
        return '', False

    def _turn_time_line(self, grant, round_number, request_id):
        """Sample remaining turn time from the actual grant deadline and bind it for replay.

        Model guidance only: reflects the real grant cap and any tool wait before this round,
        and retains the sampled tuple (or its absence) durably on the round row so replay
        after reopening the ledger preserves payload_digest. Returns (line, sample, legacy_round)
        where legacy_round is True only when replaying a pre-migration row whose time_sample is NULL."""
        deadline = grant.get('run_deadline') if isinstance(grant, dict) else None
        if self.attempt_continues():
            # ADR 0316 amendment of 2026-12-20: a job's model sees the time left of the job, not of this attempt.
            deadline = self._job_deadline
        if type(deadline) not in (int, float) or not math.isfinite(deadline) or type(round_number) is not int or round_number < 1:
            return '', _TIME_SAMPLE_UNSET, False

        def sample():
            try:
                now = self.wall()
            except Exception:
                return None
            if type(now) not in (int, float) or not math.isfinite(now):
                return None
            return max(0, int(deadline - now))

        parent_message = (self.delegated_child['parent_message']
                          if getattr(self, 'delegated_child', None) is not None else grant.get('message'))
        bind = getattr(self.ledger, 'bind_round_time_sample', None)
        if callable(bind):
            bound = bind(grant, round_number, request_id, parent_message=parent_message, sample=sample)
        else:
            local = self.__dict__.setdefault('_round_time_samples', {})
            budgets = self.__dict__.setdefault('_turn_time_budgets', {})
            round_key = (grant.get('run'), grant.get('message'), round_number, request_id)
            if round_key in local:
                bound = local[round_key]
            else:
                remaining_s = sample()
                if remaining_s is None:
                    bound = None
                else:
                    turn_key = (grant.get('run'), parent_message, deadline)
                    total_s = budgets.setdefault(turn_key, remaining_s)
                    if remaining_s > total_s:
                        total_s = budgets[turn_key] = remaining_s
                    bound = (max(0, total_s - remaining_s), total_s, remaining_s)
                local[round_key] = bound
        if bound is _TIME_SAMPLE_UNSET:
            return '', _TIME_SAMPLE_UNSET, True
        if bound is None:
            return '', None, False
        elapsed_s, total_s, remaining_s = bound
        if total_s <= 0:
            return '', bound, False
        return f' Turn time: {elapsed_s}s elapsed of {total_s}s ({remaining_s}s remaining).', bound, False

    def _record_reply_observation(self, round_number, decoded_bytes, text):
        try:
            from .model_reply_observation import reply_observation
            row = reply_observation(round_number, self.transport, decoded_bytes,
                                    sum(len(part.encode('utf-8')) for part in text))
            self.reply_observations.append(row)
            del self.reply_observations[:-MAX_ROUNDS]
        except Exception as exc:
            logging.getLogger(__name__).warning(
                'Reply observation not recorded: %s', type(exc).__name__)

    def _record_round_timing(self, grant, request, started, spent, usage=None, cache=None):
        """Record one accepted round's wall-time split; diagnostics only.

        Provider, review and alignment are the measured spans; host is the
        rest of the round. A failure to record it never fails the round.
        A job's round also records its cost (ADR 0316).
        """
        try:
            ended = self.monotonic()
            total = ended - started
            values = {key: max(0.0, value) for key, value in spent.items()}
            values['host_seconds'] = max(0.0, total - sum(values.values()))
            stages, previous = dict.fromkeys(ROUND_STAGE_KEYS, 0.0), started
            for key, at in self._round_marks:
                stages[key] += max(0.0, at - previous)
                previous = at
            stages['stage_finish'] = max(0.0, ended - previous)
            # The wait since this turn's previous round ended, when its tool calls ran on the computer.
            last = getattr(self, '_last_round_end', None)
            waited = (started - last[1] if last is not None and last[0] == self._turn_key(grant) and started >= last[1]
                      else 0.0)
            self._last_round_end = (self._turn_key(grant), ended)
            values = round_timing_checked({**values, **stages, 'tools_before_seconds': waited})
            self.round_timings.append({'round': request['round'], **values})
            del self.round_timings[:-MAX_ROUNDS]
            record = getattr(self.ledger, 'record_round_timing', None)
            if record is not None:
                spend = getattr(self, 'job_spend', None) if getattr(self, 'side_spend', None) is None else None
                costs = {}
                if spend is not None:
                    cost = None if usage is None else spend.cost(usage, cache)
                    costs = {**({} if cost is None else {'cost_micros': cost}),
                             **({'side_cost_micros': spend.pending} if spend.pending else {})}
                if record(grant, request, {**values, **costs}) and costs:
                    spend.pending = 0
        except Exception as exc:
            logging.getLogger(__name__).warning(
                'Model round timing not recorded: %s', type(exc).__name__)

    def _mark(self, stage):
        if stage == 'round_received':
            self._round_marks = []
        elif stage in ROUND_STAGE_BY_MARK:
            self._round_marks.append((ROUND_STAGE_BY_MARK[stage], self.monotonic()))
        if self.timing is not None:
            self.timing(stage)
