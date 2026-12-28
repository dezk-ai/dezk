"""Closed Anthropic Messages transport for the ADR 0045 model profile.

The profile maps only host-assembled model context to Anthropic's schema.
The transport accepts one credential resolved for the admitted round and puts
its secret bytes only in the request header.
This module does not provision keys, grant tenant authority, or qualify the
provider, network, key store, pricing, retention, or residency boundary.
"""

import asyncio
import base64
import binascii
from copy import deepcopy
import hashlib
import ipaddress
import json
import re
import time
from urllib.parse import urlsplit
from uuid import UUID

import aiohttp

from .anthropic_bedrock_common import (
    BLOCK_KINDS,
    ERROR_BODY_LIMIT,
    FRAME_LIMIT,
    PROVIDER_TOOL_NAME as PROVIDER_TOOL_NAME,
    REFUSED_STOP_REASONS,
    STREAM_END as _STREAM_END,
    STREAM_LIMIT,
    THINKING_REPLAY_LIMIT as THINKING_REPLAY_LIMIT,
    BaseClaudeProfile,
    BaseClaudeStreamDecoder,
    BaseClaudeTransport,
    ClaudeResponseDenied as AnthropicResponseDenied,
    parse_tool_arguments,
    read_bounded_error,
    section_label as _section_label,  # noqa: F401
    strict_json_loads as response_json,
    tool_aliases as tool_aliases,
    validate_images,
)
from .denials import DiagnosticDenied, response_reset_after, response_retry_after, retry_after_seconds
from .errors import ProviderDenied
from .local_model import TEXT_BATCH_SECONDS
from .model_family import resolve as resolve_family
from .model_performance_timing import decoded_output, unobserved_output
from .model_protocol import MAX_ROUNDS, MAX_TOOL_CALLS, UNAVAILABLE_TOOL


ENDPOINT = "https://api.anthropic.com/v1/messages"
# Anthropic's tool name grammar. A host name that fits is presented unchanged.
API_VERSION = "2023-06-01"
MODEL = "claude-sonnet-5"
OPUS_THINKING_MODEL = "claude-opus-5-5"
# Models that refuse `thinking: disabled` (provider documentation, 2026-10-29).
# A registered endpoint's connection test records this from the provider's
# model capabilities; the list only covers an endpoint without one.
THINKING_MODELS = frozenset({OPUS_THINKING_MODEL, "claude-sonnet-5-5", "claude-fable-5-1"})


def thinking_required(model, recorded=None):
    """True when the model refuses thinking disabled: the recorded capability, else the fallback list
    and the later versions of its models."""
    if recorded in ("required", "optional"):
        return recorded == "required"
    return model in THINKING_MODELS or resolve_family("anthropic-messages", model).family == "claude-thinking"


_RETRYABLE_STREAM_ERRORS = {
    "overloaded_error": (529, "provider-error-other"),
    "api_error": (500, "provider-error-other"),
    "rate_limit_error": (429, "rate-limit"),
}

ERROR_CATEGORIES = frozenset({
    "unclassified", "invalid-request-other", "usage-limit",
    "model-field", "thinking-field", "service-tier-field", "tools-field",
    "messages-field", "system-field", "max-tokens-field", "context-limit",
    "authentication", "billing", "permission", "not-found", "rate-limit",
    "provider-error-other",
})


def block_kind(block):
    kind = block.get("type") if isinstance(block, dict) else None
    return kind if kind in BLOCK_KINDS else "other"


class AnthropicStreamSelectionDenied(ProviderDenied):
    """Closed HTTP status and reason for a response that is not the selected stream."""

    def __init__(self, status, reason, category="unclassified", *, retry_after=None, reset_after=None):
        if (type(status) is not int or not 100 <= status <= 599
                or reason not in ("http-status", "content-type")
                or (status == 200) != (reason == "content-type")
                or type(category) is not str or category not in ERROR_CATEGORIES
                or (reason == "content-type" and category != "unclassified")):
            raise ProviderDenied("Invalid Anthropic response status.")
        self.status = status
        self.reason = reason
        self.category = category
        self.retry_after = retry_after_seconds(retry_after) if reason == "http-status" else None
        self.reset_after = retry_after_seconds(reset_after) if reason == "http-status" else None
        self.no_effect = reason == "http-status" and 400 <= status < 500
        if reason == "content-type":
            super().__init__("Anthropic returned HTTP 200 without the selected event stream.")
        else:
            super().__init__(f"Anthropic returned HTTP {status} instead of the selected stream.")


def error_category(body):
    """Classify only provider error shapes and fixed message prefixes, never retain text."""
    if not isinstance(body, bytes) or len(body) > ERROR_BODY_LIMIT:
        return "unclassified"
    try:
        value = response_json(body)
    except (ValueError, UnicodeError, RecursionError):
        return "unclassified"
    if not isinstance(value, dict) or value.get("type") != "error":
        return "unclassified"
    error = value.get("error")
    if not isinstance(error, dict):
        return "unclassified"
    kind = error.get("type")
    fixed = {
        "authentication_error": "authentication",
        "billing_error": "billing",
        "permission_error": "permission",
        "not_found_error": "not-found",
        "rate_limit_error": "rate-limit",
    }
    if isinstance(kind, str) and kind in fixed:
        return fixed[kind]
    if kind != "invalid_request_error":
        return "provider-error-other" if isinstance(kind, str) else "unclassified"
    details = error.get("details")
    if isinstance(details, dict):
        code = details.get("error_code")
        if code == "enforced_spend_limit_reached":
            return "usage-limit"
        if code == "available_tools_limit_exceeded":
            return "tools-field"
    message = error.get("message")
    if not isinstance(message, str):
        return "invalid-request-other"
    lowered = message.lower()
    if any(phrase in lowered for phrase in (
            "usage limit", "spend limit", "credit balance", "insufficient credit")):
        return "usage-limit"
    if "prompt is too long" in lowered or "context window" in lowered:
        return "context-limit"
    if "input_schema" in lowered or "tool_use" in lowered:
        return "tools-field"
    if "model does not support" in lowered or "unsupported model" in lowered:
        return "model-field"
    if "service tier" in lowered and "support" in lowered:
        return "service-tier-field"
    field = re.search(
        r"(?<![a-z_])(service_tier|thinking|max_tokens|tools|messages|system|model)(?:\.|:|\[)",
        lowered,
    )
    if field:
        return field.group(1).replace("_", "-") + "-field"
    return "invalid-request-other"


async def response_error_category(response):
    """Read at most one bounded error body and return only a closed category."""
    body = await read_bounded_error(response)
    return error_category(body) if body else "unclassified"


class AnthropicCredentialResolver:
    """Bind one opaque tenant key handle to the admitted provider round."""

    PROVIDER = "anthropic"
    FIELDS = {"tenant", "handle", "provider_workspace", "key_id", "key_version"}
    # Owner, 2026-11-19: a turn reuses its resolved key for at most this long,
    # so a retired key stops within this time in a running turn and at once in a new turn.
    HOLD_SECONDS = 60

    def __init__(self, config, resolve):
        if (not isinstance(config, dict) or set(config) != self.FIELDS
                or any(not isinstance(config[field], str) or not config[field]
                       for field in ("tenant", "handle", "provider_workspace", "key_id"))
                or type(config["key_version"]) is not int or config["key_version"] < 1
                or not callable(resolve)):
            raise ProviderDenied("Invalid Anthropic credential binding.")
        try:
            if str(UUID(config["tenant"])) != config["tenant"]:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ProviderDenied("Invalid Anthropic credential binding.") from None
        self.config = dict(config)
        self.resolve = resolve
        self._held = None
        self.clock = time.monotonic

    def __call__(self, grant, request):
        held, self._held = self._held, None
        try:
            owner = grant["owner"]
            tenant = owner["tenant"]
            run = str(UUID(grant["run"]))
            generation = grant["generation"]
            request_id = str(UUID(request["request"]))
            round_number = request["round"]
        except (KeyError, ValueError, TypeError, AttributeError):
            raise ProviderDenied("Invalid Anthropic credential authority.") from None
        if (tenant != self.config["tenant"] or run != grant["run"]
                or request_id != request["request"]
                or type(generation) is not int or generation < 1
                or type(round_number) is not int or not 1 <= round_number <= MAX_ROUNDS):
            raise ProviderDenied("Anthropic credential does not belong to this round.")
        handle, binding = self._current(tenant)
        # The later rounds of the same turn reuse the key that an earlier round resolved,
        # for at most HOLD_SECONDS. A turn is its dispatch (run) and generation: the request
        # identifier is new for each round. The broker still checks the turn authority after
        # each round's credential, and a new turn, generation or key binding resolves again
        # (ADR 0227 amendment of 2026-11-19).
        turn = (run, generation, handle, json.dumps(binding, sort_keys=True))
        now = self.clock()
        if held is not None and held[0] == turn and 0 <= now - held[2] < self.HOLD_SECONDS:
            self._held = held
            return dict(held[1])
        secret = self.resolve({
            "action": "resolve",
            "handle": handle,
            "binding": binding,
            "dispatch": run,
            "generation": generation,
            "request": request_id,
            "round": round_number,
            "reason": "model.respond",
        })
        try:
            raw = base64.b64decode(secret, validate=True)
            secret = raw.decode("ascii")
        except (binascii.Error, UnicodeError, TypeError):
            raise DiagnosticDenied("model-credential-unavailable") from None
        if not secret or len(raw) > 4096:
            raise DiagnosticDenied("model-credential-unavailable")
        credential = {
            "api_key": secret,
            "provider_workspace": binding["provider_workspace"],
            "key_id": binding["key_id"],
            "key_version": binding["key_version"],
        }
        self._held = (turn, dict(credential), now)
        return credential

    def _current(self, tenant):
        """The exact key version the registered endpoint binds (ADR 0199)."""
        return self.config["handle"], {
            "class": "model-provider-key",
            "owner": {"tenant": tenant},
            "provider": self.PROVIDER,
            "provider_workspace": self.config["provider_workspace"],
            "key_id": self.config["key_id"],
            "key_version": self.config["key_version"],
        }


def tool_start_reason(block, declared_tools, blocks):
    """Name the first failed check on a refused tool_use start, as a constant."""
    if not {"type", "id", "name", "input"} <= set(block):
        return "tool-start-fields-missing"
    if not isinstance(block["id"], str) or not block["id"]:
        return "tool-start-id-invalid"
    if not isinstance(block["name"], str) or block["name"] not in declared_tools:
        return "tool-start-name-undeclared"
    if block["input"] != {}:
        return "tool-start-input-not-empty"
    if sum(item["type"] == "tool_use" for item in blocks.values()) >= MAX_TOOL_CALLS:
        return "tool-start-call-limit"
    return "unsupported-block"


IMAGE_MEDIA_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


def _image_blocks(images):
    """Host-assembled base64 blocks for member images and workspace tool results."""
    return validate_images(
        images,
        IMAGE_MEDIA_TYPES,
        7_000_000,
        lambda image: {
            "type": "image",
            "source": {"type": "base64", "media_type": image["media_type"], "data": image["data"]},
        },
        "Anthropic",
    )


DEFAULT_THINKING_EFFORT_OUTPUT_FLOOR = 16384


def default_thinking_effort(max_output_tokens):
    """Default effort for an always-thinking Anthropic model with no saved effort."""
    return (
        "medium"
        if type(max_output_tokens) is int and max_output_tokens >= DEFAULT_THINKING_EFFORT_OUTPUT_FLOOR
        else "low"
    )


class AnthropicProfileV2(BaseClaudeProfile):
    """The fixed direct-Anthropic profile selected by ADR 0045."""

    _provider_label = "Anthropic"
    accepts_images = True
    accepts_tool_images = True
    model = MODEL
    version = "anthropic-claude-sonnet-5-direct-v1"
    context_tokens = 1_000_000
    max_output_tokens = 16384

    def __init__(self, *, model=None, version=None, context_tokens=None, max_output_tokens=None,
                 thinking=None, effort=None, family=None):
        if model is not None:
            self.model = model
        if version is not None:
            self.version = version
        if context_tokens is not None:
            self.context_tokens = context_tokens
        if max_output_tokens is not None:
            self.max_output_tokens = max_output_tokens
        elif self.context_tokens < 131_072:
            self.max_output_tokens = min(self.max_output_tokens, 4096)
        required = thinking_required(self.model, thinking)
        if effort == "none" and required:
            raise ProviderDenied("Unsupported Anthropic effort.")
        self.preserves_thinking = required if effort in (None, "none") else True
        self.effort = default_thinking_effort(self.max_output_tokens) if effort in (None, "none") else effort
        self.presentation = resolve_family("anthropic-messages", self.model, family,
                                           thinks=self.preserves_thinking)
        if self.presentation.top_p is not None or self.presentation.server_settings() or (
                self.preserves_thinking and (self.presentation.temperature is not None
                                             or self.presentation.direct_host_tools)):
            raise ProviderDenied("Unsupported Anthropic family presentation.")
        self.version = self.presentation.versioned(self.version)
        self._init_profile_state()

    def request(self, context, *, allow_tools=True, closed_tools=(), measured=None, estimate_only=False):
        encoded, tools, aliases, closed = self._prepare_request_common(context, allow_tools, closed_tools)
        messages, replay_bytes = self._messages(
            context["messages"], context["tools"],
            {**aliases, **{name: name for name in closed}}, closed,
        )
        bound = self._resolve_bound(
            encoded, replay_bytes, len(messages), len(tools), context, measured, estimate_only
        )
        if estimate_only:
            return bound
        payload = {
            "model": self.model,
            "max_tokens": self.max_output_tokens,
            "service_tier": "standard_only",
            "system": context["instructions"],
            "messages": messages,
            "stream": True,
        }
        if self.preserves_thinking:
            payload["output_config"] = {"effort": self.effort}
        else:
            payload["thinking"] = {"type": "disabled"}
        if self.presentation.temperature is not None:
            payload["temperature"] = self.presentation.temperature
        if not allow_tools:
            payload["tool_choice"] = {"type": "none"}
        if tools:
            payload["tools"] = tools
            payload["tool_name_map"] = {alias: name for name, alias in aliases.items()}
        if closed:
            payload["closed_tool_names"] = closed
        if self.prompt_cache:
            payload["system"] = [{"type": "text", "text": context["instructions"], "cache_control": dict(CACHE_CONTROL)}]
            marked = 0
            for message in reversed(messages):
                results = [
                    block for block in message["content"]
                    if isinstance(block, dict) and block.get("type") == "tool_result"
                ]
                if message["role"] == "user" and results:
                    results[-1]["cache_control"] = dict(CACHE_CONTROL)
                    marked += 1
                    if marked == 2:
                        break
            for message in reversed(messages):
                texts = [
                    block for block in message["content"]
                    if message["role"] == "user" and isinstance(block, dict) and block.get("type") == "text"
                    and not block["text"].startswith("<platform_runtime>")
                ]
                if texts:
                    texts[-1]["cache_control"] = dict(CACHE_CONTROL)
                    break
        self._drop_unbound_thinking(payload)
        return payload, bound, bound + self.max_output_tokens

    @classmethod
    def _tools(cls, tools):
        aliases = cls._validate_and_alias_tools(tools)
        result = []
        for tool in tools:
            function = tool["function"]
            mapped = {"name": aliases[function["name"]], "input_schema": function["parameters"]}
            if "description" in function:
                mapped["description"] = function["description"]
            result.append(mapped)
        return result, aliases

    @staticmethod
    def _is_text_or_user_image_message(message, role):
        return set(message) == {"role", "content"} or (role == "user" and set(message) == {"role", "content", "images"})

    @staticmethod
    def _format_text_blocks(message):
        image_blocks = _image_blocks(message.get("images", ()))
        blocks = list(image_blocks)
        if message["content"].strip():
            blocks.append({"type": "text", "text": message["content"]})
        elif not image_blocks:
            blocks.append({"type": "text", "text": "(empty)"})
        return blocks

    @staticmethod
    def _matches_visible_assistant_block(result, visible):
        return bool(
            result and result[-1]["role"] == "assistant"
            and not any(item["type"] != "text" for item in result[-1]["content"])
            and "".join(item["text"] for item in result[-1]["content"]) in (visible, "\n\n" + visible)
        )

    @staticmethod
    def _format_tool_use_block(call_id, alias, arguments):
        return {"type": "tool_use", "id": call_id, "name": alias, "input": arguments}

    @staticmethod
    def _is_tool_result_block(item):
        return item["type"] == "tool_result"

    @staticmethod
    def _is_tool_result_input(message):
        return set(message) in (
            {"role", "tool_call_id", "name", "content"},
            {"role", "tool_call_id", "name", "content", "images"},
        )

    @staticmethod
    def _format_tool_result_block(tool_use_id, message):
        return {
            "type": "tool_result",
            "tool_use_id": tool_use_id,
            "content": (
                _image_blocks(message["images"]) + [{"type": "text", "text": message["content"]}]
                if "images" in message else message["content"]
            ),
        }

    @staticmethod
    def _is_open_transcript(messages, result, outstanding):
        return bool(outstanding) or messages[-1].get("role") not in ("user", "tool")

    def _messages(self, messages, tools, aliases, closed=()):
        return self._convert_messages(messages, tools, aliases, closed)


def _validate_payload(payload, profile=None):
    profile = AnthropicProfileV2() if profile is None else profile
    allowed = {
        "model", "max_tokens", "service_tier", "system", "messages", "stream",
        "thinking", "output_config", "tools", "tool_name_map", "closed_tool_names",
        "tool_choice", "temperature",
    }
    opus = profile.preserves_thinking
    if (not isinstance(payload, dict) or set(payload) - allowed
            or not {"model", "max_tokens", "service_tier", "system", "messages", "stream"} <= set(payload)
            or (opus and ("thinking" in payload or payload.get("output_config") != {"effort": profile.effort}))
            or (not opus and (payload.get("thinking") != {"type": "disabled"} or "output_config" in payload))
            or ("tool_choice" in payload and payload["tool_choice"] != {"type": "none"})
            or payload["model"] != profile.model
            or payload["max_tokens"] != profile.max_output_tokens
            or payload.get("temperature") != profile.presentation.temperature
            or payload["service_tier"] != "standard_only"
            or payload["stream"] is not True
            or not _system_checked(payload["system"], profile)
            or _breakpoints(payload) > (4 if getattr(profile, "prompt_cache", False) else 0)
            or not isinstance(payload["messages"], list)
            or ("tools" in payload and not isinstance(payload["tools"], list))
            or not isinstance(payload.get("closed_tool_names", []), list)
            or (("tools" in payload) != ("tool_name_map" in payload))
            or ("tool_name_map" in payload and (
                not isinstance(payload["tool_name_map"], dict)
                or set(payload["tool_name_map"]) != {tool.get("name") for tool in payload["tools"]}
                or any(not isinstance(name, str) or not name
                       for name in payload["tool_name_map"].values())))):
        raise ProviderDenied("Unregistered Anthropic request profile.")


CACHE_CONTROL = {"type": "ephemeral"}


def _system_checked(system, profile):
    """A plain system string, or under prompt caching one text block carrying CACHE_CONTROL."""
    if isinstance(system, str):
        return True
    return (getattr(profile, "prompt_cache", False) and isinstance(system, list) and len(system) == 1
            and isinstance(system[0], dict) and set(system[0]) == {"type", "text", "cache_control"}
            and system[0]["type"] == "text" and isinstance(system[0]["text"], str)
            and system[0]["cache_control"] == CACHE_CONTROL)


def _breakpoints(payload):
    """Count cache_control markers anywhere in the payload; each must be the host's."""
    count = 0
    stack = [payload]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            if "cache_control" in value:
                if value["cache_control"] != CACHE_CONTROL:
                    return 99
                count += 1
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return count


def _messages_endpoint(endpoint):
    """The Messages URL: https anywhere, or http on the loopback only."""
    if not isinstance(endpoint, str) or not endpoint.endswith("/v1/messages"):
        raise ProviderDenied("Invalid Anthropic endpoint.")
    try:
        parts = urlsplit(endpoint)
        hostname = parts.hostname
    except ValueError:
        raise ProviderDenied("Invalid Anthropic endpoint.") from None
    if not hostname or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ProviderDenied("Invalid Anthropic endpoint.")
    # ADR 0120 test 20: the path is taken as written under a prefix such as
    # `/x/v1/messages`; a dot segment, empty segment, percent-encoding or
    # backslash could name a wider path at the server and is refused.
    if ("//" in parts.path or "%" in parts.path or "\\" in parts.path
            or any(segment in (".", "..") for segment in parts.path.split("/"))):
        raise ProviderDenied("Invalid Anthropic endpoint.")
    if parts.scheme == "https":
        return endpoint
    if parts.scheme == "http":
        try:
            loopback = hostname == "localhost" or ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            loopback = False
        if loopback:
            return endpoint
    raise ProviderDenied("Invalid Anthropic endpoint.")


def _credential(value):
    fields = {"api_key", "provider_workspace", "key_id", "key_version"}
    if (not isinstance(value, dict) or set(value) != fields
            or any(not isinstance(value[field], str) or not value[field]
                   for field in ("api_key", "provider_workspace", "key_id"))
            or len(value["api_key"].encode()) > 4096
            or type(value["key_version"]) is not int or value["key_version"] < 1):
        raise ProviderDenied("Anthropic round credential unavailable.")
    return dict(value)


class AnthropicSSEDecoder(BaseClaudeStreamDecoder):
    """Convert the accepted Messages SSE subset to broker provider events."""

    def __init__(self, request_scope, declared_tools, *, text_batch_seconds=TEXT_BATCH_SECONDS,
                 model=MODEL, bridge_array=False, cache=False, thinking=None, closed_tools=()):
        self._init_decoder_state(
            request_scope, declared_tools,
            text_batch_seconds=text_batch_seconds,
            model=model,
            bridge_array=bridge_array,
            cache=cache,
            thinking=thinking_required(model) if thinking is None else bool(thinking),
            closed_tools=closed_tools,
        )
        self.buffer = b""
        self._pending_cr = False
        self.message_id = None

    def feed(self, chunk):
        if not isinstance(chunk, bytes):
            raise AnthropicResponseDenied("invalid-stream-chunk", field="response")
        self.total += len(chunk)
        if self.total > STREAM_LIMIT:
            raise AnthropicResponseDenied("stream-byte-limit-exceeded", field="response")
        if self._pending_cr and chunk:
            self._pending_cr = False
            if chunk.startswith(b"\n"):
                chunk = chunk[1:]
        if chunk.endswith(b"\r"):
            self._pending_cr = True
        if b"\r" in chunk:
            chunk = chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        self.buffer += chunk
        events = []
        while b"\n\n" in self.buffer:
            frame, self.buffer = self.buffer.split(b"\n\n", 1)
            if len(frame) > FRAME_LIMIT or self.terminal:
                raise AnthropicResponseDenied("invalid-stream-framing", field="response")
            event_name = None
            data = None
            for line in frame.splitlines():
                if line.startswith(b":"):
                    continue
                if line.startswith(b"event: ") and event_name is None:
                    try:
                        event_name = line[7:].decode("ascii", "strict")
                    except UnicodeError:
                        raise AnthropicResponseDenied("invalid-event-name", field="event") from None
                elif line.startswith(b"data: ") and data is None:
                    data = line[6:]
                elif line:
                    raise AnthropicResponseDenied("invalid-stream-framing", field="response")
            if data is None:
                continue
            try:
                value = response_json(data)
            except (ValueError, UnicodeError, RecursionError):
                raise AnthropicResponseDenied("invalid-stream-frame", field="response") from None
            if not isinstance(value, dict) or value.get("type") != event_name:
                raise AnthropicResponseDenied("stream-event-mismatch", field="response")
            try:
                events.extend(self._event(value))
                if value["type"] == "content_block_start":
                    self._note_progress(value["content_block"])
                    if value.get("content_block", {}).get("type") in ("thinking", "redacted_thinking"):
                        unobserved_output(self)
                elif value["type"] == "content_block_delta":
                    delta = value.get("delta", {})
                    self._note_progress(delta)
                    if delta.get("type") in ("text_delta", "input_json_delta") and (
                            delta.get("text") or delta.get("partial_json")):
                        decoded_output(self)
                    elif delta.get("type") not in ("text_delta", "input_json_delta"):
                        unobserved_output(self)
            except UnicodeError:
                raise AnthropicResponseDenied("invalid-unicode", field="response") from None
        if len(self.buffer) > FRAME_LIMIT:
            raise AnthropicResponseDenied("frame-limit-exceeded", field="response")
        return events

    _EVENT_HANDLERS = {
        "message_start": "_event_message_start",
        "content_block_start": "_event_content_block_start",
        "content_block_delta": "_event_content_block_delta",
        "content_block_stop": "_event_content_block_stop",
        "message_delta": "_event_message_delta",
        "message_stop": "_event_message_stop",
    }

    def _event(self, value):
        kind = value["type"]
        events = []
        if self.stop_reason is not None and kind not in ("ping", "message_stop", "error"):
            raise AnthropicResponseDenied("event-after-terminal", field="type")
        if kind == "ping":
            return events
        if kind == "error":
            error = value.get("error")
            error_type = error.get("type") if isinstance(error, dict) else None
            if (not self.blocks and self.sequence == 0 and not self.terminal
                    and isinstance(error_type, str) and error_type in _RETRYABLE_STREAM_ERRORS):
                status, category = _RETRYABLE_STREAM_ERRORS[error_type]
                raise AnthropicStreamSelectionDenied(status, "http-status", category)
            raise AnthropicResponseDenied("returned-an-error-event", field="response")
        handler_name = self._EVENT_HANDLERS.get(kind)
        if handler_name is None:
            raise AnthropicResponseDenied("unsupported-stream-event", field="response")
        getattr(self, handler_name)(value, events)
        return events

    def _event_message_start(self, value, _events):
        message = value.get("message")
        if self.message_id is not None:
            raise AnthropicResponseDenied("duplicate-message-start", field="response")
        if not isinstance(message, dict) or not isinstance(message.get("id"), str) or not message["id"]:
            raise AnthropicResponseDenied("invalid-message-start", field="response")
        if message.get("model") != self.model:
            raise AnthropicResponseDenied("response-identity-mismatch", field="response")
        usage = message.get("usage")
        self.message_id = message["id"]
        self.usage = self._usage(usage, initial=True)

    def _event_content_block_start(self, value, _events):
        index, block = value.get("index"), value.get("content_block")
        if (self.message_id is None or type(index) is not int or index < 0
                or index in self.blocks or len(self.blocks) >= MAX_TOOL_CALLS + 16
                or not isinstance(block, dict)):
            raise AnthropicResponseDenied("invalid-content-block", field="response")
        caller = block.get("caller")
        if caller is not None and (not isinstance(caller, dict) or caller.get("type") != "direct"):
            raise AnthropicResponseDenied("unsupported-caller", field="caller.type")
        if block.get("type") == "text" and {"type", "text"} <= set(block) and block["text"] == "":
            self.blocks[index] = {"type": "text", "text": ""}
        elif (self.thinking and block.get("type") == "thinking"
              and set(block) == {"type", "thinking", "signature"}
              and isinstance(block["thinking"], str) and isinstance(block["signature"], str)):
            if block["thinking"]:
                self._charge_thinking_bytes(block["thinking"])
            if block["signature"]:
                self._charge_thinking_bytes(block["signature"])
            self.blocks[index] = {
                "type": "thinking",
                "thinking": block["thinking"],
                "signature": block["signature"],
            }
        elif not self.thinking and block.get("type") in ("thinking", "redacted_thinking"):
            # Thinking is disabled in every non-Opus request, yet Claude
            # Sonnet 5 opened one turn with a thinking block and the whole
            # turn failed as provider-response-invalid (iteration 779,
            # 2026-10-11). It is never shown or replayed here, so its
            # content and deltas are dropped unread.
            self.blocks[index] = {"type": "dropped"}
        elif (self.thinking and block.get("type") == "redacted_thinking"
              and set(block) == {"type", "data"}
              and isinstance(block["data"], str) and bool(block["data"])):
            self._charge_thinking_bytes(block["data"])
            self.blocks[index] = {"type": "redacted_thinking", "data": block["data"]}
        elif block.get("type") == "tool_use":
            self._start_tool_use_block(index, block, caller)
        else:
            raise AnthropicResponseDenied("unsupported-block", field="content_block", kind=block_kind(block))

    def _start_tool_use_block(self, index, block, caller):
        if ({"type", "id", "name", "input"} <= set(block)
                and isinstance(block.get("id"), str) and bool(block["id"]) and block.get("input") == {}
                and isinstance(block.get("name"), str)
                and self._record_tool_use_start(index, block["id"], block["name"], caller=caller)):
            self.blocks[index].setdefault("caller", deepcopy(caller) if caller is not None else None)
            return
        if not self.thinking and self._count_tool_uses() >= MAX_TOOL_CALLS:
            # A call past the per-response bound is dropped unrun, as on the
            # OpenAI-compatible stream; thinking replay needs every
            # block, so the Opus thinking model keeps the denial.
            self.blocks[index] = {"type": "dropped"}
            return
        if (UNAVAILABLE_TOOL in self.closed_tools
                and tool_start_reason(block, self.declared_tools, self.blocks) == "tool-start-name-undeclared"
                and self._count_tool_uses() < MAX_TOOL_CALLS):
            self.blocks[index] = {
                "type": "tool_use", "provider_id": block["id"], "alias": UNAVAILABLE_TOOL,
                "caller": deepcopy(caller) if caller is not None else None,
                "name": UNAVAILABLE_TOOL, "undeclared": False, "unavailable": True, "arguments": "",
            }
            return
        raise AnthropicResponseDenied(
            tool_start_reason(block, self.declared_tools, self.blocks),
            field="content_block", kind="tool_use",
        )

    def _event_content_block_delta(self, value, events):
        index, delta = value.get("index"), value.get("delta")
        block = self.blocks.get(index) if type(index) is int else None
        if not isinstance(delta, dict) or block is None or block.get("stopped"):
            raise AnthropicResponseDenied("invalid-content-delta", field="response")
        if block["type"] == "text" and {"type", "text"} <= set(delta) and delta["type"] == "text_delta":
            text = delta["text"]
            if not isinstance(text, str):
                raise AnthropicResponseDenied("invalid-text-delta", field="response")
            self._append_text_delta(block, text, events)
        elif (block["type"] == "thinking" and delta.get("type") == "thinking_delta"
              and set(delta) == {"type", "thinking"} and isinstance(delta["thinking"], str)):
            if delta["thinking"]:
                self._charge_thinking_bytes(delta["thinking"])
                block["thinking"] += delta["thinking"]
        elif (block["type"] == "thinking" and delta.get("type") == "signature_delta"
              and set(delta) == {"type", "signature"} and isinstance(delta["signature"], str)):
            if delta["signature"]:
                self._charge_thinking_bytes(delta["signature"])
                block["signature"] += delta["signature"]
        elif block["type"] == "dropped":
            pass
        elif (block["type"] == "tool_use"
              and {"type", "partial_json"} <= set(delta)
              and delta["type"] == "input_json_delta"
              and isinstance(delta["partial_json"], str)):
            self._append_tool_input_delta(block, delta["partial_json"])
        else:
            raise AnthropicResponseDenied("unsupported-delta", field="delta")

    def _event_content_block_stop(self, value, _events):
        index = value.get("index")
        if type(index) is not int or index not in self.blocks or self.blocks[index].get("stopped"):
            raise AnthropicResponseDenied("invalid-block-stop", field="index")
        if self.blocks[index]["type"] == "thinking" and not self.blocks[index]["signature"]:
            raise AnthropicResponseDenied("missing-thinking-signature", field="response")
        self.blocks[index]["stopped"] = True

    def _event_message_delta(self, value, _events):
        delta = value.get("delta")
        if (self.message_id is None or self.stop_reason is not None
                or not isinstance(delta, dict) or {"stop_reason", "stop_sequence"} - set(delta)):
            raise AnthropicResponseDenied("invalid-terminal", field="delta.stop_reason")
        if delta["stop_reason"] not in ("end_turn", "tool_use", "max_tokens"):
            raise AnthropicResponseDenied(
                "unsupported-stop-reason-" + REFUSED_STOP_REASONS.get(delta["stop_reason"], "other"),
                field="delta.stop_reason",
            )
        if delta["stop_sequence"] is not None:
            raise AnthropicResponseDenied("unsupported-stop-sequence", field="delta.stop_sequence")
        self._validate_open_blocks_at_stop(delta["stop_reason"], "delta.stop_reason")
        self.stop_reason = delta["stop_reason"]
        later = self._usage(value.get("usage"), initial=False)
        self.usage["output_tokens"] = later["output_tokens"]

    def _event_message_stop(self, _value, events):
        if self.stop_reason is None or self.usage is None:
            raise AnthropicResponseDenied("invalid-message-stop", field="type")
        self._finalize_terminal_response(events)

    def _preserved_blocks(self, truncated):
        preserved = []
        for _, block in sorted(self.blocks.items()):
            if block["type"] == "thinking":
                preserved.append({"type": "thinking", "thinking": block["thinking"], "signature": block["signature"]})
            elif block["type"] == "redacted_thinking":
                preserved.append({"type": "redacted_thinking", "data": block["data"]})
            elif block["type"] == "text":
                preserved.append({"type": "text", "text": block["text"]})
            elif block["type"] == "tool_use" and not (truncated or block.get("oversized")):
                arguments = parse_tool_arguments(block["arguments"])
                original = {
                    "type": "tool_use", "id": block["provider_id"],
                    "name": block["alias"], "input": arguments,
                }
                if block["caller"] is not None:
                    original["caller"] = deepcopy(block["caller"])
                preserved.append(original)
        return preserved

    COUNTERS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")

    def _usage(self, value, *, initial):
        required = {"input_tokens"} if initial else {"output_tokens"}
        if (not isinstance(value, dict) or not required <= set(value)
                or any(type(value[name]) is not int or value[name] < 0
                       for name in self.COUNTERS if name in value)
                or (not self.cache and (value.get("cache_creation_input_tokens", 0) != 0
                                        or value.get("cache_read_input_tokens", 0) != 0))):
            raise AnthropicResponseDenied("unsupported-usage", field="usage")
        for field in ("cache_creation", "server_tool_use"):
            breakdown = value.get(field)
            if breakdown is not None and (not isinstance(breakdown, dict) or any(
                    type(number) is not int or number < 0 or (number != 0 and not (
                        self.cache and field == "cache_creation"))
                    for number in breakdown.values())):
                raise AnthropicResponseDenied("unsupported-usage", field=field)
        if self.cache and initial:
            from .model_performance_timing import provider_usage
            provider_usage(self, value)
            for name in self.cache_usage:
                self.cache_usage[name] = value.get(name, 0)
        cached = sum(self.cache_usage.values()) if self.cache and initial else 0
        return {
            "input_tokens": value.get("input_tokens", 0) + cached,
            "output_tokens": value.get("output_tokens", 0),
        }

    def finish(self):
        if self.buffer.strip() or not self.terminal:
            raise AnthropicResponseDenied("stream-ended-without-a-complete-terminal-frame", field="response")


class AnthropicTransport(BaseClaudeTransport):
    """Send one fixed Messages request with one round-scoped credential."""

    _transport_label = "Anthropic"

    def __init__(self, *, sock_read_timeout=60, text_batch_seconds=TEXT_BATCH_SECONDS, endpoint=ENDPOINT,
                 profile=None):
        self._init_transport_state(sock_read_timeout, text_batch_seconds)
        self.endpoint = _messages_endpoint(endpoint)
        self.profile = AnthropicProfileV2() if profile is None else profile

    def for_child(self):
        """An independent transport for a delegated child."""
        clone = type(self)(
            sock_read_timeout=self.sock_read_timeout,
            text_batch_seconds=self.text_batch_seconds,
            endpoint=self.endpoint,
            profile=self.profile,
        )
        clone.stream_observer = self.stream_observer
        return clone

    def events(self, payload, credential):
        return self._stream_events(payload, credential, _validate_payload, _credential)

    async def _read(self, payload, credential, timeout, queue, progress=None):
        timing = getattr(self, "call_timing", None)
        stream_state = {"refused": None, "received": 0}
        self._requests += 1
        request, began = self._requests, time.monotonic()
        outcome = "stream_failed"
        headers_at = None
        self._mark("request_started", request, began)
        try:
            headers = {
                "x-api-key": credential["api_key"],
                "anthropic-version": API_VERSION,
                "content-type": "application/json",
                "accept": "text/event-stream",
            }
            scope = hashlib.sha256(json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
            ).encode()).hexdigest()
            declared = payload.get("tool_name_map", {})
            wire = {
                key: value for key, value in payload.items()
                if key not in ("tool_name_map", "closed_tool_names")
            }
            connector = self._ensure_connector()
            async with aiohttp.ClientSession(
                    timeout=timeout, trust_env=False, connector=connector,
                    connector_owner=False, cookie_jar=aiohttp.DummyCookieJar(),
                    trace_configs=[self._trace(request, began)]) as session:
                if timing is not None:
                    timing.request_started()
                async with session.post(self.endpoint, json=wire, headers=headers,
                                        allow_redirects=False) as response:
                    self._mark("response_headers", request, began)
                    headers_at = time.monotonic()
                    if response.status != 200:
                        category = await response_error_category(response)
                        raise AnthropicStreamSelectionDenied(
                            response.status, "http-status", category,
                            retry_after=response_retry_after(response),
                            reset_after=response_reset_after(response),
                        )
                    if not response.content_type.startswith("text/event-stream"):
                        raise AnthropicStreamSelectionDenied(200, "content-type")
                    bridge = next((tool for tool in payload.get("tools", ())
                                   if declared.get(tool["name"]) == "tool_call"), None)
                    bridge_array = bool(bridge and "calls" in bridge["input_schema"].get("properties", {}))
                    cache = getattr(self.profile, "prompt_cache", False)
                    decoder = AnthropicSSEDecoder(
                        scope, declared, text_batch_seconds=self.text_batch_seconds,
                        model=self.profile.model, bridge_array=bridge_array, cache=cache,
                        thinking=getattr(self.profile, "preserves_thinking", None),
                        closed_tools=payload.get("closed_tool_names", ()),
                    )
                    decoder.request_payload = payload
                    self.last_cache_usage = decoder.cache_usage if cache else None
                    await self._consume_stream_chunks(
                        response, decoder, request, began, queue, timing, stream_state, progress=progress
                    )
                    if stream_state["refused"] is None:
                        decoder.finish()
                        if self.stream_observer is not None:
                            self.stream_observer.stream_confirmed()
                        if cache:
                            system = payload["system"]
                            text = system[0]["text"] if isinstance(system, list) else system
                            self._log_cache_usage(
                                decoder, text, payload["system"], payload.get("tools", []), len(payload["messages"])
                            )
                        outcome = "stream_completed"
        except asyncio.CancelledError:
            if timing is not None:
                timing.failed(canceled=True)
            outcome = "stream_cancelled"
            raise
        except BaseException as exc:
            if timing is not None:
                timing.failed()
            self._annotate_client_error(exc, request, began, headers_at, stream_state["received"])
            if stream_state["refused"] is None:
                await queue.put(exc)
        finally:
            self._last_stream_end = time.monotonic()
            if timing is not None:
                if stream_state["refused"] is not None:
                    timing.failed()
                timing.finished()
            self._mark(outcome, request, began)
            credential.clear()
            await queue.put(_STREAM_END)
