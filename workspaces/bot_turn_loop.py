"""The agentic loop of a host-driven turn (ADR 0243 section 1).

The loop builds each ``model.respond`` request that a guest would send, and calls
``ModelBroker.respond_v2`` through ``respond``. The broker does not know which side
built the request, so authority, review, the audit sink request, ledger and budget stay in one place.
The loop chooses only what runs next.

These are application guards. The broker boundary is the host model gateway, and the
operating-system boundary is the per-user microVM.
"""
import asyncio
import json
import sys
import time
from uuid import uuid5

from guest.hermes.bridge import REQUEST_NAMESPACE
from guest.hermes.catalog import BRIDGE_BY_NAME
from guest.hermes.protocol import (
    DELEGATE_BLOCKED_TOOLS, DELEGATE_TASK, MAX_ANSWER_BYTES, MAX_ARGUMENT_BYTES, build_delegate_frame,
    delegated_tasks, delegation_control, delegation_request,
)
from workspaces.errors import ProviderDenied
from workspaces.model_protocol import MAX_RECORD_BYTES


NOTE_TOOLS = ('memory', 'workspace_notes')
CONTEXT_TOOLS = ('project_context', 'skills_list', 'skill_view')
# ADR 0243: the plan of a turn lives on the host, so a plan needs no computer.
HOST_STATE_TOOLS = ('todo_list',)
# Closed allowlist of pure read-only non-host tools that may run concurrently within one round.
# Mutating tools, todo_list, memory, guest-dependent context reads (project_context, skills_list),
# host tools, and delegate_task remain strict serial barriers.
CONCURRENT_READ_ONLY_TOOLS = frozenset({
    'web_search',
    'web_extract',
    'read_file',
    'search_files',
    'skill_view',
    'workspace_notes',
})
# ADR 0316 section 3: the result of a background call on a turn that starts no job.
BACKGROUND_REFUSED = {'status': 'refused', 'reason': 'background-unavailable',
                      'note': 'Background jobs are not available here. Run the task in this turn without background.'}


def background_call(call, default=False):
    """Whether a delegate_task call starts or controls background jobs; a malformed call does neither. A call that
    does not say follows the turn's ``default``: background jobs on a member's own turn, else in the turn."""
    if delegation_control(call.get('arguments')) is not None:
        return True
    request = delegation_request(call.get('arguments'))
    return request is not None and (default if request[1] is None else request[1])


# Bound concurrent read-only calls per round to match MAX_TOOL_CALLS (8).
MAX_CONCURRENT_READ_CALLS = 8


def _json_utf8_size(text):
    return len(json.dumps(text, ensure_ascii=False).encode('utf-8'))


def recorded(content, name):
    """A result that a round can carry. The guest may return up to 256 KiB and a host web read has no
    bound of its own, but a segment record holds at most MAX_RECORD_BYTES, and a larger one ended the turn
    (stock quotes in a live run, 2026-11-12). Checks JSON-encoded size too so heavy escaping never overflows
    MAX_RECORD_BYTES at validation, and keeps both head and tail so trailing errors/tracebacks survive."""
    if not isinstance(content, str):
        return content
    encoded = content.encode('utf-8')
    json_size = _json_utf8_size(content)
    if len(encoded) <= MAX_RECORD_BYTES and json_size <= MAX_RECORD_BYTES:
        return content
    reported_size = max(len(encoded), json_size)
    marker = (f'\n[cut: the {name} result was {reported_size // 1024} KiB and a result holds at most '
              f'{MAX_RECORD_BYTES // 1024} KiB. Showing start and end. Ask for less, for example write '
              'the output to a file and read one part of it.]\n')

    def build(head_chars, tail_chars):
        head = content[:head_chars] if head_chars > 0 else ''
        tail = content[-tail_chars:] if tail_chars > 0 else ''
        return head + marker + tail

    def fits(candidate):
        return (_json_utf8_size(candidate) <= MAX_RECORD_BYTES
                and len(candidate.encode('utf-8')) <= MAX_RECORD_BYTES)

    if not fits(marker):
        fallback = marker.encode('utf-8')[:MAX_RECORD_BYTES].decode('utf-8', 'ignore')
        while fallback and not fits(fallback):
            fallback = fallback[:-1]
        return fallback

    low, high = 0, len(content) // 2
    best = build(0, 0)
    while low <= high:
        mid = (low + high) // 2
        candidate = build(mid, mid)
        if fits(candidate):
            best = candidate
            low = mid + 1
        else:
            high = mid - 1
    return best


def local_call(call):
    """The inner call of a tool_call wrapper that names a tool the computer runs itself, or None.

    The computer's tool runner sends every bridge call back to the host, which has no entry for a local
    tool and refused it ("tool-not-admitted"). The computer runs the inner call; its result keeps the
    wrapper's id and name, as the broker records a local tool reached through tool_call."""
    from workspaces.model_broker import DEFERRED_LOCAL_GUEST_TOOLS
    arguments = call.get('arguments')
    if call['name'] != 'tool_call' or not isinstance(arguments, dict):
        return None
    # The declared shape holds one call in "calls"; the broker also takes that call alone.
    calls = arguments.get('calls', [arguments])
    if type(calls) is not list or len(calls) != 1 or not isinstance(calls[0], dict):
        return None
    inner = calls[0]
    if inner.get('name') not in DEFERRED_LOCAL_GUEST_TOOLS or not isinstance(inner.get('arguments', {}), dict):
        return None
    return {'id': call['id'], 'name': inner['name'], 'arguments': inner.get('arguments', {})}


def round_request_id(cache_label, round_number):
    """The same identifier as the guest's, so that a turn keeps its ledger keys on either path."""
    return str(uuid5(REQUEST_NAMESPACE, f'{cache_label}\0{round_number}'))


class TurnLoop:
    """Run one turn from its first round to a final outcome.

    ``respond(request, deliver)`` runs one broker round and returns its terminal event.
    ``run_guest_tool(call, round)`` returns the guest's result content.
    ``run_host_tool(call, request)`` runs one host tool, whose result the host records.
    """

    def __init__(self, turn, tools, *, round_limit, respond, run_guest_tool, run_host_tool, respond_child=None,
                 run_child_host_tool=None, run_note_tool=None, run_todo_tool=None, host_called=None,
                 run_context_tool=None, correction_limit=None, final_continuation=None,
                 steering_continuation=None,
                 run_host_tool_batch=None, run_child_host_tool_batch=None, host_read_batchable=None, resume=None,
                 run_background=None, background_default=False):
        self.turn, self.tools = turn, tools
        self.round_limit = round_limit  # The broker's bound limit; the turn event names none.
        self.respond, self.run_guest_tool, self.run_host_tool = respond, run_guest_tool, run_host_tool
        self.respond_child, self.run_child_host_tool = respond_child, run_child_host_tool
        self.run_host_tool_batch = run_host_tool_batch
        self.run_child_host_tool_batch = run_child_host_tool_batch
        self.host_read_batchable = host_read_batchable
        self.run_note_tool = run_note_tool
        self.run_todo_tool = run_todo_tool
        self.run_context_tool = run_context_tool
        # ADR 0316 section 3: ``run_background(call, round)`` starts the jobs of a background delegate_task call
        # and returns the handle; None where this turn starts no job.
        self.run_background = run_background
        # ADR 0316 amendment of 2026-12-22; a turn that starts no job has no such default.
        self.background_default = run_background is not None and background_default is True
        self.host_called = host_called or (lambda _name: False)  # ADR 0263: the host runs this tool itself.
        # The broker's bound limit; the guest's turn event names at most two.
        self.correction_limit = turn.get('correction_limit', 1) if correction_limit is None else correction_limit
        self.corrections = 0
        self.progress_since_correction = False
        # ``final_continuation(round)`` says whether the broker's ledger made ``round`` the turn's one
        # correction-limit final answer round. That continuation is not a correction: it is taken once, past
        # the correction limit, and it ends the turn in a round with no tools. A final round whose reply was only
        # a tool call written as text is run once more, so the ledger allows at most two.
        self.final_continuation = final_continuation
        self.steering_continuation = steering_continuation
        self.final_taken = 0
        self.round = 1
        self.seen_calls = set()
        # ADR 0316: a later attempt continues at the broker's next round, with the state its earlier rounds built.
        self.segment = []
        if resume is not None:
            self.round, self.segment = resume['round'], list(resume['segment'])
            self.corrections, self.final_taken = resume['corrections'], resume['final_taken']
            self.progress_since_correction = resume['progress_since_correction']
            self.seen_calls = set(resume['seen_calls'])

    def request(self, segment, tools=None, *, round_number=None):
        number = self.round if round_number is None else round_number
        return {'operation': 'model.respond', 'schema': 2,
                'request': round_request_id(self.turn['cache_label'], number), 'round': number,
                'segment': segment, 'tools': list(self.tools if tools is None else tools),
                'argument_bytes': MAX_ARGUMENT_BYTES, 'answer_bytes': MAX_ANSWER_BYTES}

    def child_tools(self):
        """A delegated child's table: the turn's, without the tools that a child never has."""
        return [item for item in self.tools if item['function']['name'] not in DELEGATE_BLOCKED_TOOLS]

    async def guest_or_note(self, call, *, round_number=None, **options):
        """ADR 0243 section 5: with the notes on the host, a note call needs no computer."""
        if self.run_note_tool is not None and call['name'] in NOTE_TOOLS:
            return await self.run_note_tool(call)
        if self.run_todo_tool is not None and call['name'] in HOST_STATE_TOOLS:
            return self.run_todo_tool(call)
        if self.run_context_tool is not None and call['name'] in CONTEXT_TOOLS:
            content = await self.run_context_tool(call)
            if content is not None:
                return content
        return await self.run_guest_tool(call, self.round if round_number is None else round_number, **options)

    async def run_task(self, call, index):
        """ADR 0243 section 7: one delegated task, on the turn's one round sequence.
        The result entry has the fields of Hermes's own ``delegate_task``."""
        started, api_calls, segment = time.monotonic(), 0, []
        entry = {'task_index': index, 'status': 'failed', 'summary': None}
        while True:
            # The parent needs the last round, so a child stops before it.
            if self.round + 1 >= self.round_limit:
                entry['error'] = 'No round remains for this delegated task.'
                break
            self.round += 1
            child_round = self.round
            request = self.request(segment, self.child_tools(), round_number=child_round)
            outcome, calls, host_results, text = await self.respond_child(
                build_delegate_frame(call['id'], index, request))
            api_calls += 1
            if outcome == 'denied':
                entry['error'] = 'The platform refused this delegated task.'
                break
            if outcome != 'tool_results_required':
                entry.update(status='completed' if outcome == 'completed' else 'failed', summary=text,
                             exit_reason=outcome)
                # One closed operator line; it carries no task or provider text.
                print(f'delegation-ended: round={child_round} task={index} outcome={outcome} '
                      f'text_bytes={len(text.encode())}', file=sys.stderr, flush=True)
                break
            segment = await self._run_round_calls(
                calls, host_results,
                host_tool=lambda child_call, request=request: self.run_child_host_tool(
                    call['id'], index, child_call, request),
                host_tool_batch=(
                    (lambda batch, limit=None, request=request: self.run_child_host_tool_batch(
                        call['id'], index, batch, request, limit=limit))
                    if self.run_child_host_tool_batch is not None else None),
                host_batchable=(
                    (lambda child_call: self.host_read_batchable(child_call, delegation=(call['id'], index)))
                    if self.host_read_batchable is not None else None),
                round_number=child_round, task_id=f'child-{index}', delegation=(call['id'], index),
            )
        return {**entry, 'api_calls': api_calls, 'duration_seconds': round(time.monotonic() - started, 2)}

    async def _run_round_calls(self, calls, host_results, *, host_tool, host_tool_batch=None, host_batchable=None,
                               allow_delegate=False, **guest_options):
        """Run one round's tool calls, overlapping contiguous read-only local/web and host calls
        under MAX_CONCURRENT_READ_CALLS while preserving call order and keeping mutating calls serial."""
        segment = []
        read_batch = []
        host_read_batch = []

        async def run_read_one(original, target):
            content = await self.guest_or_note(target, **guest_options)
            return {'role': 'tool', 'tool_call_id': original['id'], 'name': original['name'],
                    'content': recorded(content, original['name'])}

        async def _drain_tasks(running):
            for task in running:
                if not task.done():
                    task.cancel()
            while any(not task.done() for task in running):
                try:
                    await asyncio.gather(*[asyncio.shield(task) for task in running if not task.done()],
                                         return_exceptions=True)
                except asyncio.CancelledError:
                    pass

        async def flush_concurrent_reads():
            if not read_batch and not host_read_batch:
                return
            reads = list(read_batch)
            hosts = list(host_read_batch)
            read_batch.clear()
            host_read_batch.clear()
            if not hosts:
                if len(reads) == 1:
                    segment.append(await run_read_one(*reads[0]))
                    return
                limit = asyncio.Semaphore(MAX_CONCURRENT_READ_CALLS)

                async def bounded_read(original, target):
                    async with limit:
                        return await run_read_one(original, target)

                running = [asyncio.create_task(bounded_read(original, target)) for original, target in reads]
                try:
                    segment.extend(await asyncio.gather(*[asyncio.shield(task) for task in running]))
                except BaseException:
                    await _drain_tasks(running)
                    raise
                return
            if not reads:
                if len(hosts) == 1 or host_tool_batch is None:
                    for item in hosts:
                        await host_tool(item)
                    return
                await host_tool_batch(hosts)
                return
            # Mixed contiguous read-only calls (e.g. web_search + concurrent_read host tool): overlap both under one
            # shared limit, so the round never runs more than MAX_CONCURRENT_READ_CALLS read calls at once.
            limit = asyncio.Semaphore(MAX_CONCURRENT_READ_CALLS)

            async def bounded_read(original, target):
                async with limit:
                    return await run_read_one(original, target)

            async def run_hosts():
                if host_tool_batch is None:
                    for item in hosts:
                        async with limit:
                            await host_tool(item)
                    return
                await host_tool_batch(hosts, limit=limit)

            read_tasks = [asyncio.create_task(bounded_read(original, target)) for original, target in reads]
            host_task = asyncio.create_task(run_hosts())
            running = [*read_tasks, host_task]
            try:
                results = await asyncio.gather(*[asyncio.shield(task) for task in running])
            except BaseException:
                await _drain_tasks(running)
                raise
            segment.extend(results[:-1])

        for item in calls:
            if item['id'] in host_results:
                continue
            inner = local_call(item)
            if inner is not None:
                if inner['name'] in CONCURRENT_READ_ONLY_TOOLS:
                    read_batch.append((item, inner))
                    continue
                await flush_concurrent_reads()
                segment.append(await run_read_one(item, inner))
                continue
            if item['name'] in BRIDGE_BY_NAME or self.host_called(item['name']):
                if host_tool_batch is not None and host_batchable is not None and host_batchable(item):
                    host_read_batch.append(item)
                    continue
                await flush_concurrent_reads()
                await host_tool(item)
                continue
            if allow_delegate and item['name'] == DELEGATE_TASK and background_call(item, self.background_default):
                await flush_concurrent_reads()
                # No child runs in this turn: the host queues each task as a job, or lists, steers or stops the
                # agent's jobs, and the parent continues.
                content = (json.dumps(BACKGROUND_REFUSED) if self.run_background is None
                           else await self.run_background(item, self.round))
                segment.append({'role': 'tool', 'tool_call_id': item['id'], 'name': item['name'],
                                'content': recorded(content, item['name'])})
                continue
            if allow_delegate and item['name'] == DELEGATE_TASK:
                await flush_concurrent_reads()
                # The children take rounds, so the parent's next round comes after them.
                content = await self.run_delegation(item)
                segment.append({'role': 'tool', 'tool_call_id': item['id'], 'name': item['name'],
                                'content': recorded(content, item['name'])})
                continue
            if item['name'] in CONCURRENT_READ_ONLY_TOOLS:
                read_batch.append((item, item))
                continue
            await flush_concurrent_reads()
            segment.append(await run_read_one(item, item))
        await flush_concurrent_reads()
        return segment

    async def run_delegation(self, call):
        """Run independent delegated subtasks concurrently; return results ordered by task_index."""
        started, tasks = time.monotonic(), delegated_tasks(call['arguments'])
        if tasks is None:
            return json.dumps({'error': 'Invalid delegate_task arguments.'})
        running = [asyncio.create_task(self.run_task(call, index)) for index in range(len(tasks))]
        try:
            results = list(await asyncio.gather(*[asyncio.shield(item) for item in running]))
        except BaseException:
            for item in running:
                if not item.done():
                    item.cancel()
            while any(not item.done() for item in running):
                try:
                    await asyncio.gather(*[asyncio.shield(item) for item in running if not item.done()],
                                         return_exceptions=True)
                except asyncio.CancelledError:
                    pass
            raise
        return json.dumps({'results': results, 'total_duration_seconds': round(time.monotonic() - started, 2)},
                          ensure_ascii=False)

    async def one_round(self, request):
        calls, host_results = [], set()

        async def deliver(event):
            if event['type'] == 'tool_call':
                if event['call']['id'] in self.seen_calls:
                    raise ProviderDenied('The model reused a completed tool call ID.')
                calls.append(event['call'])
            elif event['type'] == 'tool_result':
                host_results.add(event['result']['tool_call_id'])

        terminal = await self.respond(request, deliver)
        return terminal['outcome'], calls, host_results

    def corrected(self, calls):
        """ADR 0068: one corrective continuation, or two with a tool round between them."""
        if (calls or self.round >= self.round_limit or self.corrections >= self.correction_limit
                or (self.corrections and not self.progress_since_correction)):
            raise ProviderDenied('Invalid corrective continuation.')
        self.corrections += 1
        self.progress_since_correction = False

    async def run(self):
        segment = self.segment
        while True:
            request = self.request(segment)
            outcome, calls, host_results = await self.one_round(request)
            if outcome == 'continuation_required':
                if (not calls and self.steering_continuation is not None
                        and self.round < self.round_limit and self.steering_continuation(self.round + 1)):
                    pass
                elif (self.final_taken < 2 and not calls and self.final_continuation is not None
                        and self.round < self.round_limit and self.final_continuation(self.round + 1)):
                    self.final_taken += 1
                else:
                    self.corrected(calls)
                segment = []
                self.round += 1
                continue
            if calls:
                self.progress_since_correction = True
            if outcome != 'tool_results_required':
                return outcome
            self.seen_calls.update(call['id'] for call in calls)
            segment = await self._run_round_calls(
                calls, host_results,
                host_tool=lambda item, request=request: self.run_host_tool(item, request),
                host_tool_batch=(
                    (lambda batch, limit=None, request=request: self.run_host_tool_batch(batch, request, limit=limit))
                    if self.run_host_tool_batch is not None else None),
                host_batchable=self.host_read_batchable,
                allow_delegate=True,
            )
            self.round += 1
