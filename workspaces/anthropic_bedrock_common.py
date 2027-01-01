"""Shared message conversion, stream decoding, and transport helpers for Anthropic and Bedrock."""

import asyncio
from copy import deepcopy
import hashlib
import json
import re
import sys
import time
from uuid import UUID, uuid5

import aiohttp

from .conversations import bounded_text
from .denials import DiagnosticDenied
from .errors import ProviderDenied
from .identifiers import DuplicateKeyError, StrictJSONError, strict_loads
from .local_model import (
    CALL_SECONDS, PROFILE_VALIDATION_REQUEST, TEXT_BATCH_SECONDS, TOOL_CALL_NAMESPACE, StreamProgress, TextBatcher,
)
from .model_performance_timing import producer_event, stream_break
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
from .remote_llama import measured_checked


PROVIDER_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
FRAME_LIMIT = 64 * 1024
STREAM_LIMIT = 4 * 1024 * 1024
THINKING_REPLAY_LIMIT = 256 * 1024
ERROR_BODY_LIMIT = 4096
STREAM_END = object()

REFUSED_STOP_REASONS = {
    "stop_sequence": "stop-sequence",
    "pause_turn": "pause-turn",
    "refusal": "refusal",
    "model_context_window_exceeded": "context-window",
}

BLOCK_KINDS = frozenset({
    "text", "tool_use", "thinking", "redacted_thinking",
    "server_tool_use", "web_search_tool_result",
})


def strict_json_loads(data):
    """Parse provider JSON strictly without allowing non-finite floats."""
    import math

    def floating(value):
        number = float(value)
        if not math.isfinite(number):
            raise StrictJSONError("Non-finite number")
        return number

    return strict_loads(data, parse_float=floating)


class ClaudeResponseDenied(ProviderDenied):
    """Safe operator diagnostics; never include provider values or field names."""

    def __init__(self, code, *, field, kind=None):
        self.diagnostic = {
            "code": "provider-model-mismatch" if code == "response-identity-mismatch" else "provider-response-invalid",
            "stage": "provider-response",
        }
        self.code = code
        self.stage = "provider-response"
        self.fields = (field,)
        self.kind = kind if kind in BLOCK_KINDS or kind == "other" else None
        super().__init__(
            f"{self.stage}:{code}:{field}" + (f":{self.kind}" if self.kind is not None else "")
        )


async def read_bounded_error(response, *, limit=ERROR_BODY_LIMIT):
    """Read at most ``limit`` bytes of an HTTP error response body within 2 seconds."""
    body = bytearray()
    try:
        async with asyncio.timeout(2):
            async for chunk in response.content.iter_chunked(4096):
                body.extend(chunk)
                if len(body) > limit:
                    return b""
    except Exception:
        return b""
    return bytes(body)


def tool_aliases(names):
    """Map host tool names to provider-safe aliases."""
    readable = {
        name: name if PROVIDER_TOOL_NAME.fullmatch(name) else re.sub(r"[^A-Za-z0-9_-]", "_", name)[:64]
        for name in names
    }
    counts = {}
    for alias in readable.values():
        counts[alias] = counts.get(alias, 0) + 1
    return {
        name: alias if alias and counts[alias] == 1 else "ap_" + hashlib.sha256(name.encode()).hexdigest()[:32]
        for name, alias in readable.items()
    }


def validate_images(images, allowed_media_types, max_base64_len, make_block, provider_label, *, max_decoded_len=None):
    """Validate host-assembled image attachments and convert them with ``make_block``."""
    import base64

    if not isinstance(images, (list, tuple)) or len(images) > 4:
        raise ProviderDenied(f"Invalid {provider_label} image list.")
    blocks = []
    for image in images:
        if (not isinstance(image, dict) or set(image) != {"media_type", "data"}
                or image["media_type"] not in allowed_media_types
                or type(image["data"]) is not str or not image["data"]
                or len(image["data"]) > max_base64_len):
            raise ProviderDenied(f"Invalid {provider_label} image.")
        try:
            decoded = base64.b64decode(image["data"], validate=True)
        except ValueError as exc:
            raise ProviderDenied(f"Invalid {provider_label} image.") from exc
        if max_decoded_len is not None and len(decoded) > max_decoded_len:
            raise ProviderDenied(f"Invalid {provider_label} image.")
        blocks.append(make_block(image))
    return blocks


_SECTION_LABELS = (
    ("# Tools reachable through tool_search", "bridged-tools"),
    ("# Available host capabilities", "capabilities"),
    ("Host turn budget", "budget"),
    ("When a request asks for several separate results", "todo"),
    ("When missing information", "clarify"),
    ("# Verification in tool output", "family"),
    ("# Bounded source checks", "family"),
    ("# Finishing near the limit", "family"),
)


def section_label(section):
    for opening, label in _SECTION_LABELS:
        if section.startswith(opening):
            return label
    return "other"


def parse_tool_arguments(raw_json, *, allow_malformed=False):
    """Parse tool JSON object arguments; reject duplicate keys and non-finite floats even when recovering."""
    try:
        arguments = strict_json_loads(raw_json or "{}")
    except (DuplicateKeyError, StrictJSONError):
        raise ClaudeResponseDenied("invalid-tool-call-output", field="response") from None
    except (ValueError, RecursionError):
        if allow_malformed:
            return None
        raise ClaudeResponseDenied("invalid-tool-call-output", field="response") from None
    if not isinstance(arguments, dict):
        if allow_malformed:
            return None
        raise ClaudeResponseDenied("invalid-tool-call-output", field="response")
    return arguments


def block_declared_tool_name(name, declared_tools, closed_tools):
    """Check whether a provider-returned tool name matches declared/closed/bridged tools."""
    return (
        name in declared_tools
        or name in closed_tools
        or ("tool_call" in declared_tools.values() and bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name)))
    )


def _thinking_bytes(blocks):
    """UTF-8 bytes of thinking/reasoning content in replayed provider blocks, excluding visible text,
    tool_use blocks (already in ``raw_context``), and cryptographic signatures."""
    total = 0
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "thinking" and isinstance(block.get("thinking"), str):
            total += len(block["thinking"].encode("utf-8"))
        elif block.get("type") == "redacted_thinking" and isinstance(block.get("data"), str):
            total += len(block["data"].encode("utf-8"))
        elif isinstance(block.get("reasoningContent"), dict):
            content = block["reasoningContent"]
            reasoning = content.get("reasoningText")
            if isinstance(reasoning, dict) and isinstance(reasoning.get("text"), str):
                total += len(reasoning["text"].encode("utf-8"))
            elif isinstance(content.get("redactedContent"), str):
                total += len(content["redactedContent"].encode("utf-8"))
    return total


def _is_thinking(block):
    return block.get("type") in ("thinking", "redacted_thinking") or "reasoningContent" in block


def _prefix_digests(payload):
    """One digest for the content before each message of a request, and a last one for the whole request.

    Claude compares the system text, the tools and the earlier messages, but not thinking or cache marks."""
    def plain(blocks):
        blocks = [{"text": blocks}] if isinstance(blocks, str) else blocks
        return json.dumps([
            {key: value for key, value in block.items() if key != "cache_control"} for block in blocks
            if not _is_thinking(block) and "cachePoint" not in block
        ], sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()

    tools = payload.get("tools") or (payload.get("toolConfig") or {}).get("tools") or []
    digest = hashlib.sha256(plain(payload["system"]) + b"\0" + plain(tools))
    for message in payload["messages"]:
        yield digest.hexdigest()
        digest.update(b"\0" + message["role"].encode() + plain(message["content"]))
    yield digest.hexdigest()


class BaseClaudeProfile:
    """Shared message normalization, context-bound calculation, and thinking-replay state."""

    accepts_closed_tools = True
    # The broker may pass a measurement of an earlier round (``measured``).
    scales_bound = True
    # Without a provider count, Anthropic's docs put 1M tokens near 2.5M chars (~30%+ more tokens on newer
    # Claude models); 1.5x bytes//4 (~2.67 B/tok) keeps planning ahead while non-Claude profiles stay at 1.
    unmeasured_plan_scale = 1.5
    units = "tokens"
    _provider_label = "Anthropic"

    def _init_profile_state(self):
        self._tool_replay = {}
        self._replay_bytes = 0
        self.prompt_cache = False

    def enable_prompt_cache(self):
        self.prompt_cache = True
        return self.prompt_cache

    def charge(self, usage):
        return usage["input_tokens"] + usage["output_tokens"]

    def _replays_in(self, payload):
        """(message index, replay state) of each earlier response in a request, oldest first."""
        by_id = {call["provider_id"]: saved for saved in self._tool_replay.values()
                 for call in saved["calls"].values()}
        for index, message in enumerate(payload["messages"]):
            ids = [block.get("id") or (block.get("toolUse") or {}).get("toolUseId") for block in message["content"]]
            saved = next((by_id[item] for item in ids if item in by_id), None)
            if message["role"] == "assistant" and saved is not None:
                yield index, saved

    def _drop_unbound_thinking(self, payload):
        """Leave out the thinking that Claude would refuse because something before it changed.

        Claude 5.6 answers 400 when the content before a thinking block is not what it was (a correction that
        was sent once, shortened tool results, dropped messages). The thinking that stays must be an unbroken
        run, so everything up to the newest block that no longer matches is left out."""
        if not self.preserves_thinking or not self._tool_replay:
            return
        replays = list(self._replays_in(payload))
        digests = list(_prefix_digests(payload)) if replays else []
        stale = max((index for index, saved in replays
                     if saved["prefix"] is not None and saved["prefix"] != digests[index]), default=-1)
        for index, _ in replays:
            if index <= stale:
                message = payload["messages"][index]
                message["content"] = [block for block in message["content"] if not _is_thinking(block)]

    def remember_tool_response(self, blocks, calls, payload=None):
        """Keep a response for the turn's next requests. ``payload`` is the request that produced it."""
        if not self.preserves_thinking or not calls:
            return
        if (not isinstance(blocks, list) or not isinstance(calls, dict)
                or not 1 <= len(calls) <= MAX_TOOL_CALLS
                or any(call_id in self._tool_replay for call_id in calls)):
            raise ProviderDenied(f"Invalid {self._provider_label} thinking replay state.")
        raw = json.dumps(blocks, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        if self._replay_bytes + len(raw) > THINKING_REPLAY_LIMIT:
            raise ProviderDenied(f"{self._provider_label} thinking replay exceeds its worker bound.")
        visible = "".join(
            block["text"] for block in blocks
            if isinstance(block, dict) and isinstance(block.get("text"), str)
            and (block.get("type") == "text" or "type" not in block)
        )
        group = object()
        saved = {
            "group": group,
            "blocks": deepcopy(blocks),
            "calls": deepcopy(calls),
            "visible": visible,
            "size": len(raw),
            "thinking_size": _thinking_bytes(blocks),
            "prefix": None,
        }
        if payload is not None:
            if any(_is_thinking(block) for block in blocks):
                *_, saved["prefix"] = _prefix_digests(payload)
            for index, earlier in self._replays_in(payload):
                if (earlier["prefix"] is not None
                        and not any(_is_thinking(block) for block in payload["messages"][index]["content"])):
                    earlier["prefix"] = ""  # Left out once: this response does not follow it, so it stays out.
        for call_id in calls:
            self._tool_replay[call_id] = saved
        self._replay_bytes += len(raw)

    def replayed_thinking_bytes(self, context):
        """UTF-8 bytes of replayed thinking blocks present in ``context`` but absent from ``raw_context``."""
        if not self.preserves_thinking or not self._tool_replay or not isinstance(context, dict):
            return 0
        messages = context.get("messages")
        if not isinstance(messages, list):
            return 0
        seen, total = set(), 0
        for message in messages:
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            for call in message.get("tool_calls") or ():
                replay = self._tool_replay.get(call.get("id")) if isinstance(call, dict) else None
                if replay is not None and replay["group"] not in seen:
                    seen.add(replay["group"])
                    total += replay["thinking_size"]
        return total

    @staticmethod
    def _append_blocks(messages, role, blocks):
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": blocks})

    @staticmethod
    def _validate_and_alias_tools(tools):
        validate_request({
            "operation": "model.respond",
            "schema": 2,
            "request": PROFILE_VALIDATION_REQUEST,
            "round": 1,
            "segment": [],
            "tools": tools,
        })
        return tool_aliases([tool["function"]["name"] for tool in tools])

    def _prepare_request_common(self, context, allow_tools, closed_tools):
        if type(allow_tools) is not bool:
            raise ProviderDenied("Invalid host tool choice.")
        if not isinstance(context, dict) or set(context) != {"instructions", "messages", "tools"}:
            raise ProviderDenied(f"Invalid {self._provider_label} model context.")
        if any(not isinstance(name, str) or not PROVIDER_TOOL_NAME.fullmatch(name) for name in closed_tools):
            raise ProviderDenied("Invalid closed tool name.")
        encoded = encode_context(context)
        bounded_text(context["instructions"], 65536)
        tools, aliases = self._tools(context["tools"])
        closed = sorted(set(closed_tools) - set(aliases))
        return encoded, tools, aliases, closed

    def _context_estimate(self, encoded, replay_bytes, message_count, tool_count, context):
        return (
            (len(encoded) + replay_bytes) // 2
            + 64 * (message_count + tool_count + 1)
            + 8192
            + 2000 * image_count(context)
        )

    def _resolve_bound(self, encoded, replay_bytes, message_count, tool_count, context, measured, estimate_only):
        """Return the raw estimate when ``estimate_only`` is set, or the checked prompt bound."""
        estimate = self._context_estimate(encoded, replay_bytes, message_count, tool_count, context)
        if estimate_only:
            return estimate
        return self._check_context_bound(estimate, measured)

    def _check_context_bound(self, estimate, measured):
        """ADR 0290: the prompt bound. Only a request that the estimate refuses uses ``measured``, the provider's
        count of an earlier request of the turn and the estimate of that request. When appending, the counted prefix
        keeps its exact count with a 5% cushion and only the new delta takes the fail-closed estimate. When shrinking
        (after clearing older tool results), the estimate scales with a 10% density-shift margin clamped to [0.5, 1.0].
        A request admitted so reserves the whole room, so its real count cannot pass the reserve."""
        measured_checked(measured)
        room = self.context_tokens - self.max_output_tokens
        if estimate <= room:
            return estimate
        if measured is not None:
            count, before = measured
            if estimate >= before:
                # Exact integer ceil(count * 1.05) + unmeasured delta.
                projected = min(estimate, (count * 105 + 99) // 100 + (estimate - before))
            else:
                # Exact integer ceil(estimate * min(1.0, max(0.5, count / before * 1.10))).
                numerator = min(before * 100, max(before * 50, count * 110))
                projected = min(estimate, (estimate * numerator + before * 100 - 1) // (before * 100))
            if projected <= room:
                return room
        raise DiagnosticDenied("model-context-limit")

    def _convert_messages(self, messages, tools, aliases, closed=()):
        label = self._provider_label
        article = "An Anthropic" if label == "Anthropic" else "A Bedrock"
        if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_CONTEXT_MESSAGES:
            raise ProviderDenied(f"Invalid {label} model message count.")
        names = {item["function"]["name"] for item in tools} | set(closed)
        result = []
        outstanding = {}
        replayed = set()
        replay_bytes = 0
        for message in messages:
            if not isinstance(message, dict):
                raise ProviderDenied(f"Unsupported {label} transcript record.")
            role = message.get("role")
            is_call = role == "assistant" and set(message) == {"role", "tool_calls"}
            if outstanding and role != "tool" and not is_call:
                raise ProviderDenied(f"{article} tool call is missing its result.")
            if role in ("user", "assistant") and self._is_text_or_user_image_message(message, role):
                bounded_text(message["content"], 65536)
                self._append_blocks(result, role, self._format_text_blocks(message))
            elif is_call:
                replay_bytes += self._append_tool_calls(
                    message["tool_calls"], names, aliases, result, outstanding, replayed
                )
            elif role == "tool" and self._is_tool_result_input(message):
                call_id = message.get("tool_call_id")
                matched = outstanding.pop(call_id, None)
                if matched is None or matched[0] != message.get("name"):
                    raise ProviderDenied(f"Invalid {label} tool-result history.")
                bounded_text(message["content"], 65536)
                self._append_blocks(result, "user", [self._format_tool_result_block(matched[1], message)])
            else:
                raise ProviderDenied(f"Unsupported {label} transcript record.")
        if self._is_open_transcript(messages, result, outstanding):
            raise ProviderDenied(f"{article} model round has an open transcript.")
        return result, replay_bytes

    def _append_tool_calls(self, calls, names, aliases, result, outstanding, replayed):
        label = self._provider_label
        replay_bytes = 0
        if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_TOOL_CALLS:
            raise ProviderDenied(f"Invalid {label} tool-call history.")
        blocks, pending = [], bool(outstanding)
        for call in calls:
            if (not isinstance(call, dict) or set(call) != {"id", "type", "function"}
                    or call.get("type") != "function"):
                raise ProviderDenied(f"Invalid {label} tool-call history.")
            try:
                call_id = str(UUID(call["id"]))
            except (KeyError, ValueError, TypeError, AttributeError):
                raise ProviderDenied(f"Invalid {label} tool-call history.") from None
            function = call["function"]
            if (call_id != call["id"] or not isinstance(function, dict)
                    or set(function) != {"name", "arguments"}
                    or function.get("name") not in names
                    or not isinstance(function.get("arguments"), dict)
                    or call_id in outstanding):
                raise ProviderDenied(f"Invalid {label} tool-call history.")
            raw = json.dumps(
                function["arguments"], sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode()
            if len(raw) > MAX_ARGUMENT_BYTES:
                raise ProviderDenied(f"Invalid {label} tool-call history.")
            replay = self._tool_replay.get(call_id)
            if replay is not None:
                expected = replay["calls"].get(call_id)
                if (expected is None or expected["name"] != function["name"]
                        or expected["arguments"] != function["arguments"]
                        or expected["alias"] != aliases[function["name"]] and not expected.get("undeclared")):
                    raise ProviderDenied(f"{label} thinking replay conflicts with tool history.")
                group = replay["group"]
                if group not in replayed:
                    visible = replay["visible"]
                    if visible:
                        if not self._matches_visible_assistant_block(result, visible):
                            raise ProviderDenied(f"{label} thinking replay conflicts with visible history.")
                        result.pop()
                    self._append_blocks(result, "assistant", deepcopy(replay["blocks"]))
                    replayed.add(group)
                    replay_bytes += replay["size"]
                outstanding[call_id] = (function["name"], expected["provider_id"])
            else:
                outstanding[call_id] = (function["name"], call_id)
                blocks.append(self._format_tool_use_block(call_id, aliases[function["name"]], function["arguments"]))
        if (blocks and pending and len(result) >= 2 and result[-2]["role"] == "assistant"
                and result[-1]["role"] == "user"
                and all(self._is_tool_result_block(item) for item in result[-1]["content"])):
            result[-2]["content"].extend(blocks)
        elif blocks:
            self._append_blocks(result, "assistant", blocks)
        return replay_bytes


class BaseClaudeStreamDecoder:
    """Shared stream accumulation and terminal event emission for Anthropic and Bedrock."""

    def _init_decoder_state(
        self,
        request_scope,
        declared_tools,
        *,
        text_batch_seconds=TEXT_BATCH_SECONDS,
        model="",
        bridge_array=False,
        cache=False,
        thinking=False,
        closed_tools=(),
    ):
        self.request_scope = request_scope
        self.closed_tools = frozenset(closed_tools)
        self.cache = bool(cache)
        self.cache_usage = {"cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
        self.declared_tools = dict(declared_tools)
        self.bridge_array = bridge_array
        self.model = model
        self.thinking = bool(thinking)
        self.batch = TextBatcher(text_batch_seconds)
        self.progress = StreamProgress()
        self.text_emitted = False
        self.total = 0
        self.sequence = 0
        self.blocks = {}
        self.stop_reason = None
        self.usage = None
        self.terminal = False
        self.answer_bytes = 0
        self.thinking_bytes = 0
        self.provider_blocks = None
        self.call_mappings = None

    def _count_tool_uses(self):
        return sum(item is not None and item["type"] == "tool_use" for item in self.blocks.values())

    def _note_progress(self, output):
        """Count a block start or a delta that holds any text besides its type, at the top or one level down.

        A thinking delta counts also when it is empty: Claude hides its thinking text by default, and then these
        deltas alone show that it works. The decoder has already refused a delta for a block that is not open."""
        thinking = output.get("type") in ("thinking_delta", "signature_delta") or "reasoningContent" in output
        parts = [output, *(value for value in output.values() if isinstance(value, dict))]
        if thinking or any(isinstance(value, str) and value
                           for part in parts for name, value in part.items() if name != "type"):
            self.progress.count += 1

    def _charge_thinking_bytes(self, text):
        self.thinking_bytes += len(text.encode())
        if self.thinking_bytes > THINKING_REPLAY_LIMIT:
            raise ClaudeResponseDenied("thinking-replay-limit-exceeded", field="response")

    def _append_text_delta(self, block, text, events):
        self.answer_bytes += len(text.encode())
        if self.answer_bytes > MAX_ANSWER_BYTES:
            raise ClaudeResponseDenied("model-answer-limit-exceeded", field="response")
        block["text"] += text
        self.batch.add(text)
        if (text and not self.text_emitted) or self.batch.due():
            self._flush(events)

    def _append_tool_input_delta(self, block, partial_json):
        if block.get("oversized") or block.get("unavailable"):
            return
        block["arguments"] += partial_json
        if len(block["arguments"].encode()) > MAX_ARGUMENT_BYTES:
            if self.thinking:
                raise ClaudeResponseDenied("tool-arguments-exceed-their-limit", field="response")
            block["arguments"], block["oversized"] = "", True

    def _record_tool_use_start(self, index, provider_id, name, *, caller=None):
        count = self._count_tool_uses()
        extra = {"caller": deepcopy(caller) if caller is not None else None} if caller is not None else {}
        if block_declared_tool_name(name, self.declared_tools, self.closed_tools) and count < MAX_TOOL_CALLS:
            undeclared = name not in self.declared_tools and name not in self.closed_tools
            self.blocks[index] = {
                "type": "tool_use",
                "provider_id": provider_id,
                "alias": name,
                "name": "tool_call" if undeclared else self.declared_tools.get(name, name),
                "undeclared": undeclared,
                "arguments": "",
                **extra,
            }
            return True
        if not self.thinking and count >= MAX_TOOL_CALLS:
            self.blocks[index] = {"type": "dropped"}
            return True
        if UNAVAILABLE_TOOL in self.closed_tools and count < MAX_TOOL_CALLS:
            self.blocks[index] = {
                "type": "tool_use",
                "provider_id": provider_id,
                "alias": UNAVAILABLE_TOOL,
                "name": UNAVAILABLE_TOOL,
                "undeclared": False,
                "unavailable": True,
                "arguments": "",
                **extra,
            }
            return True
        return False

    def _validate_open_blocks_at_stop(self, reason, field):
        open_blocks = [block for block in self.blocks.values() if block is not None and not block.get("stopped")]
        if (open_blocks and reason == "max_tokens" and not self.thinking
                and all(block["type"] in ("text", "tool_use") for block in open_blocks)):
            for block in open_blocks:
                block["stopped"] = True
            open_blocks = []
        if open_blocks:
            raise ClaudeResponseDenied(
                "terminal-with-open-block-" + reason.replace("_", "-"),
                field=field, kind=open_blocks[0]["type"],
            )

    def _finalize_terminal_response(self, events):
        if any(block is not None and not block.get("stopped") for block in self.blocks.values()):
            raise ClaudeResponseDenied("content-block-remained-open", field="response")
        calls = [
            block for _, block in sorted(self.blocks.items())
            if block is not None and block["type"] == "tool_use"
        ]
        truncated = bool(calls) and self.stop_reason == "max_tokens"
        if truncated and self.thinking:
            raise ClaudeResponseDenied("incomplete-tool-call-output", field="response")
        if not truncated and calls and self.stop_reason == "end_turn":
            self.stop_reason = "tool_use"
        if (not calls and self.stop_reason == "tool_use"
                and any(block is not None and block["type"] == "text" and block["text"].strip()
                        for block in self.blocks.values())):
            self.stop_reason = "end_turn"
        if not truncated and bool(calls) != (self.stop_reason == "tool_use"):
            raise ClaudeResponseDenied("tool-call-terminal-mismatch", field="response")
        self._flush(events)
        preserved = self._preserved_blocks(truncated) if self.thinking and calls else None
        mappings = self._emit_tool_calls(calls, truncated, events)
        if self.thinking and calls:
            self.provider_blocks = preserved
            self.call_mappings = mappings
        terminal = "response.incomplete" if self.stop_reason == "max_tokens" else "response.completed"
        response = {"usage": dict(self.usage)}
        if self.stop_reason == "max_tokens":
            response["incomplete_details"] = {"reason": "max_output_tokens"}
        if self.cache:
            response["cache"] = {
                "read": self.cache_usage["cache_read_input_tokens"],
                "write": self.cache_usage["cache_creation_input_tokens"],
            }
        events.append(self._emit(terminal, response=response))
        self.terminal = True

    def _emit_tool_calls(self, calls, truncated, events):
        mappings = {}
        for position, call in enumerate(calls):
            marker = "oversized" if call.get("oversized") else "truncated" if truncated else None
            if marker is None:
                arguments = parse_tool_arguments(call["arguments"], allow_malformed=not self.thinking)
                if arguments is None:
                    marker = "malformed"
            if marker is not None:
                raw = json.dumps(
                    {"name": call["name"], marker: True, "provider_id": call["provider_id"]},
                    sort_keys=True, separators=(",", ":"),
                )
                call_id = str(uuid5(TOOL_CALL_NAMESPACE, self.request_scope + "\0" + str(position) + "\0" + raw))
                events.append(self._emit("response.output_item.done", item={
                    "type": "function_call", "call_id": call_id, "name": call["name"],
                    "arguments": {}, marker: True,
                }))
                continue
            if call["undeclared"]:
                target = {"name": call["alias"], "arguments": arguments}
                arguments = {"calls": [target]} if self.bridge_array else target
            raw = json.dumps(
                {"name": call["name"], "arguments": arguments},
                sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
            )
            call_id = str(uuid5(TOOL_CALL_NAMESPACE, self.request_scope + "\0" + str(position) + "\0" + raw))
            mappings[call_id] = {
                "provider_id": call["provider_id"],
                "name": call["name"],
                "alias": call["alias"],
                "arguments": arguments,
                "undeclared": call["undeclared"],
            }
            events.append(self._emit("response.output_item.done", item={
                "type": "function_call", "call_id": call_id,
                "name": call["name"], "arguments": arguments,
            }))
        return mappings

    def _flush(self, events):
        if self.batch.pending:
            text = self.batch.take()
            self.text_emitted = self.text_emitted or bool(text)
            events.append(self._emit("response.output_text.delta", delta=text))

    def _emit(self, kind, **fields):
        result = {"type": kind, "sequence_number": self.sequence, **fields}
        self.sequence += 1
        return result


class BaseClaudeTransport:
    """Shared async streaming transport lifecycle, tracing, and timing."""

    retry_pre_send_connect_timeout = True
    stream_observer = None
    stream_progress = None
    _transport_label = "Anthropic"

    def _init_transport_state(self, sock_read_timeout, text_batch_seconds):
        if type(sock_read_timeout) not in (int, float) or not 1 <= sock_read_timeout <= 300:
            raise ProviderDenied(f"Invalid {self._transport_label} read timeout.")
        self.sock_read_timeout = sock_read_timeout
        self.text_batch_seconds = text_batch_seconds
        self._readers = set()
        self._connector = None
        self._requests = 0
        self._last_stream_end = None
        self.timings = []

    def _mark(self, stage, request, began):
        self.timings.append({
            "stage": stage,
            "request": request,
            "at": time.time(),
            "elapsed_seconds": round(time.monotonic() - began, 6),
        })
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

    def _stream_events(self, payload, credential, validate_fn, check_cred_fn):
        async def iterate():
            nonlocal credential
            validate_fn(payload, self.profile)
            checked = check_cred_fn(credential)
            del credential
            timeout = aiohttp.ClientTimeout(total=CALL_SECONDS, connect=5, sock_read=self.sock_read_timeout)
            queue = asyncio.Queue()
            progress = StreamProgress()
            self.stream_progress = progress
            if self.stream_observer is not None:
                self.stream_observer.stream_started()
            reader = asyncio.get_running_loop().create_task(
                self._read(payload, checked, timeout, queue, progress=progress)
            )
            self._readers.add(reader)
            reader.add_done_callback(self._readers.discard)
            del checked
            try:
                while True:
                    item = await queue.get()
                    if item is STREAM_END:
                        return
                    if isinstance(item, BaseException):
                        raise item
                    yield item
            finally:
                if self.stream_progress is progress:
                    self.stream_progress = None

        return iterate()

    def _ensure_connector(self):
        if self._connector is None or self._connector.closed:
            self._connector = aiohttp.TCPConnector(use_dns_cache=False)
        return self._connector

    async def _consume_stream_chunks(self, response, decoder, request, began, queue, timing, state, progress=None):
        if progress is not None:
            decoder.progress = progress
        drained = 0
        captured = False
        first_text = first_queued = False
        async for chunk in response.content.iter_chunked(4096):
            state["received"] += len(chunk)
            if state["refused"] is not None:
                drained += len(chunk)
                if drained > STREAM_LIMIT:
                    raise ProviderDenied(f"{self._transport_label} stream byte limit exceeded.")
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
                        decoder.provider_blocks, decoder.call_mappings,
                        getattr(decoder, "request_payload", None))
                    captured = True
                for event in emitted:
                    producer_event(timing, event)
                    if (not first_queued and event.get("type") == "response.output_text.delta"
                            and event.get("delta")):
                        first_queued = True
                        self._mark("first_text_queued", request, began)
                    await queue.put(event)
            except ProviderDenied as exc:
                state["refused"] = exc
                await queue.put(exc)

    def _log_cache_usage(self, decoder, system_text, system_payload, tools_payload, message_count):
        def digest(value):
            return hashlib.sha256(
                json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
            ).hexdigest()[:8]

        sections = system_text.split("\n\n")
        previous = getattr(self, "_last_system_sections", None)
        self._last_system_sections = sections
        changed = (
            [] if previous is None
            else sorted({section_label(item) for item in set(sections) ^ set(previous)})
        )
        print(
            f"{self._transport_label} cache: write=%d read=%d system=%s tools=%s messages=%d changed=%s" % (
                decoder.cache_usage["cache_creation_input_tokens"],
                decoder.cache_usage["cache_read_input_tokens"],
                digest(system_payload),
                digest(tools_payload),
                message_count,
                ",".join(changed) or "-",
            ),
            file=sys.stderr,
            flush=True,
        )

    def _annotate_client_error(self, exc, request, began, headers_at, received):
        if isinstance(exc, aiohttp.ClientError):
            exc.stream_break = stream_break(
                exc,
                reused=any(item["stage"] == "connection_reused" and item["request"] == request
                           for item in self.timings),
                began=began,
                previous_end=self._last_stream_end,
                headers_at=headers_at,
                received=received,
                model=self.profile.model,
            )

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
        for child in list(getattr(self, "_child_transports", ())):
            stop = getattr(child, "stop_readers", None)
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
        for child in list(getattr(self, "_child_transports", ())):
            child_settle = getattr(child, "settle", None)
            if callable(child_settle):
                if not await child_settle(timeout=timeout):
                    settled = False
        return settled
