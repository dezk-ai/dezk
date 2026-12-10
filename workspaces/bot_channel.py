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

from guest.hermes.protocol import single_tool_search_call

from .denials import DiagnosticDenied
from .firecracker import ProviderDenied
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


async def serve_turn_v2(reader, writer, broker, channel, *, turn_seconds=TURN_SECONDS, attach=None):
    """Serve one admitted turn across bounded sequential model v2 rounds.

    ADR 0243: with ``attach``, the turn starts with no guest. ``reader`` and
    ``writer`` stay None until the first guest tool awaits ``attach()``.
    """
    turn_deadline = asyncio.get_running_loop().time() + turn_seconds
    copies = copy_steps()
    channel_active = asyncio.get_running_loop().time()  # The last frame either way.
    observation_binding = None
    final_observation = False
    last_observation_sequence = None
    terminal_outcome = None
    pending_bytes = bytearray()
    # ADR 0230: the latest round of each delegated child that awaits tool results.
    child_lanes = {}
    async def send(value, *, maximum=MAX_FRAME_BYTES):
        nonlocal channel_active
        try:
            raw = json.dumps(value, sort_keys=True, separators=(',', ':'),
                             ensure_ascii=False, allow_nan=False).encode('utf-8')
        except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
            raise ProviderDenied('Guest response framing denied.') from exc
        if not raw or len(raw) > maximum:
            raise ProviderDenied('Guest response frame exceeded limit.')
        try:
            writer.write(raw + b'\n')
            await asyncio.wait_for(writer.drain(), 2)
        except ConnectionError as exc:
            # One closed line for a lost channel; it holds no frame content.
            quiet = asyncio.get_running_loop().time() - channel_active
            print(f'guest-channel-lost: {type(exc).__name__} quiet_seconds={quiet:.0f} peer_closed={reader.at_eof()}',
                  file=sys.stderr, flush=True)
            raise ProviderDenied('The computer connection was lost.') from exc
        channel_active = asyncio.get_running_loop().time()

    async def read_frame(maximum=MAX_FRAME_BYTES):
        nonlocal channel_active
        while True:
            newline = pending_bytes.find(b'\n')
            if newline >= 0:
                raw = bytes(pending_bytes[:newline])
                del pending_bytes[:newline + 1]
                if len(raw) > maximum:
                    raise ProviderDenied('Guest request framing denied.')
                return raw
            if len(pending_bytes) > maximum:
                raise ProviderDenied('Guest request framing denied.')
            remaining = turn_deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise ProviderDenied('Guest turn deadline expired.')
            try:
                chunk = await asyncio.wait_for(
                    reader.read(min(65536 if maximum > MAX_FRAME_BYTES else 4096,
                                    maximum + 1 - len(pending_bytes))),
                    min(AUTHORITY_CHECK_SECONDS, remaining))
            except TimeoutError:
                broker.check(channel)
                continue
            if not chunk:
                raise ProviderDenied('Guest disconnected before the next request.')
            pending_bytes.extend(chunk)
            channel_active = asyncio.get_running_loop().time()

    async def receive():
        value = decode_v2(await read_frame())
        copying = (value.get('operation') == 'tool.call'
                   and (copy_tool(_called_tool(value), copies) or value.get('result_files') == 1))
        # ADR 0243: a runner sends its catalog right after the acknowledgement, so the two can coalesce.
        ready = value.get('operation') == 'catalog.ready'
        if value.get('operation') != 'model.observation' and pending_bytes and not copying and not ready:
            raise ProviderDenied('Guest request framing denied.')
        return value

    async def receive_copy(request, shape=None):
        """Read and validate one guest copy frame for ``request`` using default or supplied ``shape``."""
        raw = await read_frame(6_000_000)
        def unique(pairs):
            result = {}
            for key, item in pairs:
                if key in result:
                    raise ValueError('Duplicate copy field.')
                result[key] = item
            return result
        try:
            value = json.loads(raw, object_pairs_hook=unique,
                               parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
            raise ProviderDenied('Invalid guest copy frame.') from exc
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

    async def receive_room_skill(request):
        """ADR 0292: one guest frame of a room.skill.run, read with the copy frame bound."""
        raw = await read_frame(6_000_000)
        def unique(pairs):
            result = {}
            for key, item in pairs:
                if key in result:
                    raise ValueError('Duplicate room skill field.')
                result[key] = item
            return result
        try:
            value = json.loads(raw, object_pairs_hook=unique,
                               parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
            raise ProviderDenied('Invalid guest room skill frame.') from exc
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

    async def receive_result_file(request, transfer):
        """One guest frame of a host-offered result file (ADR 0129)."""
        raw = await read_frame()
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

    async def offer_result_file(request, result_file):
        """Offer a truncated read's whole result to the guest as a workspace
        file; the guest pulls it in pieces. Returns the relative path the
        guest saved it at, or False when it did not."""
        from .model_broker import RESULT_FILE_DIRECTORY
        data, name = result_file['data'], result_file['name']
        transfer = str(uuid4())
        common = {'schema': 1, 'request': request['request'], 'round': request['round'],
                  'call_id': request['call_id']}
        await send({'operation': 'tool.result_file.offer', **common, 'transfer': transfer, 'name': name,
                    'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
        sent = 0
        while True:
            stage, frame = await receive_result_file(request, transfer)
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
            await send({'operation': 'tool.result_file.data', **common, 'transfer': transfer, 'offset': offset,
                        'data': base64.b64encode(piece).decode('ascii'),
                        'sha256': hashlib.sha256(piece).hexdigest(), 'eof': sent == len(data)},
                       maximum=2 * RESULT_FILE_CHUNK)

    async def serve_delegated(frame, emit=None):
        """ADR 0230: one child round, under its own request and round."""
        inner = frame.get('respond') if isinstance(frame.get('respond'), dict) else {}
        child_request, child_round = inner.get('request'), inner.get('round')
        child_tools = list(inner.get('tools', [])) if isinstance(inner.get('tools'), list) else []
        child_bytes, child_calls, child_resolved = 0, [], []
        key = (frame.get('call_id'), frame.get('task'))
        child_lanes.pop(key, None)

        def child_declared():
            # Slice 9b: the child broker's own host table is declared too, as for the parent.
            state = (getattr(broker, '_delegations', None) or {}).get(key) or {}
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
            await (emit or send)(event)

        terminal = await broker.respond_delegated(channel, frame, deliver=deliver_child)
        if (not isinstance(terminal, dict) or terminal.get('type') != 'terminal'
                or terminal.get('request') != child_request or terminal.get('round') != child_round):
            raise ProviderDenied('Model terminal conflicts with delegated round.')
        validate_host_event(terminal)
        if (terminal['outcome'] in ('tool_results_required', 'round_limit')) != bool(child_calls):
            raise ProviderDenied('Model terminal conflicts with observed calls.')
        if terminal['outcome'] == 'tool_results_required':
            child_lanes[key] = {'request': child_request, 'round': child_round, 'tools': child_declared(),
                                'calls': child_calls, 'resolved': child_resolved}
        await (emit or send)(terminal)

    async def serve_delegated_tool(frame, emit=None):
        """ADR 0230: one child's host tool call, served by the child's broker
        under the child's latest round; its result goes to that child only."""
        target = broker.delegated_tool_broker(channel, frame)
        lane = child_lanes.get((frame['call_id'], frame['task']))
        inner = frame['call']
        if lane is None or inner['request'] != lane['request'] or inner['round'] != lane['round']:
            raise ProviderDenied('Tool call conflicts with delegated round.')
        await serve_tool_call(target, inner, lane['tools'], [item[0] for item in lane['calls']],
                              lane['calls'], lane['resolved'], emit=emit)

    async def serve_tool_call(target, request, declared_tools, observed_call_ids, observed_calls,
                              resolved_call_ids, emit=None):
        """Serve one guest-called host tool of ``target``'s latest round (the turn's broker, or a
        delegated child's broker under ADR 0230 slice 9b) and send its result."""
        request_id, round_number = request['request'], request['round']
        called = _called_tool(request)
        kind, frames = copies.get(called, (None, None))
        copy_call = called in ('file.show', 'vision_analyze') or kind is not None and frames is None
        if called == 'room.skill.run':
            # ADR 0292: the guest pulls the helper and the files, runs the helper, and streams the
            # changed files back; the host answers each step, then sends the run's summary as the result.
            while True:
                stage, payload = await receive_room_skill(request)
                result = target.room_skill_step(channel, request, stage, payload)
                if result['final']:
                    break
                operation = ('meta' if stage == 'begin' else 'data' if stage == 'chunk' else 'ack')
                await send({'operation': 'tool.room_skill.' + operation, 'schema': 1,
                            'request': request_id, 'round': round_number, 'call_id': request['call_id'],
                            **{key: value for key, value in result.items() if key != 'final'}},
                           maximum=6_000_000 if stage == 'chunk' else MAX_FRAME_BYTES)
        if copy_call:
            while True:
                stage, payload = await receive_copy(request)
                result = (target.file_show_step(channel, request, stage, payload) if called in ('file.show', 'vision_analyze')
                          else target.guest_file_step(channel, request, stage, payload, kind))
                if result['final']:
                    break
                await send({'operation': 'tool.copy.ack', 'schema': 1,
                            'request': request_id, 'round': round_number,
                            'call_id': request['call_id'],
                            'transfer': payload['transfer'],
                            'next_offset': result['next_offset']})
        if kind is not None and not copy_call:
            # Tool step with a custom frame loop; drive it until the broker step returns final.
            await frames(request, receive=lambda shape: receive_copy(request, shape),
                         step=lambda stage, payload: target.guest_file_step(channel, request, stage, payload, kind),
                         send=send, frame_bytes=MAX_FRAME_BYTES)
        stage_call = getattr(target, 'stage_tool_call', None)
        if request.get('result_files') == 1 and callable(stage_call):
            staged = stage_call(channel, request)
            if staged.get('type') == 'tool_result':
                event = staged  # a replayed durable result
            else:
                saved = (await offer_result_file(request, staged['result_file'])
                         if staged.get('result_file') is not None else None)
                event = target.finish_tool_call(channel, request, staged, saved)
        else:
            event = target.call_tool(channel, request)
        validate_host_event(
            event, declared_tools=declared_tools, observed_call_ids=observed_call_ids,
            observed_calls=observed_calls, resolved_call_ids=resolved_call_ids)
        if (event.get('type') != 'tool_result' or event.get('request') != request_id
                or event.get('round') != round_number):
            raise ProviderDenied('Tool result conflicts with guest round.')
        resolved_call_ids.append(event['result']['tool_call_id'])
        await (emit or send)(event)

    async def serve_host_read_batch(target, frames, declared_tools, observed_call_ids, observed_calls,
                                    resolved_call_ids, emit=None, limit=None):
        """Prepare a batch of read-only host tools serially, execute their RPCs concurrently with
        shielded thread ownership on cancellation/error, and commit durable results in call order.
        A mixed read batch passes its own limit, which its other read calls share."""
        from .bot_turn_loop import MAX_CONCURRENT_READ_CALLS
        prepared = [(frame, target.prepare_tool_call(channel, frame)) for frame in frames]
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
                event = target.commit_prepared_tool_call(channel, frame, item, executed_by_index[idx])
            validate_host_event(
                event, declared_tools=declared_tools, observed_call_ids=observed_call_ids,
                observed_calls=observed_calls, resolved_call_ids=resolved_call_ids)
            if (event.get('type') != 'tool_result' or event.get('request') != request_id
                    or event.get('round') != round_number):
                raise ProviderDenied('Tool result conflicts with guest round.')
            resolved_call_ids.append(event['result']['tool_call_id'])
            await (emit or send)(event)

    async def receive_request():
        """Consume identity-free guest observations before the next request."""
        nonlocal last_observation_sequence
        while True:
            value = await receive()
            if value.get('operation') != 'model.observation':
                return value
            if observation_binding is None:
                raise ProviderDenied('Guest observations are unavailable.')
            last_observation_sequence = broker.record_observation(
                observation_binding, value)

    async def drive_turn(turn):
        """ADR 0243: the host runs the loop; the guest runs one tool at a time."""
        nonlocal final_observation, last_observation_sequence
        from guest.hermes.protocol import (
            DELEGATE_TASK_HOST_TOOLS_DECLARATION, build_delegate_tool_frame, build_tool_call,
        )
        from guest.hermes.tool_frames import (
            CONTEXT_EXPORT, NOTES_EXPORT, PARENT_TASK, FrameDenied, TURN_CLOSE, build_tool_cancel,
            validate_context_exported, validate_notes_exported, build_tool_run, validate_tool_catalog, validate_tool_result,
        )
        from .bot_turn_loop import TurnLoop

        nonlocal reader, writer
        round_state = {}
        # Concurrent delegated subtasks overlap provider and host tool I/O, while serializing
        # frames over the single guest vsock stream.
        guest_lock = asyncio.Lock()

        async def guest_catalog():
            try:
                return validate_tool_catalog(await receive_request())
            except FrameDenied:
                raise ProviderDenied('The computer sent an invalid tool catalog.') from None

        # A per-turn surface is not in the image's table, so that turn starts its computer now.
        due = getattr(broker, 'notes_import_due', None)
        table = getattr(broker, 'turn_table', None)
        catalog = None if attach is None else table() if callable(table) else getattr(broker, 'deferred_catalog', None)
        if catalog is not None and (callable(due) and due() or any(
                turn.get(name) for name in ('plugins',))):
            catalog = None
        if attach is not None and catalog is None:
            reader, writer = await attach()
            await open_guest(turn)
        if catalog is None:
            catalog = await guest_catalog()
        broker.guest_absent = writer is None
        context_stale = writer is not None and getattr(broker, 'runner_context', False)
        # The broker checks this table each round, as it checks a guest's request.
        tools = catalog['tools']

        attach_task = None
        guest_ready = writer is not None

        async def _attach_guest():
            nonlocal reader, writer, guest_ready
            reader, writer = await attach()
            broker.guest_absent = False
            await open_guest(turn)
            guest = await guest_catalog()
            from .image_tool_catalog import image_tools, table_difference
            difference = table_difference(catalog['tools'], guest['tools'])
            if image_tools(guest['tools']) != image_tools(catalog['tools']):
                print(f'catalog-image-tools-differ: {json.dumps(difference)}', file=sys.stderr, flush=True)
                raise ProviderDenied('The computer sent a different tool catalog.')
            if guest['sha256'] != catalog['sha256']:
                print(f'catalog-per-turn-tools-differ: {json.dumps(difference)}', file=sys.stderr, flush=True)
            # A tool only this computer has, such as a local MCP tool, joins the later rounds.
            known = {tool['function']['name'] for tool in tools}
            tools.extend(tool for tool in guest['tools'] if tool['function']['name'] not in known)
            guest_ready = True

        async def ensure_guest():
            """Start the deferred computer once. Concurrent callers share one attach task and
            wait until open_guest and guest_catalog finish before running any tool."""
            nonlocal attach_task
            if guest_ready:
                return
            if attach_task is None:
                attach_task = asyncio.create_task(_attach_guest())
            await asyncio.shield(attach_task)

        broker.ensure_guest = ensure_guest

        async def keep_alive():
            """One round trip on a quiet guest channel. A failed one only logs; the next guest
            tool reports a lost channel as before."""
            await send(CONTEXT_EXPORT)
            try:
                value = validate_context_exported(await asyncio.wait_for(receive_request(), CONTEXT_EXPORT_SECONDS))
                if getattr(broker, 'runner_context', False):
                    broker.context_saved(channel, value)
            except (FrameDenied, ProviderDenied, TimeoutError) as exc:
                print(f'guest-keepalive-lost: {type(exc).__name__}: {str(exc)[:120]}', file=sys.stderr, flush=True)

        async def respond(request, deliver):
            if context_stale:
                await save_context()
            elif guest_ready and asyncio.get_running_loop().time() - channel_active > GUEST_KEEPALIVE_SECONDS:
                await keep_alive()
            declared = round_declared(request['tools'], broker)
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

            terminal = await broker.respond_v2(channel, request, deliver=checked)
            if (not isinstance(terminal, dict) or terminal.get('type') != 'terminal'
                    or terminal.get('request') != request['request'] or terminal.get('round') != request['round']):
                raise ProviderDenied('Model terminal conflicts with its round.')
            validate_host_event(terminal)
            # The broker's bound limit, not a frame value: the host counts the turn's rounds.
            outcome, limit = terminal['outcome'], broker.round_limit
            if ((outcome == 'tool_results_required' and (not calls or request['round'] == limit))
                    or (outcome == 'continuation_required' and request['round'] == limit)
                    or (outcome == 'round_limit' and (request['round'] != limit or not calls))
                    or (outcome not in ('tool_results_required', 'round_limit') and calls)):
                raise ProviderDenied('Model terminal conflicts with observed calls.')
            round_state.update(request=request['request'], declared=declared, calls=calls, resolved=resolved)
            return terminal

        async def save_context():
            """ADR 0243 section 6: a copy for the next turn, before a round can finish the turn. A
            lost copy only starts a computer."""
            nonlocal context_stale
            context_stale = False
            await send(CONTEXT_EXPORT)
            try:
                value = await asyncio.wait_for(receive_request(), CONTEXT_EXPORT_SECONDS)
                broker.context_saved(channel, validate_context_exported(value))
            except (FrameDenied, ProviderDenied, TimeoutError) as exc:
                print(f'context-copy-lost: {type(exc).__name__}: {str(exc)[:120]}', file=sys.stderr, flush=True)

        def _invoke_host_web_tool(call, cancelled):
            if cancelled.is_set():
                return ''
            fn = broker.host_web_tool
            if 'cancelled' in inspect.signature(fn).parameters:
                return fn(channel, call, cancelled=cancelled)
            return fn(channel, call)

        async def run_guest_tool(call, round_number, task_id=PARENT_TASK, delegation=None):
            nonlocal context_stale
            # ADR 0259: the host runs the web tools, so a search starts no computer.
            # Retain ownership of any submitted worker thread through completion on failure or
            # cancellation so no RPC or source publication outlives a failed concurrent batch.
            if call['name'] in turn_web_tools(broker):
                cancelled = threading.Event()
                work = asyncio.ensure_future(asyncio.to_thread(_invoke_host_web_tool, call, cancelled))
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
            async with guest_lock:
                await ensure_guest()
                context_stale = getattr(broker, 'runner_context', False)
                await send(build_tool_run(call['id'], call['name'], call['arguments'], round_number=round_number,
                                          task_id=task_id))
                try:
                    return await tool_outcome(call, round_number, delegation)
                except ProviderDenied:
                    # The turn deadline, a stop, or a lost authority: stop the call, then fail the turn.
                    # The turn ends either way, so a failed send changes nothing.
                    try:
                        await send(build_tool_cancel(call['id']))
                    except (ProviderDenied, OSError, TimeoutError):
                        pass
                    raise

        def reader_of(delegation):
            """The broker that serves a code cell's reads: the turn's, or the delegated child's own (ADR 0230
            slice 9b), whose transcript holds the cell's execute_code call."""
            if delegation is None:
                return broker
            child = ((getattr(broker, '_delegations', None) or {}).get(delegation) or {}).get('broker')
            if child is None:
                raise ProviderDenied('Delegated tool read is not available.')
            return child

        async def tool_outcome(call, round_number, delegation=None):
            while True:
                frame = await receive_request()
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
                expected_request = (child_lanes[delegation]['request']
                                    if delegation is not None and delegation in child_lanes
                                    else round_state['request'])
                if frame.get('request') != expected_request or frame.get('round') != round_number:
                    raise ProviderDenied('Tool frame conflicts with its round.')
                if answer is not None:
                    await send(answer(broker, channel, frame))
                elif operation == 'tool.read':
                    await send(reader_of(delegation).call_programmatic_read(channel, frame))
                else:
                    await serve_tool_call(broker, frame, round_state['declared'],
                                          [item[0] for item in round_state['calls']], round_state['calls'],
                                          round_state['resolved'])

        # ADR 0263: a tool that the host runs itself needs no computer, and a running one stays out of it.
        host_called = getattr(broker, 'host_mcp_tool', None)

        def _batchable_host_read(target, call, *, child=False):
            if target is None or not all(callable(getattr(target, name, None)) for name in (
                    'is_concurrent_read_host_tool', 'prepare_tool_call',
                    'execute_prepared_tool_call', 'commit_prepared_tool_call')):
                return False
            called = _called_tool(call)
            if not called or copy_tool(called, copies) or needs_guest(called):
                return False
            return bool(target.is_concurrent_read_host_tool(called))

        def host_read_batchable(call, *, delegation=None):
            if delegation is None:
                return _batchable_host_read(broker, call)
            child_entry = (getattr(broker, '_delegations', None) or {}).get(delegation) or {}
            return _batchable_host_read(child_entry.get('broker'), call, child=True)

        async def run_host_tool(call, request):
            # A runner that passes host calls on lets a copy tool stream its file and a whole
            # result reach the workspace; the host records the result either way.
            frame = build_tool_call(request['request'], request['round'], call)
            copying = copy_tool(_called_tool(frame), copies)
            # A host tool does not start a computer unless it needs that computer.
            if attach is not None and needs_guest(_called_tool(frame)):
                await ensure_guest()
            hosted = callable(host_called) and host_called(_called_tool(frame))
            if not hosted and getattr(broker, 'runner_host_calls', False) and (writer is not None or copying):
                await run_guest_tool(call, request['round'])
                return
            # An older runner cannot: Hermes unwraps tool_call in its own dispatcher.
            if copying:
                raise ProviderDenied('This host-driven turn asks for a feature that is not built yet.')
            await serve_tool_call(broker, frame, round_state['declared'],
                                  [item[0] for item in round_state['calls']], round_state['calls'],
                                  round_state['resolved'], emit=ignore_event)

        async def run_host_tool_batch(calls, request, limit=None):
            frames = [build_tool_call(request['request'], request['round'], call) for call in calls]
            await serve_host_read_batch(broker, frames, round_state['declared'],
                                        [item[0] for item in round_state['calls']], round_state['calls'],
                                        round_state['resolved'], emit=ignore_event, limit=limit)

        async def ignore_event(_event):
            return None

        async def respond_child(frame):
            events = []

            async def collect(event):
                events.append(event)

            await serve_delegated(frame, emit=collect)
            child = (getattr(broker, '_delegations', None) or {}).get((frame['call_id'], frame['task'])) or {}
            failure = getattr(child.get('broker'), 'last_failure', None)
            if failure:
                # Exception type and code frames only, as in the worker report; no task or provider text.
                print(f"delegation-failure: round={frame['respond']['round']} type={failure.get('type')} "
                      f"frames={failure.get('frames')}", file=sys.stderr, flush=True)
            calls = [event['call'] for event in events if event.get('type') == 'tool_call']
            results = {event['result']['tool_call_id'] for event in events if event.get('type') == 'tool_result'}
            text = ''.join(event['text'] for event in events if event.get('type') == 'text')
            return events[-1]['outcome'], calls, results, text

        async def run_child_host_tool(call_id, index, call, request):
            if attach is not None and needs_guest(call['name']):
                async with guest_lock:
                    await ensure_guest()
            frame = build_delegate_tool_frame(call_id, index, build_tool_call(request['request'], request['round'], call))
            if copy_tool(_called_tool(frame['call']), copies):
                raise ProviderDenied('This host-driven turn asks for a feature that is not built yet.')
            await serve_delegated_tool(frame, emit=ignore_event)

        async def run_child_host_tool_batch(call_id, index, calls, request, limit=None):
            delegate_frames = [
                build_delegate_tool_frame(call_id, index, build_tool_call(request['request'], request['round'], call))
                for call in calls
            ]
            targets = [broker.delegated_tool_broker(channel, item) for item in delegate_frames]
            target = targets[0]
            if any(item is not target for item in targets):
                raise ProviderDenied('Tool call conflicts with delegated round.')
            lane = child_lanes.get((call_id, index))
            inner_frames = [item['call'] for item in delegate_frames]
            if lane is None or any(
                    inner['request'] != lane['request'] or inner['round'] != lane['round']
                    for inner in inner_frames):
                raise ProviderDenied('Tool call conflicts with delegated round.')
            await serve_host_read_batch(target, inner_frames, lane['tools'],
                                        [item[0] for item in lane['calls']], lane['calls'],
                                        lane['resolved'], emit=ignore_event, limit=limit)

        async def run_note_tool(call):
            return broker.note_call(channel, call['name'], call['arguments'])

        async def run_context_tool(call):
            # ADR 0243 section 6: a running computer answers for its own files. A skill that the host
            # holds is not a file on the computer: with the computer on, its skill_view answered "not
            # found" and Haiku 5.5 built the chart without the skill (live run, 2026-11-13).
            if (guest_ready and call['name'] != 'skill_view') or not callable(getattr(broker, 'context_call', None)):
                return None
            return broker.context_call(channel, call)

        if callable(due) and due():
            # ADR 0243 section 5: one copy, before the first round reads the notes.
            await send(NOTES_EXPORT)
            try:
                exported = validate_notes_exported(await receive_request())
            except FrameDenied:
                raise ProviderDenied('The computer sent invalid notes.') from None
            if exported['complete']:
                broker.notes_imported(channel, exported['notes'])

        if getattr(broker, 'host_delegation', False):
            tools = [*tools, DELEGATE_TASK_HOST_TOOLS_DECLARATION]
        if callable(getattr(broker, 'room_note_tools', None)):
            tools = broker.room_note_tools(tools)
        try:
            outcome = await TurnLoop(turn, tools, round_limit=broker.round_limit, respond=respond, run_guest_tool=run_guest_tool,
                                     correction_limit=getattr(broker, 'correction_limit', None),
                                     final_continuation=(
                                         (lambda round_number: broker.is_correction_limit_final(channel, round_number))
                                         if callable(getattr(broker, 'is_correction_limit_final', None)) else None),
                                     run_host_tool=run_host_tool, respond_child=respond_child,
                                     run_child_host_tool=run_child_host_tool,
                                     run_host_tool_batch=run_host_tool_batch,
                                     run_child_host_tool_batch=run_child_host_tool_batch,
                                     host_read_batchable=host_read_batchable,
                                     run_todo_tool=broker.todo_call if getattr(broker, 'todo_call', None) else None,
                                     run_note_tool=run_note_tool if getattr(broker, 'host_notes', False) else None,
                                     host_called=host_called,
                                     run_context_tool=run_context_tool).run()
        finally:
            if attach_task is not None and not attach_task.done():
                attach_task.cancel()
                try:
                    await attach_task
                except BaseException:
                    pass
        if not guest_ready:
            return outcome  # No computer started, so nothing observed this turn.
        await send(TURN_CLOSE)
        if observation_binding is not None:
            try:
                value = await asyncio.wait_for(receive(), 2)
                if value.get('operation') != 'model.observation':
                    raise ProviderDenied('Final guest observation is unavailable.')
                last_observation_sequence = broker.record_observation(observation_binding, value)
                final_observation = True
            except (ProviderDenied, TimeoutError):
                # The completed turn stands; teardown records the gap.
                pass
        return outcome

    async def open_guest(turn=None):
        """Open the guest's part of the turn: observations, turn event, plugin files."""
        nonlocal observation_binding
        begin_observations = getattr(broker, 'begin_observations', None)
        if begin_observations is not None:
            observation_binding = begin_observations(channel)
        if turn is None:
            turn = broker.turn(channel)
        if observation_binding is not None:
            turn = {**turn, 'observation_sequence_start': observation_binding['next_sequence']}
        validate_turn_event(turn)
        await send(turn)
        if turn['schema'] == 2:
            from guest.hermes.catalog import acknowledgement
            from .tool_catalog import CatalogDenied
            try:
                ready = await asyncio.wait_for(receive(), CATALOG_READY_SECONDS)
            except (TimeoutError, ProviderDenied):
                raise CatalogDenied('catalog-version-mismatch') from None
            if ready != acknowledgement(turn['catalog']) or type(ready.get('schema')) is not int:
                raise CatalogDenied('catalog-version-mismatch')
        # ADR 0096: one frame of files per offered company plugin, in the turn's order.
        plugin_frames = getattr(broker, 'plugin_frames', None)
        frames = plugin_frames() if callable(plugin_frames) else []
        if len(frames) != len(turn.get('plugins', [])):
            raise ProviderDenied('Company plugin frames conflict with the turn.')
        for frame, entry in zip(frames, turn.get('plugins', [])):
            await send(validate_plugin_frame(frame, entry))
        return turn

    try:
        if attach is None:
            turn = await open_guest()
        else:
            turn = broker.turn(channel)
            validate_turn_event(turn)
        # ADR 0243 slice 11: the host loop is the only turn path, so a computer with no runner fails closed.
        if turn.get('driver') != 'host':
            raise ProviderDenied('This computer needs the current image.')
        terminal_outcome = await drive_turn(turn)
        return terminal_outcome
    finally:
        if observation_binding is not None:
            broker.stop_observations(
                observation_binding,
                final_sequence=(last_observation_sequence if final_observation else None),
                channel_lost=not final_observation,
                fence_outcome=terminal_outcome)
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
