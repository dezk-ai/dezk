"""Native AWS Bedrock Converse / ConverseStream model transport and profile."""

import asyncio
import base64
from copy import deepcopy
import hashlib
import http.client
import json
import re
import sys
import time
from urllib.parse import quote, urlsplit
from uuid import uuid5

import aiohttp
from yarl import URL

from .anthropic_model import (
    PROVIDER_TOOL_NAME,
    REFUSED_STOP_REASONS,
    AnthropicCredentialResolver,
    AnthropicResponseDenied,
    _section_label,
    response_json,
    tool_aliases,
)
from .aws_eventstream import EventStreamDecoder, EventStreamError
from .aws_sigv4 import (
    BEDROCK_REGION_RE,
    assume_role_async,
    assume_role_sync,
    parse_bedrock_credential,
    parse_bedrock_host,
    sign_request,
    sts_host_for_bedrock_host,
)
from .conversations import bounded_text
from .denials import DiagnosticDenied, NoEffectDiagnosticDenied
from .errors import ProviderDenied
from .local_model import PROFILE_VALIDATION_REQUEST, TEXT_BATCH_SECONDS, TOOL_CALL_NAMESPACE, TextBatcher
from .model_endpoint import endpoint_checked
from .model_family import resolve as resolve_family, with_turn_limits
from .model_performance_timing import decoded_output, producer_event, stream_break, unobserved_output
from .model_protocol import (
    MAX_ANSWER_BYTES,
    MAX_ARGUMENT_BYTES,
    MAX_CONTEXT_MESSAGES,
    MAX_TOOL_CALLS,
    UNAVAILABLE_TOOL,
    encode_context,
    image_count,
    validate_request,
)
from .remote_llama import ModelStreamSelectionDenied

BEDROCK_PROVIDER = 'aws-bedrock'
BEDROCK_KIND = 'bedrock'
BEDROCK_DIALECT = 'bedrock-converse'

STREAM_LIMIT = 4 * 1024 * 1024
ERROR_BODY_LIMIT = 4096
THINKING_REPLAY_LIMIT = 256 * 1024
_STREAM_END = object()
_CACHE_POINT = {'cachePoint': {'type': 'default'}}
_IMAGE_FORMATS = {
    'image/png': 'png',
    'image/jpeg': 'jpeg',
    'image/gif': 'gif',
    'image/webp': 'webp',
}


def _bedrock_image_blocks(images):
    if not isinstance(images, (list, tuple)) or len(images) > 4:
        raise ProviderDenied('Invalid Bedrock image list.')
    blocks = []
    for image in images:
        if (not isinstance(image, dict) or set(image) != {'media_type', 'data'}
                or image['media_type'] not in _IMAGE_FORMATS
                or type(image['data']) is not str or not image['data']
                or len(image['data']) > 5_300_000):
            raise ProviderDenied('Invalid Bedrock image.')
        try:
            decoded = base64.b64decode(image['data'], validate=True)
        except ValueError as exc:
            raise ProviderDenied('Invalid Bedrock image.') from exc
        if len(decoded) > 3_932_160:
            raise ProviderDenied('Invalid Bedrock image.')
        blocks.append({
            'image': {
                'format': _IMAGE_FORMATS[image['media_type']],
                'source': {'bytes': image['data']},
            },
        })
    return blocks


def _cache_points(value):
    count = 0
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if 'cachePoint' in item:
                if item != _CACHE_POINT:
                    return 99
                count += 1
            else:
                stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return count


class BedrockCredentialResolver(AnthropicCredentialResolver):
    """Resolve JSON AWS Bedrock credentials and optionally cache STS AssumeRole sessions."""

    PROVIDER = BEDROCK_PROVIDER

    def __init__(self, config, resolve, *, region='us-east-1', sts_host=None,
                 assume_role=assume_role_sync, wall=time.time):
        super().__init__(config, resolve)
        if not isinstance(region, str) or BEDROCK_REGION_RE.fullmatch(region) is None:
            raise ProviderDenied('Invalid Bedrock region configuration.')
        self.region = region
        self.sts_host = sts_host
        self._assume_role = assume_role
        self.wall = wall
        self._sts_cache = {}

    def __call__(self, grant, request):
        try:
            base = super().__call__(grant, request)
        except Exception:
            self._sts_cache.clear()
            raise
        raw_secret = base.pop('api_key', None)
        parsed = None
        try:
            try:
                parsed = parse_bedrock_credential(raw_secret)
            except ValueError:
                self._held = None
                self._sts_cache.clear()
                raise DiagnosticDenied('model-credential-unavailable') from None
            now = self.wall()
            self._sts_cache = {k: v for k, v in self._sts_cache.items() if now < v[1] - 300}
            if parsed['role_arn'] is not None:
                cache_key = (
                    self.config['handle'],
                    base['key_version'],
                    parsed['access_key_id'],
                    parsed['role_arn'],
                    parsed['external_id'],
                    self.region,
                    self.sts_host,
                )
                cached = self._sts_cache.get(cache_key)
                if cached is not None:
                    creds = dict(cached[0])
                else:
                    try:
                        assumed = self._assume_role(
                            parsed['access_key_id'],
                            parsed['secret_access_key'],
                            region=self.region,
                            role_arn=parsed['role_arn'],
                            external_id=parsed['external_id'],
                            session_token=parsed['session_token'],
                            sts_host=self.sts_host,
                        )
                    except (ValueError, OSError, TimeoutError, http.client.HTTPException):
                        raise DiagnosticDenied('model-credential-unavailable') from None
                    creds = {
                        'access_key_id': assumed['access_key_id'],
                        'secret_access_key': assumed['secret_access_key'],
                        'session_token': assumed['session_token'],
                    }
                    self._sts_cache[cache_key] = (dict(creds), assumed['expiration'])
            else:
                creds = {
                    'access_key_id': parsed['access_key_id'],
                    'secret_access_key': parsed['secret_access_key'],
                    'session_token': parsed['session_token'],
                }
            return {
                **creds,
                'provider_workspace': base['provider_workspace'],
                'key_id': base['key_id'],
                'key_version': base['key_version'],
            }
        finally:
            if isinstance(parsed, dict):
                parsed.clear()
            base.clear()
            del raw_secret


class BedrockProfileV2:
    """Closed profile mapping host-assembled model context to AWS Bedrock Converse."""

    accepts_closed_tools = True
    units = 'tokens'

    def __init__(self, endpoint, *, preserves_thinking=False):
        self.endpoint = endpoint_checked(endpoint)
        if self.endpoint['kind'] != BEDROCK_KIND:
            raise ProviderDenied('Endpoint profile kind mismatch.')
        self.model = self.endpoint['model']
        self.context_tokens = self.endpoint['context_tokens']
        self.max_output_tokens = self.endpoint['max_output_tokens']
        self.preserves_thinking = bool(preserves_thinking)
        self.presentation = resolve_family(BEDROCK_DIALECT, self.model, self.endpoint.get('family'))
        if self.presentation.server_settings() or (
                self.preserves_thinking and (
                    self.presentation.temperature is not None
                    or self.presentation.top_p is not None
                    or self.presentation.direct_host_tools)):
            raise ProviderDenied('Unsupported Bedrock family presentation.')
        self.accepts_images = self.endpoint.get('images') is True
        version = f"endpoint-r{self.endpoint['revision']}-bedrock-{'v2-thinking' if self.preserves_thinking else 'v1'}"
        if self.accepts_images:
            version += '+images'
        self.presentation, suffix = with_turn_limits(self.presentation, self.endpoint)
        self.version = self.presentation.versioned(version) + suffix
        self._tool_replay = {}
        self._replay_bytes = 0
        self.prompt_cache = False

    @property
    def accepts_tool_images(self):
        return self.accepts_images is True

    def enable_prompt_cache(self):
        self.prompt_cache = True
        return self.prompt_cache

    def charge(self, usage):
        return usage['input_tokens'] + usage['output_tokens']

    def remember_tool_response(self, blocks, calls):
        if not self.preserves_thinking or not calls:
            return
        if (not isinstance(blocks, list) or not isinstance(calls, dict)
                or not 1 <= len(calls) <= MAX_TOOL_CALLS
                or any(call_id in self._tool_replay for call_id in calls)):
            raise ProviderDenied('Invalid Bedrock thinking replay state.')
        raw = json.dumps(blocks, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
        if self._replay_bytes + len(raw) > THINKING_REPLAY_LIMIT:
            raise ProviderDenied('Bedrock thinking replay exceeds its worker bound.')
        visible = ''.join(block['text'] for block in blocks if isinstance(block, dict) and 'text' in block)
        group = object()
        saved = {
            'group': group,
            'blocks': deepcopy(blocks),
            'calls': deepcopy(calls),
            'visible': visible,
            'size': len(raw),
        }
        for call_id in calls:
            self._tool_replay[call_id] = saved
        self._replay_bytes += len(raw)

    @staticmethod
    def _append_blocks(messages, role, blocks):
        if messages and messages[-1]['role'] == role:
            messages[-1]['content'].extend(blocks)
        else:
            messages.append({'role': role, 'content': blocks})

    @staticmethod
    def _tools(tools):
        validate_request({
            'operation': 'model.respond',
            'schema': 2,
            'request': PROFILE_VALIDATION_REQUEST,
            'round': 1,
            'segment': [],
            'tools': tools,
        })
        result = []
        aliases = tool_aliases([tool['function']['name'] for tool in tools])
        for tool in tools:
            function = tool['function']
            spec = {
                'name': aliases[function['name']],
                'inputSchema': {'json': function['parameters']},
            }
            if function.get('description'):
                spec['description'] = function['description']
            result.append({'toolSpec': spec})
        return result, aliases

    def _messages(self, messages, tools, aliases, closed=()):
        from uuid import UUID

        if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_CONTEXT_MESSAGES:
            raise ProviderDenied('Invalid Bedrock model message count.')
        names = {item['function']['name'] for item in tools} | set(closed)
        result = []
        outstanding = {}
        replayed = set()
        replay_bytes = 0
        for message in messages:
            if not isinstance(message, dict):
                raise ProviderDenied('Unsupported Bedrock transcript record.')
            role = message.get('role')
            is_call = role == 'assistant' and set(message) == {'role', 'tool_calls'}
            if outstanding and role != 'tool' and not is_call:
                raise ProviderDenied('A Bedrock tool call is missing its result.')
            if role in ('user', 'assistant') and (set(message) == {'role', 'content'} or (
                    role == 'user' and set(message) == {'role', 'content', 'images'}
                    and self.accepts_images is True)):
                bounded_text(message['content'], 65536)
                image_blocks = _bedrock_image_blocks(message.get('images', ()))
                blocks = list(image_blocks)
                if message['content'].strip():
                    blocks.append({'text': message['content']})
                elif not image_blocks:
                    blocks.append({'text': '(empty)'})
                self._append_blocks(result, role, blocks)
            elif is_call:
                calls = message['tool_calls']
                if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_TOOL_CALLS:
                    raise ProviderDenied('Invalid Bedrock tool-call history.')
                blocks, pending = [], bool(outstanding)
                for call in calls:
                    if (not isinstance(call, dict) or set(call) != {'id', 'type', 'function'}
                            or call.get('type') != 'function'):
                        raise ProviderDenied('Invalid Bedrock tool-call history.')
                    try:
                        call_id = str(UUID(call['id']))
                    except (KeyError, ValueError, TypeError, AttributeError):
                        raise ProviderDenied('Invalid Bedrock tool-call history.') from None
                    function = call['function']
                    if (call_id != call['id'] or not isinstance(function, dict)
                            or set(function) != {'name', 'arguments'}
                            or function.get('name') not in names
                            or not isinstance(function.get('arguments'), dict)
                            or call_id in outstanding):
                        raise ProviderDenied('Invalid Bedrock tool-call history.')
                    raw = json.dumps(function['arguments'], sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False, allow_nan=False).encode()
                    if len(raw) > MAX_ARGUMENT_BYTES:
                        raise ProviderDenied('Invalid Bedrock tool-call history.')
                    replay = self._tool_replay.get(call_id)
                    if replay is not None:
                        expected = replay['calls'].get(call_id)
                        if (expected is None or expected['name'] != function['name']
                                or expected['arguments'] != function['arguments']
                                or expected['alias'] != aliases[function['name']] and not expected.get('undeclared')):
                            raise ProviderDenied('Bedrock thinking replay conflicts with tool history.')
                        group = replay['group']
                        if group not in replayed:
                            visible = replay['visible']
                            if visible:
                                if (not result or result[-1]['role'] != 'assistant'
                                        or any('text' not in item for item in result[-1]['content'])
                                        or ''.join(item['text'] for item in result[-1]['content'])
                                        not in (visible, '\n\n' + visible)):
                                    raise ProviderDenied('Bedrock thinking replay conflicts with visible history.')
                                result.pop()
                            self._append_blocks(result, 'assistant', deepcopy(replay['blocks']))
                            replayed.add(group)
                            replay_bytes += replay['size']
                        outstanding[call_id] = (function['name'], expected['provider_id'])
                    else:
                        outstanding[call_id] = (function['name'], call_id)
                        blocks.append({
                            'toolUse': {
                                'toolUseId': call_id,
                                'name': aliases[function['name']],
                                'input': function['arguments'],
                            },
                        })
                if (blocks and pending and len(result) >= 2 and result[-2]['role'] == 'assistant'
                        and result[-1]['role'] == 'user'
                        and all('toolResult' in item for item in result[-1]['content'])):
                    result[-2]['content'].extend(blocks)
                elif blocks:
                    self._append_blocks(result, 'assistant', blocks)
            elif role == 'tool' and (set(message) == {'role', 'tool_call_id', 'name', 'content'} or (
                    set(message) == {'role', 'tool_call_id', 'name', 'content', 'images'}
                    and self.accepts_tool_images is True)):
                call_id = message.get('tool_call_id')
                matched = outstanding.pop(call_id, None)
                if matched is None or matched[0] != message.get('name'):
                    raise ProviderDenied('Invalid Bedrock tool-result history.')
                bounded_text(message['content'], 65536)
                image_blocks = _bedrock_image_blocks(message['images']) if 'images' in message else []
                tool_content = list(image_blocks)
                if message['content'].strip():
                    tool_content.append({'text': message['content']})
                elif not tool_content:
                    tool_content.append({'text': '(empty)'})
                self._append_blocks(result, 'user', [{
                    'toolResult': {
                        'toolUseId': matched[1],
                        'content': tool_content,
                    },
                }])
            else:
                raise ProviderDenied('Unsupported Bedrock transcript record.')
        if outstanding or messages[-1].get('role') not in ('user', 'tool') or not result or result[0]['role'] != 'user':
            raise ProviderDenied('A Bedrock model round has an open transcript.')
        history_tool_aliases = {}
        for msg in result:
            for block in msg['content']:
                if 'toolUse' in block:
                    tname = block['toolUse']['name']
                    history_tool_aliases.setdefault(tname, tname)
        return result, replay_bytes, history_tool_aliases

    def request(self, context, *, allow_tools=True, closed_tools=()):
        if type(allow_tools) is not bool:
            raise ProviderDenied('Invalid host tool choice.')
        if not isinstance(context, dict) or set(context) != {'instructions', 'messages', 'tools'}:
            raise ProviderDenied('Invalid Bedrock model context.')
        if any(not isinstance(name, str) or not PROVIDER_TOOL_NAME.fullmatch(name) for name in closed_tools):
            raise ProviderDenied('Invalid closed tool name.')
        encoded = encode_context(context)
        bounded_text(context['instructions'], 65536)
        tools, aliases = self._tools(context['tools'])
        closed = sorted(set(closed_tools) - set(aliases))
        messages, replay_bytes, history_tool_aliases = self._messages(
            context['messages'], context['tools'],
            {**aliases, **{name: name for name in closed}}, closed,
        )
        bound = ((len(encoded) + replay_bytes) // 2 + 64 * (len(messages) + len(tools) + 1)
                 + 8192 + 2000 * image_count(context))
        if bound + self.max_output_tokens > self.context_tokens:
            raise DiagnosticDenied('model-context-limit')
        system = [{'text': context['instructions']}]
        inference_config = {'maxTokens': self.max_output_tokens}
        if self.presentation.temperature is not None:
            inference_config['temperature'] = self.presentation.temperature
        if self.presentation.top_p is not None:
            inference_config['topP'] = self.presentation.top_p
        payload = {
            'modelId': self.model,
            'system': system,
            'messages': messages,
            'inferenceConfig': inference_config,
        }
        has_tool_blocks = bool(history_tool_aliases)
        if tools and allow_tools:
            payload['toolConfig'] = {'tools': tools}
            payload['tool_name_map'] = {alias: name for name, alias in aliases.items()}
        elif has_tool_blocks:
            fallback_specs = [
                {'toolSpec': {'name': alias, 'inputSchema': {'json': {'type': 'object'}}}}
                for alias in sorted(history_tool_aliases)
            ]
            reverse_aliases = {alias: name for name, alias in aliases.items()}
            payload['toolConfig'] = {'tools': fallback_specs}
            payload['tool_name_map'] = {
                alias: reverse_aliases.get(alias, alias) for alias in sorted(history_tool_aliases)
            }
            payload['allow_tools'] = False
        if not allow_tools:
            payload['allow_tools'] = False
        if closed:
            payload['closed_tool_names'] = closed
        if self.prompt_cache:
            system.append(dict(_CACHE_POINT))
            remaining = 3
            for message in reversed(messages):
                if message['role'] != 'user' or remaining <= 1:
                    continue
                last_result = max((i for i, block in enumerate(message['content']) if 'toolResult' in block), default=-1)
                if last_result >= 0:
                    message['content'].insert(last_result + 1, dict(_CACHE_POINT))
                    remaining -= 1
            for message in reversed(messages):
                if message['role'] != 'user' or remaining <= 0:
                    continue
                last_text = max((
                    i for i, block in enumerate(message['content'])
                    if isinstance(block.get('text'), str) and not block['text'].startswith('<platform_runtime>')
                ), default=-1)
                if last_text >= 0:
                    if (last_text + 1 >= len(message['content'])
                            or message['content'][last_text + 1] != _CACHE_POINT):
                        message['content'].insert(last_text + 1, dict(_CACHE_POINT))
                    break
        return payload, bound, bound + self.max_output_tokens


def _validate_payload(payload, profile):
    allowed = {
        'modelId', 'system', 'messages', 'inferenceConfig', 'toolConfig',
        'tool_name_map', 'closed_tool_names', 'allow_tools',
    }
    required = {'modelId', 'system', 'messages', 'inferenceConfig'}
    if (not isinstance(payload, dict) or set(payload) - allowed or not required <= set(payload)
            or payload['modelId'] != profile.model
            or not isinstance(payload['inferenceConfig'], dict)
            or payload['inferenceConfig'].get('maxTokens') != profile.max_output_tokens
            or not isinstance(payload['system'], list) or not payload['system']
            or not isinstance(payload['messages'], list) or not payload['messages']
            or _cache_points(payload) > (4 if getattr(profile, 'prompt_cache', False) else 0)
            or ('allow_tools' in payload and payload['allow_tools'] is not False)
            or not isinstance(payload.get('closed_tool_names', []), list)
            or (('toolConfig' in payload) != ('tool_name_map' in payload))):
        raise ProviderDenied('Unregistered Bedrock request profile.')
    previous_role = None
    for message in payload['messages']:
        if (not isinstance(message, dict) or message.get('role') not in ('user', 'assistant')
                or message['role'] == previous_role or not isinstance(message.get('content'), list)):
            raise ProviderDenied('Unregistered Bedrock request profile.')
        previous_role = message['role']
    if payload['messages'][0]['role'] != 'user':
        raise ProviderDenied('Unregistered Bedrock request profile.')
    if 'toolConfig' in payload:
        tool_config = payload['toolConfig']
        if (not isinstance(tool_config, dict) or not isinstance(tool_config.get('tools'), list)
                or not isinstance(payload['tool_name_map'], dict)):
            raise ProviderDenied('Unregistered Bedrock request profile.')
        expected_names = {item.get('toolSpec', {}).get('name') for item in tool_config['tools']
                          if isinstance(item, dict) and 'toolSpec' in item}
        if (set(payload['tool_name_map']) != expected_names
                or any(not isinstance(name, str) or not name for name in payload['tool_name_map'].values())):
            raise ProviderDenied('Unregistered Bedrock request profile.')


class BedrockStreamDecoder:
    """Decode AWS Bedrock ConverseStream EventStream frames into closed broker events."""

    def __init__(self, request_scope, declared_tools, *, text_batch_seconds=TEXT_BATCH_SECONDS,
                 model='', bridge_array=False, cache=False, thinking=False, closed_tools=()):
        self.request_scope = request_scope
        self.closed_tools = frozenset(closed_tools)
        self.cache = bool(cache)
        self.cache_usage = {'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 0}
        self.declared_tools = dict(declared_tools)
        self.bridge_array = bridge_array
        self.model = model
        self.thinking = bool(thinking)
        self.batch = TextBatcher(text_batch_seconds)
        self.text_emitted = False
        self._stream = EventStreamDecoder()
        self.total = 0
        self.sequence = 0
        self.started = False
        self.blocks = {}
        self.stop_reason = None
        self.usage = None
        self.terminal = False
        self.answer_bytes = 0
        self.thinking_bytes = 0
        self.provider_blocks = None
        self.call_mappings = None

    def feed(self, chunk):
        if not isinstance(chunk, bytes):
            raise AnthropicResponseDenied('invalid-stream-chunk', field='response')
        self.total += len(chunk)
        if self.total > STREAM_LIMIT:
            raise AnthropicResponseDenied('stream-byte-limit-exceeded', field='response')
        try:
            frames = self._stream.feed(chunk)
        except EventStreamError:
            raise AnthropicResponseDenied('invalid-stream-frame', field='response') from None
        events = []
        for headers, payload_bytes in frames:
            if self.terminal:
                raise AnthropicResponseDenied('invalid-stream-framing', field='response')
            msg_type = headers.get(':message-type')
            if msg_type in ('exception', 'error'):
                raise AnthropicResponseDenied('returned-an-error-event', field='response')
            if msg_type != 'event':
                raise AnthropicResponseDenied('unsupported-stream-event', field='response')
            content_type = headers.get(':content-type')
            if content_type is not None and content_type != 'application/json':
                raise AnthropicResponseDenied('invalid-stream-frame', field='response')
            event_type = headers.get(':event-type')
            if not isinstance(event_type, str) or not event_type:
                raise AnthropicResponseDenied('unsupported-stream-event', field='response')
            try:
                value = response_json(payload_bytes)
            except (ValueError, UnicodeError, RecursionError):
                raise AnthropicResponseDenied('invalid-stream-frame', field='response') from None
            if not isinstance(value, dict):
                raise AnthropicResponseDenied('invalid-stream-frame', field='response')
            events.extend(self._event(event_type, value))
        return events

    def _event(self, kind, value):
        events = []
        if self.stop_reason is not None and kind != 'metadata':
            raise AnthropicResponseDenied('event-after-terminal', field='type')
        if kind == 'messageStart':
            self._event_message_start(value)
        elif kind == 'contentBlockStart':
            self._event_content_block_start(value)
        elif kind == 'contentBlockDelta':
            self._event_content_block_delta(value, events)
        elif kind == 'contentBlockStop':
            self._event_content_block_stop(value)
        elif kind == 'messageStop':
            self._event_message_stop(value, events)
        elif kind == 'metadata':
            self._event_metadata(value, events)
        else:
            raise AnthropicResponseDenied('unsupported-stream-event', field='response')
        return events

    def _event_message_start(self, value):
        if self.started:
            raise AnthropicResponseDenied('duplicate-message-start', field='response')
        if value.get('role') != 'assistant':
            raise AnthropicResponseDenied('invalid-message-start', field='response')
        self.started = True

    def _start_tool_use(self, index, tool_use):
        tool_id = tool_use.get('toolUseId')
        name = tool_use.get('name')
        if not isinstance(tool_id, str) or not tool_id:
            raise AnthropicResponseDenied('tool-start-id-invalid', field='content_block', kind='tool_use')
        if not isinstance(name, str):
            raise AnthropicResponseDenied('tool-start-name-undeclared', field='content_block', kind='tool_use')
        count = sum(item is not None and item['type'] == 'tool_use' for item in self.blocks.values())
        if (name in self.declared_tools or name in self.closed_tools
                or ('tool_call' in self.declared_tools.values()
                    and re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', name))) and count < MAX_TOOL_CALLS:
            undeclared = name not in self.declared_tools and name not in self.closed_tools
            self.blocks[index] = {
                'type': 'tool_use',
                'provider_id': tool_id,
                'alias': name,
                'name': 'tool_call' if undeclared else self.declared_tools.get(name, name),
                'undeclared': undeclared,
                'arguments': '',
            }
        elif not self.thinking and count >= MAX_TOOL_CALLS:
            self.blocks[index] = {'type': 'dropped'}
        elif UNAVAILABLE_TOOL in self.closed_tools and count < MAX_TOOL_CALLS:
            self.blocks[index] = {
                'type': 'tool_use',
                'provider_id': tool_id,
                'alias': UNAVAILABLE_TOOL,
                'name': UNAVAILABLE_TOOL,
                'undeclared': False,
                'unavailable': True,
                'arguments': '',
            }
        elif count >= MAX_TOOL_CALLS:
            raise AnthropicResponseDenied('tool-start-call-limit', field='content_block', kind='tool_use')
        else:
            raise AnthropicResponseDenied('tool-start-name-undeclared', field='content_block', kind='tool_use')

    def _event_content_block_start(self, value):
        index = value.get('contentBlockIndex')
        start = value.get('start')
        if (not self.started or type(index) is not int or index < 0
                or index in self.blocks or len(self.blocks) >= MAX_TOOL_CALLS + 16
                or not isinstance(start, dict)):
            raise AnthropicResponseDenied('invalid-content-block', field='response')
        if not start:
            self.blocks[index] = None
        elif set(start) == {'toolUse'} and isinstance(start['toolUse'], dict):
            self._start_tool_use(index, start['toolUse'])
        else:
            raise AnthropicResponseDenied('unsupported-block', field='content_block', kind='other')

    def _event_content_block_delta(self, value, events):
        index = value.get('contentBlockIndex')
        delta = value.get('delta')
        if (not self.started or type(index) is not int or index < 0
                or not isinstance(delta, dict)):
            raise AnthropicResponseDenied('invalid-content-delta', field='response')
        if index not in self.blocks:
            if len(self.blocks) >= MAX_TOOL_CALLS + 16:
                raise AnthropicResponseDenied('invalid-content-block', field='response')
            self.blocks[index] = None
        block = self.blocks[index]
        if block is not None and block.get('stopped'):
            raise AnthropicResponseDenied('invalid-content-delta', field='response')
        if set(delta) == {'text'} and isinstance(delta['text'], str):
            if block is None:
                block = self.blocks[index] = {'type': 'text', 'text': ''}
            if block['type'] != 'text':
                raise AnthropicResponseDenied('unsupported-delta', field='delta')
            text = delta['text']
            self.answer_bytes += len(text.encode())
            if self.answer_bytes > MAX_ANSWER_BYTES:
                raise AnthropicResponseDenied('model-answer-limit-exceeded', field='response')
            block['text'] += text
            self.batch.add(text)
            if text:
                decoded_output(self)
            if (text and not self.text_emitted) or self.batch.due():
                self._flush(events)
        elif set(delta) == {'toolUse'} and isinstance(delta['toolUse'], dict):
            tu = delta['toolUse']
            if block is None or block['type'] not in ('tool_use', 'dropped') or set(tu) != {'input'} or not isinstance(tu['input'], str):
                raise AnthropicResponseDenied('unsupported-delta', field='delta')
            if block['type'] == 'dropped' or block.get('oversized') or block.get('unavailable'):
                return
            block['arguments'] += tu['input']
            if tu['input']:
                decoded_output(self)
            if len(block['arguments'].encode()) > MAX_ARGUMENT_BYTES:
                if self.thinking:
                    raise AnthropicResponseDenied('tool-arguments-exceed-their-limit', field='response')
                block['arguments'], block['oversized'] = '', True
        elif set(delta) == {'reasoningContent'} and isinstance(delta['reasoningContent'], dict):
            unobserved_output(self)
            if not self.thinking:
                if block is None:
                    self.blocks[index] = {'type': 'dropped'}
                elif block['type'] != 'dropped':
                    raise AnthropicResponseDenied('unsupported-delta', field='delta')
                return
            if block is None:
                block = self.blocks[index] = {'type': 'reasoning', 'text': '', 'signature': '', 'redacted': None}
            if block['type'] != 'reasoning':
                raise AnthropicResponseDenied('unsupported-delta', field='delta')
            rc = delta['reasoningContent']
            if not rc or set(rc) - {'text', 'signature', 'redactedContent'}:
                raise AnthropicResponseDenied('unsupported-delta', field='delta')
            if 'text' in rc:
                if not isinstance(rc['text'], str):
                    raise AnthropicResponseDenied('unsupported-delta', field='delta')
                self.thinking_bytes += len(rc['text'].encode())
                if self.thinking_bytes > THINKING_REPLAY_LIMIT:
                    raise AnthropicResponseDenied('thinking-replay-limit-exceeded', field='response')
                block['text'] += rc['text']
            if 'signature' in rc:
                if not isinstance(rc['signature'], str):
                    raise AnthropicResponseDenied('unsupported-delta', field='delta')
                self.thinking_bytes += len(rc['signature'].encode())
                if self.thinking_bytes > THINKING_REPLAY_LIMIT:
                    raise AnthropicResponseDenied('thinking-replay-limit-exceeded', field='response')
                block['signature'] += rc['signature']
            if 'redactedContent' in rc:
                if not isinstance(rc['redactedContent'], str) or not rc['redactedContent']:
                    raise AnthropicResponseDenied('unsupported-delta', field='delta')
                self.thinking_bytes += len(rc['redactedContent'].encode())
                if self.thinking_bytes > THINKING_REPLAY_LIMIT:
                    raise AnthropicResponseDenied('thinking-replay-limit-exceeded', field='response')
                block['redacted'] = rc['redactedContent']
        else:
            raise AnthropicResponseDenied('unsupported-delta', field='delta')

    def _event_content_block_stop(self, value):
        index = value.get('contentBlockIndex')
        if type(index) is not int or index not in self.blocks:
            raise AnthropicResponseDenied('invalid-block-stop', field='index')
        block = self.blocks[index]
        if block is None:
            block = self.blocks[index] = {'type': 'text', 'text': ''}
        if block.get('stopped'):
            raise AnthropicResponseDenied('invalid-block-stop', field='index')
        if block['type'] == 'reasoning' and not (block['signature'] or block['redacted']):
            raise AnthropicResponseDenied('missing-thinking-signature', field='response')
        block['stopped'] = True

    def _event_message_stop(self, value, events):
        if not self.started or self.stop_reason is not None:
            raise AnthropicResponseDenied('invalid-terminal', field='stopReason')
        reason = value.get('stopReason')
        if reason not in ('end_turn', 'tool_use', 'max_tokens'):
            mapped = {
                'stop_sequence': 'stop-sequence',
                'content_filtered': 'refusal',
                'guardrail_intervened': 'refusal',
                'model_context_window_exceeded': 'context-window',
            }
            label = mapped.get(reason) or REFUSED_STOP_REASONS.get(reason, 'other')
            raise AnthropicResponseDenied('unsupported-stop-reason-' + label, field='stopReason')
        open_blocks = [block for block in self.blocks.values() if block is not None and not block.get('stopped')]
        if (open_blocks and reason == 'max_tokens' and not self.thinking
                and all(block['type'] in ('text', 'tool_use') for block in open_blocks)):
            for block in open_blocks:
                block['stopped'] = True
            open_blocks = []
        if open_blocks:
            raise AnthropicResponseDenied(
                'terminal-with-open-block-' + reason.replace('_', '-'),
                field='stopReason', kind=open_blocks[0]['type'],
            )
        self.stop_reason = reason
        if self.usage is not None:
            self._finalize(events)

    def _event_metadata(self, value, events):
        usage = value.get('usage')
        if (not self.started or self.usage is not None or not isinstance(usage, dict)
                or not {'inputTokens', 'outputTokens'} <= set(usage)):
            raise AnthropicResponseDenied('unsupported-usage', field='usage')
        counters = ('inputTokens', 'outputTokens', 'cacheReadInputTokens', 'cacheWriteInputTokens')
        if any(type(usage[name]) is not int or usage[name] < 0 for name in counters if name in usage):
            raise AnthropicResponseDenied('unsupported-usage', field='usage')
        cache_read = usage.get('cacheReadInputTokens', 0)
        cache_write = usage.get('cacheWriteInputTokens', 0)
        if not self.cache and (cache_read != 0 or cache_write != 0):
            raise AnthropicResponseDenied('unsupported-usage', field='usage')
        total_input = usage['inputTokens'] + cache_read + cache_write
        self.usage = {'input_tokens': total_input, 'output_tokens': usage['outputTokens']}
        if self.cache:
            self.cache_usage['cache_read_input_tokens'] = cache_read
            self.cache_usage['cache_creation_input_tokens'] = cache_write
        if self.stop_reason is not None:
            self._finalize(events)

    def _finalize(self, events):
        if any(block is not None and not block.get('stopped') for block in self.blocks.values()):
            raise AnthropicResponseDenied('content-block-remained-open', field='response')
        calls = [block for _, block in sorted(self.blocks.items())
                 if block is not None and block['type'] == 'tool_use']
        truncated = bool(calls) and self.stop_reason == 'max_tokens'
        if truncated and self.thinking:
            raise AnthropicResponseDenied('incomplete-tool-call-output', field='response')
        if not truncated and calls and self.stop_reason == 'end_turn':
            self.stop_reason = 'tool_use'
        if (not calls and self.stop_reason == 'tool_use'
                and any(block is not None and block['type'] == 'text' and block['text'].strip()
                        for block in self.blocks.values())):
            self.stop_reason = 'end_turn'
        if not truncated and bool(calls) != (self.stop_reason == 'tool_use'):
            raise AnthropicResponseDenied('tool-call-terminal-mismatch', field='response')
        self._flush(events)
        preserved = self._preserved_blocks(truncated)
        mappings = self._emit_tool_calls(calls, truncated, events)
        if self.thinking and calls:
            self.provider_blocks = preserved
            self.call_mappings = mappings
        terminal = 'response.incomplete' if self.stop_reason == 'max_tokens' else 'response.completed'
        response = {'usage': dict(self.usage)}
        if self.stop_reason == 'max_tokens':
            response['incomplete_details'] = {'reason': 'max_output_tokens'}
        if self.cache:
            response['cache'] = {
                'read': self.cache_usage['cache_read_input_tokens'],
                'write': self.cache_usage['cache_creation_input_tokens'],
            }
        events.append(self._emit(terminal, response=response))
        self.terminal = True

    def _preserved_blocks(self, truncated):
        preserved = []
        for _, block in sorted(self.blocks.items()):
            if block is None:
                continue
            if block['type'] == 'reasoning':
                if block['redacted'] is not None:
                    preserved.append({'reasoningContent': {'redactedContent': block['redacted']}})
                else:
                    preserved.append({'reasoningContent': {'reasoningText': {
                        'text': block['text'],
                        'signature': block['signature'],
                    }}})
            elif block['type'] == 'text':
                preserved.append({'text': block['text']})
            elif block['type'] == 'tool_use' and not (truncated or block.get('oversized')):
                try:
                    arguments = response_json(block['arguments'] or '{}')
                except (ValueError, RecursionError):
                    raise AnthropicResponseDenied('invalid-tool-call-output', field='response') from None
                if not isinstance(arguments, dict):
                    raise AnthropicResponseDenied('invalid-tool-call-output', field='response')
                preserved.append({'toolUse': {
                    'toolUseId': block['provider_id'],
                    'name': block['alias'],
                    'input': arguments,
                }})
        return preserved

    def _emit_tool_calls(self, calls, truncated, events):
        mappings = {}
        for position, call in enumerate(calls):
            marker = 'oversized' if call.get('oversized') else 'truncated' if truncated else None
            if marker is not None:
                raw = json.dumps({'name': call['name'], marker: True, 'provider_id': call['provider_id']},
                                 sort_keys=True, separators=(',', ':'))
                call_id = str(uuid5(TOOL_CALL_NAMESPACE, self.request_scope + '\0' + str(position) + '\0' + raw))
                events.append(self._emit('response.output_item.done', item={
                    'type': 'function_call', 'call_id': call_id, 'name': call['name'],
                    'arguments': {}, marker: True,
                }))
                continue
            try:
                arguments = response_json(call['arguments'] or '{}')
            except (ValueError, RecursionError):
                raise AnthropicResponseDenied('invalid-tool-call-output', field='response') from None
            if not isinstance(arguments, dict):
                raise AnthropicResponseDenied('invalid-tool-call-output', field='response')
            if call['undeclared']:
                target = {'name': call['alias'], 'arguments': arguments}
                arguments = {'calls': [target]} if self.bridge_array else target
            raw = json.dumps({'name': call['name'], 'arguments': arguments},
                             sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
            call_id = str(uuid5(TOOL_CALL_NAMESPACE, self.request_scope + '\0' + str(position) + '\0' + raw))
            mappings[call_id] = {
                'provider_id': call['provider_id'],
                'name': call['name'],
                'alias': call['alias'],
                'arguments': arguments,
                'undeclared': call['undeclared'],
            }
            events.append(self._emit('response.output_item.done', item={
                'type': 'function_call', 'call_id': call_id,
                'name': call['name'], 'arguments': arguments,
            }))
        return mappings

    def _flush(self, events):
        if self.batch.pending:
            text = self.batch.take()
            self.text_emitted = self.text_emitted or bool(text)
            events.append(self._emit('response.output_text.delta', delta=text))

    def _emit(self, kind, **fields):
        result = {'type': kind, 'sequence_number': self.sequence, **fields}
        self.sequence += 1
        return result

    def finish(self):
        try:
            self._stream.finish()
        except EventStreamError:
            raise AnthropicResponseDenied('stream-ended-without-a-complete-terminal-frame', field='response') from None
        if not self.terminal:
            raise AnthropicResponseDenied('stream-ended-without-a-complete-terminal-frame', field='response')


def _classify_http_error(status, error_type, body):
    """Map Bedrock HTTP error status/type/message to a closed denial code without retaining provider text."""
    etype = (error_type or '').split(':', 1)[0].strip()
    if status in (401, 403) or etype in (
            'AccessDeniedException', 'UnrecognizedClientException',
            'InvalidSignatureException', 'ExpiredTokenException'):
        return 'provider-authentication'
    if status == 429 or etype in ('ThrottlingException', 'ServiceQuotaExceededException'):
        return 'provider-rate-limit'
    if isinstance(body, bytes) and len(body) <= ERROR_BODY_LIMIT:
        try:
            parsed = response_json(body)
        except (ValueError, UnicodeError, RecursionError):
            parsed = None
        if isinstance(parsed, dict):
            msg = parsed.get('message')
            if isinstance(msg, str):
                lowered = msg.lower()
                if any(phrase in lowered for phrase in (
                        'too many tokens', 'input is too long', 'context window',
                        'prompt is too long', 'maximum number of tokens')):
                    return 'model-context-limit'
    return 'provider-request-refused'


async def _read_bounded_error(response):
    body = bytearray()
    try:
        async with asyncio.timeout(2):
            async for chunk in response.content.iter_chunked(4096):
                body.extend(chunk)
                if len(body) > ERROR_BODY_LIMIT:
                    return b''
    except Exception:
        return b''
    return bytes(body)


class BedrockTransport:
    """Stream ConverseStream responses from AWS Bedrock Runtime with SigV4 signing."""

    retry_pre_send_connect_timeout = True
    stream_observer = None

    def __init__(self, endpoint, profile, *, sock_read_timeout=60, text_batch_seconds=TEXT_BATCH_SECONDS,
                 assume_role=assume_role_async):
        self.endpoint = endpoint_checked(endpoint)
        if self.endpoint['kind'] != BEDROCK_KIND or getattr(profile, 'model', None) != self.endpoint['model']:
            raise ProviderDenied('Endpoint transport kind mismatch.')
        if type(sock_read_timeout) not in (int, float) or not 1 <= sock_read_timeout <= 300:
            raise ProviderDenied('Invalid Bedrock read timeout.')
        parts = urlsplit(self.endpoint['base_url'])
        self.host = parts.hostname
        try:
            self.region, self.control_host = parse_bedrock_host(self.host)
        except ValueError:
            raise ProviderDenied('Invalid Bedrock endpoint.') from None
        self.sts_host = sts_host_for_bedrock_host(self.host)
        self.profile = profile
        self.sock_read_timeout = sock_read_timeout
        self.text_batch_seconds = text_batch_seconds
        self._assume_role = assume_role
        self._readers = set()
        self._connector = None
        self._requests = 0
        self._last_stream_end = None
        self.timings = []

    def for_child(self):
        clone = type(self)(
            self.endpoint, self.profile,
            sock_read_timeout=self.sock_read_timeout,
            text_batch_seconds=self.text_batch_seconds,
            assume_role=self._assume_role,
        )
        clone.stream_observer = self.stream_observer
        return clone

    def _mark(self, stage, request, began):
        self.timings.append({
            'stage': stage,
            'request': request,
            'at': time.time(),
            'elapsed_seconds': round(time.monotonic() - began, 6),
        })
        del self.timings[:-512]

    def _trace(self, request, began):
        trace = aiohttp.TraceConfig()
        for signal, stage in (
                (trace.on_dns_resolvehost_start, 'dns_started'),
                (trace.on_dns_resolvehost_end, 'dns_completed'),
                (trace.on_connection_create_start, 'connection_started'),
                (trace.on_connection_create_end, 'connection_completed'),
                (trace.on_connection_reuseconn, 'connection_reused')):
            async def mark(_session, _context, _params, stage=stage):
                self._mark(stage, request, began)
            signal.append(mark)
        return trace

    def _credential(self, value):
        key = self.endpoint['key']
        meta_fields = ('provider_workspace', 'key_id', 'key_version')
        if (not isinstance(value, dict)
                or any(value.get(field) != key[field] for field in meta_fields)):
            raise ProviderDenied('Bedrock round credential unavailable.')
        if set(value) == {'api_key', *meta_fields}:
            if not isinstance(value['api_key'], str) or not value['api_key']:
                raise ProviderDenied('Bedrock round credential unavailable.')
            return {'api_key': value['api_key']}
        if set(value) == {'access_key_id', 'secret_access_key', 'session_token', *meta_fields}:
            if (not isinstance(value['access_key_id'], str) or not value['access_key_id']
                    or not isinstance(value['secret_access_key'], str) or not value['secret_access_key']
                    or (value['session_token'] is not None and not isinstance(value['session_token'], str))):
                raise ProviderDenied('Bedrock round credential unavailable.')
            return {
                'access_key_id': value['access_key_id'],
                'secret_access_key': value['secret_access_key'],
                'session_token': value['session_token'],
            }
        raise ProviderDenied('Bedrock round credential unavailable.')

    async def events(self, payload, credential):
        _validate_payload(payload, self.profile)
        checked = self._credential(credential)
        timeout = aiohttp.ClientTimeout(total=600, connect=5, sock_read=self.sock_read_timeout)
        queue = asyncio.Queue()
        if self.stream_observer is not None:
            self.stream_observer.stream_started()
        reader = asyncio.get_running_loop().create_task(
            self._read(payload, checked, timeout, queue))
        self._readers.add(reader)
        reader.add_done_callback(self._readers.discard)
        del checked
        while True:
            item = await queue.get()
            if item is _STREAM_END:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    async def _resolve_signing_creds(self, credential):
        if 'api_key' not in credential:
            return credential
        raw = credential.pop('api_key')
        parsed = None
        try:
            try:
                parsed = parse_bedrock_credential(raw)
            except ValueError:
                raise DiagnosticDenied('model-credential-unavailable') from None
            if parsed['role_arn'] is not None:
                try:
                    assumed = await self._assume_role(
                        parsed['access_key_id'],
                        parsed['secret_access_key'],
                        region=self.region,
                        role_arn=parsed['role_arn'],
                        external_id=parsed['external_id'],
                        session_token=parsed['session_token'],
                        sts_host=self.sts_host,
                    )
                except (ValueError, OSError, TimeoutError, aiohttp.ClientError):
                    raise DiagnosticDenied('model-credential-unavailable') from None
                return {
                    'access_key_id': assumed['access_key_id'],
                    'secret_access_key': assumed['secret_access_key'],
                    'session_token': assumed['session_token'],
                }
            return {
                'access_key_id': parsed['access_key_id'],
                'secret_access_key': parsed['secret_access_key'],
                'session_token': parsed['session_token'],
            }
        finally:
            if isinstance(parsed, dict):
                parsed.clear()
            del raw

    async def _read(self, payload, credential, timeout, queue):
        timing = getattr(self, 'call_timing', None)
        refused = None
        self._requests += 1
        request, began = self._requests, time.monotonic()
        outcome = 'stream_failed'
        headers_at, received = None, 0
        signing_creds = None
        self._mark('request_started', request, began)
        try:
            signing_creds = await self._resolve_signing_creds(credential)
            scope = hashlib.sha256(json.dumps(
                payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                allow_nan=False).encode()).hexdigest()
            declared = {} if payload.get('allow_tools', True) is False else payload.get('tool_name_map', {})
            wire = {key: value for key, value in payload.items()
                    if key not in ('modelId', 'tool_name_map', 'closed_tool_names', 'allow_tools')}
            body_bytes = json.dumps(
                wire, ensure_ascii=False, separators=(',', ':'), allow_nan=False,
            ).encode('utf-8')
            path = f"/model/{quote(self.profile.model, safe='')}/converse-stream"
            signed_headers = sign_request(
                'POST', self.host, path, '',
                {'content-type': 'application/json', 'accept': 'application/vnd.amazon.eventstream'},
                body_bytes, region=self.region, service='bedrock',
                access_key_id=signing_creds['access_key_id'],
                secret_access_key=signing_creds['secret_access_key'],
                session_token=signing_creds.get('session_token'),
            )
            signing_creds.clear()
            credential.clear()
            if self._connector is None or self._connector.closed:
                self._connector = aiohttp.TCPConnector(use_dns_cache=False)
            async with aiohttp.ClientSession(
                    timeout=timeout, trust_env=False, connector=self._connector,
                    connector_owner=False, cookie_jar=aiohttp.DummyCookieJar(),
                    trace_configs=[self._trace(request, began)]) as session:
                if timing is not None:
                    timing.request_started()
                async with session.post(URL(self.endpoint['base_url'] + path, encoded=True), data=body_bytes,
                                        headers=signed_headers, allow_redirects=False) as response:
                    self._mark('response_headers', request, began)
                    headers_at = time.monotonic()
                    if response.status != 200:
                        error_body = await _read_bounded_error(response)
                        if 500 <= response.status <= 599:
                            raise ModelStreamSelectionDenied(response.status, 'provider-error-other')
                        code = _classify_http_error(
                            response.status, response.headers.get('x-amzn-errortype'), error_body,
                        )
                        raise NoEffectDiagnosticDenied(code)
                    content_type = response.content_type or ''
                    if not content_type.startswith('application/vnd.amazon.eventstream'):
                        raise DiagnosticDenied('provider-response-invalid')
                    tools = payload.get('toolConfig', {}).get('tools', ())
                    bridge = next((tool for tool in tools
                                   if declared.get(tool.get('toolSpec', {}).get('name')) == 'tool_call'), None)
                    bridge_schema = bridge.get('toolSpec', {}).get('inputSchema', {}).get('json', {}) if bridge else {}
                    bridge_array = bool(bridge and 'calls' in bridge_schema.get('properties', {}))
                    cache = getattr(self.profile, 'prompt_cache', False)
                    decoder = BedrockStreamDecoder(
                        scope, declared, text_batch_seconds=self.text_batch_seconds,
                        model=self.profile.model, bridge_array=bridge_array, cache=cache,
                        thinking=getattr(self.profile, 'preserves_thinking', False),
                        closed_tools=payload.get('closed_tool_names', ()),
                    )
                    self.last_cache_usage = decoder.cache_usage if cache else None
                    drained = 0
                    captured = False
                    first_text = first_queued = False
                    async for chunk in response.content.iter_chunked(4096):
                        received += len(chunk)
                        if refused is not None:
                            drained += len(chunk)
                            if drained > STREAM_LIMIT:
                                raise ProviderDenied('Bedrock stream byte limit exceeded.')
                            continue
                        try:
                            if timing is not None:
                                decoder.call_timing = timing
                                decoder.call_received_at = timing.monotonic()
                            emitted = decoder.feed(chunk)
                            if decoder.answer_bytes and not first_text:
                                first_text = True
                                self._mark('first_text_decoded', request, began)
                            if decoder.terminal and decoder.call_mappings and not captured:
                                self.profile.remember_tool_response(
                                    decoder.provider_blocks, decoder.call_mappings)
                                captured = True
                            for event in emitted:
                                producer_event(timing, event)
                                if (not first_queued and event.get('type') == 'response.output_text.delta'
                                        and event.get('delta')):
                                    first_queued = True
                                    self._mark('first_text_queued', request, began)
                                await queue.put(event)
                        except ProviderDenied as exc:
                            refused = exc
                            await queue.put(exc)
                    if refused is None:
                        decoder.finish()
                        if self.stream_observer is not None:
                            self.stream_observer.stream_confirmed()
                        if cache:
                            def digest(value):
                                return hashlib.sha256(json.dumps(
                                    value, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=False).encode()).hexdigest()[:8]
                            text = payload['system'][0]['text']
                            sections = text.split('\n\n')
                            previous = getattr(self, '_last_system_sections', None)
                            self._last_system_sections = sections
                            changed = ([] if previous is None else
                                       sorted({_section_label(item) for item in set(sections) ^ set(previous)}))
                            print('Bedrock cache: write=%d read=%d system=%s tools=%s messages=%d changed=%s' % (
                                decoder.cache_usage['cache_creation_input_tokens'],
                                decoder.cache_usage['cache_read_input_tokens'],
                                digest(payload['system']),
                                digest(payload.get('toolConfig', {}).get('tools', [])),
                                len(payload['messages']), ','.join(changed) or '-'),
                                file=sys.stderr, flush=True)
                    if refused is None:
                        outcome = 'stream_completed'
        except asyncio.CancelledError:
            if timing is not None:
                timing.failed(canceled=True)
            outcome = 'stream_cancelled'
            raise
        except BaseException as exc:
            if timing is not None:
                timing.failed()
            if isinstance(exc, aiohttp.ClientError):
                exc.stream_break = stream_break(
                    exc, reused=any(item['stage'] == 'connection_reused' and item['request'] == request
                                    for item in self.timings),
                    began=began, previous_end=self._last_stream_end, headers_at=headers_at,
                    received=received, model=self.profile.model,
                )
            if refused is None:
                await queue.put(exc)
        finally:
            self._last_stream_end = time.monotonic()
            if timing is not None:
                if refused is not None:
                    timing.failed()
                timing.finished()
            self._mark(outcome, request, began)
            if isinstance(signing_creds, dict):
                signing_creds.clear()
            credential.clear()
            await queue.put(_STREAM_END)

    async def stop_readers(self):
        cancellation = None
        pending = tuple(task for task in self._readers if not task.done())
        if pending:
            for task in pending:
                task.cancel()
            from .async_host_gate import _drain
            _, cancellation = await _drain(asyncio.gather(*pending, return_exceptions=True))
        if self._connector is not None:
            await self._connector.close()
            self._connector = None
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
        if settled and self._connector is not None:
            await self._connector.close()
            self._connector = None
        for child in list(getattr(self, '_child_transports', ())):
            child_settle = getattr(child, 'settle', None)
            if callable(child_settle):
                if not await child_settle(timeout=timeout):
                    settled = False
        return settled
