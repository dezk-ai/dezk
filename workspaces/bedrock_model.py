"""Native AWS Bedrock Converse / ConverseStream model transport and profile."""

import asyncio
import hashlib
import http.client
import json
import time
from urllib.parse import quote, urlsplit

import aiohttp
from yarl import URL

from .anthropic_bedrock_common import (
    ERROR_BODY_LIMIT,
    REFUSED_STOP_REASONS,
    STREAM_END as _STREAM_END,
    STREAM_LIMIT,
    BaseClaudeProfile,
    BaseClaudeStreamDecoder,
    BaseClaudeTransport,
    ClaudeResponseDenied as AnthropicResponseDenied,
    parse_tool_arguments,
    read_bounded_error,
    strict_json_loads as response_json,
    validate_images,
)
from .anthropic_model import AnthropicCredentialResolver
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
from .denials import DiagnosticDenied, NoEffectDiagnosticDenied, response_retry_after
from .errors import ProviderDenied
from .local_model import TEXT_BATCH_SECONDS
from .model_endpoint import endpoint_checked
from .model_family import resolve as resolve_family, with_turn_limits
from .model_performance_timing import decoded_output, unobserved_output
from .model_protocol import MAX_TOOL_CALLS
from .remote_llama import ModelStreamSelectionDenied

BEDROCK_PROVIDER = 'aws-bedrock'
BEDROCK_KIND = 'bedrock'
BEDROCK_DIALECT = 'bedrock-converse'

_CACHE_POINT = {'cachePoint': {'type': 'default'}}
_IMAGE_FORMATS = {
    'image/png': 'png',
    'image/jpeg': 'jpeg',
    'image/gif': 'gif',
    'image/webp': 'webp',
}


def _bedrock_image_blocks(images):
    return validate_images(
        images,
        _IMAGE_FORMATS,
        5_300_000,
        lambda image: {
            'image': {
                'format': _IMAGE_FORMATS[image['media_type']],
                'source': {'bytes': image['data']},
            },
        },
        'Bedrock',
        max_decoded_len=3_932_160,
    )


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


class BedrockProfileV2(BaseClaudeProfile):
    """Closed profile mapping host-assembled model context to AWS Bedrock Converse."""

    _provider_label = 'Bedrock'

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
        self._init_profile_state()

    @property
    def accepts_tool_images(self):
        return self.accepts_images is True

    @classmethod
    def _tools(cls, tools):
        aliases = cls._validate_and_alias_tools(tools)
        result = []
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

    def _is_text_or_user_image_message(self, message, role):
        return set(message) == {'role', 'content'} or (
            role == 'user' and set(message) == {'role', 'content', 'images'} and self.accepts_images is True
        )

    @staticmethod
    def _format_text_blocks(message):
        image_blocks = _bedrock_image_blocks(message.get('images', ()))
        blocks = list(image_blocks)
        if message['content'].strip():
            blocks.append({'text': message['content']})
        elif not image_blocks:
            blocks.append({'text': '(empty)'})
        return blocks

    @staticmethod
    def _matches_visible_assistant_block(result, visible):
        return bool(
            result and result[-1]['role'] == 'assistant'
            and not any('text' not in item for item in result[-1]['content'])
            and ''.join(item['text'] for item in result[-1]['content']) in (visible, '\n\n' + visible)
        )

    @staticmethod
    def _format_tool_use_block(call_id, alias, arguments):
        return {'toolUse': {'toolUseId': call_id, 'name': alias, 'input': arguments}}

    @staticmethod
    def _is_tool_result_block(item):
        return 'toolResult' in item

    def _is_tool_result_input(self, message):
        return set(message) == {'role', 'tool_call_id', 'name', 'content'} or (
            set(message) == {'role', 'tool_call_id', 'name', 'content', 'images'}
            and self.accepts_tool_images is True
        )

    @staticmethod
    def _format_tool_result_block(tool_use_id, message):
        image_blocks = _bedrock_image_blocks(message['images']) if 'images' in message else []
        tool_content = list(image_blocks)
        if message['content'].strip():
            tool_content.append({'text': message['content']})
        elif not tool_content:
            tool_content.append({'text': '(empty)'})
        return {'toolResult': {'toolUseId': tool_use_id, 'content': tool_content}}

    @staticmethod
    def _is_open_transcript(messages, result, outstanding):
        return bool(outstanding) or messages[-1].get('role') not in ('user', 'tool') or not result or result[0]['role'] != 'user'

    def _messages(self, messages, tools, aliases, closed=()):
        result, replay_bytes = self._convert_messages(messages, tools, aliases, closed)
        history_tool_aliases = {}
        for msg in result:
            for block in msg['content']:
                if 'toolUse' in block:
                    tname = block['toolUse']['name']
                    history_tool_aliases.setdefault(tname, tname)
        return result, replay_bytes, history_tool_aliases

    def request(self, context, *, allow_tools=True, closed_tools=(), measured=None, estimate_only=False):
        encoded, tools, aliases, closed = self._prepare_request_common(context, allow_tools, closed_tools)
        messages, replay_bytes, history_tool_aliases = self._messages(
            context['messages'], context['tools'],
            {**aliases, **{name: name for name in closed}}, closed,
        )
        bound = self._resolve_bound(
            encoded, replay_bytes, len(messages), len(tools), context, measured, estimate_only
        )
        if estimate_only:
            return bound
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
            # Keep full toolConfig.tools on final rounds to preserve Bedrock KV cache.
            reverse_aliases = {alias: name for name, alias in aliases.items()}
            kept_tools = list(tools)
            kept_names = {
                entry['toolSpec']['name']
                for entry in kept_tools
                if isinstance(entry, dict) and 'toolSpec' in entry
            }
            kept_map = {alias: name for name, alias in aliases.items()}
            for alias in sorted(history_tool_aliases):
                if alias not in kept_names:
                    kept_tools.append({'toolSpec': {'name': alias, 'inputSchema': {'json': {'type': 'object'}}}})
                    kept_names.add(alias)
                    kept_map.setdefault(alias, reverse_aliases.get(alias, alias))
            payload['toolConfig'] = {'tools': kept_tools}
            payload['tool_name_map'] = kept_map
            payload['allow_tools'] = False
        if not allow_tools:
            payload['allow_tools'] = False
        if closed:
            payload['closed_tool_names'] = closed
        if self.prompt_cache:
            system.append(dict(_CACHE_POINT))
            remaining = 3
            # Amazon Nova takes a cache point after a text only; it refuses a request with one after a tool result.
            after_results = 'amazon.nova' not in self.model
            for message in reversed(messages):
                if message['role'] != 'user' or remaining <= 1 or not after_results:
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
        self._drop_unbound_thinking(payload)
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


class BedrockStreamDecoder(BaseClaudeStreamDecoder):
    """Decode AWS Bedrock ConverseStream EventStream frames into closed broker events."""

    def __init__(self, request_scope, declared_tools, *, text_batch_seconds=TEXT_BATCH_SECONDS,
                 model='', bridge_array=False, cache=False, thinking=False, closed_tools=()):
        self._init_decoder_state(
            request_scope, declared_tools,
            text_batch_seconds=text_batch_seconds,
            model=model,
            bridge_array=bridge_array,
            cache=cache,
            thinking=thinking,
            closed_tools=closed_tools,
        )
        self._stream = EventStreamDecoder()
        self.started = False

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
                exc_type = headers.get(':exception-type')
                norm_type = exc_type.strip().lower() if isinstance(exc_type, str) else ''
                if msg_type == 'exception' and not self.started and not self.sequence:
                    if norm_type == 'throttlingexception':
                        raise _throttling_denial(429)
                    if norm_type in ('internalserverexception', 'serviceunavailableexception',
                                     'modelstreamerrorexception'):
                        raise ModelStreamSelectionDenied(
                            500 if norm_type == 'internalserverexception' else 503, 'provider-error-other')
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
            self._note_progress(value['start'])
        elif kind == 'contentBlockDelta':
            self._event_content_block_delta(value, events)
            self._note_progress(value['delta'])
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
        if self._record_tool_use_start(index, tool_id, name):
            return
        if self._count_tool_uses() >= MAX_TOOL_CALLS:
            raise AnthropicResponseDenied('tool-start-call-limit', field='content_block', kind='tool_use')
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
            if delta['text']:
                decoded_output(self)
            self._append_text_delta(block, delta['text'], events)
        elif set(delta) == {'toolUse'} and isinstance(delta['toolUse'], dict):
            tu = delta['toolUse']
            if (block is None or block['type'] not in ('tool_use', 'dropped')
                    or set(tu) != {'input'} or not isinstance(tu['input'], str)):
                raise AnthropicResponseDenied('unsupported-delta', field='delta')
            if block['type'] == 'dropped' or block.get('oversized') or block.get('unavailable'):
                return
            if tu['input']:
                decoded_output(self)
            self._append_tool_input_delta(block, tu['input'])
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
                self._charge_thinking_bytes(rc['text'])
                block['text'] += rc['text']
            if 'signature' in rc:
                if not isinstance(rc['signature'], str):
                    raise AnthropicResponseDenied('unsupported-delta', field='delta')
                self._charge_thinking_bytes(rc['signature'])
                block['signature'] += rc['signature']
            if 'redactedContent' in rc:
                if not isinstance(rc['redactedContent'], str) or not rc['redactedContent']:
                    raise AnthropicResponseDenied('unsupported-delta', field='delta')
                self._charge_thinking_bytes(rc['redactedContent'])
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
        self._validate_open_blocks_at_stop(reason, 'stopReason')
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
        self._finalize_terminal_response(events)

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
                arguments = parse_tool_arguments(block['arguments'])
                preserved.append({'toolUse': {
                    'toolUseId': block['provider_id'],
                    'name': block['alias'],
                    'input': arguments,
                }})
        return preserved

    def finish(self):
        try:
            self._stream.finish()
        except EventStreamError:
            raise AnthropicResponseDenied('stream-ended-without-a-complete-terminal-frame', field='response') from None
        if not self.terminal:
            raise AnthropicResponseDenied('stream-ended-without-a-complete-terminal-frame', field='response')


def _throttling_denial(status, retry_after=None):
    """Closed retryable denial for transient Bedrock throttling (HTTP 429/ThrottlingException or stream frame)."""
    exc = NoEffectDiagnosticDenied('provider-rate-limit')
    exc.provider_http_status = status
    exc.provider_error_category = 'rate-limit'
    exc.retry_after = retry_after
    exc.retryable_provider_refusal = True
    return exc


def _is_transient_throttling(status, error_type):
    """True for transient Bedrock throttling (HTTP 429 or ThrottlingException), never hard service quotas."""
    etype = (error_type or '').split(':', 1)[0].strip()
    if etype == 'ServiceQuotaExceededException':
        return False
    return status == 429 or etype == 'ThrottlingException'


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
    return await read_bounded_error(response)


class BedrockTransport(BaseClaudeTransport):
    """Stream ConverseStream responses from AWS Bedrock Runtime with SigV4 signing."""

    _transport_label = 'Bedrock'

    def __init__(self, endpoint, profile, *, sock_read_timeout=60, text_batch_seconds=TEXT_BATCH_SECONDS,
                 assume_role=assume_role_async):
        self._init_transport_state(sock_read_timeout, text_batch_seconds)
        self.endpoint = endpoint_checked(endpoint)
        if self.endpoint['kind'] != BEDROCK_KIND or getattr(profile, 'model', None) != self.endpoint['model']:
            raise ProviderDenied('Endpoint transport kind mismatch.')
        parts = urlsplit(self.endpoint['base_url'])
        self.host = parts.hostname
        try:
            self.region, self.control_host = parse_bedrock_host(self.host)
        except ValueError:
            raise ProviderDenied('Invalid Bedrock endpoint.') from None
        self.sts_host = sts_host_for_bedrock_host(self.host)
        self.profile = profile
        self._assume_role = assume_role

    def for_child(self):
        clone = type(self)(
            self.endpoint, self.profile,
            sock_read_timeout=self.sock_read_timeout,
            text_batch_seconds=self.text_batch_seconds,
            assume_role=self._assume_role,
        )
        clone.stream_observer = self.stream_observer
        return clone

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

    def events(self, payload, credential):
        return self._stream_events(payload, credential, _validate_payload, self._credential)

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

    async def _read(self, payload, credential, timeout, queue, progress=None):
        timing = getattr(self, 'call_timing', None)
        stream_state = {'refused': None, 'received': 0}
        self._requests += 1
        request, began = self._requests, time.monotonic()
        outcome = 'stream_failed'
        headers_at = None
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
            connector = self._ensure_connector()
            async with aiohttp.ClientSession(
                    timeout=timeout, trust_env=False, connector=connector,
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
                        retry_after = response_retry_after(response)
                        if 500 <= response.status <= 599 or response.status == 408:
                            raise ModelStreamSelectionDenied(
                                response.status, 'provider-error-other', retry_after=retry_after,
                            )
                        headers = getattr(response, 'headers', None)
                        error_type = headers.get('x-amzn-errortype') if hasattr(headers, 'get') else None
                        code = _classify_http_error(response.status, error_type, error_body)
                        if _is_transient_throttling(response.status, error_type):
                            raise _throttling_denial(response.status, retry_after=retry_after)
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
                    decoder.request_payload = payload
                    self.last_cache_usage = decoder.cache_usage if cache else None
                    await self._consume_stream_chunks(
                        response, decoder, request, began, queue, timing, stream_state, progress=progress
                    )
                    if stream_state['refused'] is None:
                        decoder.finish()
                        if self.stream_observer is not None:
                            self.stream_observer.stream_confirmed()
                        if cache:
                            self._log_cache_usage(
                                decoder,
                                payload['system'][0]['text'],
                                payload['system'],
                                payload.get('toolConfig', {}).get('tools', []),
                                len(payload['messages']),
                            )
                        outcome = 'stream_completed'
        except asyncio.CancelledError:
            if timing is not None:
                timing.failed(canceled=True)
            outcome = 'stream_cancelled'
            raise
        except BaseException as exc:
            if timing is not None:
                timing.failed()
            self._annotate_client_error(exc, request, began, headers_at, stream_state['received'])
            if stream_state['refused'] is None:
                await queue.put(exc)
        finally:
            self._last_stream_end = time.monotonic()
            if timing is not None:
                if stream_state['refused'] is not None:
                    timing.failed()
                timing.finished()
            self._mark(outcome, request, began)
            if isinstance(signing_creds, dict):
                signing_creds.clear()
            credential.clear()
            await queue.put(_STREAM_END)
