"""Unit tests for Anthropic/Bedrock SSE decoding, FIFO thinking replay, EventStream retries, and Bedrock toolConfig cache."""

import asyncio
import json
import struct
import zlib
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from .anthropic_bedrock_common import THINKING_REPLAY_LIMIT, parse_tool_arguments
from .anthropic_model import (
    MODEL as ANTHROPIC_MODEL,
    OPUS_THINKING_MODEL,
    AnthropicProfileV2,
    AnthropicResponseDenied,
    AnthropicSSEDecoder,
    AnthropicStreamSelectionDenied,
)
from .bedrock_model import BedrockProfileV2, BedrockStreamDecoder, BedrockTransport
from .model_ledger import retryable_provider_refusal
from .remote_llama import ModelStreamSelectionDenied

TOOL_ALIAS = "connector_mail_search"
TOOL = {
    "type": "function",
    "function": {
        "name": "connector.mail.search",
        "description": "Search mail.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}
KEY = {"handle": str(uuid4()), "provider_workspace": "ws", "key_id": "k1", "key_version": 1}
BEDROCK_EP = {
    "revision": 2,
    "label": "test-bedrock",
    "kind": "bedrock",
    "base_url": "https://bedrock-runtime.us-east-1.amazonaws.com",
    "model": "anthropic.claude-sonnet-4-5-20250929-v1:0",
    "context_tokens": 200000,
    "max_output_tokens": 4096,
    "digest": None,
    "key": KEY,
    "prompt_cache": True,
}


def sse_frame(kind, sep="\n\n", **fields):
    value = {"type": kind, **fields}
    line_sep = "\r\n" if sep == "\r\n\r\n" else "\n"
    return f"event: {kind}{line_sep}data: {json.dumps(value)}{sep}".encode()


def anthropic_stream(*blocks, stop="end_turn", model=ANTHROPIC_MODEL, sep="\n\n"):
    body = sse_frame(
        "message_start",
        sep=sep,
        message={
            "id": "msg_1",
            "model": model,
            "usage": {"input_tokens": 10, "output_tokens": 0},
        },
    )
    for block in blocks:
        body += block
    body += sse_frame(
        "message_delta",
        sep=sep,
        delta={"stop_reason": stop, "stop_sequence": None},
        usage={"output_tokens": 4},
    )
    body += sse_frame("message_stop", sep=sep)
    return body


def encode_eventstream(hdrs, payload):
    hbuf = bytearray()
    for k, v in hdrs:
        kb = k.encode("utf-8")
        hbuf.append(len(kb))
        hbuf.extend(kb)
        vb = v.encode("utf-8")
        hbuf.append(7)
        hbuf.extend(struct.pack("!H", len(vb)))
        hbuf.extend(vb)
    total_len = 12 + len(hbuf) + len(payload) + 4
    prelude = struct.pack("!II", total_len, len(hbuf))
    prelude_crc = zlib.crc32(prelude) & 0xFFFFFFFF
    body = prelude + struct.pack("!I", prelude_crc) + bytes(hbuf) + payload
    msg_crc = zlib.crc32(body) & 0xFFFFFFFF
    return body + struct.pack("!I", msg_crc)


class AnthropicDecoderHardeningTests(TestCase):
    def test_crlf_sse_separators_decode_across_chunk_boundaries(self):
        raw = anthropic_stream(
            sse_frame("content_block_start", sep="\r\n\r\n", index=0, content_block={"type": "text", "text": ""}),
            sse_frame("content_block_delta", sep="\r\n\r\n", index=0, delta={"type": "text_delta", "text": "hello"}),
            sse_frame("content_block_stop", sep="\r\n\r\n", index=0),
            sep="\r\n\r\n",
        )
        decoder = AnthropicSSEDecoder("scope", {}, text_batch_seconds=0)
        events = []
        # Feed 7 bytes at a time so \r\n\r\n splits across chunks.
        for start in range(0, len(raw), 7):
            events.extend(decoder.feed(raw[start:start + 7]))
        decoder.finish()
        self.assertEqual([e["type"] for e in events], ["response.output_text.delta", "response.completed"])
        self.assertEqual(events[0]["delta"], "hello")

    def test_non_empty_thinking_delta_and_seeded_signature_replace_then_append(self):
        raw = anthropic_stream(
            sse_frame(
                "content_block_start",
                index=0,
                content_block={"type": "thinking", "thinking": "seed ", "signature": "stale-seed"},
            ),
            sse_frame("content_block_delta", index=0, delta={"type": "thinking_delta", "thinking": "reasoning step"}),
            sse_frame("content_block_delta", index=0, delta={"type": "signature_delta", "signature": "sig-part-1"}),
            sse_frame("content_block_delta", index=0, delta={"type": "signature_delta", "signature": "-part-2"}),
            sse_frame("content_block_stop", index=0),
            sse_frame(
                "content_block_start",
                index=1,
                content_block={"type": "tool_use", "id": "toolu_1", "name": TOOL_ALIAS, "input": {}},
            ),
            sse_frame("content_block_delta", index=1, delta={"type": "input_json_delta", "partial_json": '{"query":"x"}'}),
            sse_frame("content_block_stop", index=1),
            stop="tool_use",
            model=OPUS_THINKING_MODEL,
        )
        decoder = AnthropicSSEDecoder("scope", {TOOL_ALIAS: "connector.mail.search"}, model=OPUS_THINKING_MODEL)
        events = decoder.feed(raw)
        decoder.finish()
        self.assertEqual(events[-1]["type"], "response.completed")
        self.assertEqual(
            decoder.provider_blocks[0],
            {"type": "thinking", "thinking": "seed reasoning step", "signature": "sig-part-1-part-2"},
        )

    def test_retryable_sse_error_events_before_output_become_retryable_refusals(self):
        for err_type, expected_status in (
            ("overloaded_error", 529),
            ("api_error", 500),
            ("rate_limit_error", 429),
        ):
            with self.subTest(err_type=err_type):
                raw = sse_frame("error", error={"type": err_type, "message": "transient"})
                decoder = AnthropicSSEDecoder("scope", {})
                with self.assertRaises(AnthropicStreamSelectionDenied) as caught:
                    decoder.feed(raw)
                self.assertEqual(caught.exception.status, expected_status)
                self.assertTrue(retryable_provider_refusal(caught.exception))
        # After a content block has started, the same error stays a fatal AnthropicResponseDenied.
        started = AnthropicSSEDecoder("scope", {})
        started.feed(
            sse_frame("message_start", message={"id": "msg_1", "model": ANTHROPIC_MODEL, "usage": {"input_tokens": 1, "output_tokens": 0}})
            + sse_frame("content_block_start", index=0, content_block={"type": "text", "text": ""})
        )
        with self.assertRaises(AnthropicResponseDenied):
            started.feed(sse_frame("error", error={"type": "overloaded_error", "message": "late"}))
        # Non-retryable error type before output stays AnthropicResponseDenied.
        with self.assertRaises(AnthropicResponseDenied):
            AnthropicSSEDecoder("scope", {}).feed(
                sse_frame("error", error={"type": "invalid_request_error", "message": "bad"})
            )

    def test_malformed_tool_json_emits_malformed_marker_on_non_thinking_stream(self):
        raw = anthropic_stream(
            sse_frame(
                "content_block_start",
                index=0,
                content_block={"type": "tool_use", "id": "toolu_1", "name": TOOL_ALIAS, "input": {}},
            ),
            sse_frame("content_block_delta", index=0, delta={"type": "input_json_delta", "partial_json": '{"query":'}),
            sse_frame("content_block_stop", index=0),
            stop="tool_use",
        )
        decoder = AnthropicSSEDecoder("scope", {TOOL_ALIAS: "connector.mail.search"}, text_batch_seconds=0)
        events = decoder.feed(raw)
        decoder.finish()
        call = events[0]["item"]
        self.assertEqual((call["name"], call["arguments"], call["malformed"]), ("connector.mail.search", {}, True))
        # Duplicate keys and non-finite floats remain strictly rejected via parse_tool_arguments.
        for strict_bad in ('{"query":"a","query":"b"}', '{"query":NaN}', '{"query":1e999}'):
            with self.subTest(strict_bad=strict_bad), self.assertRaises(AnthropicResponseDenied):
                parse_tool_arguments(strict_bad)

    def test_thinking_replay_evicts_oldest_groups_fifo_at_bound(self):
        profile = AnthropicProfileV2(model=OPUS_THINKING_MODEL, version="opus-fifo")
        sig_size = THINKING_REPLAY_LIMIT // 2 - 200
        ids = [str(uuid4()), str(uuid4()), str(uuid4())]
        for i, cid in enumerate(ids):
            blocks = [{"type": "thinking", "thinking": "", "signature": f"{i}" * sig_size}]
            profile.remember_tool_response(
                blocks,
                {cid: {"provider_id": f"tu_{i}", "name": "connector.mail.search", "alias": TOOL_ALIAS, "arguments": {}}},
            )
        self.assertNotIn(ids[0], profile._tool_replay)
        self.assertIn(ids[1], profile._tool_replay)
        self.assertIn(ids[2], profile._tool_replay)
        self.assertLessEqual(profile._replay_bytes, THINKING_REPLAY_LIMIT)
        # Single oversized block is skipped without raising.
        oversized_id = str(uuid4())
        profile.remember_tool_response(
            [{"type": "thinking", "thinking": "", "signature": "z" * (THINKING_REPLAY_LIMIT + 10)}],
            {oversized_id: {"provider_id": "tu_big", "name": "t", "alias": "t", "arguments": {}}},
        )
        self.assertNotIn(oversized_id, profile._tool_replay)


class BedrockTransportHardeningTests(TestCase):
    def test_bedrock_keeps_full_tool_config_on_allow_tools_false_with_history(self):
        profile = BedrockProfileV2(BEDROCK_EP)
        profile.enable_prompt_cache()
        cid = str(uuid4())
        ctx = {
            "instructions": "Host prompt.",
            "tools": [TOOL],
            "messages": [
                {"role": "user", "content": "Search"},
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": cid, "type": "function", "function": {"name": "connector.mail.search", "arguments": {"query": "hi"}}}
                    ],
                },
                {"role": "tool", "tool_call_id": cid, "name": "connector.mail.search", "content": "ok"},
                {"role": "user", "content": "Summarize"},
            ],
        }
        working, _, _ = profile.request(ctx, allow_tools=True)
        final, _, _ = profile.request(ctx, allow_tools=False)
        self.assertEqual(final["toolConfig"]["tools"], working["toolConfig"]["tools"])
        self.assertIs(final["allow_tools"], False)

    def test_bedrock_retries_pre_start_transient_eventstream_exceptions(self):
        for exc_type, expected_status in (
            ("serviceUnavailableException", 503),
            ("modelStreamErrorException", 503),
            ("internalServerException", 500),
        ):
            with self.subTest(exc_type=exc_type):
                frame = encode_eventstream(
                    [(":message-type", "exception"), (":exception-type", exc_type)],
                    b'{"message":"transient"}',
                )
                with self.assertRaises(ModelStreamSelectionDenied) as caught:
                    BedrockStreamDecoder("s", {}, model=BEDROCK_EP["model"]).feed(frame)
                self.assertEqual(caught.exception.status, expected_status)
                self.assertTrue(retryable_provider_refusal(caught.exception))
        # After messageStart, exception frames stay non-retryable.
        dec = BedrockStreamDecoder("s", {}, model=BEDROCK_EP["model"])
        dec.feed(encode_eventstream([(":message-type", "event"), (":event-type", "messageStart")], b'{"role":"assistant"}'))
        late = encode_eventstream([(":message-type", "exception"), (":exception-type", "serviceUnavailableException")], b"{}")
        with self.assertRaises(AnthropicResponseDenied) as caught:
            dec.feed(late)
        self.assertFalse(retryable_provider_refusal(caught.exception))

    def test_bedrock_http_408_raises_retryable_stream_selection_denied(self):
        profile = BedrockProfileV2(BEDROCK_EP)
        transport = BedrockTransport(BEDROCK_EP, profile)
        payload, _, _ = profile.request({"instructions": "Hi", "messages": [{"role": "user", "content": "x"}], "tools": []})
        cred = {
            "access_key_id": "TESTBEDROCKKEY000001",
            "secret_access_key": "test-secret",
            "session_token": None,
            "provider_workspace": KEY["provider_workspace"],
            "key_id": KEY["key_id"],
            "key_version": KEY["key_version"],
        }

        class Resp408:
            status = 408
            content_type = "application/json"
            headers = {"Retry-After": "1"}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            @property
            def content(self):
                class C:
                    async def iter_chunked(self, n):
                        yield b'{"message":"timeout"}'

                return C()

        class Sess:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def post(self, *a, **kw):
                return Resp408()

        async def run():
            with patch("aiohttp.ClientSession", Sess):
                try:
                    await anext(transport.events(payload, cred))
                finally:
                    await transport.settle(timeout=5)

        with self.assertRaises(ModelStreamSelectionDenied) as caught:
            asyncio.run(run())
        self.assertEqual((caught.exception.status, caught.exception.retry_after), (408, 1.0))
        self.assertTrue(retryable_provider_refusal(caught.exception))
