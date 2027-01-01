"""The Ollama wire protocol of a registered `ollama` endpoint (ADR 0022, ADR 0076).

ADR 0200 removed the platform's own Ollama residents and their pins. This
module keeps the profile request shape, the stream decoder, the closed
transport and the host model gate that a registered `ollama` endpoint uses;
`model_endpoint_transport` binds them to the registered server and model.

Metadata and quotas are application guards. The model service is trusted.
This module does not grant guest access to host networking or qualify isolation.
"""
import fcntl
import asyncio
import hashlib
import json
import time
import os
from copy import deepcopy
from pathlib import Path
import stat
from typing import Protocol
from uuid import UUID, uuid5

import aiohttp

from .model_performance_timing import decoded_output, producer_event
from .async_host_gate import async_gate, gate_completion, gate_value

from .conversations import bounded_text
from .chat_phase_timing import PhaseTimeline
from .denials import DiagnosticDenied, metadata_refusal, model_preflight_denied
from .errors import ProviderDenied
from .identifiers import DuplicateKeyError, strict_loads
from .model_broker import ModelNotAttempted
from .model_protocol import (
    MAX_ANSWER_BYTES, MAX_ARGUMENT_BYTES, MAX_CONTEXT_MESSAGES, MAX_RUN_SECONDS, MAX_TOOL_CALLS, NAME, encode_context,
    validate_request,
)

# The Ollama server version a registered endpoint's preflight requires.
VERSION = '0.32.13'
FRAME_LIMIT = 65536
STREAM_LIMIT = 2 * 1024 * 1024
_STREAM_END = object()
TOOL_CALL_NAMESPACE = UUID('e622451d-33ae-44d6-b756-ff18f635c83d')
PROFILE_VALIDATION_REQUEST = '00000000-0000-0000-0000-000000000000'


def decode(raw):
    try:
        value = strict_loads(raw)
        if not isinstance(value, dict):
            raise ValueError
        return value
    except DuplicateKeyError:
        raise ProviderDenied('Duplicate model field.') from None
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ProviderDenied('Malformed model frame.') from exc


def tool_context_bound(rendered, items):
    """The input reservation for a tool-carrying request: half the JSON bytes,
    plus a renderer allowance per message and declaration.

    Byte-BPE tokens are two bytes or more for every script this profile
    carries (English about four, CJK about three), so half the bytes stays
    above the count the provider reports. The earlier reservation counted
    every byte as a token and 1024 per item, which refused a seventeen-tool
    turn on a long conversation at a 65536 context while the prompt was a
    few thousand tokens (2026-09-18); the transport now also refuses a round
    the provider reports as filling its context (``truncation_suspected``).
    """
    return (len(rendered) + 1) // 2 + 64 * items


def truncation_suspected(usage, context_length):
    """Ollama drops the oldest prompt tokens silently when a prompt exceeds
    ``num_ctx``; a round whose reported input and output fill the context is
    refused rather than recorded as the model having read everything."""
    return usage['input_tokens'] + usage['output_tokens'] >= context_length


class OllamaProfileV2:
    """The tool-capable v2 request shape of the Ollama chat API.

    A registered endpoint's profile (`model_endpoint_transport`) names the
    model, its version and its context and output bounds."""

    units = 'tokens'

    def __init__(self, model, *, version, context_tokens, max_output_tokens):
        if (not isinstance(model, str) or not 1 <= len(model) <= 128 or not isinstance(version, str)
                or type(context_tokens) is not int or type(max_output_tokens) is not int
                or not 0 < max_output_tokens < context_tokens):
            raise ProviderDenied('Invalid Ollama model profile.')
        self.model, self.version = model, version
        self.context_tokens, self.max_output_tokens = context_tokens, max_output_tokens

    def charge(self, usage):
        return usage['input_tokens'] + usage['output_tokens']

    def request(self, context, *, allow_tools=True):
        if type(allow_tools) is not bool:
            raise ProviderDenied('Invalid host tool choice.')
        if (not isinstance(context, dict)
                or set(context) != {'instructions', 'messages', 'tools'}):
            raise ProviderDenied('Invalid v2 local model context.')
        encode_context(context)
        bounded_text(context['instructions'], 65536)
        messages, tools = context['messages'], context['tools']
        validate_request({
            'operation': 'model.respond', 'schema': 2,
            'request': PROFILE_VALIDATION_REQUEST, 'round': 1,
            'segment': [], 'tools': tools,
        })
        if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_CONTEXT_MESSAGES:
            raise ProviderDenied('Invalid v2 local model message count.')
        names = {item['function']['name'] for item in tools}
        outstanding, open_calls = {}, None
        provider_messages = []
        for message in messages:
            if not isinstance(message, dict):
                raise ProviderDenied('Unsupported v2 local model transcript record.')
            role = message.get('role')
            is_tool_call = (
                role == 'assistant' and set(message) == {'role', 'tool_calls'})
            if outstanding and role != 'tool' and not is_tool_call:
                raise ProviderDenied('A v2 local model tool call is missing its result.')
            if role in ('user', 'assistant') and set(message) == {'role', 'content'}:
                bounded_text(message['content'], 65536)
                previous = provider_messages[-1] if provider_messages else None
                if (role == 'assistant' and previous is not None
                        and previous.get('role') == 'assistant'
                        and set(previous) == {'role', 'content'}):
                    # The transcript records each streamed delta as its own
                    # assistant record; rendered as separate assistant turns, that
                    # history teaches the model to answer in fragments and stop.
                    # One provider message per assistant turn, bounded as a whole.
                    previous['content'] += message['content']
                    bounded_text(previous['content'], 65536)
                else:
                    provider_messages.append(dict(message))
            elif role == 'assistant' and set(message) == {'role', 'tool_calls'}:
                calls = message['tool_calls']
                if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_TOOL_CALLS:
                    raise ProviderDenied('Invalid v2 local model tool-call history.')
                copied, pending = [], bool(outstanding)
                for call in calls:
                    if (not isinstance(call, dict)
                            or set(call) != {'id', 'type', 'function'}
                            or call.get('type') != 'function'):
                        raise ProviderDenied('Invalid v2 local model tool-call history.')
                    try:
                        call_id = str(UUID(call['id']))
                    except (KeyError, ValueError, TypeError, AttributeError):
                        raise ProviderDenied(
                            'Invalid v2 local model tool-call history.') from None
                    function = call['function']
                    if (call_id != call['id'] or not isinstance(function, dict)
                            or set(function) != {'name', 'arguments'}
                            or function.get('name') not in names
                            or not isinstance(function.get('arguments'), dict)
                            or call_id in outstanding):
                        raise ProviderDenied('Invalid v2 local model tool-call history.')
                    raw_arguments = json.dumps(
                        function['arguments'], sort_keys=True, separators=(',', ':'),
                        ensure_ascii=False, allow_nan=False).encode()
                    if len(raw_arguments) > MAX_ARGUMENT_BYTES:
                        raise ProviderDenied('Invalid v2 local model tool-call history.')
                    outstanding[call_id] = function['name']
                    copied.append({
                        'function': {
                            'name': function['name'],
                            'arguments': deepcopy(function['arguments']),
                        },
                    })
                if (provider_messages and provider_messages[-1].get('role') == 'assistant'
                        and set(provider_messages[-1]) == {'role', 'tool_calls'}):
                    provider_messages[-1]['tool_calls'].extend(copied)
                elif pending and provider_messages and provider_messages[-1].get('role') == 'tool':
                    # Every call of a round precedes its results (iteration 514).
                    open_calls['tool_calls'].extend(copied)
                else:
                    open_calls = {'role': 'assistant', 'tool_calls': copied}
                    provider_messages.append(open_calls)
            elif role == 'tool' and set(message) == {
                    'role', 'tool_call_id', 'name', 'content'}:
                call_id = message.get('tool_call_id')
                if outstanding.pop(call_id, None) != message.get('name'):
                    raise ProviderDenied('Invalid v2 local model tool-result history.')
                bounded_text(message['content'], 65536)
                provider_messages.append({
                    'role': 'tool', 'tool_name': message['name'],
                    'content': message['content'],
                })
            else:
                raise ProviderDenied('Unsupported v2 local model transcript record.')
        if outstanding or messages[-1].get('role') not in ('user', 'tool'):
            raise ProviderDenied('A v2 local model round has an open transcript.')
        provider_messages = ([{'role': 'system', 'content': context['instructions']}]
                             + provider_messages)
        if not tools:
            # Preserve the qualified v1 text-only reservation exactly.
            bound = sum(len(message['content'].encode()) + 128
                        for message in provider_messages) + 1024
        else:
            rendered = json.dumps(
                {'messages': provider_messages, 'tools': tools}, sort_keys=True,
                separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()
            bound = tool_context_bound(rendered, len(provider_messages) + len(tools) + 1)
        if bound + self.max_output_tokens > self.context_tokens:
            raise DiagnosticDenied('model-context-limit')
        payload = {
            'model': self.model,
            'messages': provider_messages,
            'stream': True,
            'think': False,
            'tools': deepcopy(tools),
            'options': {
                'num_ctx': self.context_tokens,
                'num_predict': self.max_output_tokens,
            },
        }
        if not allow_tools:
            payload['allow_tools'] = False
        return payload, bound, bound + self.max_output_tokens


def _validate_v2_transport_payload(payload, profiles):
    """Validate the exact tool-capable Ollama wire shape without guest authority.

    `profiles` is the (plain, interactive) pair whose bounds the payload must
    carry; a registered endpoint's transport (ADR 0076) passes its own."""
    if (not isinstance(payload, dict)
            or set(payload) - {'allow_tools'} != {'model', 'messages', 'stream', 'think', 'tools', 'options'}
            or ('allow_tools' in payload and payload['allow_tools'] is not False)
            or payload.get('stream') is not True or payload.get('think') is not False
            or payload.get('model') != profiles[0].model):
        raise ProviderDenied('Unregistered local model request profile.')
    # The shape is closed per model: the registered context and output bounds.
    plain, interactive = profiles
    if ((payload.get('options', {}).get('num_ctx'),
         payload.get('options', {}).get('num_predict')) not in {
                (plain.context_tokens, plain.max_output_tokens),
                (interactive.context_tokens, interactive.max_output_tokens)}
            or set(payload.get('options', {})) != {'num_ctx', 'num_predict'}
            or not isinstance(payload.get('tools'), list)
            or (not payload['tools'] and payload['options']['num_predict']
                != interactive.max_output_tokens and payload.get('allow_tools') is not False)):
        raise ProviderDenied('Unregistered local model request profile.')
    validate_request({
        'operation': 'model.respond', 'schema': 2,
        'request': PROFILE_VALIDATION_REQUEST, 'round': 1,
        'segment': [], 'tools': payload['tools'],
    })
    messages = payload.get('messages')
    if (not isinstance(messages, list) or not 2 <= len(messages) <= MAX_CONTEXT_MESSAGES + 1
            or not isinstance(messages[0], dict)
            or set(messages[0]) != {'role', 'content'}
            or messages[0].get('role') != 'system'):
        raise ProviderDenied('Unregistered local model request profile.')
    bounded_text(messages[0]['content'], 65536)
    names = {item['function']['name'] for item in payload['tools']}
    outstanding = []
    for message in messages[1:]:
        if not isinstance(message, dict):
            raise ProviderDenied('Unregistered local model request profile.')
        role = message.get('role')
        is_tool_call = role == 'assistant' and set(message) == {'role', 'tool_calls'}
        if outstanding and role != 'tool' and not is_tool_call:
            raise ProviderDenied('Unregistered local model request profile.')
        if role in ('user', 'assistant') and set(message) == {'role', 'content'}:
            bounded_text(message['content'], 65536)
        elif role == 'assistant' and set(message) == {'role', 'tool_calls'}:
            calls = message['tool_calls']
            if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_TOOL_CALLS:
                raise ProviderDenied('Unregistered local model request profile.')
            for call in calls:
                if (not isinstance(call, dict) or set(call) != {'function'}
                        or not isinstance(call['function'], dict)
                        or set(call['function']) != {'name', 'arguments'}
                        or call['function'].get('name') not in names
                        or not isinstance(call['function'].get('arguments'), dict)):
                    raise ProviderDenied('Unregistered local model request profile.')
                try:
                    raw = json.dumps(
                        call['function']['arguments'], sort_keys=True,
                        separators=(',', ':'), ensure_ascii=False,
                        allow_nan=False).encode()
                except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
                    raise ProviderDenied(
                        'Unregistered local model request profile.') from exc
                if len(raw) > MAX_ARGUMENT_BYTES:
                    raise ProviderDenied('Unregistered local model request profile.')
                outstanding.append(call['function']['name'])
        elif role == 'tool' and set(message) == {'role', 'tool_name', 'content'}:
            if not outstanding or outstanding.pop(0) != message.get('tool_name'):
                raise ProviderDenied('Unregistered local model request profile.')
            bounded_text(message['content'], 65536)
        else:
            raise ProviderDenied('Unregistered local model request profile.')
    if outstanding or messages[-1].get('role') not in ('user', 'tool'):
        raise ProviderDenied('Unregistered local model request profile.')
    rendered = json.dumps(
        {'messages': messages, 'tools': payload['tools']}, sort_keys=True,
        separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()
    bound = tool_context_bound(rendered, len(messages) + len(payload['tools']) + 1)
    if bound + plain.max_output_tokens > plain.context_tokens:
        raise ProviderDenied('Unregistered local model request profile.')
    return payload


class HostModelGate:
    """One configured host ledger for every platform tenant, with crash quarantine.

    The file is only the operating-system lock; the busy flag is in PostgreSQL.
    Provisioning is operator-only. Replacing this file is not recovery.
    No automatic reset or reconciliation is provided for uncertain computation (busy 1);
    an operator clears it with scripts/host_model_gate_reconcile.py.
    A fresh store (busy 2) has no attempt recorded, so the first acquire clears it.
    """
    def __init__(self, path, *, records):
        """The selected PostgreSQL records hold the busy flag; no SQLite gate exists."""
        path = Path(path)
        if records is None:
            raise ProviderDenied('Host model gate needs its PostgreSQL selection.')
        parent = path.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
            raise ProviderDenied('Private host model state required.')
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1:
                raise ProviderDenied('Private host model gate required.')
            records.check_lock(fd)
            self.fd,self.records,self.locked=fd,records,False
        except BaseException:
            records.close()
            os.close(fd)
            raise

    def idle(self):
        from .host_model_gate_postgresql import FRESH
        return self.records.read_busy() in (0, FRESH)

    def acquire(self):
        if self.locked:
            raise ProviderDenied('Platform model invocation active.')
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ProviderDenied('Platform model invocation active.') from exc
        self.locked = True
        try:
            from .host_model_gate_postgresql import FRESH
            busy = self.records.read_busy()
            if busy == FRESH:
                # The exclusive lock proves that no call is in flight, and the store records none.
                self.records.write_busy(0)
            elif busy != 0:
                raise ProviderDenied('Previous model computation requires reconciliation.')
        except BaseException:
            self.release()
            raise

    def attempted(self):
        if not self.locked:
            raise ProviderDenied('Model host gate not held.')
        self.records.write_busy(1)

    def terminal(self):
        if not self.locked:
            raise ProviderDenied('Model host gate not held.')
        self.records.write_busy(0)

    def release(self):
        if self.locked:
            self.locked = False
            fcntl.flock(self.fd, fcntl.LOCK_UN)

    def close(self):
        self.release()
        try:self.records.close()
        finally:os.close(self.fd)


TEXT_BATCH_SECONDS = 0.25
# The whole time of one model call. It is above the longest turn, so the turn's own deadline ends a long answer first.
CALL_SECONDS = MAX_RUN_SECONDS + 30
GATE_WAIT_SECONDS = 120  # A turn waits this long for the single resident slot, within its run deadline.
TEXT_BATCH_BYTES = 256


class TextBatcher:
    """Coalesce streamed text into bounded deltas.

    Every delta the broker receives becomes a host-observed record and a visible
    delivery, each a call to a host service. A fast provider emitting one delta
    per token starved those services of the publisher's session refresh. Text is
    held for at most TEXT_BATCH_SECONDS or TEXT_BATCH_BYTES, and always released
    before any other event, so ordering and the transcript's content are unchanged.
    """

    def __init__(self, seconds=TEXT_BATCH_SECONDS, limit=TEXT_BATCH_BYTES, clock=time.monotonic):
        self.seconds, self.limit, self.clock = seconds, limit, clock
        self.pending, self.started = [], None

    def add(self, text):
        if self.started is None:
            self.started = self.clock()
        self.pending.append(text)

    def due(self):
        return bool(self.pending) and (self.seconds <= 0 or self.clock() - self.started >= self.seconds
                                       or sum(len(t.encode('utf-8')) for t in self.pending) >= self.limit)

    def take(self):
        text, self.pending, self.started = ''.join(self.pending), [], None
        return text


class StreamProgress:
    """How many times one provider stream brought model output: answer text, thinking text or a piece of a tool call.

    The decoder counts. Its transport shows the newest stream's count as ``stream_progress``, and the broker reads it
    to tell a working model from a stalled stream: thinking and tool arguments give the broker no event. A keepalive
    or an empty delta does not count. A count only, never the output."""

    def __init__(self):
        self.count = 0


class OllamaDecoder:
    def __init__(self, model, call_scope='', declared_tools=None, text_batch_seconds=TEXT_BATCH_SECONDS):
        self.batch = TextBatcher(text_batch_seconds)
        self.progress = StreamProgress()
        # The model every frame must name: the registered endpoint's model
        # (ADR 0076), which its transport checked at preflight.
        if not isinstance(model, str) or not 1 <= len(model) <= 128:
            raise ProviderDenied('Invalid Ollama model name.')
        self.model = model
        if not isinstance(call_scope, str) or len(call_scope.encode()) > 128:
            raise ProviderDenied('Invalid model call scope.')
        if declared_tools is not None and (
                not isinstance(declared_tools, (set, frozenset))
                or any(not isinstance(name, str) or NAME.fullmatch(name) is None
                       for name in declared_tools)):
            raise ProviderDenied('Invalid declared model tools.')
        self.buffer, self.total, self.frames = b'', 0, 0
        self.terminal = False
        self.sequence = 0
        self.answer_bytes = 0
        self.tool_calls = 0
        self.pending_calls = []
        self.call_scope = call_scope
        self.declared_tools = declared_tools

    def feed(self, chunk):
        self.total += len(chunk)
        if self.total > STREAM_LIMIT:
            raise ProviderDenied('Model stream byte limit exceeded.')
        self.buffer += chunk
        events = []
        while b'\n' in self.buffer:
            line, self.buffer = self.buffer.split(b'\n', 1)
            if len(line) > FRAME_LIMIT or self.terminal:
                raise ProviderDenied('Invalid model stream framing.')
            self.frames += 1
            if self.frames > 8192:
                raise ProviderDenied('Model event limit exceeded.')
            value = decode(line)
            if set(value) - {'model', 'created_at', 'message', 'done', 'done_reason', 'total_duration',
                             'load_duration', 'prompt_eval_count', 'prompt_eval_duration', 'prompt_eval_cached_count',
                             'eval_count', 'eval_duration'}:
                raise ProviderDenied('Unsupported model response field.')
            if value.get('model') != self.model or type(value.get('done')) is not bool or 'error' in value:
                raise ProviderDenied('Model stream identity or status invalid.')
            message = value.get('message')
            if (not isinstance(message, dict) or message.get('role') != 'assistant'
                    or set(message) - {'role', 'content', 'thinking', 'tool_calls'}):
                raise ProviderDenied('Unsupported model output.')
            if 'thinking' in message and not isinstance(message['thinking'], str):
                raise ProviderDenied('Invalid thinking field.')
            content = message.get('content')
            if not isinstance(content, str):
                raise ProviderDenied('Invalid model text.')
            self.answer_bytes += len(content.encode())
            if self.answer_bytes > MAX_ANSWER_BYTES:
                raise ProviderDenied('Model answer limit exceeded.')
            if content:
                self.batch.add(content)
            if content or message.get('thinking') or message.get('tool_calls'):
                self.progress.count += 1
                decoded_output(self)
            calls = message.get('tool_calls', [])
            if calls or value['done'] or self.batch.due():
                self._flush_text(events)
            if not isinstance(calls, list):
                raise ProviderDenied('Invalid model tool-call output.')
            for call in calls:
                # Ollama 0.32 labels each call with its own `id` and `index`. Both are
                # tolerated on the wire and neither is used: the host derives the call
                # identifier from the call content below, never from the model.
                if (not isinstance(call, dict) or set(call) - {'function', 'id'}
                        or 'function' not in call
                        or ('id' in call and not isinstance(call['id'], str))
                        or not isinstance(call['function'], dict)
                        or set(call['function']) - {'name', 'arguments', 'index'}
                        or not {'name', 'arguments'} <= set(call['function'])
                        or ('index' in call['function']
                            and (type(call['function']['index']) is not int
                                 or call['function']['index'] < 0))):
                    raise ProviderDenied('Invalid model tool-call output.')
                name = call['function']['name']
                arguments = call['function']['arguments']
                # A deferred tool called by its own name is the call tool_call
                # carries, as on the endpoint transport (iteration 539); the
                # catalog and policy judge it there. Refusing the response ended
                # Gemma's turns unconfirmed (iteration 576, 2026-10-04).
                if (isinstance(name, str) and NAME.fullmatch(name) is not None
                        and isinstance(arguments, dict)
                        and self.declared_tools is not None
                        and name not in self.declared_tools
                        and 'tool_call' in self.declared_tools):
                    name, arguments = 'tool_call', {'name': name, 'arguments': arguments}
                if (not isinstance(name, str) or NAME.fullmatch(name) is None
                        or not isinstance(arguments, dict)
                        or (self.declared_tools is not None
                            and name not in self.declared_tools)):
                    raise ProviderDenied('Invalid model tool-call output.')
                try:
                    raw_call = json.dumps(
                        {'name': name, 'arguments': arguments}, sort_keys=True,
                        separators=(',', ':'), ensure_ascii=False,
                        allow_nan=False).encode()
                except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
                    raise ProviderDenied('Invalid model tool-call output.') from exc
                if (len(raw_call) > MAX_ARGUMENT_BYTES
                        or self.tool_calls >= MAX_TOOL_CALLS):
                    raise ProviderDenied('Model tool-call output exceeds its limit.')
                call_id = str(uuid5(
                    TOOL_CALL_NAMESPACE,
                    self.call_scope + '\0' + str(self.tool_calls) + '\0'
                    + raw_call.decode()))
                self.tool_calls += 1
                # Held to the terminal frame, which says whether the output
                # limit cut the response off.
                self.pending_calls.append({'type': 'function_call', 'call_id': call_id,
                                           'name': name, 'arguments': arguments})
            if value['done']:
                if value.get('done_reason') not in ('stop', 'length'):
                    raise ProviderDenied('Unsupported model terminal status.')
                # A response cut off at the output limit runs none of its calls:
                # each is marked truncated with no arguments, and the broker
                # tells the model to write in parts, as on the endpoint
                # transport. Refusing the response ended Gemma's turns
                # unconfirmed at its 1024-token limit (iteration 578, 2026-10-04).
                truncated = value.get('done_reason') == 'length'
                for item in self.pending_calls:
                    if truncated:
                        item = {**item, 'arguments': {}, 'truncated': True}
                    events.append(self.event('response.output_item.done', item=item))
                self.pending_calls = []
                usage = {'input_tokens': value.get('prompt_eval_count'), 'output_tokens': value.get('eval_count')}
                if any(type(v) is not int or v < 0 for v in usage.values()):
                    raise ProviderDenied('Model terminal usage unavailable.')
                self.terminal = True
                kind = 'response.completed' if value['done_reason'] == 'stop' else 'response.incomplete'
                response = {'usage': usage}
                cached = value.get('prompt_eval_cached_count')
                if type(cached) is int and 0 <= cached <= usage['input_tokens']:
                    response['cache'] = {'read': cached, 'write': 0}
                events.append(self.event(kind, response=response))
        if len(self.buffer) > FRAME_LIMIT:
            raise ProviderDenied('Model frame limit exceeded.')
        if self.batch.due():
            self._flush_text(events)
        return events

    def _flush_text(self, events):
        if self.batch.pending:
            events.append(self.event('response.output_text.delta', delta=self.batch.take()))

    def event(self, kind, **fields):
        result = {'type': kind, 'sequence_number': self.sequence, **fields}
        self.sequence += 1
        return result

    def finish(self):
        if self.buffer or not self.terminal:
            raise ProviderDenied('Model stream ended without a complete terminal frame.')


class StreamObserver(Protocol):
    """The optional observer of a model transport's provider streams (the transport's ``stream_observer``).

    A transport calls ``stream_started()`` once for each stream, just before it starts the reader that sends the
    request, and ``stream_confirmed()`` at most once for that stream, when its reader saw the provider's complete end
    (a finished decoder, no refusal, and for a gated transport a clean terminal gate reply). A failed, refused or
    cancelled stream is never confirmed. A raise from ``stream_started()`` stops the stream before its request; a
    raise from ``stream_confirmed()`` fails the stream, which then stays unconfirmed. Without an observer (None, the
    default) a transport reports nothing. An application guard, not a security boundary."""

    def stream_started(self) -> None: ...

    def stream_confirmed(self) -> None: ...


class KeptConnection:
    """One HTTP connection that a model transport keeps for its rounds, until the end of its turn."""

    _connector = None

    def _session(self, timeout, trace=None):
        """A session on this transport's kept connection. A transport serves one turn of one member, so
        its rounds share a socket and no other turn does. No cookie or credential stays in it."""
        if self._connector is None or self._connector.closed:
            self._connector = aiohttp.TCPConnector(use_dns_cache=False)
        return aiohttp.ClientSession(timeout=timeout, trust_env=False, connector=self._connector,
                                     connector_owner=False, cookie_jar=aiohttp.DummyCookieJar(),
                                     trace_configs=[] if trace is None else [trace])

    async def _close_connector(self):
        connector, self._connector = self._connector, None
        if connector is not None:
            await connector.close()


class OllamaTransport(KeptConnection):
    """The closed Ollama chat transport. A registered endpoint's transport
    (`model_endpoint_transport.EndpointOllamaTransport`) names the server, the
    model, the context and the gate, and provides `preflight` and `_validate`.
    Nothing else is ever addressed."""

    # The server runs on this host, behind its model gate. After an unknown end the gate refuses the next call,
    # so only a server elsewhere gets the broker's retries after a timeout or a server error.
    on_this_host = True

    @property
    def retry_pre_send_connect_timeout(self):
        return not self.on_this_host

    # The observer of this transport's provider streams (:class:`StreamObserver`), or None.
    stream_observer = None
    stream_progress = None

    def __init__(self, gate, *, base_url, model, context_length, sock_read_timeout=30,
                 text_batch_seconds=TEXT_BATCH_SECONDS):
        if type(sock_read_timeout) not in (int, float) or not 1 <= sock_read_timeout <= 300:
            raise ProviderDenied('Invalid local model read timeout.')
        self.gate = gate
        self._gate = async_gate(gate)
        self.base_url = base_url
        self.model = model
        self.gate_timings = PhaseTimeline()
        self.sock_read_timeout = sock_read_timeout
        self.context_length = context_length
        self.text_batch_seconds = text_batch_seconds
        self._readers = set()

    def for_child(self):
        """An independent transport sharing the host gate while keeping its own reader set."""
        clone = type(self)(self.gate, base_url=self.base_url, model=self.model,
                           context_length=self.context_length,
                           sock_read_timeout=self.sock_read_timeout,
                           text_batch_seconds=self.text_batch_seconds)
        clone.stream_observer = self.stream_observer
        return clone

    async def metadata(self, session, route, payload=None):
        method = session.get if payload is None else session.post
        args = {} if payload is None else {'json': payload}
        async with method(self.base_url + route, allow_redirects=False, **args) as response:
            if response.status != 200:
                raise metadata_refusal(response.status)
            raw = bytearray()
            async for part in response.content.iter_chunked(4096):
                raw.extend(part)
                if len(raw) > 2 * 1024 * 1024:
                    raise ProviderDenied('Model metadata limit exceeded.')
            return decode(raw)

    def _decoder(self, request_scope, names):
        return OllamaDecoder(self.model, request_scope, names, text_batch_seconds=self.text_batch_seconds)

    async def events(self, payload, credential):
        if credential is not None or not isinstance(payload, dict):
            raise ProviderDenied('Local transport accepts no provider credential.')
        if payload.get('model') != self.model:
            raise ProviderDenied('Local transport serves another resident model.')
        self._validate(payload)
        timing = getattr(self, 'call_timing', None)
        wait_started = timing.monotonic() if timing is not None else None
        await self._acquire_gate()
        if timing is not None:
            timing.queue_seconds = timing.monotonic() - wait_started
        timeout = aiohttp.ClientTimeout(total=CALL_SECONDS, connect=5, sock_read=self.sock_read_timeout)
        started = False
        try:
            async with self._session(timeout) as session:
                try:
                    # Each round checks the model again: its name can point to another digest at any time,
                    # and the chat request does not name the digest.
                    await self.preflight(session)
                except Exception as exc:
                    raise model_preflight_denied(exc) from exc
            attempted = gate_completion(await self._gate.attempted(), 'attempted')
            # The reader does not exist until this exact durable acknowledgement.
            if attempted.error is None and attempted.cancellation is not None:
                # Cancellation here proves that no POST was ever created.
                cleared = gate_completion(await self._gate.terminal(), 'terminal')
                if cleared.error is not None:
                    raise cleared.error
                raise attempted.cancellation
            gate_value(attempted, 'attempted')
            # The reader owns the stream and the gate. A consumer that stops early
            # (a host-side denial mid-stream) does not make the computation
            # uncertain: the reader drains the provider to its end and only a
            # stream that ends short of that leaves the gate quarantined.
            queue = asyncio.Queue()
            progress = StreamProgress()
            if self.stream_observer is not None:
                self.stream_observer.stream_started()
            reader = asyncio.get_running_loop().create_task(
                self._read(payload, timeout, queue, progress=progress)
            )
            started = True
            self.stream_progress = progress
            self._readers.add(reader)
            reader.add_done_callback(self._readers.discard)
        finally:
            if not started:
                gate_value(await self._gate.release(), 'release')
        ended = False
        try:
            while True:
                item = await queue.get()
                if item is _STREAM_END:
                    ended = True
                    return
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            if self.stream_progress is progress:
                self.stream_progress = None
            if not self.on_this_host and not ended and not reader.done():
                reader.cancel()
                try:
                    await reader
                except asyncio.CancelledError:
                    task = asyncio.current_task()
                    if task is not None and task.cancelling():
                        raise
                except Exception:
                    pass

    async def _acquire_gate(self, *, wait_seconds=None):
        """Hold the single resident slot, waiting for another turn's round to
        end. The gate refused a second turn outright, so a user's turn during
        the runner's round was denied on the local transport (2026-09-18); the
        wait stays inside the turn's run deadline, and any other refusal (a
        computation left unreconciled) is final at once."""
        bound = GATE_WAIT_SECONDS if wait_seconds is None else wait_seconds
        started = time.monotonic()
        self.gate_timings.mark('gate_wait_started')
        try:
            await self._wait_for_gate(bound, started)
        except BaseException:
            self.gate_timings.mark('gate_wait_failed')
            raise
        self.gate_timings.mark('gate_acquired')

    async def _wait_for_gate(self, bound, started):
        while True:
            acquired = None
            try:
                acquired = gate_completion(await self._gate.acquire(), 'acquire')
                if acquired.error is None and acquired.cancellation is not None:
                    released = gate_completion(await self._gate.release(), 'release')
                    if released.error is not None:
                        raise released.error
                    raise acquired.cancellation
                gate_value(acquired, 'acquire')
                return
            except ProviderDenied as exc:
                if (acquired is not None and acquired.cancellation is not None
                        or str(exc) != 'Platform model invocation active.'
                        or time.monotonic() - started >= bound):
                    raise ModelNotAttempted("Local model admission unavailable.") from exc
            except Exception as exc:
                raise ModelNotAttempted("Local model admission unavailable.") from exc
            await asyncio.sleep(.25)

    @staticmethod
    def _wire(payload):
        wire = {key: value for key, value in payload.items() if key != 'allow_tools'}
        if payload.get('allow_tools') is False:
            wire['tools'] = []
        return wire

    async def _refusal(self, response):
        """The denial for an HTTP refusal; the broker retries a busy server, and a failed one on another host."""
        from .denials import response_retry_after
        from .remote_llama import ModelStreamSelectionDenied
        busy = response.status in (429, 503)
        if busy:
            # Ollama refuses a full queue before any computation, so the gate has nothing to wait for.
            gate_value(gate_completion(await self._gate.terminal(), 'terminal'), 'terminal')
        if busy or (500 <= response.status <= 599 and not self.on_this_host):
            return ModelStreamSelectionDenied(
                response.status, 'rate-limit' if response.status == 429 else 'provider-error-other',
                retry_after=response_retry_after(response))
        return ProviderDenied('Local model did not return the selected stream.')

    async def _read(self, payload, timeout, queue, progress=None):
        timing = getattr(self, 'call_timing', None)
        refused = None
        try:
            async with self._session(timeout) as session:
                if timing is not None:
                    timing.request_started()
                async with session.post(self.base_url + '/api/chat', json=self._wire(payload), allow_redirects=False) as response:
                    if response.status != 200:
                        raise await self._refusal(response)
                    if response.content_type != 'application/x-ndjson':
                        raise ProviderDenied('Local model did not return the selected stream.')
                    request_scope = hashlib.sha256(json.dumps(
                        payload, sort_keys=True, separators=(',', ':'),
                        ensure_ascii=False, allow_nan=False).encode()).hexdigest()
                    decoder = self._decoder(request_scope, {item['function']['name'] for item in payload['tools']})
                    if progress is not None:
                        decoder.progress = progress
                    drained = 0
                    async for chunk in response.content.iter_chunked(4096):
                        if refused is not None:
                            # The output is refused; the provider still finishes.
                            drained += len(chunk)
                            if drained > STREAM_LIMIT:
                                raise ProviderDenied('Model stream byte limit exceeded.')
                            continue
                        try:
                            if timing is not None:
                                decoder.call_timing = timing
                                decoder.call_received_at = timing.monotonic()
                            for event in decoder.feed(chunk):
                                producer_event(timing, event)
                                if (event.get('type') in ('response.completed', 'response.incomplete')
                                        and truncation_suspected(event['response']['usage'], self.context_length)):
                                    raise ProviderDenied('Model context was truncated by the provider.')
                                await queue.put(event)
                        except ProviderDenied as exc:
                            refused = exc
                            await queue.put(exc)
                    if refused is None:
                        decoder.finish()
                    # The provider ended its stream: the computation is over
                    # whether or not the host accepted its output.
                    terminal = gate_completion(await self._gate.terminal(), 'terminal')
                    if terminal.error is None and refused is None and self.stream_observer is not None:
                        self.stream_observer.stream_confirmed()
                    gate_value(terminal, 'terminal')
        except asyncio.CancelledError:
            if timing is not None:
                timing.failed(canceled=True)
            raise
        except BaseException as exc:
            if timing is not None:
                timing.failed()
            if refused is None:
                await queue.put(exc)
        finally:
            if timing is not None:
                if refused is not None:
                    timing.failed()
                timing.finished()
            try:
                released = gate_completion(await self._gate.release(), 'release')
                gate_value(released, 'release')
            finally:
                queue.put_nowait(_STREAM_END)

    async def stop_readers(self):
        """Stop local readers and close the connection before gate close; server computation can be unknown."""
        cancellation = None
        pending = tuple(task for task in self._readers if not task.done())
        if pending:
            for task in pending:
                task.cancel()
            from .async_host_gate import _drain
            _, cancellation = await _drain(asyncio.gather(*pending, return_exceptions=True))
        await self._close_connector()
        for child in list(getattr(self, '_child_transports', ())):
            stop = getattr(child, 'stop_readers', None)
            if callable(stop):
                try:
                    await stop()
                except asyncio.CancelledError as exc:
                    cancellation = cancellation or exc
        if cancellation is not None:
            raise cancellation

    async def settle(self, timeout=330):
        """Wait for an abandoned stream to drain so the gate reflects the provider's end."""
        pending = set(self._readers)
        if pending:
            await asyncio.wait(pending, timeout=timeout)
        settled = not any(task for task in self._readers if not task.done())
        if settled:
            await self._close_connector()
        for child in list(getattr(self, '_child_transports', ())):
            child_settle = getattr(child, 'settle', None)
            if callable(child_settle):
                if not await child_settle(timeout=timeout):
                    settled = False
        return settled
