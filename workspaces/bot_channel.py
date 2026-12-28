"""One request on an already host-bound guest stream.

The host adapter must authenticate owner and generation before supplying this
channel. A Unix pathname or guest CID by itself is not dispatch authority.
"""
import asyncio
import base64
import hashlib
import inspect
import json
import os
import socket
import sys
import threading
from uuid import uuid4

from guest.hermes.protocol import (
    build_delegate_tool_frame, build_tool_call, delegate_task_declaration, single_tool_search_call,
)
from guest.hermes.tool_frames import (
    CONTEXT_EXPORT, NOTES_EXPORT, PARENT_TASK, TURN_CLOSE, FrameDenied, build_tool_cancel, build_tool_run,
    validate_context_exported, validate_notes_exported, validate_tool_catalog, validate_tool_result,
)

from .denials import DiagnosticDenied
from .errors import ProviderDenied
from .model_protocol import (
    LEGACY_ANSWER_BYTES, MAX_FRAME_BYTES, MAX_RUN_SECONDS, decode_v2, validate_host_event, validate_plugin_frame,
    validate_turn_event,
)

# A guest pipelines its first copy frame behind these calls; registered tool kinds may add more (:func:`copy_steps`).
COPY_TOOLS = ('file.show', 'vision_analyze', 'room.skill.run')
# The stages of a `tool.copy.` frame and the fields of each stage: a copy to the computer (file.show, ADR 0238).
COPY_STAGES = ('begin', 'chunk', 'slides_begin', 'slides_chunk', 'finish', 'error')


def _copy_fields(stage):
    return ({'transfer', 'size', 'sha256'} if stage in ('begin', 'slides_begin') else
            {'transfer', 'offset', 'data', 'sha256'} if stage in ('chunk', 'slides_chunk') else
            {'transfer'} if stage == 'finish' else {'reason'})


# ADR 0292: the frames of one room.skill.run, outside the transcript records.
ROOM_SKILL_FRAMES = {'begin': {'transfer'}, 'chunk': {'transfer', 'offset', 'limit'},
                     'output': {'transfer', 'size', 'sha256'}, 'output_chunk': {'transfer', 'offset', 'data', 'sha256'},
                     'finish': {'transfer'}, 'error': {'reason'}}
# ADR 0129: the largest piece of a whole-result file one data frame carries.
RESULT_FILE_CHUNK = 1024 * 1024
CONTEXT_EXPORT_SECONDS = 2


def _called_tool(value):
    """Return the tool a guest call names, looking inside one tool-search wrapper."""
    name = value.get('name')
    if name != 'tool_call':
        return name
    wrapped = single_tool_search_call(value.get('arguments'))
    return None if wrapped is None else wrapped['name']


# One guest turn may use the whole run: the default run deadline is 300 s
# (ADR 0073, RUN_SECONDS in bot_dispatch) and the host fences the run at it.
# This bound stayed at 120 s after that change, so a six-round tool turn on a
# provider with 20 s first-chunk latency died here with "Guest turn deadline
# expired" after producing its result (curl_headers and stocks, 2026-09-19).
# A run bound longer by its model family passes its own turn_seconds
# (ADR 0024 amendment 2026-10-04).
# ADR 0262: while a turn waits for a guest, it checks its authority this often. A Cancel
# fences the computer after 3 s (CANCEL_IN_PLACE_SECONDS), so this stays well under that.
AUTHORITY_CHECK_SECONDS = 1
TURN_SECONDS = 300
# A computer in today's image drops the turn after 300 s with no frame from the host. Before a
# round, a channel quiet for longer than this gets one context-export round trip, which every image
# answers, so the computer's timer starts again.
GUEST_KEEPALIVE_SECONDS = 180
# The guest serves one connection at a time, so its acknowledgement can wait
# behind the previous turn's close; 5 s refused two of 1,022 turns as a
# version mismatch (iterations 581 and 588). The observation ledger already
# allows a guest 30 s to become ready.
CATALOG_READY_SECONDS = 30


def guest_request_handler(operation):
    """Return the registered ``guest_requests`` handler for ``operation``, or None."""
    from .model_broker import agent_tools
    for kind in agent_tools():
        handler = kind.get('guest_requests', {}).get(operation)
        if handler is not None:
            return handler
    return None


def turn_seconds_for(grant, now):
    """The guest turn bound for one admitted run: the default, or the time left
    before a longer run deadline, never beyond the platform maximum."""
    return min(MAX_RUN_SECONDS, max(TURN_SECONDS, grant['run_deadline'] - now))


def copy_steps():
    """Return ``{tool_name: (step, frames)}`` for registered tool-kind ``file_steps``."""
    from .extensions import registry
    return {name: (step, entry.get('frames')) for kind in registry('tools').entries()
            for step, entry in kind.get('file_steps', {}).items() for name in entry['tools']}


def copy_tool(name, steps=None):
    """Whether the guest streams copy frames for ``name``."""
    return name in COPY_TOOLS or name in (copy_steps() if steps is None else steps)


def needs_guest(name):
    """Whether a host tool works only with a computer (ADR 0243): a copy, a browser tool, or an
    attachment fetch, whose whole result the guest saves to the workspace (ADR 0129)."""
    from .chat_attachments import FETCH_TOOL
    from .tool_provenance import BROWSER_HERMES_NAMES, BROWSER_TOOL_NAMES
    return (copy_tool(name) or name == FETCH_TOOL or name in BROWSER_TOOL_NAMES
            or name in BROWSER_HERMES_NAMES.values())


async def guest_attach(control, *, timeout):
    """Ask the host for the guest channel of a deferred turn (ADR 0243).

    The host boots the computer, then passes the channel on ``control``.
    The worker never names a generation or a guest. The host admits the boot.
    """
    def wait():
        control.settimeout(timeout)
        control.sendall(b'A')
        answer, descriptors, _flags, _address = socket.recv_fds(control, 1, 1)
        if answer != b'K' or len(descriptors) != 1:
            for descriptor in descriptors:
                os.close(descriptor)
            # Its own code, never the general refusal that sent the member to an administrator.
            raise DiagnosticDenied('computer-not-started')
        return descriptors[0]
    try:
        descriptor = await asyncio.get_running_loop().run_in_executor(None, wait)
    except OSError as exc:
        raise DiagnosticDenied('computer-not-started') from exc
    return await asyncio.open_connection(sock=socket.socket(fileno=descriptor), limit=MAX_FRAME_BYTES + 1)


def round_declared(tools, broker):
    """The names that a round can observe: its own tools, the broker's host table and its web
    tools, each once. ADR 0263: an MCP read is a stub in the turn's table and a host tool too."""
    named = {tool['function']['name'] for tool in tools if isinstance(tool, dict)}
    host = set(getattr(broker, 'host_tools', None) or ())
    return [*tools, *sorted((host | set(turn_web_tools(broker))) - named)]


def turn_web_tools(broker):
    """ADR 0259: the web tools that the host runs this turn."""
    table = getattr(broker, 'turn_web_tools', None)
    return table() if callable(table) else ()


def _loads_unique_json(raw, *, duplicate_message, error_message):
    """Parse one JSON frame rejecting duplicate object keys and NaN/Infinity constants."""
    def unique(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError(duplicate_message)
            result[key] = item
        return result

    try:
        return json.loads(raw, object_pairs_hook=unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise ProviderDenied(error_message) from exc


async def _ignore_event(_event):
    return None


class _TurnV2Session:
    """Mutable state and wire/loop driver for one model v2 turn."""

    def __init__(self, reader, writer, broker, channel, *, turn_seconds, attach):
        self.reader = reader
        self.writer = writer
        self.broker = broker
        self.channel = channel
        self.attach = attach
        loop = asyncio.get_running_loop()
        self.turn_deadline = loop.time() + turn_seconds
        self.copies = copy_steps()
        self.channel_active = loop.time()  # The last frame either way.
        self.observation_binding = None
        self.final_observation = False
        self.last_observation_sequence = None
        self.terminal_outcome = None
        self.pending_bytes = bytearray()
        # ADR 0230: the latest round of each delegated child that awaits tool results.
        self.child_lanes = {}
        self.turn = None
        self.round_state = {}
        # Concurrent delegated subtasks overlap provider and host tool I/O, while serializing
        # frames over the single guest vsock stream.
        self.guest_lock = asyncio.Lock()
        self.catalog = None
        self.tools = None
        self.context_stale = False
        self.attach_task = None
        self.guest_ready = False
        self.host_called = None

    # --- Wire framing & observations ---

    async def send(self, value, *, maximum=None):
        if maximum is None:
            maximum = MAX_FRAME_BYTES
        try:
            raw = json.dumps(value, sort_keys=True, separators=(',', ':'),
                             ensure_ascii=False, allow_nan=False).encode('utf-8')
        except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
            raise ProviderDenied('Guest response framing denied.') from exc
        if not raw or len(raw) > maximum:
            raise ProviderDenied('Guest response frame exceeded limit.')
        try:
            self.writer.write(raw + b'\n')
            await asyncio.wait_for(self.writer.drain(), 2)
        except ConnectionError as exc:
            # One closed line for a lost channel; it holds no frame content.
            quiet = asyncio.get_running_loop().time() - self.channel_active
            print(
                f'guest-channel-lost: {type(exc).__name__} quiet_seconds={quiet:.0f} '
                f'peer_closed={self.reader.at_eof()}',
                file=sys.stderr, flush=True,
            )
            raise ProviderDenied('The computer connection was lost.') from exc
        self.channel_active = asyncio.get_running_loop().time()

    async def read_frame(self, maximum=None):
        if maximum is None:
            maximum = MAX_FRAME_BYTES
        while True:
            newline = self.pending_bytes.find(b'\n')
            if newline >= 0:
                raw = bytes(self.pending_bytes[:newline])
                del self.pending_bytes[:newline + 1]
                if len(raw) > maximum:
                    raise ProviderDenied('Guest request framing denied.')
                return raw
            if len(self.pending_bytes) > maximum:
                raise ProviderDenied('Guest request framing denied.')
            remaining = self.turn_deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise ProviderDenied('Guest turn deadline expired.')
            try:
                chunk = await asyncio.wait_for(
                    self.reader.read(min(65536 if maximum > MAX_FRAME_BYTES else 4096,
                                         maximum + 1 - len(self.pending_bytes))),
                    min(AUTHORITY_CHECK_SECONDS, remaining))
            except TimeoutError:
                self.broker.check(self.channel)
                continue
            if not chunk:
                raise ProviderDenied('Guest disconnected before the next request.')
            self.pending_bytes.extend(chunk)
            self.channel_active = asyncio.get_running_loop().time()

    async def receive(self):
        value = decode_v2(await self.read_frame())
        copying = (value.get('operation') == 'tool.call'
                   and (copy_tool(_called_tool(value), self.copies) or value.get('result_files') == 1))
        # ADR 0243: a runner sends its catalog right after the acknowledgement, so the two can coalesce.
        ready = value.get('operation') == 'catalog.ready'
        if value.get('operation') != 'model.observation' and self.pending_bytes and not copying and not ready:
            raise ProviderDenied('Guest request framing denied.')
        return value

    async def receive_request(self):
        """Consume identity-free guest observations before the next request."""
        while True:
            value = await self.receive()
            if value.get('operation') != 'model.observation':
                return value
            if self.observation_binding is None:
                raise ProviderDenied('Guest observations are unavailable.')
            self.last_observation_sequence = self.broker.record_observation(
                self.observation_binding, value)

    # --- Streaming file & result-file transfers ---

    async def receive_copy(self, request, shape=None):
        """Read and validate one guest copy frame for ``request`` using default or supplied ``shape``."""
        raw = await self.read_frame(6_000_000)
        value = _loads_unique_json(
            raw, duplicate_message='Duplicate copy field.', error_message='Invalid guest copy frame.',
        )
        prefix, stages, fields_of = shape or ('tool.copy.', COPY_STAGES, _copy_fields)
        if (type(value) is not dict or value.get('operation') not in tuple(prefix + stage for stage in stages)
                or value.get('schema') != 1
                or any(value.get(key) != request[key] for key in ('request', 'round'))
                or value.get('call_id') != request['call_id']):
            raise ProviderDenied('Guest copy frame conflicts with tool call.')
        stage = value['operation'].split('.')[-1]
        common = {'operation', 'schema', 'request', 'round', 'call_id'}
        fields = fields_of(stage)
        if set(value) != common | fields:
            raise ProviderDenied('Invalid guest copy frame.')
        return ('source-error' if stage == 'error' and shape is None else stage), {key: value[key] for key in fields}

    async def receive_room_skill(self, request):
        """ADR 0292: one guest frame of a room.skill.run, read with the copy frame bound."""
        raw = await self.read_frame(6_000_000)
        value = _loads_unique_json(
            raw, duplicate_message='Duplicate room skill field.', error_message='Invalid guest room skill frame.',
        )
        prefix = 'tool.room_skill.'
        stage = value.get('operation', '')[len(prefix):] if type(value) is dict and type(
            value.get('operation')) is str and value['operation'].startswith(prefix) else None
        if (stage not in ROOM_SKILL_FRAMES or value.get('schema') != 1
                or any(value.get(key) != request[key] for key in ('request', 'round'))
                or value.get('call_id') != request['call_id']):
            raise ProviderDenied('Guest room skill frame conflicts with tool call.')
        if set(value) != {'operation', 'schema', 'request', 'round', 'call_id'} | ROOM_SKILL_FRAMES[stage]:
            raise ProviderDenied('Invalid guest room skill frame.')
        return stage, {key: value[key] for key in ROOM_SKILL_FRAMES[stage]}

    async def receive_result_file(self, request, transfer):
        """One guest frame of a host-offered result file (ADR 0129)."""
        raw = await self.read_frame()
        try:
            value = json.loads(raw)
        except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
            raise ProviderDenied('Invalid guest result file frame.') from exc
        prefix = 'tool.result_file.'
        if (type(value) is not dict or value.get('operation') not in
                (prefix + 'chunk', prefix + 'finish', prefix + 'error')
                or value.get('schema') != 1
                or any(value.get(key) != request[key] for key in ('request', 'round'))
                or value.get('call_id') != request['call_id']):
            raise ProviderDenied('Guest result file frame conflicts with tool call.')
        stage = value['operation'][len(prefix):]
        fields = ({'transfer', 'offset', 'limit'} if stage == 'chunk' else
                  {'transfer'} if stage == 'finish' else {'reason'})
        if (set(value) != {'operation', 'schema', 'request', 'round', 'call_id'} | fields
                or stage != 'error' and value['transfer'] != transfer
                or stage == 'error' and value['reason'] not in ('destination-unavailable', 'destination-exists',
                                                                'write-failed')):
            raise ProviderDenied('Invalid guest result file frame.')
        return stage, value

    async def offer_result_file(self, request, result_file):
        """Offer a truncated read's whole result to the guest as a workspace
        file; the guest pulls it in pieces. Returns the relative path the
        guest saved it at, or False when it did not."""
        from .model_broker import RESULT_FILE_DIRECTORY
        data, name = result_file['data'], result_file['name']
        transfer = str(uuid4())
        common = {'schema': 1, 'request': request['request'], 'round': request['round'],
                  'call_id': request['call_id']}
        await self.send({'operation': 'tool.result_file.offer', **common, 'transfer': transfer, 'name': name,
                         'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
        sent = 0
        while True:
            stage, frame = await self.receive_result_file(request, transfer)
            if stage == 'error':
                return False
            if stage == 'finish':
                return f'{RESULT_FILE_DIRECTORY}/{name}' if sent == len(data) else False
            offset, limit = frame['offset'], frame['limit']
            if (type(offset) is not int or type(limit) is not int or offset != sent
                    or not 1 <= limit <= RESULT_FILE_CHUNK or offset >= len(data)):
                raise ProviderDenied('Invalid guest result file chunk.')
            piece = data[offset:offset + limit]
            sent = offset + len(piece)
            await self.send({'operation': 'tool.result_file.data', **common, 'transfer': transfer, 'offset': offset,
                             'data': base64.b64encode(piece).decode('ascii'),
                             'sha256': hashlib.sha256(piece).hexdigest(), 'eof': sent == len(data)},
                            maximum=2 * RESULT_FILE_CHUNK)

    async def _stream_room_skill(self, target, request):
        # ADR 0292: the guest pulls the helper and the files, runs the helper, and streams the
        # changed files back; the host answers each step, then sends the run's summary as the result.
        request_id, round_number = request['request'], request['round']
        while True:
            stage, payload = await self.receive_room_skill(request)
            result = target.room_skill_step(self.channel, request, stage, payload)
            if result['final']:
                break
            operation = ('meta' if stage == 'begin' else 'data' if stage == 'chunk' else 'ack')
            await self.send({'operation': 'tool.room_skill.' + operation, 'schema': 1,
                             'request': request_id, 'round': round_number, 'call_id': request['call_id'],
                             **{key: value for key, value in result.items() if key != 'final'}},
                            maximum=6_000_000 if stage == 'chunk' else MAX_FRAME_BYTES)

    async def _stream_copy(self, target, request, called, kind):
        request_id, round_number = request['request'], request['round']
        while True:
            stage, payload = await self.receive_copy(request)
            result = (target.file_show_step(self.channel, request, stage, payload)
                      if called in ('file.show', 'vision_analyze')
                      else target.guest_file_step(self.channel, request, stage, payload, kind))
            if result['final']:
                break
            await self.send({'operation': 'tool.copy.ack', 'schema': 1,
                             'request': request_id, 'round': round_number,
                             'call_id': request['call_id'],
                             'transfer': payload['transfer'],
                             'next_offset': result['next_offset']})

    # --- Host & delegated tool serving ---

    async def _emit_tool_result(self, event, request_id, round_number, declared_tools,
                                observed_call_ids, observed_calls, resolved_call_ids, emit=None):
        validate_host_event(
            event, declared_tools=declared_tools, observed_call_ids=observed_call_ids,
            observed_calls=observed_calls, resolved_call_ids=resolved_call_ids)
        if (event.get('type') != 'tool_result' or event.get('request') != request_id
                or event.get('round') != round_number):
            raise ProviderDenied('Tool result conflicts with guest round.')
        resolved_call_ids.append(event['result']['tool_call_id'])
        await (emit or self.send)(event)

    async def serve_delegated(self, frame, emit=None):
        """ADR 0230: one child round, under its own request and round."""
        inner = frame.get('respond') if isinstance(frame.get('respond'), dict) else {}
        child_request, child_round = inner.get('request'), inner.get('round')
        child_tools = list(inner.get('tools', [])) if isinstance(inner.get('tools'), list) else []
        child_bytes, child_calls, child_resolved = 0, [], []
        key = (frame.get('call_id'), frame.get('task'))
        self.child_lanes.pop(key, None)

        def child_declared():
            # Slice 9b: the child broker's own host table is declared too, as for the parent.
            state = (getattr(self.broker, '_delegations', None) or {}).get(key) or {}
            return round_declared(child_tools, state.get('broker'))

        async def deliver_child(event):
            nonlocal child_bytes
            if (not isinstance(event, dict) or event.get('type') == 'terminal'
                    or event.get('request') != child_request or event.get('round') != child_round):
                raise ProviderDenied('Model event conflicts with delegated round.')
            validate_host_event(
                event, declared_tools=child_declared(), answer_bytes=child_bytes,
                observed_call_ids=[item[0] for item in child_calls], observed_calls=child_calls,
                resolved_call_ids=child_resolved, answer_limit=inner.get('answer_bytes', LEGACY_ANSWER_BYTES))
            if event['type'] == 'text':
                child_bytes += len(event['text'].encode('utf-8'))
            elif event['type'] == 'tool_call':
                child_calls.append((event['call']['id'], event['call']['name']))
            elif event['type'] == 'tool_result':
                # Slice 9b: a host-executed result for one of this child round's calls.
                child_resolved.append(event['result']['tool_call_id'])
            await (emit or self.send)(event)

        terminal = await self.broker.respond_delegated(self.channel, frame, deliver=deliver_child)
        if (not isinstance(terminal, dict) or terminal.get('type') != 'terminal'
                or terminal.get('request') != child_request or terminal.get('round') != child_round):
            raise ProviderDenied('Model terminal conflicts with delegated round.')
        validate_host_event(terminal)
        if (terminal['outcome'] in ('tool_results_required', 'round_limit')) != bool(child_calls):
            raise ProviderDenied('Model terminal conflicts with observed calls.')
        if terminal['outcome'] == 'tool_results_required':
            self.child_lanes[key] = {'request': child_request, 'round': child_round, 'tools': child_declared(),
                                     'calls': child_calls, 'resolved': child_resolved}
        await (emit or self.send)(terminal)

    async def serve_delegated_tool(self, frame, emit=None):
        """ADR 0230: one child's host tool call, served by the child's broker
        under the child's latest round; its result goes to that child only."""
        target = self.broker.delegated_tool_broker(self.channel, frame)
        lane = self.child_lanes.get((frame['call_id'], frame['task']))
        inner = frame['call']
        if lane is None or inner['request'] != lane['request'] or inner['round'] != lane['round']:
            raise ProviderDenied('Tool call conflicts with delegated round.')
        await self.serve_tool_call(target, inner, lane['tools'], [item[0] for item in lane['calls']],
                                   lane['calls'], lane['resolved'], emit=emit)

    async def serve_tool_call(self, target, request, declared_tools, observed_call_ids, observed_calls,
                              resolved_call_ids, emit=None):
        """Serve one guest-called host tool of ``target``'s latest round (the turn's broker, or a
        delegated child's broker under ADR 0230 slice 9b) and send its result."""
        request_id, round_number = request['request'], request['round']
        called = _called_tool(request)
        kind, frames = self.copies.get(called, (None, None))
        copy_call = called in ('file.show', 'vision_analyze') or kind is not None and frames is None
        if called == 'room.skill.run':
            await self._stream_room_skill(target, request)
        if copy_call:
            await self._stream_copy(target, request, called, kind)
        if kind is not None and not copy_call:
            # Tool step with a custom frame loop; drive it until the broker step returns final.
            await frames(request, receive=lambda shape: self.receive_copy(request, shape),
                         step=lambda stage, payload: target.guest_file_step(self.channel, request, stage, payload, kind),
                         send=self.send, frame_bytes=MAX_FRAME_BYTES)
        stage_call = getattr(target, 'stage_tool_call', None)
        if request.get('result_files') == 1 and callable(stage_call):
            staged = stage_call(self.channel, request)
            if staged.get('type') == 'tool_result':
                event = staged  # a replayed durable result
            else:
                saved = (await self.offer_result_file(request, staged['result_file'])
                         if staged.get('result_file') is not None else None)
                event = target.finish_tool_call(self.channel, request, staged, saved)
        else:
            event = target.call_tool(self.channel, request)
        await self._emit_tool_result(
            event, request_id, round_number, declared_tools,
            observed_call_ids, observed_calls, resolved_call_ids, emit=emit)

    async def serve_host_read_batch(self, target, frames, declared_tools, observed_call_ids, observed_calls,
                                    resolved_call_ids, emit=None, limit=None):
        """Prepare a batch of read-only host tools serially, execute their RPCs concurrently with
        shielded thread ownership on cancellation/error, and commit durable results in call order.
        A mixed read batch passes its own limit, which its other read calls share."""
        from .bot_turn_loop import MAX_CONCURRENT_READ_CALLS
        prepared = [(frame, target.prepare_tool_call(self.channel, frame)) for frame in frames]
        cancelled = threading.Event()
        limit = asyncio.Semaphore(MAX_CONCURRENT_READ_CALLS) if limit is None else limit
        works = []
        work_indices = []

        async def run_prepared(item):
            async with limit:
                if cancelled.is_set():
                    return None
                return await asyncio.to_thread(target.execute_prepared_tool_call, item, cancelled=cancelled)

        for idx, (_frame, item) in enumerate(prepared):
            if item.get('type') == 'prepared':
                works.append(asyncio.ensure_future(run_prepared(item)))
                work_indices.append(idx)
        executed_by_index = {}
        if works:
            try:
                results = await asyncio.gather(*[asyncio.shield(work) for work in works])
            except BaseException:
                cancelled.set()
                while any(not work.done() for work in works):
                    try:
                        await asyncio.gather(*[asyncio.shield(work) for work in works if not work.done()],
                                             return_exceptions=True)
                    except BaseException:
                        pass
                raise
            for idx, outcome in zip(work_indices, results, strict=True):
                executed_by_index[idx] = outcome
        for idx, (frame, item) in enumerate(prepared):
            request_id, round_number = frame['request'], frame['round']
            if item.get('type') == 'tool_result':
                event = item
            else:
                event = target.commit_prepared_tool_call(self.channel, frame, item, executed_by_index[idx])
            await self._emit_tool_result(
                event, request_id, round_number, declared_tools,
                observed_call_ids, observed_calls, resolved_call_ids, emit=emit)

    # --- Guest handshake, deferred attach, keepalive & teardown ---

    async def open_guest(self, turn=None):
        """Open the guest's part of the turn: observations, turn event, plugin files."""
        begin_observations = getattr(self.broker, 'begin_observations', None)
        if begin_observations is not None:
            self.observation_binding = begin_observations(self.channel)
        if turn is None:
            turn = self.broker.turn(self.channel)
        if self.observation_binding is not None:
            turn = {**turn, 'observation_sequence_start': self.observation_binding['next_sequence']}
        validate_turn_event(turn)
        await self.send(turn)
        if turn['schema'] == 2:
            from guest.hermes.catalog import acknowledgement
            from .tool_catalog import CatalogDenied
            try:
                ready = await asyncio.wait_for(self.receive(), CATALOG_READY_SECONDS)
            except (TimeoutError, ProviderDenied):
                raise CatalogDenied('catalog-version-mismatch') from None
            if ready != acknowledgement(turn['catalog']) or type(ready.get('schema')) is not int:
                raise CatalogDenied('catalog-version-mismatch')
        # ADR 0096: one frame of files per offered company plugin, in the turn's order.
        plugin_frames = getattr(self.broker, 'plugin_frames', None)
        frames = plugin_frames() if callable(plugin_frames) else []
        if len(frames) != len(turn.get('plugins', [])):
            raise ProviderDenied('Company plugin frames conflict with the turn.')
        for frame, entry in zip(frames, turn.get('plugins', []), strict=True):
            await self.send(validate_plugin_frame(frame, entry))
        return turn

    async def _guest_catalog(self):
        try:
            return validate_tool_catalog(await self.receive_request())
        except FrameDenied:
            raise ProviderDenied('The computer sent an invalid tool catalog.') from None

    async def _attach_guest(self):
        self.reader, self.writer = await self.attach()
        self.broker.guest_absent = False
        await self.open_guest(self.turn)
        guest = await self._guest_catalog()
        from .image_tool_catalog import image_tools, table_difference
        difference = table_difference(self.catalog['tools'], guest['tools'])
        if image_tools(guest['tools']) != image_tools(self.catalog['tools']):
            print(f'catalog-image-tools-differ: {json.dumps(difference)}', file=sys.stderr, flush=True)
            raise ProviderDenied('The computer sent a different tool catalog.')
        if guest['sha256'] != self.catalog['sha256']:
            print(f'catalog-per-turn-tools-differ: {json.dumps(difference)}', file=sys.stderr, flush=True)
        # A tool only this computer has, such as a local MCP tool, joins the later rounds.
        known = {tool['function']['name'] for tool in self.tools}
        self.tools.extend(tool for tool in guest['tools'] if tool['function']['name'] not in known)
        self.guest_ready = True

    async def ensure_guest(self):
        """Start the deferred computer once. Concurrent callers share one attach task and
        wait until open_guest and guest_catalog finish before running any tool."""
        if self.guest_ready:
            return
        if self.attach_task is None:
            self.attach_task = asyncio.create_task(self._attach_guest())
        await asyncio.shield(self.attach_task)

    async def keep_alive(self):
        """One round trip on a quiet guest channel. A failed one only logs; the next guest
        tool reports a lost channel as before."""
        await self.send(CONTEXT_EXPORT)
        try:
            value = validate_context_exported(await asyncio.wait_for(self.receive_request(), CONTEXT_EXPORT_SECONDS))
            if getattr(self.broker, 'runner_context', False):
                self.broker.context_saved(self.channel, value)
        except (FrameDenied, ProviderDenied, TimeoutError) as exc:
            print(f'guest-keepalive-lost: {type(exc).__name__}: {str(exc)[:120]}', file=sys.stderr, flush=True)

    async def save_context(self):
        """ADR 0243 section 6: a copy for the next turn, before a round can finish the turn. A
        lost copy only starts a computer."""
        self.context_stale = False
        await self.send(CONTEXT_EXPORT)
        try:
            value = await asyncio.wait_for(self.receive_request(), CONTEXT_EXPORT_SECONDS)
            self.broker.context_saved(self.channel, validate_context_exported(value))
        except (FrameDenied, ProviderDenied, TimeoutError) as exc:
            print(f'context-copy-lost: {type(exc).__name__}: {str(exc)[:120]}', file=sys.stderr, flush=True)

    async def close(self):
        if self.observation_binding is not None:
            self.broker.stop_observations(
                self.observation_binding,
                final_sequence=(self.last_observation_sequence if self.final_observation else None),
                channel_lost=not self.final_observation,
                fence_outcome=self.terminal_outcome)
        if self.writer is not None:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except OSError:
                pass

    # --- Host-driven turn loop & callbacks (ADR 0243) ---

    async def respond(self, request, deliver):
        if self.context_stale:
            await self.save_context()
        elif self.guest_ready and asyncio.get_running_loop().time() - self.channel_active > GUEST_KEEPALIVE_SECONDS:
            await self.keep_alive()
        declared = round_declared(request['tools'], self.broker)
        calls, resolved = [], []
        state = {'answer_bytes': 0}

        async def checked(event):
            if (not isinstance(event, dict) or event.get('type') == 'terminal'
                    or event.get('request') != request['request'] or event.get('round') != request['round']):
                raise ProviderDenied('Model event conflicts with its round.')
            validate_host_event(event, declared_tools=declared, answer_bytes=state['answer_bytes'],
                                observed_call_ids=[item[0] for item in calls], observed_calls=calls,
                                resolved_call_ids=resolved, answer_limit=request['answer_bytes'])
            if event['type'] == 'text':
                state['answer_bytes'] += len(event['text'].encode('utf-8'))
            elif event['type'] == 'tool_call':
                calls.append((event['call']['id'], event['call']['name']))
            elif event['type'] == 'tool_result':
                resolved.append(event['result']['tool_call_id'])
            await deliver(event)

        terminal = await self.broker.respond_v2(self.channel, request, deliver=checked)
        if (not isinstance(terminal, dict) or terminal.get('type') != 'terminal'
                or terminal.get('request') != request['request'] or terminal.get('round') != request['round']):
            raise ProviderDenied('Model terminal conflicts with its round.')
        validate_host_event(terminal)
        # The broker's bound limit, not a frame value: the host counts the turn's rounds.
        outcome, limit = terminal['outcome'], self.broker.round_limit
        if ((outcome == 'tool_results_required' and (not calls or request['round'] == limit))
                or (outcome == 'continuation_required' and request['round'] == limit)
                or (outcome == 'round_limit' and (request['round'] != limit or not calls))
                or (outcome not in ('tool_results_required', 'round_limit') and calls)):
            raise ProviderDenied('Model terminal conflicts with observed calls.')
        self.round_state.update(request=request['request'], declared=declared, calls=calls, resolved=resolved)
        return terminal

    def _invoke_host_web_tool(self, call, cancelled):
        if cancelled.is_set():
            return ''
        fn = self.broker.host_web_tool
        if 'cancelled' in inspect.signature(fn).parameters:
            return fn(self.channel, call, cancelled=cancelled)
        return fn(self.channel, call)

    async def _run_host_web_tool(self, call):
        # ADR 0259: the host runs the web tools, so a search starts no computer.
        # Retain ownership of any submitted worker thread through completion on failure or
        # cancellation so no RPC or source publication outlives a failed concurrent batch.
        cancelled = threading.Event()
        work = asyncio.ensure_future(asyncio.to_thread(self._invoke_host_web_tool, call, cancelled))
        try:
            return await asyncio.shield(work)
        except BaseException:
            cancelled.set()
            while not work.done():
                try:
                    await asyncio.shield(work)
                except BaseException:
                    if work.done():
                        break
            raise

    async def run_guest_tool(self, call, round_number, task_id=PARENT_TASK, delegation=None):
        if call['name'] in turn_web_tools(self.broker):
            return await self._run_host_web_tool(call)
        async with self.guest_lock:
            await self.ensure_guest()
            self.context_stale = getattr(self.broker, 'runner_context', False)
            await self.send(build_tool_run(call['id'], call['name'], call['arguments'], round_number=round_number,
                                           task_id=task_id))
            try:
                return await self._tool_outcome(call, round_number, delegation)
            except (ProviderDenied, asyncio.CancelledError):
                # The turn deadline, a stop, cancellation, or a lost authority: stop the call,
                # then propagate. The turn ends either way, so a failed cancel send changes nothing.
                if self.writer is not None and not getattr(self.writer, 'is_closing', lambda: False)():
                    try:
                        await self.send(build_tool_cancel(call['id']))
                    except (ProviderDenied, OSError, TimeoutError, asyncio.CancelledError):
                        pass
                raise

    def _reader_of(self, delegation):
        """The broker that serves a code cell's reads: the turn's, or the delegated child's own (ADR 0230
        slice 9b), whose transcript holds the cell's execute_code call."""
        if delegation is None:
            return self.broker
        child = ((getattr(self.broker, '_delegations', None) or {}).get(delegation) or {}).get('broker')
        if child is None:
            raise ProviderDenied('Delegated tool read is not available.')
        return child

    async def _tool_outcome(self, call, round_number, delegation=None):
        while True:
            frame = await self.receive_request()
            operation = frame.get('operation')
            if operation == 'tool.result':
                try:
                    return validate_tool_result(frame, outstanding=call['id'])['content']
                except FrameDenied:
                    raise ProviderDenied('The computer sent an invalid tool result.') from None
            # Dispatch an extension-registered guest request operation if present.
            answer = None
            if operation not in ('tool.call', 'tool.read'):
                answer = guest_request_handler(operation)
                if answer is None:
                    raise ProviderDenied('Unexpected frame during a tool call.')
            expected_request = (self.child_lanes[delegation]['request']
                                if delegation is not None and delegation in self.child_lanes
                                else self.round_state['request'])
            if frame.get('request') != expected_request or frame.get('round') != round_number:
                raise ProviderDenied('Tool frame conflicts with its round.')
            if answer is not None:
                await self.send(answer(self.broker, self.channel, frame))
            elif operation == 'tool.read':
                await self.send(self._reader_of(delegation).call_programmatic_read(self.channel, frame))
            else:
                await self.serve_tool_call(self.broker, frame, self.round_state['declared'],
                                           [item[0] for item in self.round_state['calls']], self.round_state['calls'],
                                           self.round_state['resolved'])

    def _batchable_host_read(self, target, call):
        if target is None or not all(callable(getattr(target, name, None)) for name in (
                'is_concurrent_read_host_tool', 'prepare_tool_call',
                'execute_prepared_tool_call', 'commit_prepared_tool_call')):
            return False
        called = _called_tool(call)
        if not called or copy_tool(called, self.copies) or needs_guest(called):
            return False
        return bool(target.is_concurrent_read_host_tool(called))

    def host_read_batchable(self, call, *, delegation=None):
        if delegation is None:
            return self._batchable_host_read(self.broker, call)
        child_entry = (getattr(self.broker, '_delegations', None) or {}).get(delegation) or {}
        return self._batchable_host_read(child_entry.get('broker'), call)

    async def run_host_tool(self, call, request):
        # A runner that passes host calls on lets a copy tool stream its file and a whole
        # result reach the workspace; the host records the result either way.
        frame = build_tool_call(request['request'], request['round'], call)
        copying = copy_tool(_called_tool(frame), self.copies)
        # A host tool does not start a computer unless it needs that computer.
        if self.attach is not None and needs_guest(_called_tool(frame)):
            await self.ensure_guest()
        hosted = callable(self.host_called) and self.host_called(_called_tool(frame))
        if not hosted and getattr(self.broker, 'runner_host_calls', False) and (self.writer is not None or copying):
            await self.run_guest_tool(call, request['round'])
            return
        # An older runner cannot: Hermes unwraps tool_call in its own dispatcher.
        if copying:
            raise ProviderDenied('This host-driven turn asks for a feature that is not built yet.')
        await self.serve_tool_call(self.broker, frame, self.round_state['declared'],
                                   [item[0] for item in self.round_state['calls']], self.round_state['calls'],
                                   self.round_state['resolved'], emit=_ignore_event)

    async def run_host_tool_batch(self, calls, request, limit=None):
        frames = [build_tool_call(request['request'], request['round'], call) for call in calls]
        await self.serve_host_read_batch(self.broker, frames, self.round_state['declared'],
                                         [item[0] for item in self.round_state['calls']], self.round_state['calls'],
                                         self.round_state['resolved'], emit=_ignore_event, limit=limit)

    async def run_background(self, call, round_number):
        """ADR 0316 section 3: queue each task of a background delegate_task call as a job."""
        from .model_delegation import background_delegation
        return await asyncio.to_thread(background_delegation, self.broker, self.channel, call, round_number)

    async def respond_child(self, frame):
        events = []

        async def collect(event):
            events.append(event)

        await self.serve_delegated(frame, emit=collect)
        child = (getattr(self.broker, '_delegations', None) or {}).get((frame['call_id'], frame['task'])) or {}
        failure = getattr(child.get('broker'), 'last_failure', None)
        if failure:
            # Exception type and code frames only, as in the worker report; no task or provider text.
            print(f"delegation-failure: round={frame['respond']['round']} type={failure.get('type')} "
                  f"frames={failure.get('frames')}", file=sys.stderr, flush=True)
        calls = [event['call'] for event in events if event.get('type') == 'tool_call']
        results = {event['result']['tool_call_id'] for event in events if event.get('type') == 'tool_result'}
        text = ''.join(event['text'] for event in events if event.get('type') == 'text')
        return events[-1]['outcome'], calls, results, text

    async def run_child_host_tool(self, call_id, index, call, request):
        if self.attach is not None and needs_guest(call['name']):
            async with self.guest_lock:
                await self.ensure_guest()
        frame = build_delegate_tool_frame(call_id, index, build_tool_call(request['request'], request['round'], call))
        if copy_tool(_called_tool(frame['call']), self.copies):
            raise ProviderDenied('This host-driven turn asks for a feature that is not built yet.')
        await self.serve_delegated_tool(frame, emit=_ignore_event)

    async def run_child_host_tool_batch(self, call_id, index, calls, request, limit=None):
        delegate_frames = [
            build_delegate_tool_frame(call_id, index, build_tool_call(request['request'], request['round'], call))
            for call in calls
        ]
        targets = [self.broker.delegated_tool_broker(self.channel, item) for item in delegate_frames]
        target = targets[0]
        if any(item is not target for item in targets):
            raise ProviderDenied('Tool call conflicts with delegated round.')
        lane = self.child_lanes.get((call_id, index))
        inner_frames = [item['call'] for item in delegate_frames]
        if lane is None or any(
                inner['request'] != lane['request'] or inner['round'] != lane['round']
                for inner in inner_frames):
            raise ProviderDenied('Tool call conflicts with delegated round.')
        await self.serve_host_read_batch(target, inner_frames, lane['tools'],
                                         [item[0] for item in lane['calls']], lane['calls'],
                                         lane['resolved'], emit=_ignore_event, limit=limit)

    async def run_note_tool(self, call):
        return self.broker.note_call(self.channel, call['name'], call['arguments'])

    async def run_context_tool(self, call):
        # ADR 0243 section 6: a running computer answers for its own files. A skill that the host
        # holds is not a file on the computer: with the computer on, its skill_view answered "not
        # found" and Haiku 5.5 built the chart without the skill (live run, 2026-11-13).
        if (self.guest_ready and call['name'] != 'skill_view') or not callable(getattr(self.broker, 'context_call', None)):
            return None
        return self.broker.context_call(self.channel, call)

    async def _prepare_catalog(self, turn):
        # A per-turn surface is not in the image's table, so that turn starts its computer now.
        due = getattr(self.broker, 'notes_import_due', None)
        table = getattr(self.broker, 'turn_table', None)
        catalog = (None if self.attach is None else
                   table() if callable(table) else getattr(self.broker, 'deferred_catalog', None))
        if catalog is not None and (callable(due) and due() or any(
                turn.get(name) for name in ('plugins',))):
            catalog = None
        if self.attach is not None and catalog is None:
            self.reader, self.writer = await self.attach()
            await self.open_guest(turn)
        if catalog is None:
            catalog = await self._guest_catalog()
        self.broker.guest_absent = self.writer is None
        self.context_stale = self.writer is not None and getattr(self.broker, 'runner_context', False)
        # The broker checks this table each round, as it checks a guest's request.
        self.catalog = catalog
        self.tools = catalog['tools']
        self.guest_ready = self.writer is not None
        self.broker.ensure_guest = self.ensure_guest
        # ADR 0263: a tool that the host runs itself needs no computer, and a running one stays out of it.
        self.host_called = getattr(self.broker, 'host_mcp_tool', None)
        return due

    async def _import_notes_if_due(self, due):
        if callable(due) and due():
            # ADR 0243 section 5: one copy, before the first round reads the notes.
            await self.send(NOTES_EXPORT)
            try:
                exported = validate_notes_exported(await self.receive_request())
            except FrameDenied:
                raise ProviderDenied('The computer sent invalid notes.') from None
            if exported['complete']:
                self.broker.notes_imported(self.channel, exported['notes'])

    async def _close_guest_turn(self, outcome, *, wait_for_observation=True):
        if not self.guest_ready or self.writer is None or getattr(self.writer, 'is_closing', lambda: False)():
            return outcome  # No computer started or channel already closed.
        await self.send(TURN_CLOSE)
        if wait_for_observation and self.observation_binding is not None:
            try:
                value = await asyncio.wait_for(self.receive(), 2)
                if value.get('operation') != 'model.observation':
                    raise ProviderDenied('Final guest observation is unavailable.')
                self.last_observation_sequence = self.broker.record_observation(self.observation_binding, value)
                self.final_observation = True
            except (ProviderDenied, TimeoutError):
                # The completed turn stands; teardown records the gap.
                pass
        return outcome

    async def drive_turn(self, turn):
        """ADR 0243: the host runs the loop; the guest runs one tool at a time."""
        from .bot_turn_loop import TurnLoop
        self.turn = turn
        due = await self._prepare_catalog(turn)
        await self._import_notes_if_due(due)
        if getattr(self.broker, 'host_delegation', False):
            self.tools = [*self.tools, delegate_task_declaration(
                getattr(self.broker, 'background_jobs', False), getattr(self.broker, 'background_default', False))]
        if callable(getattr(self.broker, 'room_note_tools', None)):
            self.tools = self.broker.room_note_tools(self.tools)
        outcome = None
        succeeded = False
        try:
            outcome = await TurnLoop(
                turn, self.tools, round_limit=self.broker.round_limit,
                respond=self.respond, run_guest_tool=self.run_guest_tool,
                correction_limit=getattr(self.broker, 'correction_limit', None),
                final_continuation=(
                    (lambda round_number: self.broker.is_correction_limit_final(self.channel, round_number))
                    if callable(getattr(self.broker, 'is_correction_limit_final', None)) else None),
                steering_continuation=(
                    (lambda round_number: self.broker.is_steering_continuation(self.channel, round_number))
                    if callable(getattr(self.broker, 'is_steering_continuation', None)) else None),
                run_host_tool=self.run_host_tool, respond_child=self.respond_child,
                run_child_host_tool=self.run_child_host_tool,
                run_host_tool_batch=self.run_host_tool_batch,
                run_child_host_tool_batch=self.run_child_host_tool_batch,
                host_read_batchable=self.host_read_batchable,
                run_todo_tool=self.broker.todo_call if getattr(self.broker, 'todo_call', None) else None,
                run_note_tool=self.run_note_tool if getattr(self.broker, 'host_notes', False) else None,
                host_called=self.host_called,
                run_context_tool=self.run_context_tool,
                resume=getattr(self.broker, 'resume_plan', None),
                run_background=self.run_background if getattr(self.broker, 'background_jobs', False) else None,
                background_default=getattr(self.broker, 'background_default', False),
            ).run()
            succeeded = True
        finally:
            if self.attach_task is not None and not self.attach_task.done():
                self.attach_task.cancel()
                try:
                    await self.attach_task
                except BaseException:
                    pass
            if not succeeded:
                try:
                    await self._close_guest_turn(None, wait_for_observation=False)
                except (Exception, asyncio.CancelledError):
                    pass
        return await self._close_guest_turn(outcome, wait_for_observation=True)


async def serve_turn_v2(reader, writer, broker, channel, *, turn_seconds=TURN_SECONDS, attach=None):
    """Serve one admitted turn across bounded sequential model v2 rounds.

    ADR 0243: with ``attach``, the turn starts with no guest. ``reader`` and
    ``writer`` stay None until the first guest tool awaits ``attach()``.
    """
    session = _TurnV2Session(reader, writer, broker, channel, turn_seconds=turn_seconds, attach=attach)
    try:
        if attach is None:
            turn = await session.open_guest()
        else:
            turn = broker.turn(channel)
            validate_turn_event(turn)
        # ADR 0243 slice 11: the host loop is the only turn path, so a computer with no runner fails closed.
        if turn.get('driver') != 'host':
            raise ProviderDenied('This computer needs the current image.')
        session.terminal_outcome = await session.drive_turn(turn)
        return session.terminal_outcome
    finally:
        # However the turn ended, it waits for no approval any more.
        end_calls = getattr(getattr(broker, 'host_mcp_call', None), 'end', None)
        try:
            if callable(end_calls):
                await asyncio.to_thread(end_calls)  # Its calls wait for the connector service.
        finally:
            await session.close()
