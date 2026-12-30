"""OpenAI-compatible chat endpoints, qualified against vLLM.

Reuse the bounded chat/tool wire format; discovery has no llama.cpp dependency.
Provider keys exist only in a round's task context and never in worker config.

An endpoint at exactly OPENAI_API_BASE uses the openai-api dialect (ADR 0111):
the host payload, its validation and its digests are unchanged, and only the
wire request renames tools to the provider's grammar, sends the output bound
as max_completion_tokens, and may set a family-approved reasoning effort.
Sampling settings are not offered there.

A model at the OpenAI API gets the same payload sent to /v1/responses,
unless its measured family runs on Chat Completions, as pinned
Hermes's codex_responses mode builds
it (agent/codex_responses_adapter.py), and its stream is read into the same
closed events. Its encrypted reasoning items stay in this worker for the turn.
"""
import asyncio
import hashlib
import json
from copy import deepcopy
from dataclasses import replace

from .anthropic_model import AnthropicCredentialResolver, _credential, tool_aliases
from .denials import DiagnosticDenied
from .errors import ProviderDenied
from .model_endpoint import OPENAI_API_BASE, PROBE_LIMIT, cache_write_priced, endpoint_checked, endpoint_key_provider, listed_model, openai_relative_path
from .model_family import admin_efforts, with_sampling, with_turn_limits
from .model_performance_timing import decoded_output, unobserved_output
from .model_protocol import MAX_ANSWER_BYTES, MAX_ARGUMENT_BYTES, MAX_TOOL_CALLS
from .remote_llama import (
    STREAM_LIMIT, THINKING_FIELDS, RemoteLlamaProfileV2, RemoteLlamaTransport, SSEDecoder, metadata_refusal,
)

# A Responses frame repeats a whole output item, and its terminal frame the whole
# response, so a frame holds up to the answer and argument bounds.
RESPONSES_FRAME_LIMIT = 1024 * 1024
# The encrypted reasoning this worker keeps for one turn; past it the oldest is
# not sent again, which the API accepts without item ids (owner decision).
REASONING_REPLAY_LIMIT = 256 * 1024
# Server-side tool items emitted by OpenAI / xAI Responses API when opt-in server tools (e.g. x_search) run.
SERVER_TOOL_ITEM_TYPES = frozenset({'x_search_call', 'web_search_call'})
# Deltas of output that this decoder reads whole from output_item.done, so they only show that the model works.
WORKING_DELTAS = frozenset({'response.function_call_arguments.delta', 'response.reasoning_text.delta',
                            'response.reasoning_summary_text.delta'})


def openai_api(endpoint):
    """The dialect follows the registered base URL exactly, never a pattern."""
    return endpoint['base_url'] == OPENAI_API_BASE


class OpenAICredentialResolver(AnthropicCredentialResolver):
    """The OpenAI-compatible bearer (vLLM and compatible servers)."""
    PROVIDER = 'openai'


class OpenAIAPICredentialResolver(AnthropicCredentialResolver):
    """The tenant's OpenAI API key, for an endpoint at exactly OPENAI_API_BASE."""
    PROVIDER = 'openai-api'


def credential_resolver(endpoint):
    """The resolver class for a checked `openai` endpoint's key provider."""
    provider = endpoint_key_provider(endpoint['kind'], endpoint['base_url'])
    if provider == 'openai':
        return OpenAICredentialResolver
    if provider == 'openai-api':
        return OpenAIAPICredentialResolver
    raise ProviderDenied('Endpoint has no OpenAI key provider.')


class OpenAIProfile(RemoteLlamaProfileV2):
    def __init__(self, endpoint):
        self.endpoint = endpoint_checked(endpoint)
        if self.endpoint['kind'] != 'openai':
            raise ProviderDenied('Endpoint profile kind mismatch.')
        wire = 'openai'
        if openai_api(self.endpoint):
            self.dialect, wire = 'openai-api', 'openai-api'
        super().__init__(model=self.endpoint['model'], version=f"endpoint-r{self.endpoint['revision']}-{wire}-v1",
                         context_tokens=self.endpoint['context_tokens'], max_output_tokens=self.endpoint['max_output_tokens'],
                         family=self.endpoint.get('family'))
        if self.dialect == 'openai-api' and (self.presentation.temperature is not None
                                              or self.presentation.top_p is not None
                                              or set(self.presentation.server_settings()) - {'reasoning_effort'}):
            raise ProviderDenied('Unsupported OpenAI API family presentation.')
        # An administrator's effort replaces the family's, inside the
        # levels the family declares for this exact model.
        effort = self.endpoint.get('effort')
        if effort is not None:
            if effort not in admin_efforts(self.dialect, self.model, family=self.endpoint.get('family')):
                raise ProviderDenied('Unsupported model effort.')
            self.presentation = replace(self.presentation, reasoning_effort=effort)
            self.version += '+effort-' + effort
        # The Responses API for every OpenAI API model except a measured Chat Completions family,
        # and for any OpenAI-compatible Grok endpoint opting in to native server-side x_search.
        self.x_search = self.endpoint.get('x_search') is True
        self.responses = (self.dialect == 'openai-api' and not self.presentation.chat_completions) or self.x_search
        if self.x_search:
            self.version += '+x-search'
        # ADR 0289: the administrator says whether this model reads the member's images.
        self.accepts_images = self.endpoint.get('images') is True
        if self.accepts_images:
            self.version += '+images'
        self.presentation, suffix = with_turn_limits(self.presentation, self.endpoint)
        self.version += suffix
        self.presentation, suffix = with_sampling(self.presentation, self.endpoint)
        self.version += suffix
        self._reasoning = []
        self.thinking_refused = False  # This server takes no thinking back.

    def remember_reasoning(self, items, call_ids):
        """Keep one response's reasoning, as the server sent it, for the calls it made, in this worker only."""
        if not items or not call_ids:
            return
        size = len(json.dumps(items, separators=(',', ':')).encode())
        if size > REASONING_REPLAY_LIMIT:
            return
        self._reasoning.append({'calls': frozenset(call_ids), 'items': deepcopy(items), 'size': size})
        while sum(group['size'] for group in self._reasoning) > REASONING_REPLAY_LIMIT:
            self._reasoning.pop(0)

    def reasoning_for(self, call_id):
        return next((group for group in self._reasoning if call_id in group['calls']), None)


class ResponsesDecoder(SSEDecoder):
    """Read one Responses API stream into the closed provider events, as
    pinned Hermes assembles it (agent/codex_runtime.py): text from output_text
    deltas, calls and reasoning from output_item.done, and usage and status from
    the terminal frame, never its repeated output. Call ids stay the host's."""

    def __init__(self, *args, on_terminal=None, allow_server_tools=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.reasoning, self.on_terminal = [], on_terminal
        self.allow_server_tools = bool(allow_server_tools)
        self.server_tool_calls = 0

    def feed(self, chunk):
        self.total += len(chunk)
        if self.total > STREAM_LIMIT:
            raise ProviderDenied('Model stream byte limit exceeded.')
        self.buffer += chunk
        events = []
        while b'\n' in self.buffer:
            line, self.buffer = self.buffer.split(b'\n', 1)
            line = line.rstrip(b'\r')
            if not line or line.startswith(b':') or line.startswith(b'event: ') or line == b'data: [DONE]':
                continue
            if len(line) > RESPONSES_FRAME_LIMIT or self.terminal or not line.startswith(b'data: '):
                raise ProviderDenied('Invalid model stream framing.')
            try:
                value = json.loads(line[6:])
            except ValueError:
                raise ProviderDenied('Invalid model stream frame.') from None
            if not isinstance(value, dict):
                raise ProviderDenied('Invalid model stream frame.')
            kind = value.get('type')
            # Event types counted for last_stream; never their content.
            if (isinstance(kind, str) and kind.isascii() and len(kind) <= 64
                    and (kind in self.fields or len(self.fields) < 16)):
                self.fields[kind] = self.fields.get(kind, 0) + 1
            if kind == 'response.output_text.delta':
                self._text(value.get('delta'))
            elif kind == 'response.refusal.delta':
                raise ProviderDenied('Model provider refused the request.')
            elif kind == 'response.output_item.done':
                self._item(value.get('item'))
                self.progress.count += 1
            elif kind in WORKING_DELTAS and isinstance(value.get('delta'), str) and value['delta']:
                self.progress.count += 1
            elif kind in ('response.completed', 'response.incomplete'):
                events.extend(self._terminal(kind, value.get('response')))
            elif kind in ('response.failed', 'error'):
                raise ProviderDenied('Model stream identity or status invalid.')
            if self.batch.due():
                self._flush_text(events)
        if len(self.buffer) > RESPONSES_FRAME_LIMIT:
            raise ProviderDenied('Model frame limit exceeded.')
        return events

    def _text(self, delta):
        if not isinstance(delta, str):
            raise ProviderDenied('Invalid model text.')
        if delta:
            self.answer_bytes += len(delta.encode())
            if self.answer_bytes > MAX_ANSWER_BYTES:
                raise ProviderDenied('Model answer limit exceeded.')
            self.batch.add(delta)
            self.progress.count += 1
            decoded_output(self)

    def _item(self, item):
        kind = item.get('type') if isinstance(item, dict) else None
        if kind == 'function_call':
            name, arguments = item.get('name'), item.get('arguments')
            if not isinstance(name, str) or not isinstance(arguments, str):
                raise ProviderDenied('Invalid model tool-call output.')
            index = len(self.calls) + len(self.dropped)
            if len(self.calls) >= MAX_TOOL_CALLS:
                self.dropped.add(index)  # As on Chat Completions: the model issues the rest next round.
                return
            oversized = len(arguments.encode()) > MAX_ARGUMENT_BYTES
            self.calls[index] = {'name': name, 'arguments': '' if oversized else arguments,
                                 **({'oversized': True} if oversized else {})}
            decoded_output(self)
        elif kind == 'reasoning':
            encrypted = item.get('encrypted_content')
            if isinstance(encrypted, str) and encrypted:
                self.reasoning.append({'type': 'reasoning', 'encrypted_content': encrypted, 'summary': []})
            unobserved_output(self)
        elif self.allow_server_tools and kind in SERVER_TOOL_ITEM_TYPES:
            self.server_tool_calls += 1
            unobserved_output(self)
        elif kind != 'message':  # A message's text arrived as output_text deltas.
            raise ProviderDenied('Unsupported model output.')

    def _terminal(self, kind, response):
        if not isinstance(response, dict):
            raise ProviderDenied('Model terminal usage unavailable.')
        usage = response.get('usage')
        if isinstance(usage, dict):
            details = usage.get('input_tokens_details')
            self.usage = {'prompt_tokens': usage.get('input_tokens'), 'completion_tokens': usage.get('output_tokens'),
                          'prompt_tokens_details': (
                              {'cached_tokens': details.get('cached_tokens'),
                               **({'cache_write_tokens': details['cache_write_tokens']}
                                  if 'cache_write_tokens' in details else {})}
                              if isinstance(details, dict) else None
                          )}
        if kind == 'response.incomplete':
            details = response.get('incomplete_details')
            reason = details.get('reason') if isinstance(details, dict) else None
            if reason == 'content_filter':
                raise ProviderDenied('Model provider filtered the output.')
            if reason != 'max_output_tokens':
                raise ProviderDenied('Unsupported model terminal status.')
            self.finish_reason = 'length'
        else:
            self.finish_reason = 'tool_calls' if self.calls else 'stop'
        events = self._finish()
        if self.on_terminal is not None:
            self.on_terminal(self.reasoning, [event['item']['call_id'] for event in events
                                              if event['type'] == 'response.output_item.done'])
        return events


class OpenAITransport(RemoteLlamaTransport):
    def __init__(self, endpoint, profile, *, sock_read_timeout=60):
        self.endpoint = endpoint_checked(endpoint)
        if self.endpoint['kind'] != 'openai' or profile.model != self.endpoint['model']:
            raise ProviderDenied('Endpoint transport kind mismatch.')
        super().__init__({'base_url': self.endpoint['base_url'], 'api_key': '', 'model_path': profile.model,
                          'build': None, 'context_tokens': profile.context_tokens,
                          'ca': '/etc/ssl/certs/ca-certificates.crt'},
                         profile=profile, sock_read_timeout=sock_read_timeout)
        # The round's bearer is instance state, not a context variable: the
        # broker consumes the stream one anext() per task, and a ContextVar
        # token set in the first task cannot be reset in another (ValueError
        # ended every live round on the first vLLM endpoint, 2026-09-22).
        # ``_active`` keeps a transport to one round at a time.
        self._secret = None
        self._active = False
        # The server listed the model to this turn. Later rounds send no list request: the chat request
        # itself has the key and the model checked.
        self._listed = False
        # The server's list has a price for a cache write, so it keeps only what a request marks.
        self._marks_cache = False
        # The tenant and member of the turn, which the broker sets from the turn's grant.
        self.cache_scope = None
        # The further headers of the turn, which only an extension gives (workspaces.provider_headers).
        self.request_headers = {}

    def for_child(self):
        """An independent transport for a delegated child so concurrent siblings do not share
        single-stream ``_active``, ``_secret``, ``_readers``, or ``_last_decoder`` state."""
        clone = type(self)(self.endpoint, self.profile, sock_read_timeout=self.sock_read_timeout)
        clone.stream_observer = self.stream_observer
        clone.request_headers = self.request_headers
        return clone

    def _headers(self):
        key = self._secret
        return {**self.request_headers, 'Accept': 'text/event-stream', **({'Authorization': 'Bearer ' + key} if key else {})}

    def _wire(self, payload):
        allow_x_search = getattr(self.profile, 'x_search', False) and payload.get('tool_choice') != 'none'
        wire = super()._wire(payload)
        # vLLM refuses tools=[]; plain chat has neither tools nor tool_choice.
        if not wire['tools']:
            wire.pop('tools')
            wire.pop('tool_choice')
        aliases = self._aliases(payload)
        if openai_api(self.endpoint):
            wire = self._openai_api_wire(wire, aliases)
        else:
            wire = self._alias_wire(wire, aliases)
            if 'reasoning_effort' in wire.get('chat_template_kwargs', {}):
                # ADR 0289 section 9: Ollama and vLLM read the effort at the top level, llama-server templates in
                # chat_template_kwargs; the same level goes in both places.
                wire['reasoning_effort'] = wire['chat_template_kwargs']['reasoning_effort']
            self._add_thinking(wire, payload)
            if self._marks_cache and not getattr(self.profile, 'responses', False):
                self._mark_cache(wire['messages'])
        if getattr(self.profile, 'responses', False):
            wire = self._responses_wire(wire, allow_x_search=allow_x_search)
            if self.cache_scope is not None and openai_api(self.endpoint):
                # OpenAI sends requests with one key to the same prompt cache. Only a digest leaves the host.
                # Another server of this API can refuse a field that it does not know, so it gets none.
                scope = json.dumps(self.cache_scope, separators=(',', ':')).encode()
                wire['prompt_cache_key'] = hashlib.sha256(scope).hexdigest()[:32]
        return wire

    def _add_thinking(self, wire, payload):
        """Give the model its earlier thinking of this turn, in the field that this server sent it in.

        Without it a model thinks about the same things again before each call. Pinned Hermes sends it too."""
        if self.profile.thinking_refused or getattr(self.profile, 'responses', False):
            return
        added = set()
        for message, source in zip(wire['messages'], payload['messages'], strict=True):
            for call in source.get('tool_calls') or []:  # The wire can have other call IDs.
                group = self.profile.reasoning_for(call['id'])
                if group is not None and id(group) not in added:
                    message.update(deepcopy(group['items']))
                    added.add(id(group))

    @staticmethod
    def _mark_cache(messages):
        """Mark the end of the instructions, which other turns share, and of the newest message for the next request."""
        for message in {id(item): item for item in (messages[0], messages[-1])}.values():
            content = message.get('content')
            if isinstance(content, str) and content:
                message['content'] = [{'type': 'text', 'text': content, 'cache_control': {'type': 'ephemeral'}}]
            elif isinstance(content, list) and content and content[-1].get('type') == 'text' and content[-1]['text']:
                message['content'] = [*content[:-1], {**content[-1], 'cache_control': {'type': 'ephemeral'}}]

    def _without_extras(self, wire):
        """A server that refuses the thinking, by its field or its size, or the cache marks gets neither for the rest
        of the turn."""
        found = [message.pop(field) for message in wire.get('messages', ()) for field in THINKING_FIELDS if field in message]
        self.profile.thinking_refused = self.profile.thinking_refused or bool(found)
        marked = [message for message in wire.get('messages', ()) if isinstance(message.get('content'), list)
                  and any('cache_control' in part for part in message['content'])]
        for message in marked:
            parts = [{key: value for key, value in part.items() if key != 'cache_control'} for part in message['content']]
            message['content'] = parts[0]['text'] if len(parts) == 1 else parts
        self._marks_cache = self._marks_cache and not marked
        return bool(found or marked)

    def _path(self, payload):
        suffix = 'responses' if getattr(self.profile, 'responses', False) else 'chat/completions'
        return openai_relative_path(self.endpoint['base_url'], suffix)

    def _responses_wire(self, wire, *, allow_x_search=False):
        """The Chat Completions wire as Responses API input items, as
        Hermes's _chat_messages_to_responses_input converts them: no item ids and
        store false, each kept reasoning group before the response it came from."""
        messages = wire['messages']
        items, replayed = [], set()
        for message in messages[1:]:
            role = message['role']
            if role == 'user' and isinstance(message.get('content'), list):
                # ADR 0289: the member's images as Responses input_image parts, before the text.
                items.append({'type': 'message', 'role': role, 'content': [
                    {'type': 'input_image', 'image_url': part['image_url']['url']} if part['type'] == 'image_url'
                    else {'type': 'input_text', 'text': part['text']} for part in message['content']]})
            elif role in ('user', 'assistant') and message.get('content'):
                items.append({'type': 'message', 'role': role, 'content': [
                    {'type': 'input_text' if role == 'user' else 'output_text', 'text': message['content']}]})
            for call in message.get('tool_calls') or []:
                group = self.profile.reasoning_for(call['id'])
                if group is not None and id(group) not in replayed:
                    # The response's own text came before its calls, so its reasoning goes before both.
                    at = len(items) - 1 if items and items[-1]['type'] == 'message' and items[-1]['role'] == 'assistant' \
                        else len(items)
                    items[at:at] = deepcopy(group['items'])
                    replayed.add(id(group))
                items.append({'type': 'function_call', 'call_id': call['id'], 'name': call['function']['name'],
                              'arguments': call['function']['arguments']})
            if role == 'tool':
                items.append({'type': 'function_call_output', 'call_id': message['tool_call_id'],
                              'output': message['content']})
        result = {'model': wire['model'], 'instructions': messages[0]['content'], 'input': items,
                  'stream': True, 'store': False,
                  'max_output_tokens': wire['max_completion_tokens'] if 'max_completion_tokens' in wire else wire['max_tokens']}
        if 'tools' in wire:
            result['tools'] = [{'type': 'function', 'name': tool['function']['name'],
                                'description': tool['function'].get('description', ''),
                                'parameters': tool['function']['parameters'], 'strict': False}
                               for tool in wire['tools']]
            result['tool_choice'] = wire['tool_choice']
        if allow_x_search:
            result.setdefault('tools', []).append({'type': 'x_search'})
            result.setdefault('tool_choice', 'auto')
        if 'reasoning_effort' in wire:
            effort = wire['reasoning_effort']
            result['reasoning'] = {'effort': effort}
            if effort != 'none':
                result['include'] = ['reasoning.encrypted_content']
        return result

    @staticmethod
    def _aliases(payload):
        names = [item['function']['name'] for item in payload['tools']]
        for message in payload.get('messages') or ():
            for call in message.get('tool_calls') or ():
                names.append(call['function']['name'])
        return tool_aliases(list(dict.fromkeys(names)))

    @staticmethod
    def _alias_wire(wire, aliases):
        wire = deepcopy(wire)
        for tool in wire.get('tools', []):
            tool['function']['name'] = aliases[tool['function']['name']]
        for message in wire['messages']:
            for call in message.get('tool_calls') or []:
                call['function']['name'] = aliases[call['function']['name']]
        if 'kimi' in str(wire.get('model')).lower():
            OpenAITransport._number_calls(wire['messages'])
        return wire

    @staticmethod
    def _number_calls(messages):
        """Give each call the ID that Kimi writes itself: functions.<name>:<number>, counted from the first message.

        After other IDs Kimi often only describes its next call, or writes it in a form that the server drops, and
        the turn ends early. Moonshot's own API renames the IDs; other servers of the model do not."""
        renamed = {}
        for message in messages:
            for call in message.get('tool_calls') or []:
                number = f"functions.{call['function']['name']}:{len(renamed)}"
                renamed[call['id']], call['id'] = number, number
            if message['role'] == 'tool':
                message['tool_call_id'] = renamed[message['tool_call_id']]

    @staticmethod
    def _openai_api_wire(wire, aliases):
        """Provider tool names and the output bound field of the OpenAI API."""
        wire = OpenAITransport._alias_wire(wire, aliases)
        template = wire.pop('chat_template_kwargs', None)
        if template is not None:
            if set(template) != {'reasoning_effort'}:
                raise ProviderDenied('Unsupported OpenAI API family presentation.')
            wire['reasoning_effort'] = template['reasoning_effort']
        wire['max_completion_tokens'] = wire.pop('max_tokens')
        return wire

    def _decoder(self, request_scope, payload):
        responses = getattr(self.profile, 'responses', False)
        if not responses and not openai_api(self.endpoint) and not payload['tools'] and payload.get('tool_choice') == 'none':
            return super()._decoder(request_scope, payload)
        aliases = self._aliases(payload)
        declared = {item['function']['name'] for item in payload['tools']}
        decoder = (ResponsesDecoder if responses else SSEDecoder)(
            request_scope, declared, text_batch_seconds=self.text_batch_seconds,
            aliases={aliases[name]: name for name in declared},
            on_terminal=self.profile.remember_reasoning,
            **({'allow_server_tools': getattr(self.profile, 'x_search', False) and payload.get('tool_choice') != 'none'}
               if responses else {}))
        self._last_decoder = decoder  # Its shape is read by last_stream.
        return decoder

    async def preflight(self, session):
        if self._listed:
            return
        route = openai_relative_path(self.endpoint['base_url'], 'models')
        async with session.get(self.config['base_url'] + route, headers=self._headers(),
                               allow_redirects=False) as response:
            if response.status in (404, 405):
                # OpenAI-compatible servers such as AWS Bedrock Runtime (/openai/v1) omit
                # GET /models; the chat/completions request itself enforces auth and model ID.
                self._listed = True
                return
            if response.status != 200:
                raise metadata_refusal(response.status)
            if (response.content_length or 0) > PROBE_LIMIT:
                raise ProviderDenied('Remote model metadata oversized.')
            chunks, total = [], 0
            async for chunk in response.content.iter_chunked(65536):
                total += len(chunk)
                if total > PROBE_LIMIT:
                    raise ProviderDenied('Remote model metadata oversized.')
                chunks.append(chunk)
            body = b''.join(chunks)
        models = json.loads(body)
        if not listed_model(models, self.profile.model):
            raise DiagnosticDenied('model-not-served')
        self._marks_cache = cache_write_priced(models, self.profile.model)
        self._listed = True

    async def events(self, payload, credential):
        if self._active:
            raise ProviderDenied('A model round is already active on this transport.')
        key = self.endpoint['key']
        if key is None:
            if credential is not None:
                raise ProviderDenied('Unexpected model credential.')
            secret = None
        else:
            value = _credential(credential)
            if any(value[field] != key[field] for field in ('provider_workspace', 'key_id', 'key_version')):
                raise ProviderDenied('Model credential does not match this endpoint.')
            secret = value['api_key']
            if any(ord(c) < 33 or ord(c) > 126 for c in secret):
                raise ProviderDenied('Invalid model bearer credential.')
        self._active = True
        self._secret = secret
        inner = super().events(payload, None)
        try:
            async for event in inner:
                yield event
        finally:
            try:
                await inner.aclose()
            finally:
                # Cancellation closes this round's network task and its credential context.
                readers = set(self._readers)
                for reader in readers:
                    reader.cancel()
                if readers:
                    await asyncio.gather(*readers, return_exceptions=True)
                self._secret = None
                self._active = False
