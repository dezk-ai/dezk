"""A pinned remote llama-server as a second model transport (ADR 0021, ADR 0024).

An install host's local Ollama model shares its GPU with the desktop and the guests
and has a 64k context; a GPU server on the same network serves Qwen3.8-Flash-Next
through llama.cpp's OpenAI-compatible endpoint with a 262k context. This module is
that endpoint as a transport: the same closed profile contract the local model
keeps (every request built here from the host's context, JSON bytes bounding the
input, no truncation), the same host-side event shapes the broker consumes, and a
preflight that pins the server build, model, and context before any request.

The bearer key is host-held configuration; it enters only the request header and
never a payload, a record, or an error. A remote server holds no host GPU state, so
an abandoned request needs no quarantine: the server finishes it alone.
"""
import asyncio
import hashlib
import json
import time
from contextlib import asynccontextmanager
from uuid import UUID, uuid5

import aiohttp

from .model_performance_timing import decoded_output, unobserved_output, producer_event, stream_break

from .conversations import bounded_text
from .denials import (DiagnosticDenied, metadata_refusal, model_preflight_denied,
                      response_reset_after, response_retry_after, retry_after_seconds)
from .errors import ProviderDenied
from .local_model import (CALL_SECONDS, KeptConnection, PROFILE_VALIDATION_REQUEST, TEXT_BATCH_SECONDS,
                          TOOL_CALL_NAMESPACE, StreamProgress, TextBatcher)
from .model_family import resolve as resolve_family
from .completion_policy import CORRECTION
from .model_ledger import MALFORMED_ECHO_BYTES, json_type_name, truncate_utf8
from .model_protocol import (MAX_ANSWER_BYTES, MAX_ARGUMENT_BYTES, MAX_CONTEXT_MESSAGES, MAX_TOOL_CALLS, NAME,
                             encode_context, validate_request)

MODEL_LABEL = 'qwen3.8-flash-next-ud-iq4_xs'
FRAME_LIMIT = 65536
STREAM_LIMIT = 4 * 1024 * 1024
_STREAM_END = object()
CONFIGURATION_FIELDS = frozenset({'base_url', 'api_key', 'model_path', 'build', 'context_tokens', 'ca'})


class RemoteLlamaProfileV2:
    """Tool-capable v2 profile for the pinned remote llama-server.

    The bound is the local model's: JSON bytes count as tokens, plus 1024 per
    message and per declaration. With a 262k context that leaves room for the
    read bodies of a connector turn (ADR 0035) that the local profile refuses.
    """

    model, version, units = MODEL_LABEL, 'llamacpp-qwen38-flash-next-v3', 'tokens'
    dialect = 'openai-chat'
    # 2026-11-15: an OpenAI-compatible server (Ollama, llama.cpp, vLLM, OpenAI) reuses a cached
    # prompt prefix by itself, so the broker keeps the system text the same in every round of a turn
    # and moves the round number to a notice after the newest result (ADR 0045 amendment 2026-10-07).
    # In a live run the round number changed 7,056 tokens into a Gemma prompt of 20,000, and Ollama read the
    # whole prompt again on every round: 9 to 13 seconds a round before the first word.
    stable_prefix = True
    # ADR 0289: whether the model reads the member's images; an endpoint's setting turns it on.
    accepts_images = False
    context_tokens = 262144

    @property
    def accepts_tool_images(self):
        """A model that reads images also reads a vision tool's images, sent after the tool results."""
        return self.accepts_images is True
    max_output_tokens = 4096

    def __init__(self, *, model=None, version=None, context_tokens=None, max_output_tokens=None, family=None):
        # No arguments: the former built-in pin. A registered llama-server endpoint
        # (ADR 0076) names its model path, its own version and its bounds.
        if model is not None:
            self.model = model
        if version is not None:
            self.version = version
        if context_tokens is not None:
            self.context_tokens = context_tokens
        if max_output_tokens is not None:
            self.max_output_tokens = max_output_tokens
        # ADR 0111: the exact model's family presentation, recorded in the
        # profile version.
        # ADR 0289: `family` is the administrator's choice for a model name the table does not list.
        self.presentation = resolve_family(self.dialect, self.model, family)
        self.version = self.presentation.versioned(self.version)
        self.family_choice = family

    def lean_template(self):
        """The chat-template switch for a round after a reply that spent its whole length limit on
        reasoning, as pinned Hermes turns reasoning off for that retry (agent/turn_truncation.py): thinking
        off where the family switches it, else the lowest effort an administrator may set for this model."""
        presentation = getattr(self, 'presentation', None)
        if presentation is None:
            return {}
        if presentation.enable_thinking is not None or presentation.final_thinking is False:
            return {'enable_thinking': False}
        from .model_family import admin_efforts
        levels = admin_efforts(self.dialect, self.model, family=getattr(self, 'family_choice', None))
        return {'reasoning_effort': levels[0]} if levels else {}

    @property
    def leans_reasoning(self):
        """Whether a lean round sends other template settings than an ordinary one."""
        return sampling(self.presentation, lean=self.lean_template()) != sampling(self.presentation)

    def charge(self, usage):
        return usage['input_tokens'] + usage['output_tokens']

    # The broker may pass a measurement of an earlier round (``measured``).
    scales_bound = True

    def request(self, context, *, allow_tools=True, lean=False, measured=None, estimate_only=False):
        """The provider payload, the prompt bound and the reserve. ``estimate_only`` returns the half-a-byte
        prompt estimate alone, which the broker keeps with the provider's count as ``measured``."""
        if type(allow_tools) is not bool or type(lean) is not bool or type(estimate_only) is not bool:
            raise ProviderDenied('Invalid host tool choice.')
        measured_checked(measured)
        if not isinstance(context, dict) or set(context) != {'instructions', 'messages', 'tools'}:
            raise ProviderDenied('Invalid v2 remote model context.')
        encode_context(context)
        bounded_text(context['instructions'], 65536)
        messages, tools = context['messages'], context['tools']
        validate_request({'operation': 'model.respond', 'schema': 2, 'request': PROFILE_VALIDATION_REQUEST,
                          'round': 1, 'segment': [], 'tools': tools})
        if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_CONTEXT_MESSAGES:
            raise ProviderDenied('Invalid v2 remote model message count.')
        names = {item['function']['name'] for item in tools}
        provider_messages = [{'role': 'system', 'content': context['instructions']}]
        outstanding, open_calls, held = {}, None, []
        for message in messages:
            if not isinstance(message, dict):
                raise ProviderDenied('Unsupported v2 remote model transcript record.')
            role = message.get('role')
            is_tool_call = role == 'assistant' and set(message) == {'role', 'tool_calls'}
            if outstanding and role != 'tool' and not is_tool_call:
                raise ProviderDenied('A v2 remote model tool call is missing its result.')
            if (role == 'user' and set(message) == {'role', 'content', 'images'}
                    and getattr(self, 'accepts_images', False) is True):
                # ADR 0289: the member's images before the text, as OpenAI chat content parts.
                bounded_text(message['content'], 65536)
                provider_messages.append({'role': 'user', 'content': [
                    *image_parts(message['images']), {'type': 'text', 'text': message['content']}]})
            elif role in ('user', 'assistant') and set(message) == {'role', 'content'}:
                bounded_text(message['content'], 65536)
                previous = provider_messages[-1]
                if role == 'assistant' and previous.get('role') == 'assistant' and set(previous) == {'role', 'content'}:
                    # Streamed deltas are stored one record each; one assistant turn is sent.
                    previous['content'] += message['content']
                    bounded_text(previous['content'], 65536)
                else:
                    provider_messages.append(dict(message))
            elif is_tool_call:
                calls = message['tool_calls']
                if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_TOOL_CALLS:
                    raise ProviderDenied('Invalid v2 remote model tool-call history.')
                copied, pending = [], bool(outstanding)
                for call in calls:
                    if (not isinstance(call, dict) or set(call) != {'id', 'type', 'function'}
                            or call.get('type') != 'function'):
                        raise ProviderDenied('Invalid v2 remote model tool-call history.')
                    try:
                        call_id = str(UUID(call['id']))
                    except (KeyError, ValueError, TypeError, AttributeError):
                        raise ProviderDenied('Invalid v2 remote model tool-call history.') from None
                    function = call['function']
                    if (call_id != call['id'] or not isinstance(function, dict)
                            or set(function) != {'name', 'arguments'} or function.get('name') not in names
                            or not isinstance(function.get('arguments'), dict) or call_id in outstanding):
                        raise ProviderDenied('Invalid v2 remote model tool-call history.')
                    raw_arguments = json.dumps(function['arguments'], sort_keys=True, separators=(',', ':'),
                                               ensure_ascii=False, allow_nan=False)
                    if len(raw_arguments.encode()) > MAX_ARGUMENT_BYTES:
                        raise ProviderDenied('Invalid v2 remote model tool-call history.')
                    outstanding[call_id] = function['name']
                    copied.append({'id': call_id, 'type': 'function',
                                   'function': {'name': function['name'], 'arguments': raw_arguments}})
                previous = provider_messages[-1]
                if previous.get('role') == 'assistant' and 'tool_calls' in previous:
                    previous['tool_calls'].extend(copied)
                elif pending and previous.get('role') == 'tool':
                    # A host tool answers in the round, so its result is stored
                    # between the round's calls. The provider needs every call
                    # of the round in one assistant message before any result:
                    # a guest call, a tool_search answered in-round, then another
                    # guest call was refused with HTTP 400 (iteration 514).
                    open_calls['tool_calls'].extend(copied)
                else:
                    open_calls = {'role': 'assistant', 'content': None, 'tool_calls': copied}
                    provider_messages.append(open_calls)
            elif role == 'tool' and (set(message) == {'role', 'tool_call_id', 'name', 'content'} or (
                    set(message) == {'role', 'tool_call_id', 'name', 'content', 'images'}
                    and self.accepts_tool_images is True)):
                call_id = message.get('tool_call_id')
                if outstanding.pop(call_id, None) != message.get('name'):
                    raise ProviderDenied('Invalid v2 remote model tool-result history.')
                bounded_text(message['content'], 65536)
                provider_messages.append({'role': 'tool', 'tool_call_id': call_id, 'content': message['content']})
                if 'images' in message:
                    # A tool message of the OpenAI chat wire holds text only. The images follow every
                    # result of the round, in a user message that names the call they belong to.
                    held.append({'role': 'user', 'content': [*image_parts(message['images']), {
                        'type': 'text', 'text': f"[Host: the images of the {message['name']} result "
                                                f"for call {call_id}.]"}]})
                if not outstanding:
                    provider_messages.extend(held)
                    held = []
            else:
                raise ProviderDenied('Unsupported v2 remote model transcript record.')
        if outstanding or messages[-1].get('role') not in ('user', 'tool'):
            raise ProviderDenied('A v2 remote model round has an open transcript.')
        # An image counts as IMAGE_TOKENS, not as its base64 bytes, which read as millions of tokens.
        images = sum(1 for item in provider_messages if isinstance(item.get('content'), list)
                     for part in item['content'] if part.get('type') == 'image_url')
        counted = [{**item, 'content': [part for part in item['content'] if part.get('type') == 'text']}
                   if isinstance(item.get('content'), list) else item for item in provider_messages]
        rendered = json.dumps({'messages': counted, 'tools': tools}, sort_keys=True,
                              separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()
        # A fail-closed prompt estimate from the rendered bytes: the pinned
        # tokenizers average about four bytes per token on prose and JSON and
        # above two on any script, so half the byte count stays above the real
        # count; each message and declaration adds template overhead. Counting
        # every byte as a token with 1 KiB per record refused a 35k-token
        # conversation at 262k capacity once 27 tools were declared
        # (iteration 123, 2026-09-22).
        overhead = 64 * (len(provider_messages) + len(tools) + 1) + IMAGE_TOKENS * images
        bound = len(rendered) // 2 + overhead
        if estimate_only:
            return bound
        # 2026-11-22 (owner): the round's answer room is what the window leaves, at most the registered maximum.
        # Models with a 32,768-token window and a 31,973-token maximum refused every turn, a new
        # conversation's first round too. Too little room still refuses.
        allowance = output_tokens(self.max_output_tokens, not allow_tools, room=self.context_tokens - bound)
        if allowance is None:
            # Owner, 2026-11-22: the half-a-byte estimate is about twice the real count of English and JSON.
            # Only a round that it refuses uses the scale that the provider's own count for an earlier round of the
            # turn gave, so every round that fits today sends the same request as before. Before any count, ASCII
            # bytes count three to a token and other bytes two (owner, 2026-11-22: a 32,768-token window refused
            # the first model round of a GitLab turn at 32,752 estimated tokens).
            ascii_bytes = len(rendered.decode('utf-8').encode('ascii', 'ignore'))
            scaled = (-(-bound * int(bound_scale(*measured) * 1000) // 1000) if measured is not None
                      else ascii_bytes // ASCII_BYTES_PER_TOKEN + (len(rendered) - ascii_bytes) // 2 + overhead)
            allowance = output_tokens(self.max_output_tokens, not allow_tools, room=self.context_tokens - scaled)
            if allowance is not None:
                bound = scaled
        if allowance is None:
            allowance = output_tokens(self.max_output_tokens, not allow_tools)
            exc = DiagnosticDenied('model-context-limit')
            # What the refused request was made of, as counts and byte sizes only, for the run report: in a live run a
            # 32-round Qwen 3.8 turn was refused with no tool result cleared.
            exc.context_bound = context_bound_facts(counted, tools, bound=bound, reserve=allowance,
                                                    context_tokens=self.context_tokens, images=images)
            raise exc
        hide_tools = not allow_tools and getattr(self.presentation, 'final_tools', None) is False
        payload = {'model': self.model, 'messages': provider_messages, 'tools': [] if hide_tools else list(tools),
                   'stream': True,
                   'stream_options': {'include_usage': True}, 'max_tokens': allowance,
                   'tool_choice': ('none' if not allow_tools else
                                   'required' if tools and corrected(context['messages']) else 'auto')}
        if hide_tools:
            # The family can write a call as text in a round with no tools; the server stops at its tag, so the
            # round ends at once instead of streaming the call (11.5 KB for 71 s in a live run).
            payload['stop'] = [TOOL_CALL_STOP]
        payload.update(sampling(self.presentation, final=not allow_tools,
                                lean=self.lean_template() if lean else None))
        return payload, bound, bound + allowance


# OpenAI-style error codes kept as closed categories; anything else is "other".
ERROR_CODES = {
    'invalid_api_key': 'authentication', 'insufficient_quota': 'billing',
    'model_not_found': 'not-found', 'rate_limit_exceeded': 'rate-limit',
    'unsupported_parameter': 'unsupported-parameter', 'unsupported_value': 'unsupported-value',
    'context_length_exceeded': 'context-limit', 'invalid_value': 'invalid-value',
}
# OpenAI-style error types that name a quota or rate limit without a listed code.
ERROR_TYPES = {'insufficient_quota': 'billing', 'rate_limit_error': 'rate-limit',
               'requests': 'rate-limit', 'tokens': 'rate-limit'}
HTTP_STATUS_CATEGORIES = {401: 'authentication', 402: ERROR_CODES['insufficient_quota'], 429: 'rate-limit'}
# Our own request fields; a provider's `param` is kept only when it names one.
REQUEST_FIELDS = frozenset({
    'model', 'messages', 'tools', 'tool_choice', 'stream', 'stream_options', 'max_tokens',
    'max_completion_tokens', 'max_output_tokens', 'temperature', 'top_p', 'parallel_tool_calls',
    'top_k', 'min_p', 'presence_penalty', 'chat_template_kwargs', 'reasoning_effort', 'stop',
    'instructions', 'input', 'store', 'reasoning', 'include', 'prompt_cache_key',
})
ERROR_BODY_LIMIT = 4096


class ModelStreamSelectionDenied(ProviderDenied):
    """A response that is not the selected stream, with closed diagnostics only."""

    def __init__(self, status, category='unclassified', param=None, *, retry_after=None, reset_after=None):
        self.status = status
        self.category = category
        self.param = param
        self.retry_after = retry_after_seconds(retry_after)
        self.reset_after = retry_after_seconds(reset_after)
        self.no_effect = type(status) is int and 400 <= status < 500
        super().__init__('Remote model did not return the selected stream.')


def error_diagnostic(body, status=None, *, _unwrap=True):
    """Classify an OpenAI-style error body without retaining its text."""
    status_category = HTTP_STATUS_CATEGORIES.get(status) if type(status) is int else None
    try:
        value = json.loads(body) if isinstance(body, bytes) and len(body) <= ERROR_BODY_LIMIT else None
    except (ValueError, UnicodeError, RecursionError):
        value = None
    error = value.get('error') if isinstance(value, dict) else None
    if not isinstance(error, dict):
        return status_category or 'unclassified', None
    code = error.get('code')
    kind = error.get('type')
    category = (ERROR_CODES[code] if isinstance(code, str) and code in ERROR_CODES
                else HTTP_STATUS_CATEGORIES[code] if type(code) is int and code in HTTP_STATUS_CATEGORIES
                else ERROR_TYPES[kind] if isinstance(kind, str) and kind in ERROR_TYPES
                else 'invalid-request-other' if kind == 'invalid_request_error'
                else status_category or 'provider-error-other')
    param = error.get('param')
    field = param.split('[', 1)[0].split('.', 1)[0] if isinstance(param, str) else None
    valid_field = field if field in REQUEST_FIELDS else None
    if category == 'provider-error-other' and isinstance(error.get('metadata'), dict):
        raw = error['metadata'].get('raw')
        if isinstance(raw, str):
            raw_bytes = raw.encode('utf-8')
            if len(raw_bytes) <= ERROR_BODY_LIMIT:
                from .anthropic_model import error_category as anthropic_error_category
                upstream = anthropic_error_category(raw_bytes)
                if upstream not in ('unclassified', 'provider-error-other'):
                    return upstream, valid_field
                if _unwrap:
                    nested_category, nested_field = error_diagnostic(raw_bytes, _unwrap=False)
                    if nested_category not in ('unclassified', 'provider-error-other') or nested_field is not None:
                        return (nested_category if nested_category != 'unclassified' else category,
                                nested_field or valid_field)
    return category, valid_field


# ADR 0289: a fail-closed token count for one image: providers bill a few hundred to about 1,600 tokens.
IMAGE_TOKENS = 2000
# A final answer round, with no tools, writes an answer; its output allowance is at most this. In a live run, Qwen 3.8
# wrote an 11.5 KB tool call as text in a time-limit final round for 71 s, and its retry then ran out of time.
# An answer of a few thousand tokens fits; a runaway reply stops sooner.
FINAL_ANSWER_TOKENS = 4096
# The least scale of the prompt estimate: never fewer than one token for each four bytes, and the margin over
# the scale that a provider's count gave.
MIN_BOUND_SCALE = 0.5
# The bytes of ASCII text, JSON and code for one token before a provider count: the tokenizers average four.
ASCII_BYTES_PER_TOKEN = 3
BOUND_SCALE_MARGIN = 1.2


def bound_scale(input_tokens, estimate):
    """The scale for later rounds of a turn from a round's provider-counted input tokens and the half-a-byte
    ``estimate`` of the same context, at most 1: the estimate itself."""
    return min(1.0, round(max(MIN_BOUND_SCALE, input_tokens * BOUND_SCALE_MARGIN / estimate), 3))


def measured_checked(measured):
    """Refuse a measurement that is not the provider's count of a request and the estimate of the same request."""
    if measured is not None and (type(measured) is not tuple or len(measured) != 2
                                 or any(type(value) is not int or value < 1 for value in measured)):
        raise ProviderDenied('Invalid prompt measurement.')


# The least answer room that a round keeps when the window cannot hold the registered maximum.
MIN_ANSWER_TOKENS = 4096
# The tag that opens a call written as text (model_broker.TOOL_CALL_TEXT).
TOOL_CALL_STOP = '<tool_call>'


def output_tokens(max_output_tokens, final, room=None):
    """The output allowance of a round: the profile's, or at most FINAL_ANSWER_TOKENS in a final answer round.
    With ``room``, the tokens the window leaves after the prompt bound, the allowance shrinks to fit, or is None
    when the room is under the smaller of the allowance and MIN_ANSWER_TOKENS."""
    allowance = min(max_output_tokens, FINAL_ANSWER_TOKENS) if final else max_output_tokens
    if room is None:
        return allowance
    return min(allowance, room) if room >= min(allowance, MIN_ANSWER_TOKENS) else None


def context_bound_facts(messages, tools, *, bound, reserve, context_tokens, images=0):
    """The parts of a request refused as too large: counts and byte sizes, never content."""
    def size(value):
        return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode())
    parts = {'system': 0, 'user': 0, 'assistant_text': 0, 'tool_calls': 0, 'tool_results': 0}
    calls = {}
    for message in messages:
        role = message.get('role')
        if role == 'tool':
            parts['tool_results'] += size(message.get('content'))
        elif role == 'assistant':
            parts['assistant_text'] += size(message.get('content')) + size(message.get('reasoning_content'))
            for call in message.get('tool_calls') or ():
                function = call.get('function') or {}
                name = function.get('name') if isinstance(function.get('name'), str) else 'tool'
                calls[name[:64]] = calls.get(name[:64], 0) + size(function.get('arguments'))
                parts['tool_calls'] += size(function.get('arguments'))
        elif role in ('system', 'user'):
            parts[role] += size(message.get('content'))
    largest = dict(sorted(calls.items(), key=lambda item: -item[1])[:5])
    return {'bound': bound, 'reserve': reserve, 'context_tokens': context_tokens, 'messages': len(messages),
            'tools': len(tools), 'tool_bytes': size(tools), 'images': images, 'bytes': parts,
            'call_argument_bytes': largest}


def image_parts(images):
    """ADR 0289: the member's images as OpenAI chat `image_url` parts with data URLs. The same checks as the
    Anthropic blocks (ADR 0141): at most four, of the four image types, valid base64."""
    from .anthropic_model import _image_blocks
    return [{'type': 'image_url', 'image_url': {'url': f"data:{block['source']['media_type']};base64,{block['source']['data']}"}}
            for block in _image_blocks(images)]


def sampling(presentation, *, final=False, lean=None):
    """The OpenAI chat sampling fields a family presentation sets; ``final``
    is the answer-only round, where a family may turn template thinking off, and
    ``lean`` the profile's template switch for a round after a reasoning-only length stop."""
    if presentation is None:
        return {}
    fields = {key: value for key, value in (
        ('temperature', presentation.temperature), ('top_p', presentation.top_p),
        ('top_k', presentation.top_k), ('min_p', presentation.min_p),
        ('presence_penalty', presentation.presence_penalty)) if value is not None}
    template = {key: value for key, value in (
        ('enable_thinking', presentation.enable_thinking),
        ('reasoning_effort', presentation.reasoning_effort)) if value is not None}
    if final and getattr(presentation, 'final_thinking', None) is False:
        template['enable_thinking'] = False
    if lean:
        template.update(lean)
    if template:
        fields['chat_template_kwargs'] = template
    return fields


def corrected(messages):
    """Whether the host's messages at the end of a request hold the correction that asks for the requested action, so
    the round requires a tool call. The correction is not in the system text, which stays the same for each round of a
    turn. A member who writes the same text only makes the round require a tool call; that grants no permission."""
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get('role') != 'user':
            return False
        if isinstance(message.get('content'), str) and message['content'].endswith(CORRECTION):
            return True
    return False


def _validate_transport_payload(payload, profile=None):
    """The exact payload the profile builds and nothing else, without guest authority."""
    profile = RemoteLlamaProfileV2() if profile is None else profile
    final = isinstance(payload, dict) and payload.get('tool_choice') == 'none'
    expected_sampling = sampling(getattr(profile, 'presentation', None), final=final)
    lean = profile.lean_template() if callable(getattr(profile, 'lean_template', None)) else {}
    if lean and isinstance(payload, dict) and 'chat_template_kwargs' in payload and (
            payload['chat_template_kwargs'] != expected_sampling.get('chat_template_kwargs')):
        # The lean round of the same profile, and no other template.
        expected_sampling = sampling(getattr(profile, 'presentation', None), final=final, lean=lean)
    if (not isinstance(payload, dict)
            or set(payload) - {'stop'} != {'model', 'messages', 'tools', 'stream', 'stream_options', 'max_tokens',
                                           'tool_choice', *expected_sampling}
            or payload.get('stop', [TOOL_CALL_STOP]) != [TOOL_CALL_STOP]
            or ('stop' in payload) != (final and not payload.get('tools')
                                       and getattr(getattr(profile, 'presentation', None), 'final_tools', None) is False)
            or any(payload[key] != value for key, value in expected_sampling.items())
            or payload['model'] != profile.model or payload['stream'] is not True
            or payload['stream_options'] != {'include_usage': True}
            or type(payload['max_tokens']) is not int
            or not (min(output_tokens(profile.max_output_tokens, final), MIN_ANSWER_TOKENS) <= payload['max_tokens']
                    <= output_tokens(profile.max_output_tokens, final))
            or not isinstance(payload['tools'], list) or not isinstance(payload['messages'], list)
            or not payload['messages']
            or payload['tool_choice'] not in ('none', (
                'required' if payload['tools'] and corrected(payload['messages']) else 'auto'))):
        raise ProviderDenied('Unregistered remote model request profile.')
    validate_request({'operation': 'model.respond', 'schema': 2, 'request': PROFILE_VALIDATION_REQUEST,
                      'round': 1, 'segment': [], 'tools': payload['tools']})


def _carries_text(value):
    """Whether a delta field has text: a string, or a list of parts such as OpenRouter's ``reasoning_details``."""
    if isinstance(value, list):
        return any(isinstance(part, dict) and any(part.get(name) for name in ('text', 'summary', 'data'))
                   for part in value)
    return isinstance(value, str) and bool(value)


# Amazon Bedrock leaves the opening tag of the model's own tool syntax at the end of the text before each call of
# DeepSeek V3.2 (live run, 2026-12-29). The call itself arrives parsed, so the tag is not part of the answer.
CALL_MARKER = '<\uff5cDSML\uff5cfunction_calls'


def _marker_start(text):
    """Where the end of ``text`` starts the marker or a part of it, with the white space before it."""
    start = text.rfind('<')
    return len(text[:start].rstrip()) if start >= 0 and CALL_MARKER.startswith(text[start:]) else len(text)


# Where a server of this API puts the model's thinking, the most complete first. A reply can have more than one.
THINKING_FIELDS = ('reasoning_details', 'reasoning_content', 'reasoning')


def _join_thinking(whole, part):
    """Add one streamed piece: text to text, and the entries of ``reasoning_details`` as one entry for each block."""
    if isinstance(part, str):
        return (whole or '') + part
    whole = whole or []
    for entry in part:
        if not isinstance(entry, dict):
            continue
        key = {'reasoning.text': 'text', 'reasoning.summary': 'summary'}.get(entry.get('type'))
        last = whole[-1] if whole else {}
        if key and all(last.get(name) == entry.get(name) for name in ('type', 'index')):
            last.update({name: value for name, value in entry.items() if value is not None and name != key})
            last[key] = (last.get(key) or '') + (entry.get(key) or '')
        else:
            whole.append(dict(entry))
    return whole


class SSEDecoder:
    """Turn one llama-server SSE stream into the host's closed provider events.

    Tool-call arguments arrive as string fragments per call index and are joined;
    the host derives every call identifier from the request scope, the call's
    position, and its content, never from the server's own id.
    """

    def __init__(self, request_scope=None, declared_tools=None, text_batch_seconds=TEXT_BATCH_SECONDS,
                 aliases=None, on_terminal=None):
        self.batch = TextBatcher(text_batch_seconds)
        self.progress = StreamProgress()
        # Provider tool name -> host name, for a dialect that renames tools on the wire.
        self.aliases = dict(aliases) if aliases is not None else None
        self.buffer = b''
        self.total = 0
        self.sequence = 0
        self.terminal = False
        self.answer_bytes = 0
        self.calls = {}
        self.dropped = set()
        self.finish_reason = None
        self.usage = None
        # Delta field names that carried a value, counted; never their content.
        self.fields = {}
        # The model's thinking by field, for ``on_terminal`` only: it is no event and no log has it.
        self.thinking, self.on_terminal = {}, on_terminal
        self.call_scope = request_scope or ''
        self.declared_tools = set(declared_tools) if declared_tools is not None else None

    def feed(self, chunk):
        self.total += len(chunk)
        if self.total > STREAM_LIMIT:
            raise ProviderDenied('Model stream byte limit exceeded.')
        self.buffer += chunk
        events = []
        while b'\n' in self.buffer:
            line, self.buffer = self.buffer.split(b'\n', 1)
            line = line.rstrip(b'\r')
            if not line or line.startswith(b':'):
                continue
            if len(line) > FRAME_LIMIT or self.terminal:
                raise ProviderDenied('Invalid model stream framing.')
            if not line.startswith(b'data: '):
                raise ProviderDenied('Invalid model stream framing.')
            data = line[6:]
            if data == b'[DONE]':
                events.extend(self._finish())
                continue
            try:
                value = json.loads(data)
            except ValueError:
                raise ProviderDenied('Invalid model stream frame.') from None
            if not isinstance(value, dict) or 'error' in value:
                raise ProviderDenied('Model stream identity or status invalid.')
            choices = value.get('choices')
            if not isinstance(choices, list):
                raise ProviderDenied('Unsupported model output.')
            for choice in choices:
                if not isinstance(choice, dict) or choice.get('index', 0) != 0:
                    raise ProviderDenied('Unsupported model output.')
                delta = choice.get('delta') or {}
                if not isinstance(delta, dict):
                    raise ProviderDenied('Unsupported model output.')
                extra_output = extra_text = False
                for field, carried in delta.items():
                    if carried not in (None, '', [], {}):
                        if (isinstance(field, str) and field.isascii() and len(field) <= 32
                                and (field in self.fields or len(self.fields) < 16)):
                            self.fields[field] = self.fields.get(field, 0) + 1
                        if field not in ('role', 'content', 'tool_calls'):
                            extra_output = True
                            if _carries_text(carried):
                                extra_text = True
                            if self.on_terminal is not None and field in THINKING_FIELDS and isinstance(
                                    carried, (str, list)) and isinstance(carried, type(self.thinking.get(field, carried))):
                                self.thinking[field] = _join_thinking(self.thinking.get(field), carried)
                if delta.get('refusal'):
                    # A declined request, never an empty answer. Its text is not retained.
                    raise ProviderDenied('Model provider refused the request.')
                content = delta.get('content')
                if content:
                    if not isinstance(content, str):
                        raise ProviderDenied('Invalid model text.')
                    self.answer_bytes += len(content.encode())
                    if self.answer_bytes > MAX_ANSWER_BYTES:
                        raise ProviderDenied('Model answer limit exceeded.')
                    self.batch.add(content)
                tool_progress = False
                for fragment in delta.get('tool_calls') or []:
                    self._fragment(fragment)
                    fn = fragment.get('function') if isinstance(fragment, dict) else None
                    if isinstance(fn, dict) and (fn.get('name') or fn.get('arguments')):
                        tool_progress = True
                if extra_output:
                    # These fields can include reasoning that this decoder does
                    # not validate or expose as a complete output-token stream.
                    unobserved_output(self)
                if extra_text:
                    self.progress.count += 1  # Thinking text, under the name that this server gives it.
                if content or tool_progress:
                    self.progress.count += 1
                    decoded_output(self)
                reason = choice.get('finish_reason')
                if reason is not None:
                    if reason == 'content_filter':
                        raise ProviderDenied('Model provider filtered the output.')
                    if reason not in ('stop', 'length', 'tool_calls'):
                        raise ProviderDenied('Unsupported model terminal status.')
                    self.finish_reason = reason
            usage = value.get('usage')
            if isinstance(usage, dict):
                self.usage = usage
            if self.batch.due():
                text = self.batch.take()
                shown = _marker_start(text)
                if text[:shown]:
                    events.append(self.event('response.output_text.delta', delta=text[:shown]))
                if text[shown:]:
                    self.batch.add(text[shown:])  # Only the end of the reply says whether this is the marker.
        if len(self.buffer) > FRAME_LIMIT:
            raise ProviderDenied('Model frame limit exceeded.')
        return events

    def _flush_text(self, events):
        if self.batch.pending:
            events.append(self.event('response.output_text.delta', delta=self.batch.take()))

    def _fragment(self, fragment):
        if not isinstance(fragment, dict) or type(fragment.get('index')) is not int or fragment['index'] < 0:
            raise ProviderDenied('Invalid model tool-call output.')
        index = fragment['index']
        if index in self.dropped:
            return
        if index not in self.calls and len(self.calls) >= MAX_TOOL_CALLS:
            # A ninth parallel call in one response ended a meeting-prep skill
            # turn (iteration 522). Calls past the per-response bound are dropped
            # before anything runs; the transcript holds only the calls that ran,
            # so the model issues the rest in its next response.
            self.dropped.add(index)
            return
        call = self.calls.setdefault(index, {'name': '', 'arguments': ''})
        function = fragment.get('function') or {}
        if not isinstance(function, dict):
            raise ProviderDenied('Invalid model tool-call output.')
        name, arguments = function.get('name'), function.get('arguments')
        if name is not None:
            if not isinstance(name, str):
                raise ProviderDenied('Invalid model tool-call output.')
            call['name'] += name
        if arguments is not None:
            if not isinstance(arguments, str):
                raise ProviderDenied('Invalid model tool-call output.')
            if call.get('oversized'):
                return
            call['arguments'] += arguments
            if len(call['arguments'].encode()) > MAX_ARGUMENT_BYTES:
                # Over the protocol's argument bound: the text is dropped and
                # the call never runs, like a call cut off at the output limit;
                # the broker tells the model to write in parts.
                call['arguments'], call['oversized'] = '', True

    def _finish(self):
        if self.finish_reason is None:
            raise ProviderDenied('Model stream ended without a terminal status.')
        # A response cut off at the output limit runs none of its calls: each is
        # marked truncated with empty arguments, and the broker answers it with
        # a closed refusal the model reads. A long file write once ended a
        # member's turn here (2026-10-02).
        truncated = bool(self.calls) and self.finish_reason == 'length'
        events = []
        text = self.batch.take()
        if self.calls and text.endswith(CALL_MARKER):
            text = text[:_marker_start(text)]
        if text:  # Text precedes the calls and the terminal.
            events.append(self.event('response.output_text.delta', delta=text))
        for position, index in enumerate(sorted(self.calls)):
            call = self.calls[index]
            name = call['name']
            if self.aliases is not None:
                name = self.aliases.get(name, '')
            # A model that calls a deferred tool by its own name, past the
            # declared set, made the call tool_call carries: the catalog and
            # policy judge it there, and an unknown name is a refusal the model
            # reads. Refusing the whole response ended a member's GitLab turn
            # unconfirmed (iteration 539, 2026-10-03).
            deferred = (self.declared_tools is not None and name not in self.declared_tools
                        and 'tool_call' in self.declared_tools
                        and NAME.fullmatch(call['name'] or '') is not None)
            if deferred:
                name = 'tool_call'
            if NAME.fullmatch(name) is None or (self.declared_tools is not None and name not in self.declared_tools):
                raise ProviderDenied('Invalid model tool-call output.')
            oversized = call.get('oversized', False)
            malformed = False
            parse_error = None
            raw_arguments = None
            raw_arguments_truncated = False
            if not (truncated or oversized):
                # Arguments that are not one JSON object run nothing, like a
                # truncated call; the broker tells the model to resend them.
                # Refusing the response ended Qwen's daily-finance turn
                # unconfirmed (iteration 577, 2026-10-04).
                raw_text = call['arguments'] or '{}'
                try:
                    arguments = json.loads(raw_text)
                except json.JSONDecodeError as exc:
                    arguments = None
                    parse_error = f'{exc.msg} (line {exc.lineno}, column {exc.colno})'
                except ValueError:
                    arguments = None
                malformed = not isinstance(arguments, dict)
                if malformed:
                    if parse_error is None:
                        parse_error = f'expected a JSON object, got {json_type_name(arguments)}'
                    raw_arguments, raw_arguments_truncated = truncate_utf8(raw_text, MALFORMED_ECHO_BYTES)
            if truncated or oversized or malformed:
                arguments = {}
                raw_call = json.dumps({'name': name, 'truncated': call['arguments'], 'oversized': oversized,
                                       'malformed': malformed},
                                      sort_keys=True, separators=(',', ':'), ensure_ascii=False)
            else:
                if deferred:
                    arguments = {'name': call['name'], 'arguments': arguments}
                raw_call = json.dumps({'name': name, 'arguments': arguments}, sort_keys=True,
                                      separators=(',', ':'), ensure_ascii=False, allow_nan=False)
            call_id = str(uuid5(TOOL_CALL_NAMESPACE, self.call_scope + '\0' + str(position) + '\0' + raw_call))
            item = {'type': 'function_call', 'call_id': call_id, 'name': name, 'arguments': arguments}
            if oversized:
                item['oversized'] = True
            elif truncated:
                item['truncated'] = True
            elif malformed:
                item['malformed'] = True
                if raw_arguments:
                    item['raw_arguments'] = raw_arguments
                if raw_arguments_truncated:
                    item['raw_arguments_truncated'] = True
                if parse_error:
                    item['parse_error'] = parse_error
            events.append(self.event('response.output_item.done', item=item))
        usage = self.usage or {}
        closed = {'input_tokens': usage.get('prompt_tokens'), 'output_tokens': usage.get('completion_tokens')}
        if any(type(v) is not int or v < 0 for v in closed.values()):
            raise ProviderDenied('Model terminal usage unavailable.')
        self.terminal = True
        kind = 'response.incomplete' if self.finish_reason == 'length' else 'response.completed'
        response = {'usage': closed}
        # Standard OpenAI-compatible servers report automatic prefix-cache reads
        # only (`cache_write_tokens` absent -> 0), whereas gateways that price
        # cache writes also emit `cache_write_tokens`.
        # An absent or malformed count stays missing, not zero.
        details = usage.get('prompt_tokens_details')
        if isinstance(details, dict):
            cached = details.get('cached_tokens')
            written = details.get('cache_write_tokens', 0)
            if (type(cached) is int and type(written) is int
                    and cached >= 0 and written >= 0 and cached + written <= closed['input_tokens']):
                response['cache'] = {'read': cached, 'write': written}
        if self.finish_reason == 'length':
            response['incomplete_details'] = {'reason': 'max_output_tokens'}
        events.append(self.event(kind, response=response))
        thinking = next(({field: self.thinking[field]} for field in THINKING_FIELDS if self.thinking.get(field)), None)
        if thinking:
            self.on_terminal(thinking, [event['item']['call_id'] for event in events if 'item' in event])
        return events

    def event(self, kind, **fields):
        result = {'type': kind, 'sequence_number': self.sequence, **fields}
        self.sequence += 1
        return result

    def finish(self):
        """The last events after the server closed the stream normally. Some OpenAI-compatible servers, such as
        Amazon Bedrock at bedrock-mantle, send no `[DONE]`: a stream with its finish reason and its usage is complete."""
        if not self.terminal and self.finish_reason is not None and not self.buffer.strip():
            return self._finish()
        if self.buffer.strip() or not self.terminal:
            raise ProviderDenied('Model stream ended without a complete terminal frame.')
        return []


def remote_llama_configuration(value, context_tokens=None):
    """The closed host configuration for one remote server: the former built-in pin
    (a bearer key and a pinned build), or a registered endpoint (ADR 0076:
    no key, `build` None, the registered context)."""
    if not isinstance(value, dict) or set(value) != CONFIGURATION_FIELDS:
        raise ProviderDenied('Invalid remote model configuration.')
    for key in ('base_url', 'model_path', 'ca'):
        if not isinstance(value[key], str) or not value[key]:
            raise ProviderDenied('Invalid remote model configuration.')
    if value['build'] is not None and (not isinstance(value['build'], str) or not value['build']):
        raise ProviderDenied('Invalid remote model configuration.')
    # The pin carries its bearer key; a registered endpoint (no pinned build) sends none.
    if not isinstance(value['api_key'], str) or (value['build'] is not None and not value['api_key']):
        raise ProviderDenied('Invalid remote model configuration.')
    if not value['base_url'].startswith(('http://', 'https://')) or value['base_url'].endswith('/'):
        raise ProviderDenied('Invalid remote model endpoint.')
    if value['context_tokens'] != (RemoteLlamaProfileV2.context_tokens if context_tokens is None else context_tokens):
        raise ProviderDenied('Remote model context profile mismatch.')
    return dict(value)


class RemoteLlamaTransport(KeptConnection):
    retry_pre_send_connect_timeout = True
    # The observer of this transport's provider streams (local_model.StreamObserver), or None.
    stream_observer = None
    stream_progress = None

    def __init__(self, config, *, sock_read_timeout=60, text_batch_seconds=TEXT_BATCH_SECONDS, profile=None):
        if type(sock_read_timeout) not in (int, float) or not 1 <= sock_read_timeout <= 300:
            raise ProviderDenied('Invalid remote model read timeout.')
        # The profile whose exact payload this transport sends: the pin's, or
        # a registered endpoint's (its model path and bounds).
        self.profile = RemoteLlamaProfileV2() if profile is None else profile
        self.config = remote_llama_configuration(config, context_tokens=self.profile.context_tokens)
        if self.config['model_path'] != self.profile.model and profile is not None:
            raise ProviderDenied('Remote model profile names another model.')
        self.sock_read_timeout = sock_read_timeout
        self.text_batch_seconds = text_batch_seconds
        self._readers = set()
        self._last_stream_end = None
        self.timings = []

    def for_child(self):
        """An independent transport for a delegated child so concurrent siblings keep separate
        stream reader sets and stream diagnostics."""
        clone = type(self)(self.config, sock_read_timeout=self.sock_read_timeout,
                           text_batch_seconds=self.text_batch_seconds, profile=self.profile)
        clone.stream_observer = self.stream_observer
        return clone

    def _mark(self, stage):
        # Fixed stage names and clocks only; no prompts, responses, or credentials.
        self.timings.append({'stage': stage, 'at': time.time()})
        del self.timings[:-64]

    def _headers(self):
        headers = {'Accept': 'text/event-stream'}
        if self.config['api_key']:
            headers['Authorization'] = 'Bearer ' + self.config['api_key']
        return headers

    async def metadata(self, session, route):
        async with session.get(self.config['base_url'] + route, headers=self._headers(),
                               allow_redirects=False) as response:
            if response.status != 200:
                raise metadata_refusal(response.status)
            if (response.content_length or 0) > FRAME_LIMIT:
                raise ProviderDenied('Remote model metadata oversized.')
            body = await response.read()
            if len(body) > FRAME_LIMIT:
                raise ProviderDenied('Remote model metadata oversized.')
            return json.loads(body)

    async def preflight(self, session):
        props = await self.metadata(session, '/props')
        models = await self.metadata(session, '/v1/models')
        if not isinstance(props, dict) or not isinstance(models, dict):
            raise ProviderDenied('Pinned remote model profile mismatch.')
        data = models.get('data')
        ids = [m.get('id') for m in data if isinstance(m, dict)] if isinstance(data, list) else []
        settings = props.get('default_generation_settings')
        settings = settings if isinstance(settings, dict) else {}
        model, pinned_build = self.config['model_path'], self.config['build']
        # The pin names the exact file; a registered endpoint may
        # name the server's --alias, which `/props` reports beside the file path.
        names = (props.get('model_path'),) if pinned_build is not None else (
            props.get('model_path'), props.get('model_alias'))
        path = props.get('model_path')
        if ((pinned_build is not None and props.get('build_info') != pinned_build)
                or not isinstance(path, str) or not path
                or model not in names
                or ids != [model]
                or (pinned_build is not None and settings.get('n_ctx') != self.config['context_tokens'])):
            raise ProviderDenied('Pinned remote model profile mismatch.')

    async def events(self, payload, credential):
        # The key is transport configuration, never a per-request credential.
        if credential is not None:
            raise ProviderDenied('Remote transport accepts no provider credential.')
        _validate_transport_payload(payload, self.profile)
        timeout = aiohttp.ClientTimeout(total=CALL_SECONDS, connect=5, sock_read=self.sock_read_timeout)
        async with self._session(timeout) as session:
            try:
                self._mark('preflight_started')
                await self.preflight(session)
                self._mark('preflight_completed')
            except Exception as exc:
                raise model_preflight_denied(exc) from exc
        queue = asyncio.Queue()
        progress = StreamProgress()
        self.stream_progress = progress
        if self.stream_observer is not None:
            self.stream_observer.stream_started()
        reader = asyncio.get_running_loop().create_task(self._read(payload, timeout, queue, progress=progress))
        self._readers.add(reader)
        reader.add_done_callback(self._readers.discard)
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
            if not ended and not reader.done():
                reader.cancel()
                try:
                    await reader
                except asyncio.CancelledError:
                    task = asyncio.current_task()
                    if task is not None and task.cancelling():
                        raise
                except Exception:
                    pass

    def _wire(self, payload):
        return {**payload, 'model': self.config['model_path']}

    @asynccontextmanager
    async def _post(self, session, payload, wire):
        def send():
            return session.post(self.config['base_url'] + self._path(payload), json=wire,
                                headers=self._headers(), allow_redirects=False)
        async with send() as response:
            if response.status not in (400, 422) or not self._without_extras(wire):
                yield response
                return
        async with send() as response:
            yield response

    def _without_extras(self, wire):
        """Whether ``wire`` had fields that a server can refuse, which this takes out."""
        return False

    def _path(self, payload):
        return '/v1/chat/completions'

    def _decoder(self, request_scope, payload):
        names = {item['function']['name'] for item in payload['tools']}
        if not names and payload.get('tool_choice') == 'none':
            # The answer-only round hides its tools (ADR 0111, final_tools), but
            # the server still returned Qwen's call (iteration 588). The broker,
            # which knows the turn's declarations, answers such a call with the
            # final round's no-effect result; refusing it here ended the turn.
            names = None
        decoder = SSEDecoder(request_scope, names, text_batch_seconds=self.text_batch_seconds)
        self._last_decoder = decoder
        return decoder

    @property
    def last_stream(self):
        """The shape of the newest stream: which delta fields carried values and
        how often, the finish reason, and counts. No content. Qwen's final
        rounds ended with output tokens and no answer, and nothing said what
        those tokens were (iteration 585, 2026-10-05)."""
        decoder = getattr(self, '_last_decoder', None)
        if decoder is None:
            return None
        reason = decoder.finish_reason if isinstance(decoder.finish_reason, str) else None
        return {'fields': dict(decoder.fields), 'finish_reason': reason and reason[:32],
                'text_bytes': decoder.answer_bytes, 'calls': len(decoder.calls), 'dropped': len(decoder.dropped)}

    async def _read(self, payload, timeout, queue, progress=None):
        timing = getattr(self, 'call_timing', None)
        refused = None
        began, headers_at, received = time.monotonic(), None, 0
        reused, trace = False, aiohttp.TraceConfig()

        async def reuse(_session, _context, _params):
            nonlocal reused
            reused = True
            self._mark('connection_reused')
        trace.on_connection_reuseconn.append(reuse)
        try:
            async with self._session(timeout, trace) as session:
                request_scope = hashlib.sha256(json.dumps(
                    payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
                wire = self._wire(payload)
                self._mark('provider_request_started')
                if timing is not None:
                    timing.request_started()
                async with self._post(session, payload, wire) as response:
                    headers_at = time.monotonic()
                    if response.status != 200:
                        body = await response.content.read(ERROR_BODY_LIMIT + 1)
                        raise ModelStreamSelectionDenied(
                            response.status, *error_diagnostic(body, status=response.status),
                            retry_after=response_retry_after(response),
                            reset_after=response_reset_after(response),
                        )
                    if not response.content_type.startswith('text/event-stream'):
                        raise ModelStreamSelectionDenied(200, 'content-type')
                    decoder = self._decoder(request_scope, payload)
                    if progress is not None:
                        decoder.progress = progress
                    drained = 0
                    first_chunk = True
                    async for chunk in response.content.iter_chunked(4096):
                        received += len(chunk)
                        if first_chunk:
                            self._mark('provider_first_chunk')
                            first_chunk = False
                        if refused is not None:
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
                                await queue.put(event)
                        except ProviderDenied as exc:
                            refused = exc
                            await queue.put(exc)
                    if refused is None:
                        for event in decoder.finish():
                            producer_event(timing, event)
                            await queue.put(event)
                        if self.stream_observer is not None:
                            self.stream_observer.stream_confirmed()
        except asyncio.CancelledError:
            if timing is not None:
                timing.failed(canceled=True)
            raise
        except BaseException as exc:
            if timing is not None:
                timing.failed()
            if isinstance(exc, aiohttp.ClientError):
                exc.stream_break = stream_break(exc, reused=reused, began=began, previous_end=self._last_stream_end,
                                                headers_at=headers_at, received=received, model=self.profile.model)
            if refused is None:
                await queue.put(exc)
        finally:
            self._last_stream_end = time.monotonic()
            if timing is not None:
                if refused is not None:
                    timing.failed()
                timing.finished()
            await queue.put(_STREAM_END)

    async def stop_readers(self):
        """Stop live readers and close the connection on this transport and any delegated child transports."""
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

    async def settle(self, timeout=600):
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
