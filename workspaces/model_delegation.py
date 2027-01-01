"""ADR 0230: the host side of Hermes's delegate_task inside one turn.

A delegated child's round arrives as a ``model.delegate`` frame between rounds of its
parent turn. The broker admits it only for an outstanding ``delegate_task`` call that it
observed, and serves it with a child broker over the turn's own authority, profile, key,
ledger and audit. The child's transcript stays in this process, under a child message
derived from the turn's message; it never enters the conversation transcript, the
parent's provider input or the member's answer.

Slice 9b: on an image with ``hermes-delegation-host-tools-v1`` a child also gets the turn's
host tools except ``CHILD_BLOCKED_HOST_TOOLS`` and any ``child_blocked`` tools declared by registered tool kinds.
The child's own broker reviews, records and answers each call in the child's transcript; the
executors run under the turn's grant.

The admission checks here are application guards in the trusted model broker. Each
child model call stays inside the model broker boundary of a parent round.
"""

from copy import deepcopy
import asyncio
import hashlib
import json
import sys
from uuid import UUID, uuid5

from guest.hermes.protocol import (DELEGATE_BLOCKED_TOOLS, DELEGATE_TASK, MAX_DELEGATED_TASKS, child_host_tool,
                                   delegated_tasks, delegation_control, delegation_request)

from .conversations import ConversationStore
from .errors import ProviderDenied
from .model_protocol import (MIN_ROUND_LIMIT, build_terminal_event, validate_delegate_request,
                             validate_delegate_tool_request)
from .subagent_context import intersect_tool_capabilities, normalize_forked_context

PARENT = 'parent'
CHILD_REFUSED_TOOLS = DELEGATE_BLOCKED_TOOLS
DELEGATED_TASK_GUIDANCE = (
    '\n\nDelegated task: you are a subagent of the main agent of this turn. The user message is '
    'the one task the main agent gave you. You see no conversation history, and you cannot ask '
    'the user a question. Work only on this task, with the tools you have. When you finish, answer '
    'with a short summary of what you did and found, with the exact paths, identifiers and results '
    'the main agent needs. Your answer goes to the main agent, not to the user.')
# ADR 0316 section 3: a background job's own turn. Its answer is the summary that the agent reads later.
BACKGROUND_TASK_GUIDANCE = (
    '\n\nBackground job: the main agent gave you the user message as one task to do in the background. You see no '
    'conversation history, and the user is not here. Work only on this task, with the tools you have. '
    'When you finish, answer with a short summary of what you did and found, with the exact paths, identifiers and '
    'results that the main agent needs. Your answer goes to the main agent later, not to the user.')
# ADR 0316 amendment of 2026-12-22: a member's own turn that can start a background job decides this first. The
# text of the tool alone did not move a model that had already begun the work. The line between the two is three
# minutes (product owner, 2027-01-01). A model takes its own work for much longer than it is, so the text says how fast
# it works. In measured jobs a step took about 9 seconds, and most jobs ended within three minutes.
LONG_WORK_GUIDANCE = (
    '\n\n# Long work\nDecide this first, before any other tool call. Your first call is delegate_task, which runs the '
    'work as a background job, in two cases:\n'
    '- The user does not want to wait, is leaving, or asks for the work in the background. Do this also when the work is '
    'short.\n'
    '- The work clearly takes you more than three minutes, which is about 20 steps: dozens of files to read one by one, '
    'research on many subjects, a report of many pages, or a whole program to build and test.\n'
    'Then say in one line what runs and end the turn. Do all other work yourself in this turn. You work much faster than '
    'a person: in three minutes you can read ten files, write and run a script, and make and check a document. A request '
    'is not long because it is difficult, has many instructions or gives you much time.')
# Per-broker lists of run-report details; a child starts its own.
_REPORT_LISTS = ('tool_routing_reasons', 'argument_refusals', 'follow_through_corrections', 'ending_checks',
                 'provider_retries', 'round_timings', 'reply_observations')
# Closed reasons recorded when a delegated round is refused; never task or provider text.
DELEGATION_REFUSAL_REASONS = frozenset({
    'no-outstanding-call', 'not-delegate-task', 'task-out-of-range',
    'round-limit', 'blocked-tool', 'child-round',
})


def child_message(message, call_id, task):
    """The ledger key of one child: derived from the turn's message, the call and the task."""
    return str(uuid5(UUID(message), f'delegate\0{call_id}\0{task}'))


def task_text(task, *, parent_messages=None):
    """The child's only user message: the goal, the context the parent's call gave, and optional normalized history."""
    text = f"{task['goal']}\n\nContext from the main agent:\n{task['context']}" if task.get('context') else task['goal']
    if parent_messages:
        background = normalize_forked_context(parent_messages)
        if background:
            text = f'{text}\n\n{background}'
    return text


def turn_other_messages(broker, grant):
    """ADR 0230: the ledger keys of the turn's other sequences: its parent's
    message and each admitted child's key, without this broker's own. A per-turn bound that
    the ledger keeps per sequence, the browser call limit, counts all of them."""
    child = broker.delegated_child
    parent = grant['message'] if child is None else child['parent_message']
    keys = [parent] + [child_message(parent, *key) for key, state in sorted(broker._delegations.items())
                       if state.get('broker') is not None]
    return tuple(key for key in keys if key != grant['message'])


def extension_blocked_tools():
    """Return host tool names that registered tool kinds exclude from delegated children (``child_blocked``).

    Raises ``EditionRefused`` if a registered ``child_blocked`` value is not a tuple or frozenset of non-empty
    strings."""
    from .edition import EditionRefused
    from .extensions import registry
    blocked = set()
    for kind in registry('tools').entries():
        value = kind.get('child_blocked', ())
        if type(value) not in (tuple, frozenset) or any(type(name) is not str or not name for name in value):
            raise EditionRefused('A tool kind gives an invalid child_blocked value.')
        blocked.update(value)
    return frozenset(blocked)


def child_host_tools(parent):
    """The host tools a child gets: the parent's current table without the blocked tools
    and the assistant's answered tools, or None. A child neither proposes a goal nor reports for its run."""
    from .model_broker import ANSWERED
    from .goal_tools import TOOL_NAME as GOAL_TOOL
    blocked = extension_blocked_tools() | {GOAL_TOOL}
    parent_table = parent.host_tools or {}
    allowed = intersect_tool_capabilities(parent_table.keys(), None, blocked_tools=blocked)
    table = {name: entry for name, entry in parent_table.items()
             if name in allowed and child_host_tool(name) and entry['execution'] != ANSWERED}
    return table or None


class _ObservationGate:
    """The parent's observation gap check for a child's host tool; a child round reports no
    observation rounds of its own."""

    def __init__(self, observations):
        self.require = observations.require



def claim_round(sequence, lane, round_number):
    """Claim one round number of the turn for a sequence; a number has one owner."""
    owner = sequence.get(round_number)
    if owner is not None and owner != lane:
        raise ProviderDenied('Model round sequence conflicts.')
    sequence[round_number] = lane


def round_gap(sequence, lane, round_number):
    """``(skipped_rounds, first_round)`` for the ledger: the numbers since this sequence's
    previous round, each of which another sequence of the turn holds."""
    own = [number for number, owner in sequence.items() if owner == lane and number < round_number]
    if not own:
        return 0, (1 if lane == PARENT else round_number)
    gap = range(max(own) + 1, round_number)
    if any(sequence.get(number) in (None, lane) for number in gap):
        raise ProviderDenied('Model round sequence conflicts.')
    first = 1 if lane == PARENT else min(own)
    return len(gap), first


class _ChildTranscript:
    """The host-held transcript of one child, with the content service's receipts."""

    def __init__(self):
        self.records = []

    def append(self, grant, round_number, sequence, origin, record):
        wrapper = ConversationStore.agent_record(round_number, origin, record)
        if sequence != len(self.records):
            raise ProviderDenied('Delegated transcript sequence conflicts.')
        self.records.append(wrapper)
        return {'schema': 1, 'message': grant['message'], 'generation': grant['generation'],
                'round': round_number, 'sequence': sequence, 'transcript_end': sequence + 1,
                'origin': origin, 'record_digest': hashlib.sha256(
                    ConversationStore.agent_record_bytes(wrapper)).hexdigest()}


class _SerializedTransport:
    """Serialize overlapping streams on a single-active-stream transport or shared host gate.

    The lock stays held through stream close, background reader drain/settlement, and gate
    release (including on output validation errors, early consumer close, and cancellation),
    so the next sibling never calls a shared single-operation gate while the previous reader's
    terminal or release operation is still in flight.
    """

    def __init__(self, transport, lock):
        self._transport = transport
        self._lock = lock

    def __getattr__(self, name):
        return getattr(self._transport, name)

    async def events(self, payload, credential):
        async with self._lock:
            stream = self._transport.events(payload, credential)
            try:
                async for event in stream:
                    yield event
            finally:
                try:
                    await stream.aclose()
                finally:
                    settle = getattr(self._transport, 'settle', None)
                    stop = getattr(self._transport, 'stop_readers', None)
                    if callable(settle):
                        try:
                            if not await settle() and callable(stop):
                                await stop()
                        except asyncio.CancelledError:
                            if callable(stop):
                                await stop()
                            raise
                    elif callable(stop):
                        await stop()


def _child_transport(transport):
    """Give a delegated child independent transport state, track it on the parent transport
    for worker settlement/shutdown, and serialize shared single-operation gates or streams."""
    if transport is None:
        return None
    for_child = getattr(transport, 'for_child', None)
    if callable(for_child):
        child = for_child()
        if child is not transport:
            transport.__dict__.setdefault('_child_transports', []).append(child)
        gate = getattr(child, 'gate', None)
        # Loopback Ollama transports share one single-operation host gate (AsyncSelectedHostGate
        # rejects overlapping operations), whereas remote endpoints use NoGate (locked=False).
        if gate is not None and getattr(gate, 'locked', True) is not False:
            lock = transport.__dict__.setdefault('_child_stream_lock', asyncio.Lock())
            return _SerializedTransport(child, lock)
        return child
    if type(getattr(transport, '_active', None)) is bool:
        lock = transport.__dict__.setdefault('_child_stream_lock', asyncio.Lock())
        return _SerializedTransport(transport, lock)
    return transport


def _child_broker(parent, channel, grant, key, task, base):
    """A broker for one child that shares the parent's collaborators and authority."""
    from .model_broker import ModelBroker
    child = ModelBroker.__new__(ModelBroker)
    child.__dict__.update(parent.__dict__)
    child.transport = _child_transport(parent.transport)
    for name in _REPORT_LISTS:
        setattr(child, name, [])
    # A child counts its own corrections and diagnostics without aliasing the parent's.
    child.follow_through_count, child.follow_through_kinds, child.correction_limit_reached = 0, set(), None
    child.correction_limit_final_round = None
    child.hidden_context, child._ending_open, child.trajectory_facts = {}, {}, {}
    child.repeat_stop = child.call_refusal = child.answer_restart = None
    child.last_failure = child.last_review_failure = child.last_diagnostic = None
    child._round_marks, child._last_round_end = [], None
    transcript = _ChildTranscript()
    message = child_message(grant['message'], *key)

    def authorize(_channel):
        return {**parent.check(channel), 'message': message}

    def context(_grant):
        value = {
            'prefix': {'instructions': base['prefix']['instructions'] + DELEGATED_TASK_GUIDANCE,
                       'messages': [{'role': 'user', 'content': task_text(
                           task, parent_messages=base['prefix'].get('messages'))}]},
            'records': deepcopy(transcript.records), 'base_cursor': base['base_cursor'],
        }
        for name in ('host_clock', 'sovereignty', 'bot', 'skill_index'):
            if name in base:
                value[name] = deepcopy(base[name])
        return value

    child.authorize, child.agent_context, child.agent_append = authorize, context, transcript.append
    # The parent's round read reads the parent's turn; a child reads its own host-held transcript
    # at each round, and keeps none of the parent's values for its rounds.
    child.agent_round, child._turn_base, child._turn_records = None, None, None
    child.append = lambda *_args, **_kwargs: None
    # A child's answer stays in its transcript. The parent's one-effect answer write
    # goes to the conversation, and the content service refuses a child's message there.
    child.agent_answer = None
    child.finish_content = lambda *_args, **_kwargs: None
    child.agent_review = lambda _grant, raw: parent.agent_review(parent.check(channel), raw)
    # The node model policy admits the turn's own message (model_node_policy FIELDS); a child
    # round is admitted under that turn, so the parent's adapter sees the parent's grant.
    if callable(parent.policy_adapter):
        child.policy_adapter = lambda _grant, metadata: parent.policy_adapter(parent.check(channel), metadata)
    child.record_alignment = None
    child.timing = child.attachment_images = None
    child.compaction = False  # ADR 0290: a delegated child never compacts.
    child._memory_capture = False
    child.context_preload, child.assistant, child._catalog = False, None, None
    child._initial_grant = child._initial_context = child._compacted = None
    child._turn_images = None
    child._uses_default_round_limit = False
    child.round_limit = parent.round_limit - 1
    # A child records no round timings, so its rounds never took the time pacing, and children that
    # kept calling tools ran the turn out of time before the parent could answer (an install, 2026-11-21).
    # A child round projects from the parent's recorded rounds, and it is final one round earlier than the
    # parent's would be, so the parent keeps a round to answer.
    child.pacing_timings = lambda _grant: parent.ledger.round_timings(parent.check(channel))
    child.pacing_reserve_rounds = 1
    child.side_spend = parent.job_spend
    child.delegated_child = {'lane': key, 'transcript': transcript, 'parent_message': grant['message']}
    # Slice 9b: the host tools of the turn without the blocked ones, on an image that has them,
    # through the child's own catalog; a delegation turn always has the host catalog.
    catalog = getattr(parent, '_catalog', None)
    child.host_tools = child_host_tools(parent) if catalog is not None else None
    # With no host tool a child may use, the catalog still holds the turn's proxy MCP
    # tools, which a large server offers only through tool_search.
    if (child.host_tools is None and catalog is not None
            and getattr(parent, 'native_mcp_tools', None)):
        child.host_tools = {}
    child._host_tools_all = child._proxy_view = None
    child._proxy_families = ()
    child.observations = (None if child.host_tools is None or parent.observations is None
                          else _ObservationGate(parent.observations))
    # The executors and the content service admit the turn's message, as the policy adapter does.
    child._effect_grant = lambda _grant: parent.check(channel)
    if child.host_tools is not None:
        from .model_broker import _bot_tools
        from .tool_catalog import CatalogView
        bot_tools = _bot_tools(child._bot_record(base))
        # ADR 0263: a host-run MCP tool is in both tables. `_proxy_mcp_catalog` adds it once, and the
        # second copy failed the catalog as a duplicate, which ended the turn (live run, 2026-11-06).
        definitions = [item for item in child.guest_called_tools(bot_tools)
                       if item['function']['name'] not in child.native_mcp_tools]
        child._catalog = CatalogView(
            parent._catalog_owner, definitions + child._proxy_mcp_catalog(bot_tools, definitions),
            skill_hints=parent._proxy_skill_hints(base))
        child._catalog_task, child._catalog_hints, child._catalog_hint_issues = task_text(task), [], 0
    return child


def _refused(round_number, reason):
    """One closed operator line for a refused child round; it carries no task or provider text."""
    print(f'delegation-refused: round={round_number} reason={reason}', file=sys.stderr, flush=True)


async def respond_delegated(broker, channel, frame, *, deliver=None):
    """Serve one child round of the turn, or refuse it with a ``denied`` terminal event.

    A refusal ends that child only; Hermes reports it to the parent as the task's error.
    A frame outside the turn's round sequence breaks the protocol and ends the turn.
    """
    validate_delegate_request(frame)
    inner, key = frame['respond'], (frame['call_id'], frame['task'])
    round_number = inner['round']
    if not broker.delegation or broker.delegated_child is not None:
        raise ProviderDenied('Delegation is not available in this turn.')
    sequence = broker._round_sequence
    if round_number != max(sequence, default=0) + 1:
        raise ProviderDenied('Model round sequence conflicts.')
    claim_round(sequence, key, round_number)
    denied = build_terminal_event(inner['request'], round_number, 'denied')
    state = broker._delegations.get(key)
    if state is not None and state.get('refused'):
        _refused(round_number, 'child-refused-before')
        return denied
    grant = broker.check(channel)
    # The parent's turn context, with the round read after the turn's first read.
    base = broker._turn_context(grant)
    call = next((item for item in broker._outstanding(base['records']) if item['id'] == key[0]), None)
    tasks = delegated_tasks(call['arguments']) if call is not None and call['name'] == DELEGATE_TASK else None
    names = {item.get('function', {}).get('name') for item in inner.get('tools', []) if isinstance(item, dict)}
    reason = ('no-outstanding-call' if call is None else 'not-delegate-task' if tasks is None
              else 'task-out-of-range' if key[1] >= len(tasks) or len(tasks) > MAX_DELEGATED_TASKS
              else 'round-limit' if round_number >= broker.round_limit or broker.round_limit - 1 < MIN_ROUND_LIMIT
              else 'blocked-tool' if names & CHILD_REFUSED_TOOLS else None)
    if reason is not None:
        broker._delegations[key] = {**(state or {}), 'refused': True, 'refusal_reason': reason}
        _refused(round_number, reason)
        return denied
    if state is None:
        state = broker._delegations[key] = {
            'broker': _child_broker(broker, channel, grant, key, tasks[key[1]], base), 'refused': False}
    try:
        return await state['broker'].respond_v2(channel, inner, deliver=deliver)
    except ProviderDenied as exc:
        state['refused'] = True
        state['refusal_reason'] = 'child-round'
        # The broker's own refusal messages are fixed platform text, never provider or task text.
        cause = exc.__cause__
        detail = '' if cause is None else f" cause={type(cause).__name__}" + (
            f":{cause.args[0]}" if isinstance(cause, KeyError) and cause.args else '')
        _refused(round_number, 'child-round: ' + str(exc)[:160] + detail
                 + f" diagnostic={getattr(exc, 'diagnostic', None)}")
        return denied


def delegated_tool_broker(broker, channel, frame):
    """ADR 0230: the child broker that serves one ``tool.delegate`` frame.

    The frame must name an admitted child with host tools that the host has not refused, its
    ``delegate_task`` call must still be outstanding in the parent's transcript, and its inner
    ``tool.call`` must name that child's latest round. Any other frame breaks the protocol."""
    validate_delegate_tool_request(frame)
    key, inner = (frame['call_id'], frame['task']), frame['call']
    state = broker._delegations.get(key)
    if (not broker.delegation or broker.delegated_child is not None
            or state is None or state.get('refused') or state.get('broker') is None
            or state['broker'].host_tools is None):
        raise ProviderDenied('Delegated tool call is not available.')
    own = [number for number, owner in broker._round_sequence.items() if owner == key]
    if not own or inner['round'] != max(own):
        raise ProviderDenied('Delegated tool call conflicts with its round.')
    records = broker._turn_context(broker.check(channel))['records']
    if not any(call['id'] == key[0] and call['name'] == DELEGATE_TASK for call in broker._outstanding(records)):
        raise ProviderDenied('Delegated tool call has no outstanding delegate_task call.')
    return state['broker']


# ADR 0316 section 3: the closed result of a background delegate_task call.
JOB_REFUSALS = frozenset({'background-unavailable', 'busy', 'unavailable'})
JOB_QUEUED_NOTE = ('Each task now runs as its own background job. Its result does not come back in this turn, '
                   'so do not wait for it: answer the user now.')


def _job_refused(reason):
    note = {'busy': 'This agent has too many background jobs. Run the task in this turn with background '
                    'false, or try again later.'}.get(reason, 'Run the task in this turn with background false.')
    return json.dumps({'status': 'refused', 'reason': reason, 'note': note}, sort_keys=True)


# The closed refusals of ``list``, ``steer`` and ``stop``, each with the host's note for the model.
JOB_CONTROL_REFUSALS = {
    'background-unavailable': 'This turn cannot control background jobs.',
    'unavailable': 'The job did not get this request. Try again later.',
    'not-found': 'You started no job with this id. Use action list to see your jobs.',
    'not-started': 'The job has not started, so it cannot read a note yet. Try again later, or stop it.',
    'ended': 'The job already ended or is writing its final answer.',
    'note-limit': 'The job already has the most notes that it can take. Stop it and start a new one instead.',
}
JOB_CONTROL_DONE = {
    'steer': ('steered', 'The job reads the note at its next step. It does not answer in this turn.'),
    'stop': ('stopping', 'The job stops soon. Steps that it already took stay.'),
}
JOB_FIELDS = {'job', 'state', 'stopping', 'outcome', 'age_seconds', 'run_seconds', 'task'}


def _job_control(result, action):
    """The model's result of one control call, from the content service's closed answer."""
    if not isinstance(result, dict):
        raise ProviderDenied('Invalid background job result.')
    if result.get('status') == 'refused' and set(result) == {'status', 'reason'} \
            and result['reason'] in JOB_CONTROL_REFUSALS:
        return json.dumps({**result, 'note': JOB_CONTROL_REFUSALS[result['reason']]}, sort_keys=True)
    if action == 'list':
        jobs = result.get('jobs')
        if (set(result) != {'status', 'jobs'} or result['status'] != 'listed' or not isinstance(jobs, list)
                or any(not isinstance(item, dict) or set(item) != JOB_FIELDS for item in jobs)):
            raise ProviderDenied('Invalid background job result.')
        # A field with no value says nothing to the model.
        jobs = [{name: value for name, value in item.items() if value not in (None, False)} for item in jobs]
        return json.dumps({'status': 'listed', 'jobs': jobs}, sort_keys=True)
    status, note = JOB_CONTROL_DONE[action]
    if result != {'status': status}:
        raise ProviderDenied('Invalid background job result.')
    return json.dumps({'status': status, 'note': note}, sort_keys=True)


def background_delegation(broker, channel, call, round_number):
    """Start one job of kind ``background`` for each task of an outstanding delegate_task call, or list,
    steer or stop the jobs that this agent started.

    The content effect binds the owner, the agent, the conversation and the run to the turn's grant;
    the model names only the tasks, or one job and a note. A retried call returns the same jobs. An
    application guard in the trusted model broker; the host admits each job later as its own turn."""
    grant = broker.check(channel)
    if not broker.background_jobs or not callable(broker.job_content):
        return _job_refused('background-unavailable')
    records = broker._turn_context(grant)['records']
    rounds = [wrapper.get('round') for wrapper in records]
    outstanding = next((item for item in broker._outstanding(records) if item['id'] == call.get('id')), None)
    request = None if outstanding is None else delegation_request(outstanding['arguments'])
    control = None if outstanding is None else delegation_control(outstanding['arguments'])
    if (not rounds or rounds[-1] != round_number or outstanding is None or outstanding['name'] != DELEGATE_TASK
            or outstanding['arguments'] != call.get('arguments')
            or control is None and (request is None or not (
                broker.background_default if request[1] is None else request[1]))):
        raise ProviderDenied('Background delegation has no outstanding call.')
    if control is not None:
        action, job, text = control
        result = broker.job_content(broker._effect_grant(grant), 'agent.jobs', schema=1, round=round_number,
                                    call=outstanding['id'], operation=action, job=job, text=text)
        broker.check(channel, grant)
        return _job_control(result, action)
    # The content service takes the closed shape of the call, where a task without a context has no such field.
    tasks = [{name: value for name, value in task.items() if value is not None} for task in request[0]]
    result = broker.job_content(broker._effect_grant(grant), 'agent.job', schema=1, round=round_number,
                                call=outstanding['id'], tasks=tasks)
    broker.check(channel, grant)
    if isinstance(result, dict) and result.get('status') == 'refused' and set(result) == {'status', 'reason'} \
            and result['reason'] in JOB_REFUSALS:
        return _job_refused(result['reason'])
    jobs = result.get('jobs') if isinstance(result, dict) and set(result) == {'status', 'jobs'} \
        and result['status'] == 'queued' else None
    if (not isinstance(jobs, list) or len(jobs) != len(request[0])
            or any(not isinstance(item, dict) or set(item) != {'task_index', 'job', 'state'}
                   or item['task_index'] != index or item['state'] != 'queued' or type(item['job']) is not str
                   for index, item in enumerate(jobs))):
        raise ProviderDenied('Invalid background job result.')
    return json.dumps({'status': 'queued', 'jobs': jobs, 'note': JOB_QUEUED_NOTE}, sort_keys=True)
