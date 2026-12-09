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
import math
import re
import sys
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid5

import aiohttp

from .model_performance_timing import decoded_output, unobserved_output, producer_event, provider_usage, stream_break

from .conversations import bounded_text
from .denials import DiagnosticDenied
from .firecracker import ProviderDenied
from .identifiers import strict_loads
from .local_model import PROFILE_VALIDATION_REQUEST, TEXT_BATCH_SECONDS, TOOL_CALL_NAMESPACE, TextBatcher
from .model_family import resolve as resolve_family
from .model_protocol import (MAX_ANSWER_BYTES, MAX_ARGUMENT_BYTES, MAX_CONTEXT_MESSAGES, MAX_ROUNDS, MAX_TOOL_CALLS, UNAVAILABLE_TOOL,
                             encode_context, image_count, validate_request)


ENDPOINT = "https://api.anthropic.com/v1/messages"
# Anthropic's tool name grammar. A host name that fits is presented unchanged.
PROVIDER_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
API_VERSION = "2023-06-01"
MODEL = "claude-sonnet-5"
OPUS_THINKING_MODEL = "claude-opus-5-5"
# Models that refuse `thinking: disabled` (provider documentation, 2026-10-29).
# A registered endpoint's connection test records this from the provider's
# model capabilities; the list only covers an endpoint without one.
THINKING_MODELS = frozenset({OPUS_THINKING_MODEL, "claude-sonnet-5-5", "claude-fable-5-1"})


def thinking_required(model, recorded=None):
    """True when the model refuses thinking disabled: the recorded capability, else the fallback list."""
    return recorded == "required" if recorded in ("required", "optional") else model in THINKING_MODELS

FRAME_LIMIT = 64 * 1024
STREAM_LIMIT = 4 * 1024 * 1024
THINKING_REPLAY_LIMIT = 256 * 1024
ERROR_BODY_LIMIT = 4096
_STREAM_END = object()

ERROR_CATEGORIES = frozenset({
    "unclassified", "invalid-request-other", "usage-limit",
    "model-field", "thinking-field", "service-tier-field", "tools-field",
    "messages-field", "system-field", "max-tokens-field", "context-limit",
    "authentication", "billing", "permission", "not-found", "rate-limit",
    "provider-error-other",
})


# The block kinds this decoder knows of, as a closed label set. A refusal may
# name the kind it refused, which is a protocol constant of the provider's
# schema, never a value the provider returned or a field of this account's
# content. Anything else is reported as "other" (iteration 184, 2026-09-23:
# one live turn was refused at its first content block with nothing recorded
# to say which shape arrived).
BLOCK_KINDS = frozenset({
    "text", "tool_use", "thinking", "redacted_thinking",
    "server_tool_use", "web_search_tool_result",
})


def block_kind(block):
    kind = block.get("type") if isinstance(block, dict) else None
    return kind if kind in BLOCK_KINDS else "other"


# Stop reasons the decoder refuses, as closed diagnostic labels.
REFUSED_STOP_REASONS = {
    "stop_sequence": "stop-sequence",
    "pause_turn": "pause-turn",
    "refusal": "refusal",
    "model_context_window_exceeded": "context-window",
}


class AnthropicResponseDenied(ProviderDenied):
    """Safe operator diagnostics; never include provider values or field names."""

    def __init__(self, code, *, field, kind=None):
        # A reply from another model has its own member text (ADR 0045); no provider value is shown.
        self.diagnostic = {"code": "provider-model-mismatch" if code == "response-identity-mismatch"
                           else "provider-response-invalid", "stage": "provider-response"}
        self.code = code
        self.stage = "provider-response"
        self.fields = (field,)
        self.kind = kind if kind in BLOCK_KINDS or kind == "other" else None
        super().__init__(f"{self.stage}:{code}:{field}"
                         + (f":{self.kind}" if self.kind is not None else ""))


class AnthropicStreamSelectionDenied(ProviderDenied):
    """Closed HTTP status and reason for a response that is not the selected stream."""

    def __init__(self, status, reason, category="unclassified"):
        if (type(status) is not int or not 100 <= status <= 599
                or reason not in ("http-status", "content-type")
                or (status == 200) != (reason == "content-type")
                or type(category) is not str or category not in ERROR_CATEGORIES
                or (reason == "content-type" and category != "unclassified")):
            raise ProviderDenied("Invalid Anthropic response status.")
        self.status = status
        self.reason = reason
        self.category = category
        self.no_effect = reason == "http-status" and 400 <= status < 500
        if reason == "content-type":
            super().__init__("Anthropic returned HTTP 200 without the selected event stream.")
        else:
            super().__init__(f"Anthropic returned HTTP {status} instead of the selected stream.")


def response_json(data):
    """Provider metadata is extensible; ambiguous JSON is not."""
    def floating(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("Non-finite number")
        return number

    return strict_loads(data, parse_float=floating)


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
        lowered)
    if field:
        return field.group(1).replace("_", "-") + "-field"
    return "invalid-request-other"


async def response_error_category(response):
    """Read at most one bounded error body and return only a closed category."""
    body = bytearray()
    try:
        async with asyncio.timeout(2):
            async for chunk in response.content.iter_chunked(4096):
                body.extend(chunk)
                if len(body) > ERROR_BODY_LIMIT:
                    return "unclassified"
    except Exception:
        return "unclassified"
    return error_category(bytes(body))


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
        # Owner, 2026-11-19: one key resolve for each turn, not each round.
        self._held = None
        self.clock = time.monotonic

    def __call__(self, grant, request):
        # Take the held key first, so any refused round drops it.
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
            raise DiagnosticDenied('model-credential-unavailable') from None
        if not secret or len(raw) > 4096:
            raise DiagnosticDenied('model-credential-unavailable')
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


def tool_aliases(names):
    """Map host tool names to the names Anthropic is shown.

    A model is told about tools by their host names in guidance and history,
    so it is shown the same name wherever the provider's grammar allows it
    (iteration268: a model shown only opaque hashes named a tool it had not
    been given). A dotted host name has its other characters replaced with
    underscores. A name that collides after that, or cannot be shown, falls
    back to the opaque digest. The map is presentation only: every call still
    resolves through it to one declared host name.
    """
    readable = {name: name if PROVIDER_TOOL_NAME.fullmatch(name)
                else re.sub(r"[^A-Za-z0-9_-]", "_", name)[:64] for name in names}
    counts = {}
    for alias in readable.values():
        counts[alias] = counts.get(alias, 0) + 1
    return {name: alias if alias and counts[alias] == 1
            else "ap_" + hashlib.sha256(name.encode()).hexdigest()[:32]
            for name, alias in readable.items()}


def tool_start_reason(block, declared_tools, blocks):
    """Name the first failed check on a refused tool_use start, as a constant.

    The reason never carries the provider's name, identifier, or input.
    """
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
    import base64
    if not isinstance(images, (list, tuple)) or len(images) > 4:
        raise ProviderDenied("Invalid Anthropic image list.")
    blocks = []
    for image in images:
        if (not isinstance(image, dict) or set(image) != {"media_type", "data"}
                or image["media_type"] not in IMAGE_MEDIA_TYPES or type(image["data"]) is not str
                or not image["data"] or len(image["data"]) > 7_000_000):
            raise ProviderDenied("Invalid Anthropic image.")
        try:
            base64.b64decode(image["data"], validate=True)
        except ValueError as exc:
            raise ProviderDenied("Invalid Anthropic image.") from exc
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": image["media_type"],
                                                   "data": image["data"]}})
    return blocks


DEFAULT_THINKING_EFFORT_OUTPUT_FLOOR = 16384


def default_thinking_effort(max_output_tokens):
    """Default effort for an always-thinking Anthropic model with no saved effort.

    Uses medium when the output ceiling leaves room for thinking and visible output,
    and falls back to low under smaller legacy ceilings."""
    return ("medium" if type(max_output_tokens) is int
            and max_output_tokens >= DEFAULT_THINKING_EFFORT_OUTPUT_FLOOR else "low")


class AnthropicProfileV2:
    """The fixed direct-Anthropic profile selected by ADR 0045."""

    # Every Claude model this profile serves reads images (ADR 0141 amendment).
    accepts_images = True
    accepts_tool_images = True
    # The decoder gives the broker a call to a closed tool, and the broker refuses it.
    accepts_closed_tools = True

    model = MODEL
    version = "anthropic-claude-sonnet-5-direct-v1"
    units = "tokens"
    context_tokens = 1_000_000
    max_output_tokens = 16384

    def __init__(self, *, model=None, version=None, context_tokens=None, max_output_tokens=None, thinking=None,
                 effort=None, family=None):
        # No arguments: the pinned model of ADR 0045. A registered Anthropic
        # endpoint (ADR 0076) names its model id, its own version and bounds.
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
        # An administrator's effort: `none` turns thinking off, a level
        # turns it on at that level; None keeps the model's own setting.
        required = thinking_required(self.model, thinking)
        if effort == "none" and required:
            raise ProviderDenied("Unsupported Anthropic effort.")
        self.preserves_thinking = required if effort in (None, "none") else True
        self.effort = default_thinking_effort(self.max_output_tokens) if effort in (None, "none") else effort
        # ADR 0111: the exact model's family presentation, recorded in the
        # profile version. Anthropic takes one sampling control, and none
        # while thinking is on.
        # ADR 0289: `family` is the administrator's choice for a model name the table does not list.
        self.presentation = resolve_family("anthropic-messages", self.model, family)
        if self.presentation.top_p is not None or self.presentation.server_settings() or (
                self.preserves_thinking and (self.presentation.temperature is not None
                                             or self.presentation.direct_host_tools)):
            raise ProviderDenied("Unsupported Anthropic family presentation.")
        self.version = self.presentation.versioned(self.version)
        # A published worker owns one turn. Keep provider thinking and native
        # tool identifiers only in that worker's memory while its tool loop
        # is active; neither belongs in conversation or audit records.
        self._tool_replay = {}
        self._replay_bytes = 0
        # Off until the worker enables it from the model's setting (ADR 0289).
        self.prompt_cache = False

    def enable_prompt_cache(self):
        """Mark cache breakpoints on host content. ADR 0289: the model's setting decides, not the
        family. A profile that replays its thinking caches too: the breakpoints sit on the system text
        and tool results, never on a thinking block, and replayed blocks keep the cache valid. Before
        this, Sonnet 5.5, Opus 5.5 and Fable 5.1, which must think, never cached (live run, 2026-11-15)."""
        self.prompt_cache = True
        return self.prompt_cache

    def charge(self, usage):
        return usage["input_tokens"] + usage["output_tokens"]

    def request(self, context, *, allow_tools=True, closed_tools=()):
        """`closed_tools` are names that the round does not declare but may meet: the model
        can still name them, and earlier rounds of the turn can hold them."""
        if type(allow_tools) is not bool:
            raise ProviderDenied('Invalid host tool choice.')
        if not isinstance(context, dict) or set(context) != {"instructions", "messages", "tools"}:
            raise ProviderDenied("Invalid Anthropic model context.")
        if any(not isinstance(name, str) or not PROVIDER_TOOL_NAME.fullmatch(name) for name in closed_tools):
            raise ProviderDenied("Invalid closed tool name.")
        encoded = encode_context(context)
        bounded_text(context["instructions"], 65536)
        tools, aliases = self._tools(context["tools"])
        closed = sorted(set(closed_tools) - set(aliases))
        messages, replay_bytes = self._messages(context["messages"], context["tools"],
                                                {**aliases, **{name: name for name in closed}}, closed)
        # An image counts at most about 1,600 tokens once the provider scales it.
        # Half the bytes, as local_model.tool_context_bound reserves: a token is two bytes or more in
        # every script, so the bound stays above the provider's count. Counting each byte as a token refused
        # a 25-page LinkedIn turn on Opus at about a quarter of its window, before in-turn clearing began.
        bound = (len(encoded) + replay_bytes) // 2 + 64 * (len(messages) + len(tools) + 1) + 8192 + 2000 * image_count(context)
        if bound + self.max_output_tokens > self.context_tokens:
            raise DiagnosticDenied('model-context-limit')
        payload = {
            "model": self.model,
            "max_tokens": self.max_output_tokens,
            "service_tier": "standard_only",
            "system": context["instructions"],
            "messages": messages,
            "stream": True,
        }
        if self.preserves_thinking:
            # Without an administrator's level, medium is used at 16,384+ output tokens
            # and low under smaller legacy ceilings so visible output keeps room.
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
            # Two breakpoints on host-assembled content only: the end of the
            # tools and system prefix, and the newest tool result. The bytes
            # sent are otherwise identical (ADR 0045 amendment 2026-10-07).
            payload["system"] = [{"type": "text", "text": context["instructions"],
                                  "cache_control": dict(CACHE_CONTROL)}]
            # The newest result, and the previous round's newest result where the
            # last round's cache entry ended: the provider looks back only 20
            # blocks for a cached prefix, and a round of parallel calls adds more
            # (iteration 638: rounds 10, 15 and 17-20 missed after such rounds).
            marked = 0
            for message in reversed(messages):
                results = [block for block in message["content"]
                           if isinstance(block, dict) and block.get("type") == "tool_result"]
                if message["role"] == "user" and results:
                    results[-1]["cache_control"] = dict(CACHE_CONTROL)
                    marked += 1
                    if marked == 2:
                        break
            # The newest member text, past the host's runtime blocks. The next turn's breakpoint finds this
            # entry within the provider's 20-block lookback and reads the earlier history from the cache; the
            # other breakpoints mark this turn's tool results, which the next turn does not hold.
            for message in reversed(messages):
                texts = [block for block in message["content"] if message["role"] == "user"
                         and isinstance(block, dict) and block.get("type") == "text"
                         and not block["text"].startswith("<platform_runtime>")]
                if texts:
                    texts[-1]["cache_control"] = dict(CACHE_CONTROL)
                    break
        return payload, bound, bound + self.max_output_tokens

    @staticmethod
    def _tools(tools):
        validate_request({
            "operation": "model.respond",
            "schema": 2,
            "request": PROFILE_VALIDATION_REQUEST,
            "round": 1,
            "segment": [],
            "tools": tools,
        })
        result = []
        aliases = tool_aliases([tool["function"]["name"] for tool in tools])
        for tool in tools:
            function = tool["function"]
            alias = aliases[function["name"]]
            mapped = {"name": alias, "input_schema": function["parameters"]}
            if "description" in function:
                mapped["description"] = function["description"]
            result.append(mapped)
        return result, aliases

    def _messages(self, messages, tools, aliases, closed=()):
        if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_CONTEXT_MESSAGES:
            raise ProviderDenied("Invalid Anthropic model message count.")
        names = {item["function"]["name"] for item in tools} | set(closed)
        result = []
        outstanding = {}
        replayed = set()
        replay_bytes = 0
        for message in messages:
            if not isinstance(message, dict):
                raise ProviderDenied("Unsupported Anthropic transcript record.")
            role = message.get("role")
            is_call = role == "assistant" and set(message) == {"role", "tool_calls"}
            if outstanding and role != "tool" and not is_call:
                raise ProviderDenied("An Anthropic tool call is missing its result.")
            if role in ("user", "assistant") and (set(message) == {"role", "content"} or (
                    role == "user" and set(message) == {"role", "content", "images"})):
                bounded_text(message["content"], 65536)
                # ADR 0141 amendment 2026-10-09: the member's images, before the text.
                AnthropicProfileV2._append_blocks(
                    result, role, _image_blocks(message.get("images", ()))
                    + [{"type": "text", "text": message["content"]}])
            elif is_call:
                calls = message["tool_calls"]
                if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_TOOL_CALLS:
                    raise ProviderDenied("Invalid Anthropic tool-call history.")
                blocks, pending = [], bool(outstanding)
                for call in calls:
                    if (not isinstance(call, dict) or set(call) != {"id", "type", "function"}
                            or call.get("type") != "function"):
                        raise ProviderDenied("Invalid Anthropic tool-call history.")
                    try:
                        call_id = str(UUID(call["id"]))
                    except (KeyError, ValueError, TypeError, AttributeError):
                        raise ProviderDenied("Invalid Anthropic tool-call history.") from None
                    function = call["function"]
                    if (call_id != call["id"] or not isinstance(function, dict)
                            or set(function) != {"name", "arguments"}
                            or function.get("name") not in names
                            or not isinstance(function.get("arguments"), dict)
                            or call_id in outstanding):
                        raise ProviderDenied("Invalid Anthropic tool-call history.")
                    raw = json.dumps(function["arguments"], sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()
                    if len(raw) > MAX_ARGUMENT_BYTES:
                        raise ProviderDenied("Invalid Anthropic tool-call history.")
                    replay = self._tool_replay.get(call_id)
                    if replay is not None:
                        expected = replay["calls"].get(call_id)
                        # A bridged call keeps the model's own tool name in
                        # its replayed block, not the bridge's alias.
                        if (expected is None or expected["name"] != function["name"]
                                or expected["arguments"] != function["arguments"]
                                or expected["alias"] != aliases[function["name"]] and not expected.get("undeclared")):
                            raise ProviderDenied("Anthropic thinking replay conflicts with tool history.")
                        group = replay["group"]
                        if group not in replayed:
                            visible = replay["visible"]
                            if visible:
                                # The broker opens a later round's text with a paragraph break;
                                # the replayed blocks restore the model's own text.
                                if (not result or result[-1]["role"] != "assistant"
                                        or any(item["type"] != "text" for item in result[-1]["content"])
                                        or "".join(item["text"] for item in result[-1]["content"])
                                        not in (visible, "\n\n" + visible)):
                                    raise ProviderDenied("Anthropic thinking replay conflicts with visible history.")
                                result.pop()
                            self._append_blocks(result, "assistant", deepcopy(replay["blocks"]))
                            replayed.add(group)
                            replay_bytes += replay["size"]
                        outstanding[call_id] = (function["name"], expected["provider_id"])
                    else:
                        outstanding[call_id] = (function["name"], call_id)
                        blocks.append({"type": "tool_use", "id": call_id,
                                       "name": aliases[function["name"]],
                                       "input": function["arguments"]})
                if (blocks and pending and len(result) >= 2 and result[-2]["role"] == "assistant"
                        and result[-1]["role"] == "user"
                        and all(item["type"] == "tool_result" for item in result[-1]["content"])):
                    # A host result answered in the round sits between the
                    # round's calls; every tool_use of the round belongs before
                    # it (the OpenAI-compatible path was refused, iteration 514).
                    result[-2]["content"].extend(blocks)
                elif blocks:
                    self._append_blocks(result, "assistant", blocks)
            elif role == "tool" and set(message) in (
                    {"role", "tool_call_id", "name", "content"},
                    {"role", "tool_call_id", "name", "content", "images"}):
                call_id = message.get("tool_call_id")
                matched = outstanding.pop(call_id, None)
                if matched is None or matched[0] != message.get("name"):
                    raise ProviderDenied("Invalid Anthropic tool-result history.")
                bounded_text(message["content"], 65536)
                self._append_blocks(result, "user", [{
                    "type": "tool_result",
                    "tool_use_id": matched[1],
                    "content": (_image_blocks(message["images"])
                                + [{"type": "text", "text": message["content"]}]
                                if "images" in message else message["content"]),
                }])
            else:
                raise ProviderDenied("Unsupported Anthropic transcript record.")
        if outstanding or messages[-1].get("role") not in ("user", "tool"):
            raise ProviderDenied("An Anthropic model round has an open transcript.")
        return result, replay_bytes

    def remember_tool_response(self, blocks, calls):
        """Retain one complete Opus tool response in this worker only."""
        if not self.preserves_thinking or not calls:
            return
        if (not isinstance(blocks, list) or not isinstance(calls, dict)
                or not 1 <= len(calls) <= MAX_TOOL_CALLS
                or any(call_id in self._tool_replay for call_id in calls)):
            raise ProviderDenied("Invalid Anthropic thinking replay state.")
        raw = json.dumps(blocks, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        if self._replay_bytes + len(raw) > THINKING_REPLAY_LIMIT:
            raise ProviderDenied("Anthropic thinking replay exceeds its worker bound.")
        visible = "".join(block["text"] for block in blocks if block["type"] == "text")
        group = object()
        saved = {"group": group, "blocks": deepcopy(blocks), "calls": deepcopy(calls),
                 "visible": visible, "size": len(raw)}
        for call_id in calls:
            self._tool_replay[call_id] = saved
        self._replay_bytes += len(raw)

    @staticmethod
    def _append_blocks(messages, role, blocks):
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": blocks})


def _validate_payload(payload, profile=None):
    profile = AnthropicProfileV2() if profile is None else profile
    allowed = {"model", "max_tokens", "service_tier", "system", "messages", "stream",
               "thinking", "output_config", "tools", "tool_name_map", "closed_tool_names",
               "tool_choice", "temperature"}
    opus = profile.preserves_thinking
    if (not isinstance(payload, dict) or set(payload) - allowed
            or not {"model", "max_tokens", "service_tier", "system", "messages", "stream"} <= set(payload)
            or (opus and ("thinking" in payload or payload.get("output_config") != {"effort": profile.effort}))
            or (not opus and (payload.get("thinking") != {"type": "disabled"}
                              or "output_config" in payload))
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

# Host-authored openings of system-text sections, as closed labels for the
# cache log. Tenant and bot text is never logged; it is reported as "other".
_SECTION_LABELS = (
    ("# Tools reachable through tool_search", "bridged-tools"),
    ("# Available host capabilities", "capabilities"),
    ("Host turn budget", "budget"),
    ("For multi-step work", "todo"),
    ("When missing information", "clarify"),
    ("Report the evidence already obtained", "final-correction"),
    ("# Verification in tool output", "family"),
    ("# Bounded source checks", "family"),
    ("# Finishing near the limit", "family"),
)


def _section_label(section):
    if "earlier messages of this conversation are not shown" in section:
        return "omitted"
    for opening, label in _SECTION_LABELS:
        if section.startswith(opening):
            return label
    return "other"


def _system_checked(system, profile):
    """A plain system string, or under prompt caching exactly one text block
    carrying the host's five-minute breakpoint."""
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


class AnthropicSSEDecoder:
    """Convert the accepted Messages SSE subset to broker provider events."""

    def __init__(self, request_scope, declared_tools, *, text_batch_seconds=TEXT_BATCH_SECONDS,
                 model=MODEL, bridge_array=False, cache=False, thinking=None, closed_tools=()):
        self.request_scope = request_scope
        self.closed_tools = frozenset(closed_tools)
        # Cache counters are accepted only for a request that carried
        # breakpoints; their tokens join input for budgets and are kept apart
        # here for evidence (ADR 0045 amendment 2026-10-07).
        self.cache = cache
        self.cache_usage = {"cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
        self.declared_tools = dict(declared_tools)
        self.bridge_array = bridge_array
        self.model = model
        # The profile's own decision; a bare decoder falls back to the model list.
        self.thinking = thinking_required(model) if thinking is None else bool(thinking)
        self.batch = TextBatcher(text_batch_seconds)
        self.text_emitted = False
        self.buffer = b""
        self.total = 0
        self.sequence = 0
        self.message_id = None
        self.blocks = {}
        self.stop_reason = None
        self.usage = None
        self.terminal = False
        self.answer_bytes = 0
        self.provider_blocks = None
        self.call_mappings = None
        self.thinking_bytes = 0

    def feed(self, chunk):
        if not isinstance(chunk, bytes):
            raise AnthropicResponseDenied("invalid-stream-chunk", field="response")
        self.total += len(chunk)
        if self.total > STREAM_LIMIT:
            raise AnthropicResponseDenied("stream-byte-limit-exceeded", field="response")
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
                if value['type'] == 'content_block_start':
                    if value.get('content_block', {}).get('type') in ('thinking', 'redacted_thinking'):
                        unobserved_output(self)
                elif value['type'] == 'content_block_delta':
                    delta = value.get('delta', {})
                    if delta.get('type') in ('text_delta', 'input_json_delta') and (
                            delta.get('text') or delta.get('partial_json')):
                        decoded_output(self)
                    elif delta.get('type') not in ('text_delta', 'input_json_delta'):
                        unobserved_output(self)
            except UnicodeError:
                raise AnthropicResponseDenied("invalid-unicode", field="response") from None
        if len(self.buffer) > FRAME_LIMIT:
            raise AnthropicResponseDenied("frame-limit-exceeded", field="response")
        return events

    def _event(self, value):
        kind = value["type"]
        events = []
        if self.stop_reason is not None and kind not in ("ping", "message_stop", "error"):
            raise AnthropicResponseDenied("event-after-terminal", field="type")
        if kind == "ping":
            return events
        if kind == "error":
            raise AnthropicResponseDenied("returned-an-error-event", field="response")
        if kind == "message_start":
            message = value.get("message")
            # Only a reply naming another model is a model mismatch;
            # a second start or a start without its message id is a broken stream.
            if self.message_id is not None:
                raise AnthropicResponseDenied("duplicate-message-start", field="response")
            if not isinstance(message, dict) or not isinstance(message.get("id"), str) or not message["id"]:
                raise AnthropicResponseDenied("invalid-message-start", field="response")
            if message.get("model") != self.model:
                raise AnthropicResponseDenied("response-identity-mismatch", field="response")
            usage = message.get("usage")
            self.message_id = message["id"]
            self.usage = self._usage(usage, initial=True)
        elif kind == "content_block_start":
            index, block = value.get("index"), value.get("content_block")
            if (self.message_id is None or type(index) is not int or index < 0
                    or index in self.blocks or len(self.blocks) >= MAX_TOOL_CALLS + 16
                    or not isinstance(block, dict)):
                raise AnthropicResponseDenied("invalid-content-block", field="response")
            # Consume only the declared action fields. Provider metadata never
            # grants authority and is not copied into host-observed events.
            caller = block.get("caller")
            if caller is not None and (not isinstance(caller, dict) or caller.get("type") != "direct"):
                raise AnthropicResponseDenied("unsupported-caller", field="caller.type")
            if block.get("type") == "text" and {"type", "text"} <= set(block) and block["text"] == "":
                self.blocks[index] = {"type": "text", "text": ""}
            elif (self.thinking and block.get("type") == "thinking"
                  and set(block) == {"type", "thinking", "signature"}
                  and block["thinking"] == "" and block["signature"] == ""):
                self.blocks[index] = {"type": "thinking", "thinking": "", "signature": ""}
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
                self.thinking_bytes += len(block["data"].encode())
                if self.thinking_bytes > THINKING_REPLAY_LIMIT:
                    raise AnthropicResponseDenied("thinking-replay-limit-exceeded", field="response")
                self.blocks[index] = {"type": "redacted_thinking", "data": block["data"]}
            elif (block.get("type") == "tool_use" and {"type", "id", "name", "input"} <= set(block)
                  and isinstance(block.get("id"), str) and bool(block["id"]) and block.get("input") == {}
                  and isinstance(block.get("name"), str)
                  and (block["name"] in self.declared_tools or block["name"] in self.closed_tools
                       or ("tool_call" in self.declared_tools.values()
                           and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", block["name"])))
                  and sum(item["type"] == "tool_use" for item in self.blocks.values())
                  < MAX_TOOL_CALLS):
                undeclared = block["name"] not in self.declared_tools and block["name"] not in self.closed_tools
                self.blocks[index] = {"type": "tool_use",
                                      "provider_id": block["id"],
                                      "alias": block["name"],
                                      "caller": deepcopy(caller) if caller is not None else None,
                                      "name": ("tool_call" if undeclared
                                               else self.declared_tools.get(block["name"], block["name"])),
                                      "undeclared": undeclared,
                                      "arguments": ""}
            elif (block.get("type") == "tool_use" and not self.thinking
                  and sum(item["type"] == "tool_use" for item in self.blocks.values()) >= MAX_TOOL_CALLS):
                # A call past the per-response bound is dropped unrun, as on the
                # OpenAI-compatible stream; thinking replay needs every
                # block, so the Opus thinking model keeps the denial.
                self.blocks[index] = {"type": "dropped"}
            elif (block.get("type") == "tool_use" and UNAVAILABLE_TOOL in self.closed_tools
                  and tool_start_reason(block, self.declared_tools, self.blocks) == "tool-start-name-undeclared"):
                # A call to a tool that the round does not have reaches the host under its
                # reserved name, with no arguments, so the model is refused and can still answer.
                self.blocks[index] = {"type": "tool_use", "provider_id": block["id"], "alias": UNAVAILABLE_TOOL,
                                      "caller": deepcopy(caller) if caller is not None else None,
                                      "name": UNAVAILABLE_TOOL, "undeclared": False, "unavailable": True,
                                      "arguments": ""}
            elif block.get("type") == "tool_use":
                raise AnthropicResponseDenied(tool_start_reason(block, self.declared_tools, self.blocks),
                                              field="content_block", kind="tool_use")
            else:
                raise AnthropicResponseDenied("unsupported-block", field="content_block",
                                              kind=block_kind(block))
        elif kind == "content_block_delta":
            index, delta = value.get("index"), value.get("delta")
            block = self.blocks.get(index) if type(index) is int else None
            if not isinstance(delta, dict) or block is None or block.get("stopped"):
                raise AnthropicResponseDenied("invalid-content-delta", field="response")
            if block["type"] == "text" and {"type", "text"} <= set(delta) and delta["type"] == "text_delta":
                text = delta["text"]
                if not isinstance(text, str):
                    raise AnthropicResponseDenied("invalid-text-delta", field="response")
                self.answer_bytes += len(text.encode())
                if self.answer_bytes > MAX_ANSWER_BYTES:
                    raise AnthropicResponseDenied("model-answer-limit-exceeded", field="response")
                block["text"] += text
                self.batch.add(text)
                # Release the first nonempty fragment without waiting for another
                # provider frame. Keep normal batching for the rest of this response.
                if (text and not self.text_emitted) or self.batch.due():
                    self._flush(events)
            elif (block["type"] == "thinking" and delta.get("type") == "thinking_delta"
                  and set(delta) == {"type", "thinking"} and delta["thinking"] == ""):
                pass
            elif (block["type"] == "thinking" and delta.get("type") == "signature_delta"
                  and set(delta) == {"type", "signature"}
                  and isinstance(delta["signature"], str)):
                self.thinking_bytes += len(delta["signature"].encode())
                if self.thinking_bytes > THINKING_REPLAY_LIMIT:
                    raise AnthropicResponseDenied("thinking-replay-limit-exceeded", field="response")
                block["signature"] += delta["signature"]
            elif block["type"] == "dropped":
                pass
            elif (block["type"] == "tool_use"
                  and {"type", "partial_json"} <= set(delta)
                  and delta["type"] == "input_json_delta"
                  and isinstance(delta["partial_json"], str)):
                if block.get("oversized") or block.get("unavailable"):
                    pass
                else:
                    block["arguments"] += delta["partial_json"]
                    if len(block["arguments"].encode()) > MAX_ARGUMENT_BYTES:
                        if self.thinking:
                            raise AnthropicResponseDenied("tool-arguments-exceed-their-limit", field="response")
                        # Over the argument bound: the text is dropped and the
                        # call never runs; the broker tells the model.
                        block["arguments"], block["oversized"] = "", True
            else:
                raise AnthropicResponseDenied("unsupported-delta", field="delta")
        elif kind == "content_block_stop":
            index = value.get("index")
            if type(index) is not int or index not in self.blocks or self.blocks[index].get("stopped"):
                raise AnthropicResponseDenied("invalid-block-stop", field="index")
            if self.blocks[index]["type"] == "thinking" and not self.blocks[index]["signature"]:
                raise AnthropicResponseDenied("missing-thinking-signature", field="response")
            self.blocks[index]["stopped"] = True
        elif kind == "message_delta":
            delta = value.get("delta")
            if (self.message_id is None or self.stop_reason is not None
                    or not isinstance(delta, dict) or {"stop_reason", "stop_sequence"} - set(delta)):
                raise AnthropicResponseDenied("invalid-terminal", field="delta.stop_reason")
            if delta["stop_reason"] not in ("end_turn", "tool_use", "max_tokens"):
                # A closed label for the refused reason; the provider's value is never echoed
                # (two Claude Sonnet 5 rounds ended here on iteration 615, 2026-10-06).
                raise AnthropicResponseDenied(
                    "unsupported-stop-reason-" + REFUSED_STOP_REASONS.get(delta["stop_reason"], "other"),
                    field="delta.stop_reason")
            if delta["stop_sequence"] is not None:
                raise AnthropicResponseDenied("unsupported-stop-sequence", field="delta.stop_sequence")
            open_blocks = [block for block in self.blocks.values() if not block.get("stopped")]
            if (open_blocks and delta["stop_reason"] == "max_tokens" and not self.thinking
                    and all(block["type"] in ("text", "tool_use") for block in open_blocks)):
                # The output limit cut these blocks off and the stream never
                # closed them (Claude Sonnet 5, iteration 630, a tool_use). They
                # end here: text keeps what arrived, and a cut-off call takes
                # the existing truncated path below, which runs nothing and
                # tells the model to write in parts.
                for block in open_blocks:
                    block["stopped"] = True
                open_blocks = []
            if open_blocks:
                # The allowed stop reason and the first open block's kind, as
                # closed labels (Claude Sonnet 5, iteration 629).
                raise AnthropicResponseDenied(
                    "terminal-with-open-block-" + delta["stop_reason"].replace("_", "-"),
                    field="delta.stop_reason", kind=open_blocks[0]["type"])
            self.stop_reason = delta["stop_reason"]
            later = self._usage(value.get("usage"), initial=False)
            self.usage["output_tokens"] = later["output_tokens"]
        elif kind == "message_stop":
            if self.stop_reason is None or self.usage is None:
                raise AnthropicResponseDenied("invalid-message-stop", field="type")
            if any(not block.get("stopped") for block in self.blocks.values()):
                raise AnthropicResponseDenied("content-block-remained-open", field="response")
            calls = [block for _, block in sorted(self.blocks.items()) if block["type"] == "tool_use"]
            truncated = bool(calls) and self.stop_reason == "max_tokens"
            if truncated and self.thinking:
                raise AnthropicResponseDenied("incomplete-tool-call-output", field="response")
            # Claude Haiku 5.5 ended replies with a stop reason that did not match its calls, and the
            # turn failed (live run, 2026-11-21). Complete calls under end_turn run as the model's calls; a
            # tool_use stop with no call and with text is that answer. Any other mismatch stays refused.
            if not truncated and calls and self.stop_reason == "end_turn":
                self.stop_reason = "tool_use"
            if (not calls and self.stop_reason == "tool_use"
                    and any(block["type"] == "text" and block["text"].strip() for block in self.blocks.values())):
                self.stop_reason = "end_turn"
            if not truncated and bool(calls) != (self.stop_reason == "tool_use"):
                raise AnthropicResponseDenied("tool-call-terminal-mismatch", field="response")
            self._flush(events)
            preserved = []
            mappings = {}
            for block in (block for _, block in sorted(self.blocks.items())):
                if block["type"] == "thinking":
                    preserved.append({"type": "thinking", "thinking": "", "signature": block["signature"]})
                elif block["type"] == "redacted_thinking":
                    preserved.append({"type": "redacted_thinking", "data": block["data"]})
                elif block["type"] == "text":
                    preserved.append({"type": "text", "text": block["text"]})
                elif block["type"] == "tool_use" and not (truncated or block.get("oversized")):
                    try:
                        arguments = response_json(block["arguments"] or "{}")
                    except (ValueError, RecursionError):
                        raise AnthropicResponseDenied("invalid-tool-call-output", field="response") from None
                    if not isinstance(arguments, dict):
                        raise AnthropicResponseDenied("invalid-tool-call-output", field="response")
                    original = {"type": "tool_use", "id": block["provider_id"],
                                "name": block["alias"], "input": arguments}
                    if block["caller"] is not None:
                        original["caller"] = deepcopy(block["caller"])
                    preserved.append(original)
            for position, call in enumerate(calls):
                # A call cut off at the output limit or over the argument bound
                # never runs; it is emitted marked, with no arguments, and the
                # broker answers it with a closed refusal.
                marker = "oversized" if call.get("oversized") else "truncated" if truncated else None
                if marker is not None:
                    raw = json.dumps({"name": call["name"], marker: True, "provider_id": call["provider_id"]},
                                     sort_keys=True, separators=(",", ":"))
                    call_id = str(uuid5(TOOL_CALL_NAMESPACE, self.request_scope + "\0" + str(position) + "\0" + raw))
                    events.append(self._emit("response.output_item.done", item={
                        "type": "function_call", "call_id": call_id, "name": call["name"],
                        "arguments": {}, marker: True}))
                    continue
                try:
                    arguments = response_json(call["arguments"] or "{}")
                except (ValueError, RecursionError):
                    raise AnthropicResponseDenied("invalid-tool-call-output", field="response") from None
                if not isinstance(arguments, dict):
                    raise AnthropicResponseDenied("invalid-tool-call-output", field="response")
                if call["undeclared"]:
                    target = {"name": call["alias"], "arguments": arguments}
                    arguments = {"calls": [target]} if self.bridge_array else target
                raw = json.dumps({"name": call["name"], "arguments": arguments},
                                 sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                 allow_nan=False)
                call_id = str(uuid5(TOOL_CALL_NAMESPACE,
                                    self.request_scope + "\0" + str(position) + "\0" + raw))
                mappings[call_id] = {"provider_id": call["provider_id"],
                                     "name": call["name"], "alias": call["alias"],
                                     "arguments": arguments, "undeclared": call["undeclared"]}
                events.append(self._emit("response.output_item.done", item={
                    "type": "function_call", "call_id": call_id,
                    "name": call["name"], "arguments": arguments,
                }))
            if self.thinking and calls:
                self.provider_blocks = preserved
                self.call_mappings = mappings
            terminal = "response.incomplete" if self.stop_reason == "max_tokens" else "response.completed"
            response = {"usage": dict(self.usage)}
            if self.stop_reason == "max_tokens":
                response["incomplete_details"] = {"reason": "max_output_tokens"}
            if self.cache:
                # Counted inside input_tokens; reported apart for usage evidence (ADR 0045, 2026-10-08).
                response["cache"] = {"read": self.cache_usage["cache_read_input_tokens"],
                                     "write": self.cache_usage["cache_creation_input_tokens"]}
            events.append(self._emit(terminal, response=response))
            self.terminal = True
        else:
            raise AnthropicResponseDenied("unsupported-stream-event", field="response")
        return events

    COUNTERS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")

    def _usage(self, value, *, initial):
        """The token counters of a usage object. The provider adds fields to
        usage over time (the service tier, a per-TTL cache breakdown, server
        tool counts); those it does not name here are ignored, while every
        counter it does name must be a non-negative integer; cache
        and server-tool counters must be zero for this route."""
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
            provider_usage(self, value)
            for name in self.cache_usage:
                self.cache_usage[name] = value.get(name, 0)
        cached = sum(self.cache_usage.values()) if self.cache and initial else 0
        return {"input_tokens": value.get("input_tokens", 0) + cached,
                "output_tokens": value.get("output_tokens", 0)}

    def _flush(self, events):
        if self.batch.pending:
            text = self.batch.take()
            self.text_emitted = self.text_emitted or bool(text)
            events.append(self._emit("response.output_text.delta", delta=text))

    def _emit(self, kind, **fields):
        result = {"type": kind, "sequence_number": self.sequence, **fields}
        self.sequence += 1
        return result

    def finish(self):
        if self.buffer.strip() or not self.terminal:
            raise AnthropicResponseDenied("stream-ended-without-a-complete-terminal-frame", field="response")


class AnthropicTransport:
    """Send one fixed Messages request with one round-scoped credential."""
    retry_pre_send_connect_timeout = True
    # The observer of this transport's provider streams (local_model.StreamObserver), or None.
    stream_observer = None

    def __init__(self, *, sock_read_timeout=60, text_batch_seconds=TEXT_BATCH_SECONDS, endpoint=ENDPOINT,
                 profile=None):
        if type(sock_read_timeout) not in (int, float) or not 1 <= sock_read_timeout <= 300:
            raise ProviderDenied("Invalid Anthropic read timeout.")
        # The Messages URL this transport posts to and the profile whose exact
        # payload it sends: the ADR 0045 profile's, or a registered endpoint's (ADR 0076).
        # TLS against the system trust store everywhere but this host's own
        # loopback, where the registration rule admits plain http (a fake API
        # under test); the connection follows no redirect either way.
        self.endpoint = _messages_endpoint(endpoint)
        self.profile = AnthropicProfileV2() if profile is None else profile
        self.sock_read_timeout = sock_read_timeout
        self.text_batch_seconds = text_batch_seconds
        self._readers = set()

        self._connector = None
        self._requests = 0
        self._last_stream_end = None
        self.timings = []

    def for_child(self):
        """An independent transport for a delegated child so concurrent siblings do not share
        reader sets or close one another's connector on completion."""
        clone = type(self)(sock_read_timeout=self.sock_read_timeout,
                           text_batch_seconds=self.text_batch_seconds,
                           endpoint=self.endpoint, profile=self.profile)
        clone.stream_observer = self.stream_observer
        return clone

    def _mark(self, stage, request, began):
        # Host-selected labels and clocks only; never provider or credential data.
        self.timings.append({"stage": stage, "request": request, "at": time.time(),
                             "elapsed_seconds": round(time.monotonic() - began, 6)})
        del self.timings[:-512]

    def _trace(self, request, began):
        trace = aiohttp.TraceConfig()
        for signal, stage in (
                (trace.on_dns_resolvehost_start, "dns_started"),
                (trace.on_dns_resolvehost_end, "dns_completed"),
                (trace.on_connection_create_start, "connection_started"),
                (trace.on_connection_create_end, "connection_completed"),
                (trace.on_connection_reuseconn, "connection_reused")):
            async def mark(_session, _context, _params, stage=stage):
                self._mark(stage, request, began)
            signal.append(mark)
        return trace

    async def events(self, payload, credential):
        _validate_payload(payload, self.profile)
        credential = _credential(credential)
        timeout = aiohttp.ClientTimeout(total=600, connect=5, sock_read=self.sock_read_timeout)
        queue = asyncio.Queue()
        if self.stream_observer is not None:
            self.stream_observer.stream_started()
        reader = asyncio.get_running_loop().create_task(
            self._read(payload, credential, timeout, queue))
        self._readers.add(reader)
        reader.add_done_callback(self._readers.discard)
        del credential
        while True:
            item = await queue.get()
            if item is _STREAM_END:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    async def _read(self, payload, credential, timeout, queue):
        timing = getattr(self, 'call_timing', None)
        refused = None
        self._requests += 1
        request, began = self._requests, time.monotonic()
        outcome = "stream_failed"
        headers_at, received = None, 0
        self._mark("request_started", request, began)
        try:
            headers = {
                "x-api-key": credential["api_key"],
                "anthropic-version": API_VERSION,
                "content-type": "application/json",
                "accept": "text/event-stream",
            }
            scope = hashlib.sha256(json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                allow_nan=False).encode()).hexdigest()
            declared = payload.get("tool_name_map", {})
            wire = {key: value for key, value in payload.items()
                    if key not in ("tool_name_map", "closed_tool_names")}
            # The worker owns one transport for one run. Only sockets survive
            # between rounds; each request gets a fresh cookie-free session and
            # its independently resolved credential. Settlement closes the pool.
            if self._connector is None or self._connector.closed:
                self._connector = aiohttp.TCPConnector(use_dns_cache=False)
            async with aiohttp.ClientSession(
                    timeout=timeout, trust_env=False, connector=self._connector,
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
                        raise AnthropicStreamSelectionDenied(response.status, "http-status", category)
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
                        closed_tools=payload.get("closed_tool_names", ()))
                    self.last_cache_usage = decoder.cache_usage if cache else None
                    drained = 0
                    captured = False
                    first_text = first_queued = False
                    async for chunk in response.content.iter_chunked(4096):
                        received += len(chunk)
                        if refused is not None:
                            drained += len(chunk)
                            if drained > STREAM_LIMIT:
                                raise ProviderDenied("Anthropic stream byte limit exceeded.")
                            continue
                        try:
                            if timing is not None:
                                decoder.call_timing = timing
                                decoder.call_received_at = timing.monotonic()
                            emitted = decoder.feed(chunk)
                            if decoder.answer_bytes and not first_text:
                                first_text = True
                                self._mark("first_text_decoded", request, began)
                            if decoder.terminal and decoder.call_mappings and not captured:
                                self.profile.remember_tool_response(
                                    decoder.provider_blocks, decoder.call_mappings)
                                captured = True
                            for event in emitted:
                                producer_event(timing, event)
                                if (not first_queued and event.get("type") == "response.output_text.delta"
                                        and event.get("delta")):
                                    first_queued = True
                                    self._mark("first_text_queued", request, began)
                                await queue.put(event)
                        except ProviderDenied as exc:
                            refused = exc
                            await queue.put(exc)
                    if refused is None:
                        decoder.finish()
                        if self.stream_observer is not None:
                            self.stream_observer.stream_confirmed()
                        if cache:
                            # Counts only, never content: the cache split behind the
                            # input total the broker charges (ADR 0045, 2026-10-07).
                            # Short digests of the cached prefix parts show which part
                            # changed on a miss; never content.
                            def digest(value):
                                return hashlib.sha256(json.dumps(
                                    value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False).encode()).hexdigest()[:8]
                            system = payload["system"]
                            text = system[0]["text"] if isinstance(system, list) else system
                            sections = text.split("\n\n")
                            previous = getattr(self, "_last_system_sections", None)
                            self._last_system_sections = sections
                            changed = ([] if previous is None else
                                       sorted({_section_label(item) for item in set(sections) ^ set(previous)}))
                            print("Anthropic cache: write=%d read=%d system=%s tools=%s messages=%d changed=%s" % (
                                decoder.cache_usage["cache_creation_input_tokens"],
                                decoder.cache_usage["cache_read_input_tokens"],
                                digest(payload["system"]), digest(payload.get("tools", [])),
                                len(payload["messages"]), ",".join(changed) or "-"), file=sys.stderr, flush=True)
                    if refused is None:
                        outcome = "stream_completed"
        except asyncio.CancelledError:
            if timing is not None:
                timing.failed(canceled=True)
            outcome = "stream_cancelled"
            raise
        except BaseException as exc:
            if timing is not None:
                timing.failed()
            if isinstance(exc, aiohttp.ClientError):
                exc.stream_break = stream_break(
                    exc, reused=any(item["stage"] == "connection_reused" and item["request"] == request
                                    for item in self.timings),
                    began=began, previous_end=self._last_stream_end, headers_at=headers_at, received=received,
                    model=self.profile.model)
            if refused is None:
                await queue.put(exc)
        finally:
            self._last_stream_end = time.monotonic()
            if timing is not None:
                if refused is not None:
                    timing.failed()
                timing.finished()
            self._mark(outcome, request, began)
            credential.clear()
            await queue.put(_STREAM_END)

    async def stop_readers(self):
        """Stop live readers and close connectors on this transport and any child transports."""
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
